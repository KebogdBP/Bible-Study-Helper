"""Run Bible Study Helper on MAX with a separate study database."""

import asyncio
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import signal
import ssl
import time
from urllib.parse import urlsplit

from aiohttp import web
import httpx

from .ai import AI, ServiceError, config
from .bot import Bot, Store, WELCOME
from .corpus import Corpus
from .max_api import Max, UPDATE_TYPES
from .miniapp import create_app
from .reference import Passage

LOG = logging.getLogger("bible-study.max")
API_ORIGIN = "https://platform-api2.max.ru"
MAX_WELCOME = "Bible Study Helper\n\n" + WELCOME


class MaxBot(Bot):
    async def message(self, message):
        chat, user = message["chat"], message["from"]["id"]
        if not self.accepted(chat, user):
            return
        command, _, args = (message.get("text") or "").strip().partition(" ")
        command = command.lower()
        if command in ("/start", "/help", "/menu") and not args:
            if command != "/menu" or not self.store.get(user).passage:
                markup = None
                if self.web_url:
                    markup = {"inline_keyboard": [[{"text": "Открыть панель",
                                                   "web_app": {"url": self.web_url}}]]}
                await self.telegram.send(user, MAX_WELCOME, markup)
                return
        elif command == "/text":
            session = self.store.get(user)
            if not session.passage:
                await self.telegram.send(user, "Сначала пришлите библейский отрывок.")
                return
            passage, book, low, high = self.corpus.range(Passage(**session.passage))
            lines = (f"{row['chapter']}:{row['verse']} {row['text']}" for row in book[low:high])
            await self.telegram.send(user, f"{passage.title}\n\n" + "\n".join(lines))
            return
        await super().message(message)


class Inbox:
    def __init__(self, db):
        self.db = db
        self.db.execute("CREATE TABLE IF NOT EXISTS max_inbox (id TEXT PRIMARY KEY, payload TEXT, done_at INTEGER)")
        self.db.execute("CREATE INDEX IF NOT EXISTS max_done_at ON max_inbox(done_at) WHERE done_at IS NOT NULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS max_marker (id INTEGER PRIMARY KEY, value INTEGER)")
        self.wake = asyncio.Event()
        self.wake.set()
        self.next_cleanup = 0

    def put(self, events, marker=None):
        with self.db:
            if time.monotonic() >= self.next_cleanup:
                self.db.execute("DELETE FROM max_inbox WHERE done_at < unixepoch() - 172800")
                self.next_cleanup = time.monotonic() + 3600
            for event in events:
                kind = event.get("update_type")
                if kind not in UPDATE_TYPES:
                    continue
                raw = json.dumps(event, sort_keys=True, ensure_ascii=False)
                if kind == "message_created":
                    identity = ((event.get("message") or {}).get("body") or {}).get("mid")
                elif kind == "message_callback":
                    identity = (event.get("callback") or {}).get("callback_id")
                else:
                    identity = None
                key = f"{kind}:{identity or hashlib.sha256(raw.encode()).hexdigest()}"
                self.db.execute("INSERT OR IGNORE INTO max_inbox(id,payload) VALUES (?,?)", (key, raw))
            if marker is not None:
                self.db.execute("INSERT OR REPLACE INTO max_marker VALUES (1,?)", (marker,))
        if events:
            self.wake.set()

    def marker(self):
        row = self.db.execute("SELECT value FROM max_marker WHERE id=1").fetchone()
        return row[0] if row else None

    async def deliver(self, bot, adapter):
        async def deliver_group(items):
            for key, event in items:
                try:
                    await adapter.dispatch(bot, event)
                except Exception as error:
                    LOG.warning("MAX event failed (%s)", type(error).__name__)
                else:
                    if event.get("update_type") == "bot_started":
                        LOG.info("Processed MAX bot start")
                with self.db:
                    self.db.execute("UPDATE max_inbox SET payload=NULL,done_at=unixepoch() WHERE id=?", (key,))

        while True:
            await self.wake.wait()
            self.wake.clear()
            while rows := self.db.execute(
                    "SELECT id,payload FROM max_inbox WHERE done_at IS NULL ORDER BY rowid LIMIT 20").fetchall():
                groups = {}
                for key, payload in rows:
                    event = json.loads(payload)
                    message = event.get("message") or {}
                    user = (event.get("user") or (event.get("callback") or {}).get("user")
                            or message.get("sender") or {})
                    groups.setdefault(user.get("user_id"), []).append((key, event))
                await asyncio.gather(*(deliver_group(items) for items in groups.values()))

    def webhook(self, secret):
        async def receive(request):
            received = request.headers.get("X-Max-Bot-Api-Secret", "")
            if not hmac.compare_digest(received.encode(), secret.encode()):
                raise web.HTTPForbidden()
            try:
                event = await request.json()
            except ValueError:
                raise web.HTTPBadRequest() from None
            if not isinstance(event, dict):
                raise web.HTTPBadRequest()
            self.put([event])
            return web.json_response({"ok": True})

        return receive


async def poll(adapter, inbox):
    delay = 1
    while True:
        params = {"timeout": 25, "limit": 100, "types": ",".join(UPDATE_TYPES)}
        if (marker := inbox.marker()) is not None:
            params["marker"] = marker
        try:
            batch = await adapter.request("GET", "/updates", params=params, timeout=36)
        except ServiceError as error:
            LOG.warning("MAX polling delayed (%s)", error)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
        else:
            inbox.put(batch.get("updates") or [], batch.get("marker"))
            delay = 1


async def ready(_request):
    return web.json_response({"status": "ready"})


async def main():
    token_file = config("MAX_TOKEN_FILE")
    token = Path(token_file).read_text().strip() if token_file else config("MAX_BOT_TOKEN")
    if not token:
        raise RuntimeError("MAX token is required")
    state = Path(config("STUDY_STATE", "data/study-max.sqlite"))
    state.parent.mkdir(parents=True, exist_ok=True)
    corpus = Corpus(config("BIBLE_DB", "data/bible.sqlite"))
    allowed = [int(item) for item in config("MAX_ALLOWED_IDS").split(",") if item.strip()]
    secret = config("MAX_WEBHOOK_SECRET")
    if secret and not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", secret):
        raise RuntimeError("Invalid MAX_WEBHOOK_SECRET")
    app_url = config("MAX_MINIAPP_URL")
    if app_url:
        url = urlsplit(app_url)
        if url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment:
            raise RuntimeError("MAX_MINIAPP_URL must be an HTTPS URL without a query")
    port = int(config("MAX_HTTP_PORT", "0"))
    if (app_url or secret) and not port:
        raise RuntimeError("MAX_HTTP_PORT is required for a webhook or Mini App")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    trust = ssl.create_default_context(cafile=config("SSL_CERT_FILE") or None)
    if ca := config("MAX_CA_FILE"):
        trust.load_verify_locations(cafile=ca)
    store = Store(state)
    inbox = Inbox(store.db)
    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=30)) as http, \
               httpx.AsyncClient(verify=trust, limits=httpx.Limits(max_connections=30)) as api:
        adapter = Max(api, http, token, API_ORIGIN)
        await adapter.identify()
        bot = MaxBot(adapter, AI(http), corpus, store, allowed)
        bot.web_url = app_url or None
        if not secret and (await adapter.request("GET", "/subscriptions")).get("subscriptions"):
            raise RuntimeError("Remove the MAX webhook subscription before using polling")
        if not config("MAX_SKIP_COMMAND_SYNC"):
            await adapter.register_commands()
        runner = None
        try:
            if port:
                app = create_app(bot, token, max_username=adapter.username) if app_url else web.Application()
                app.router.add_get("/ready", ready)
                if secret:
                    app.router.add_post("/webhooks/max", inbox.webhook(secret))
                runner = web.AppRunner(app, access_log=None)
                await runner.setup()
                await web.TCPSite(runner, "127.0.0.1", port).start()
            LOG.info("Bible Study Helper ready at @%s (%s)", adapter.username, "webhook" if secret else "polling")
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(inbox.deliver(bot, adapter))]
                if not secret:
                    tasks.append(group.create_task(poll(adapter, inbox)))
                await stop.wait()
                for task in tasks:
                    task.cancel()
        finally:
            if runner:
                await runner.cleanup()
            jobs = list(bot.jobs)
            for task in jobs:
                task.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)


if __name__ == "__main__":
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
