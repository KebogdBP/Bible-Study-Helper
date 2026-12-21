import hashlib
import hmac
import json
from pathlib import Path
import tempfile
import time
import unittest
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer
import httpx

from study.bot import Store
from study.corpus import Corpus
from study.max import Inbox, MaxBot, MAX_WELCOME
from study.max_api import Max, audio_attachment, buttons
from study.miniapp import create_app

DB = Path("data/bible.sqlite")


def signed(token, user, chat_type="DIALOG"):
    fields = {"user": json.dumps({"id": user}), "auth_date": str(int(time.time())),
              "chat": json.dumps({"type": chat_type, "id": 55})}
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class MaxTransport(unittest.IsolatedAsyncioTestCase):
    async def test_dispatch_and_send_through_max(self):
        requests = []

        def transport(request):
            requests.append(request)
            if request.url.path == "/me":
                return httpx.Response(200, json={"username": "bible_bot", "user_id": 321})
            return httpx.Response(200, json={"success": True})

        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
            adapter = Max(http, http, "sample-token", "https://platform-api2.max.ru")
            await adapter.identify()
            await adapter.register_commands()
            if DB.is_file():
                store = Store(":memory:")
                corpus = Corpus(DB)
                self.addCleanup(corpus.db.close)
                self.addCleanup(store.db.close)
                bot = MaxBot(adapter, None, corpus, store)
                await adapter.dispatch(bot, {"update_type": "bot_started", "user": {"user_id": 123}, "chat_id": 55})
                body = json.loads(requests[-1].content)
                self.assertIn(MAX_WELCOME.split("\n")[0], body["text"])
                self.assertEqual(requests[-1].url.params["user_id"], "123")
                event = {"update_type": "message_created", "message": {"sender": {"user_id": 123},
                         "recipient": {"chat_type": "dialog"}, "body": {"text": "/text"}}}
                await adapter.dispatch(bot, event)
                self.assertIn("Сначала пришлите", json.loads(requests[-1].content)["text"])
                event["message"]["recipient"]["chat_type"] = "chat"
                count = len(requests)
                await adapter.dispatch(bot, event)
                self.assertEqual(len(requests), count)

    async def test_inbox_deduplicates_before_and_after_restart(self):
        with tempfile.TemporaryDirectory() as path:
            state = Path(path) / "study.sqlite"
            event = {"update_type": "message_created", "message": {"body": {"mid": "m1"}}}
            store = Store(state)
            Inbox(store.db).put([event, event], 42)
            store.db.close()
            store = Store(state)
            try:
                inbox = Inbox(store.db)
                self.assertEqual(inbox.marker(), 42)
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM max_inbox").fetchone()[0], 1)
            finally:
                store.db.close()

    def test_audio_and_miniapp_link(self):
        key = {"inline_keyboard": [[{"text": "Открыть", "web_app": {
            "url": "https://example.test/study/?passage=abcdef012345&tab=questions&kind=questions-application"
        }}]]}
        converted = buttons(key, "bible_bot")[0]["payload"]["buttons"][0][0]
        self.assertEqual(converted, {"text": "Открыть", "type": "open_app", "web_app": "bible_bot",
                                     "payload": "abcdef012345__questions__questions-application"})
        attachment = {"attachments": [{"type": "file", "filename": "test.mp3",
                                       "payload": {"url": "https://max.ru/attachment"}}]}
        self.assertEqual(audio_attachment(attachment)["mime_type"], "audio/mpeg")
        attachment["attachments"][0]["filename"] = "test.pdf"
        self.assertIsNone(audio_attachment(attachment))


class MaxMiniApp(unittest.IsolatedAsyncioTestCase):
    async def test_uses_max_identity_and_links(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        bot = MaxBot(None, None, None, store, [123])
        bot.web_url = "https://example.test/study/"
        async with TestClient(TestServer(create_app(bot, "sample-token", max_username="bible_bot"))) as client:
            response = await client.get("/")
            page = await response.text()
            self.assertIn("https://st.max.ru/js/max-web-app.js", page)
            self.assertIn("/study/assets/app.js", page)
            self.assertIn("https://max.ru/bible_bot?start=askvoice", page)
            self.assertNotIn("telegram.org", page)
            signature = signed("sample-token", 123)
            native = await client.get("/api/study", headers={"X-MAX-Init-Data": signature})
            self.assertEqual(native.status, 200)
            wrong = await client.get("/api/study", headers={"X-Telegram-Init-Data": signature})
            self.assertEqual(wrong.status, 401)
            group = signed("sample-token", 123, "CHAT")
            self.assertEqual((await client.get("/api/study", headers={"X-MAX-Init-Data": group})).status, 401)
            stranger = signed("sample-token", 321)
            self.assertEqual((await client.get("/api/study", headers={"X-MAX-Init-Data": stranger})).status, 401)
