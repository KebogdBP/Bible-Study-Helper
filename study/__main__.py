"""Run the Telegram worker with long polling."""

import asyncio
import logging
import os
from pathlib import Path
import signal

import httpx

from .ai import AI, ServiceError, config
from .bot import Bot, Store, Telegram
from .corpus import Corpus
from .miniapp import configure_url, serve

LOG = logging.getLogger("bible-study")


async def main():
    token = config("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")
    state = Path(config("STUDY_STATE", "data/study.sqlite"))
    state.parent.mkdir(parents=True, exist_ok=True)
    corpus = Corpus(config("BIBLE_DB", "data/bible.sqlite"))
    allowed = [int(value) for value in config("TELEGRAM_ALLOWED_IDS").split(",") if value.strip()]
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=20)) as http:
        telegram = Telegram(http,token)
        identity = await telegram.call("getMe")
        webhook = await telegram.call("getWebhookInfo")
        if webhook.get("url"):
            raise RuntimeError("Telegram bot already has an active webhook")
        await telegram.call("setMyCommands",commands=[
            {"command":"start","description":"Как подготовить встречу"},
            {"command":"menu","description":"Открыть панель отрывка"},
            {"command":"new","description":"Начать новую встречу"},
            {"command":"notes","description":"Добавить заметки руководителя"},
            {"command":"ask","description":"Задать вопрос на любую тему"},
            {"command":"askvoice","description":"Задать голосовой вопрос"},
            {"command":"export","description":"Получить Markdown и PDF по отрывку"},
            {"command":"sources","description":"Источники библейских текстов"},
        ])
        bot = Bot(telegram,AI(http),corpus,Store(state),allowed)
        runner = await serve(bot,token)
        menu = asyncio.create_task(configure_url(bot,stop))
        LOG.info("Polling started for @%s", identity["username"])
        position = None
        try:
            while not stop.is_set():
                request = asyncio.create_task(telegram.call("getUpdates",offset=position,timeout=24,
                                                            allowed_updates=["message","callback_query"]))
                stopped = asyncio.create_task(stop.wait())
                await asyncio.wait((request,stopped),return_when=asyncio.FIRST_COMPLETED)
                if stopped.done():
                    request.cancel()
                    await asyncio.gather(request, return_exceptions=True)
                    break
                stopped.cancel()
                await asyncio.gather(stopped, return_exceptions=True)
                try:
                    updates = request.result()
                except ServiceError as error:
                    LOG.warning("%s",error)
                    await asyncio.sleep(3)
                    continue
                for update in updates:
                    try:
                        if "callback_query" in update:
                            await bot.callback(update["callback_query"])
                        elif "message" in update:
                            await bot.message(update["message"])
                    except ServiceError as error:
                        LOG.warning("Telegram operation failed (%s)",error)
                    except Exception as error:
                        LOG.error("Update handling failed (%s)",type(error).__name__)
                    position = update["update_id"] + 1
        finally:
            menu.cancel()
            await asyncio.gather(menu,return_exceptions=True)
            if runner:
                await runner.cleanup()
            for task in bot.jobs:
                task.cancel()
            await asyncio.gather(*bot.jobs,return_exceptions=True)


if __name__ == "__main__":
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx's normal request logs include Telegram's URL-based token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
