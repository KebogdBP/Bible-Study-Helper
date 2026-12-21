"""MAX Bot API transport for the shared Bible Study conversations."""

import asyncio
from html import escape
import mimetypes
from urllib.parse import parse_qs, urlsplit

import httpx

from .ai import ServiceError
from .bot import pieces

UPDATE_TYPES = ("bot_started", "message_created", "message_callback")
MEDIA_DOMAINS = ("max.ru", "oneme.ru", "mycdn.me", "okcdn.ru", "vkuseraudio.net", "vkuser.net")
COMMANDS = (
    ("start", "Как подготовить встречу"),
    ("menu", "Открыть панель отрывка"),
    ("text", "Показать текст отрывка"),
    ("new", "Начать новую встречу"),
    ("notes", "Добавить заметки руководителя"),
    ("ask", "Задать вопрос на любую тему"),
    ("askvoice", "Задать голосовой вопрос"),
    ("export", "Получить Markdown и PDF"),
    ("sources", "Источники библейских текстов"),
)


class MaxError(ServiceError):
    def __init__(self, status, code=None):
        super().__init__(f"MAX API status {status}")
        self.code = code


def media_url(address):
    try:
        url = urlsplit(address)
        host = url.hostname or ""
        if (url.scheme == "https" and url.port in (None, 443) and url.username is None
                and any(host == domain or host.endswith("." + domain) for domain in MEDIA_DOMAINS)):
            return address
    except (ValueError, TypeError):
        pass
    raise ServiceError("Invalid MAX media URL")


def buttons(keyboard, username):
    rows = []
    for row in keyboard["inline_keyboard"]:
        converted = []
        for button in row:
            caption = {"text": button["text"]}
            if "callback_data" in button:
                converted.append({**caption, "type": "callback", "payload": button["callback_data"]})
            elif "web_app" in button:
                query = parse_qs(urlsplit(button["web_app"]["url"]).query)
                payload = "__".join(query[key][0] for key in ("passage", "tab", "kind") if key in query)
                launch = {"payload": payload} if payload else {}
                converted.append({**caption, "type": "open_app", "web_app": username, **launch})
        if converted:
            rows.append(converted)
    return [{"type": "inline_keyboard", "payload": {"buttons": rows}}] if rows else []


class Max:
    def __init__(self, api, http, token, origin):
        self.api = api
        self.http = http
        self.token = token
        self.origin = origin.rstrip("/")
        self.username = ""
        self.bot_id = None
        self.chat_ids = {}

    async def request(self, method, path, *, params=None, body=None, timeout=15):
        try:
            response = await self.api.request(method, self.origin + path, params=params,
                                              json=body, headers={"Authorization": self.token},
                                              timeout=httpx.Timeout(timeout, connect=8))
            payload = response.json()
            if response.is_error or payload.get("success") is False:
                raise MaxError(response.status_code, payload.get("code"))
            return payload
        except (httpx.HTTPError, ValueError, AttributeError):
            raise ServiceError("MAX request unavailable") from None

    async def identify(self):
        identity = await self.request("GET", "/me")
        self.username = identity["username"].lstrip("@")
        self.bot_id = identity["user_id"]
        return identity

    async def register_commands(self):
        await self.request("PATCH", "/me/commands", body={
            "commands": [{"name": command, "description": description} for command, description in COMMANDS],
        })

    async def send(self, chat_id, text, keyboard=None):
        chunks = list(pieces(text))
        for index, chunk in enumerate(chunks):
            is_last = index == len(chunks) - 1
            body = {"text": chunk}
            # Keep within the wire limit after escaping user text and formatting.
            formatted = escape(chunk, quote=False)
            first, separator, rest = formatted.partition("\n")
            if index == 0 and separator:
                formatted = f"<b>{first}</b>\n{rest}"
            formatted = formatted.replace("Ответ для руководителя:", "<b>Ответ для руководителя:</b>")
            if len(formatted) <= 4000:
                body.update(text=formatted, format="html")
            if keyboard and is_last:
                body["attachments"] = buttons(keyboard, self.username)
            await self.request("POST", "/messages", params={"user_id": chat_id}, body=body)

    async def answer(self, callback_id, text=None):
        await self.request("POST", "/answers", params={"callback_id": callback_id},
                           body={"notification": text} if text else {})

    async def typing(self, chat_id):
        if actual_id := self.chat_ids.get(chat_id):
            try:
                await self.request("POST", f"/chats/{actual_id}/actions", body={"action": "typing_on"})
            except ServiceError:
                pass

    async def file(self, file_id, size_limit):
        try:
            result = bytearray()
            async with self.http.stream("GET", media_url(file_id), timeout=35,
                                        follow_redirects=False) as response:
                response.raise_for_status()
                if int(response.headers.get("Content-Length", 0)) > size_limit:
                    raise ServiceError("MAX audio exceeds the size limit")
                async for part in response.aiter_bytes():
                    result.extend(part)
                    if len(result) > size_limit:
                        raise ServiceError("MAX audio exceeds the size limit")
            return bytes(result)
        except (httpx.HTTPError, ValueError):
            raise ServiceError("MAX audio download failed") from None

    async def upload(self, name, content, mime):
        prepared = await self.request("POST", "/uploads", params={"type": "file"})
        try:
            response = await self.http.post(media_url(prepared["url"]),
                                            files={"data": (name, content, mime)},
                                            follow_redirects=False, timeout=90)
            response.raise_for_status()
            uploaded = response.json() if response.content.strip() not in (b"", b"<retval>1</retval>") else {}
            token = uploaded.get("token") or prepared.get("token")
            if token:
                return {"type": "file", "payload": {"token": token}}
        except (httpx.HTTPError, KeyError, ValueError, AttributeError):
            pass
        raise ServiceError("MAX file upload failed")

    async def send_study_documents(self, chat_id, title, markdown, pdf):
        name = title.replace(":", "-").replace("/", "-")
        materials = ((f"{name}.md", markdown, "text/markdown"), (f"{name}.pdf", pdf, "application/pdf"))
        attachments = await asyncio.gather(*(self.upload(*material) for material in materials))
        for attachment in attachments:
            body = {"text": f"Материалы встречи · {title}", "attachments": [attachment]}
            for delay in (0, 0.5, 1, 2, 4):
                if delay:
                    await asyncio.sleep(delay)
                try:
                    await self.request("POST", "/messages", params={"user_id": chat_id}, body=body)
                    break
                except MaxError as error:
                    if error.code != "attachment.not.ready" or delay == 4:
                        raise

    async def dispatch(self, bot, event):
        kind = event.get("update_type")
        if kind == "bot_started":
            user = event.get("user") or {}
            chat_id = event.get("chat_id")
        elif kind in ("message_created", "message_callback"):
            message = event.get("message") or {}
            recipient = message.get("recipient") or {}
            if recipient.get("chat_type", "").lower() not in ("dialog", "private"):
                return
            callback = event.get("callback") or {}
            user = (callback.get("user") if kind == "message_callback" else message.get("sender")) or {}
            chat_id = recipient.get("chat_id")
        else:
            return

        user_id = user.get("user_id")
        if type(user_id) is not int or user_id <= 0 or user_id == self.bot_id or user.get("is_bot"):
            return
        if type(chat_id) is int:
            self.chat_ids[user_id] = chat_id
        chat = {"id": user_id, "type": "private"}
        if kind == "message_callback":
            await bot.callback({"from": {"id": user_id}, "message": {"chat": chat},
                                "id": callback["callback_id"], "data": callback.get("payload")})
            return
        if kind == "bot_started":
            text = "/start askvoice" if event.get("payload") == "askvoice" else "/start"
            await bot.message({"chat": chat, "from": {"id": user_id}, "text": text})
            return
        body = message.get("body") or {}
        text = body.get("text") or ""
        audio = audio_attachment(body)
        fields = {"audio": audio, "caption": text} if audio and not text.startswith("/") else {"text": text}
        await bot.message({"chat": chat, "from": {"id": user_id}, **fields})


def audio_attachment(body):
    for item in body.get("attachments") or ():
        kind = item.get("type")
        payload = item.get("payload") or {}
        name = item.get("filename") or payload.get("filename")
        mime = item.get("mime_type") or payload.get("mime_type") or mimetypes.guess_type(name or "")[0]
        if kind == "file" and (not mime or not mime.startswith("audio/")):
            continue
        if kind in ("audio", "file") and payload.get("url"):
            size = item.get("size") or payload.get("size")
            return {"file_id": payload["url"], "file_name": name or "voice.ogg", "mime_type": mime or "audio/ogg",
                    "file_size": size if type(size) is int else 0}
    return None
