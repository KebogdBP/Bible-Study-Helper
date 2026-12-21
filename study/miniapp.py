"""Telegram Mini App assets and authenticated access to the current passage."""

import asyncio
import hashlib
import hmac
import json
from html import escape
from pathlib import Path
import re
import time
from urllib.parse import parse_qsl, urlsplit

from aiohttp import web

from .ai import ServiceError, config
from .bot import AUDIO_LIMIT, MAX_DIALOG_QUESTION, MODES, Passage
from .questions import is_question_mode

ROOT = Path(__file__).resolve().parent.parent / "web"
ASSETS = {"app.js", "style.css", "voice.js", "passage.webp", "avatar.webp"}
CSP = ("default-src 'none'; script-src 'self' https://telegram.org; "
       "style-src 'self' 'unsafe-inline'; img-src 'self'; font-src 'self'; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors https://web.telegram.org https://*.telegram.org")
MAX_AGE = 12 * 60 * 60
AUDIO_EXTENSIONS = {
    "audio/webm":"webm","video/webm":"webm","audio/mp4":"m4a","video/mp4":"mp4",
    "audio/m4a":"m4a","audio/x-m4a":"m4a","audio/ogg":"ogg","application/ogg":"ogg",
    "audio/wav":"wav","audio/x-wav":"wav","audio/flac":"flac","audio/x-flac":"flac",
    "audio/mpeg":"mp3","audio/mp3":"mp3",
}


def valid_dialog_id(id):
    return isinstance(id,str) and re.fullmatch(r"[A-Za-z0-9_-]{12,64}",id) is not None


def telegram_user(init_data, token, *, now=None, max_app=False):
    if not init_data or len(init_data) > 7600:
        return None
    try:
        pairs = parse_qsl(init_data, strict_parsing=True, keep_blank_values=True, max_num_fields=24)
        fields = dict(pairs)
        if len(pairs) != len(fields):
            return None
        signature = fields.pop("hash")
        check = "\n".join(f"{key}={value}" for key,value in sorted(fields.items()))
        secret = hmac.digest(b"WebAppData",token.encode(),"sha256")
        if not re.fullmatch(r"[a-f0-9]{64}",signature):
            return None
        if not hmac.compare_digest(hmac.digest(secret,check.encode(),"sha256").hex(),signature):
            return None
        now = time.time() if now is None else now
        max_age = 3600 if max_app else MAX_AGE
        if not -60 <= now - int(fields["auth_date"]) <= max_age:
            return None
        if max_app and "chat" in fields and json.loads(fields["chat"])["type"] != "DIALOG":
            return None
        user = json.loads(fields["user"])["id"]
        return user if type(user) is int and user > 0 else None
    except (ValueError, KeyError, TypeError):
        return None


def revision(session):
    info = "\0".join((session.study_id or "",session.notes,session.excerpt))
    return hashlib.sha256(info.encode()).hexdigest()[:20]


def create_app(bot, token, *, max_username=None):
    if max_username is not None and not re.fullmatch(r"[A-Za-z0-9_]+", max_username):
        raise ValueError("Invalid MAX username")
    csp = (CSP.replace("https://telegram.org", "https://st.max.ru")
           .replace("https://web.telegram.org https://*.telegram.org", "https://max.ru https://*.max.ru")
           if max_username else CSP)
    pending = {}
    export_requests = {}

    async def response_headers(request, response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = csp
        response.headers["Cache-Control"] = "public, max-age=3600" if request.match_info.get("name") else "no-store"

    def authenticate(request):
        header = "X-MAX-Init-Data" if max_username else "X-Telegram-Init-Data"
        user = telegram_user(request.headers.get(header), token, max_app=bool(max_username))
        if not user or (bot.allowed and user not in bot.allowed):
            raise web.HTTPUnauthorized()
        return user

    def study_data(user, requested=None):
        session = bot.store.get(user)
        if requested and requested != session.study_id:
            return {"changed":True,"passage":None}
        if not session.passage:
            return {"passage":None,"dialog_revision":session.dialog_revision}
        session.remember_questions()
        p,book,low,high = bot.corpus.range(Passage(**session.passage))
        selected = book[low:high]
        preview = selected if len(selected) <= 4 else selected[:2]
        return {"passage":{"id":session.study_id,"title":p.title,"edition":selected[0]["edition"].split(" (")[0],
                           "preview":[{"chapter":row["chapter"],"verse":row["verse"],"text":row["text"]} for row in preview],
                           "verse_count":len(selected),"notes":session.notes,"revision":revision(session)},
                "dialog_revision":session.dialog_revision,
                "materials":session.materials,"question_batch":session.question_batch,
                "question_batches":session.question_batches}

    async def index(request):
        path = ROOT / "index.html"
        if not max_username:
            return web.FileResponse(path)
        # Reverse proxies may mount the application at a path on a shared host.
        mount = urlsplit(bot.web_url or "").path.rstrip("/")
        prefix = escape(mount, quote=True)
        page = (path.read_text(encoding="utf-8")
                .replace('lang="ru"', 'lang="ru" data-platform="max"', 1)
                .replace("https://telegram.org/js/telegram-web-app.js?65", "https://st.max.ru/js/max-web-app.js")
                .replace("https://t.me/StudyBibleGuide_bot", f"https://max.ru/{max_username}")
                .replace('"/assets/', f'"{prefix}/assets/'))
        return web.Response(text=page, content_type="text/html")

    async def asset(request):
        name = request.match_info["name"]
        if name not in ASSETS or not (ROOT / name).is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(ROOT / name)

    async def current(request):
        data = study_data(authenticate(request),request.query.get("passage"))
        return web.json_response(data,status=409 if data.get("changed") else 200)

    async def material(request):
        user = authenticate(request)
        mode = request.match_info["mode"]
        questions = is_question_mode(mode)
        if mode not in MODES and not questions:
            raise web.HTTPNotFound()
        session = bot.store.get(user)
        expected = revision(session)
        if not session.study_id or request.query.get("passage") != session.study_id:
            return web.json_response({"changed":"passage"},status=409)
        if request.query.get("revision") != expected:
            return web.json_response({"changed":"notes"},status=409)
        after = None
        if questions:
            session.remember_questions()
            raw_after = request.query.get("after")
            if raw_after is not None:
                if not re.fullmatch(r"[0-9]{1,9}",raw_after) or int(raw_after) > session.batch_number(mode):
                    raise web.HTTPBadRequest()
                after = int(raw_after)
        if mode in session.materials and (after is None or session.batch_number(mode) > after):
            data = {"text":session.materials[mode]}
            if questions:
                data["question_batch"] = session.batch_number(mode)
            return web.json_response(data)
        key = (user,session.study_id,expected,mode,after)
        for old_key,(started,task) in list(pending.items()):
            if time.monotonic() - started > 600 and task.done():
                pending.pop(old_key,None)
        entry = pending.get(key)
        new_request = request.method == "POST"
        if entry is None and not new_request:
            return web.json_response({"error":"retry"},status=503)
        if entry is None or (new_request and entry[1].done()):
            entry = (time.monotonic(),bot.material_for(user,session,mode))
            pending[key] = entry
        task = entry[1]
        if not task.done():
            return web.json_response({"pending":True},status=202)
        try:
            text = task.result()
        except (ServiceError, asyncio.CancelledError):
            return web.json_response({"error":"retry"},status=503)
        if not text:
            return web.json_response({"changed":"notes"},status=409)
        data = {"text":text}
        if questions:
            data["question_batch"] = bot.store.get(user).batch_number(mode)
        return web.json_response(data)

    def stale_dialog(request,user):
        if request.query.get("revision") != bot.store.get(user).dialog_revision:
            return web.json_response({"changed":"dialog"},status=409)
        return None

    async def dialog(request):
        user = authenticate(request)
        conflict = stale_dialog(request,user)
        if conflict is not None:
            return conflict
        id = request.query.get("id")
        submitted = request.method == "POST"
        if submitted:
            try:
                payload = await request.json()
                id = payload["id"]
                question = payload["question"].strip()
            except (ValueError,TypeError,KeyError,AttributeError):
                raise web.HTTPBadRequest() from None
            if not question or len(question) > MAX_DIALOG_QUESTION or id is None:
                raise web.HTTPBadRequest()
            conflict = stale_dialog(request,user)
            if conflict is not None:
                return conflict
        if id is not None and not valid_dialog_id(id):
            raise web.HTTPBadRequest()
        turns = bot.store.dialog(user)
        working = bot.dialog_tasks.get(user)
        pending_turn = working[0] if working and not working[1].done() else None
        if id is None:
            data = {"turns":turns}
            if pending_turn:
                data["pending"] = pending_turn
            return web.json_response(data)
        completed = next((turn for turn in turns if turn["id"] == id),None)
        if completed:
            if submitted and completed["question"] != question:
                return web.json_response({"error":"id_conflict"},status=409)
            return web.json_response({"turn":completed})
        if pending_turn:
            if pending_turn["id"] == id and (not submitted or pending_turn["question"] == question):
                return web.json_response({"pending":pending_turn},status=202)
            if submitted:
                return web.json_response({"pending":pending_turn},status=409)
        if not submitted:
            return web.json_response({"error":"retry"},status=503)
        pending_turn,_ = bot.start_dialog(user,id,question)
        return web.json_response({"pending":pending_turn},status=202)

    def voice_status(user,id):
        completed = next((turn for turn in bot.store.dialog(user) if turn["id"] == id),None)
        if completed:
            if not completed.get("voice"):
                return web.json_response({"error":"id_conflict"},status=409)
            return web.json_response({"turn":completed})
        working = bot.dialog_tasks.get(user)
        if working and not working[1].done():
            pending = working[0]
            is_replay = pending["id"] == id and pending.get("voice")
            return web.json_response({"pending":pending},status=202 if is_replay else 409)
        return None

    async def dialog_voice(request):
        user = authenticate(request)
        conflict = stale_dialog(request,user)
        if conflict is not None:
            return conflict
        id = request.query.get("id")
        if not valid_dialog_id(id):
            raise web.HTTPBadRequest()
        claimed_type = request.content_type
        suffix = AUDIO_EXTENSIONS.get(claimed_type)
        if suffix is None:
            raise web.HTTPUnsupportedMediaType()
        if request.content_length is not None and request.content_length > AUDIO_LIMIT:
            raise web.HTTPRequestEntityTooLarge(max_size=AUDIO_LIMIT,actual_size=request.content_length)
        current = voice_status(user,id)
        if current is not None:
            return current
        audio = bytearray()
        async for part in request.content.iter_chunked(64 * 1024):
            audio.extend(part)
            if len(audio) > AUDIO_LIMIT:
                raise web.HTTPRequestEntityTooLarge(max_size=AUDIO_LIMIT,actual_size=len(audio))
        conflict = stale_dialog(request,user)
        if conflict is not None:
            return conflict
        if not audio:
            raise web.HTTPBadRequest()
        current = voice_status(user,id)
        if current is not None:
            return current

        async def load_audio():
            return bytes(audio),f"question.{suffix}",claimed_type

        pending,_ = bot.start_dialog_voice(user,id,load_audio)
        return web.json_response({"pending":pending},status=202)

    async def export(request):
        user = authenticate(request)
        id = request.query.get("id","")
        if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",id):
            raise web.HTTPBadRequest()
        session = bot.store.get(user)
        expected = revision(session)
        if not session.study_id or request.query.get("passage") != session.study_id:
            return web.json_response({"changed":"passage"},status=409)
        if request.query.get("revision") != expected:
            return web.json_response({"changed":"notes"},status=409)
        key = (user,session.study_id,expected,id)
        now = time.monotonic()
        for old_key,(started,task) in list(export_requests.items()):
            if now - started > 900 and task.done():
                export_requests.pop(old_key,None)
        entry = export_requests.get(key)
        if entry is None:
            if request.method != "POST":
                raise web.HTTPNotFound()
            entry = (now,bot.start_export(user,session))
            export_requests[key] = entry
        task = entry[1]
        if not task.done():
            return web.json_response({"pending":True},status=202)
        try:
            sent = task.result()
        except (ServiceError,asyncio.CancelledError):
            return web.json_response({"error":"retry"},status=503)
        if not sent:
            return web.json_response({"changed":"notes"},status=409)
        return web.json_response({"sent":True})

    app = web.Application(client_max_size=8192)
    app.on_response_prepare.append(response_headers)
    app.router.add_get("/",index)
    app.router.add_get("/assets/{name}",asset)
    app.router.add_get("/api/study",current)
    app.router.add_get("/api/material/{mode}",material)
    app.router.add_post("/api/material/{mode}",material)
    app.router.add_get("/api/dialog",dialog)
    app.router.add_post("/api/dialog",dialog)
    app.router.add_post("/api/dialog/voice",dialog_voice)
    app.router.add_get("/api/export",export)
    app.router.add_post("/api/export",export)
    return app


async def serve(bot, token):
    port = config("MINIAPP_PORT")
    if not port:
        return None
    runner = web.AppRunner(create_app(bot,token),access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner,"127.0.0.1",int(port)).start()
    except Exception:
        await runner.cleanup()
        raise
    return runner


async def configure_url(bot, stop):
    """Update Telegram's open button if an ingress service assigns a new HTTPS address."""
    path = config("MINIAPP_URL_FILE")
    static = config("MINIAPP_URL")
    if not (path or static):
        return
    configured = None
    while not stop.is_set():
        try:
            value = (Path(path).read_text().strip() if path else static)
            url = urlsplit(value)
            if url.scheme == "https" and url.hostname and not (url.username or url.query or url.fragment):
                if value != configured:
                    await bot.telegram.call("setChatMenuButton",menu_button={
                        "type":"web_app","text":"Панель изучения","web_app":{"url":value}})
                    bot.web_url = configured = value
        except (OSError,ValueError,ServiceError):
            pass
        try:
            await asyncio.wait_for(stop.wait(),timeout=4)
        except TimeoutError:
            pass
