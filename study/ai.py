"""Authenticated transports for the research model and voice transcription."""

import asyncio
import json
import logging
import os
from pathlib import Path

import httpx

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
LOG = logging.getLogger(__name__)


class ServiceError(RuntimeError):
    pass


def config(name, default=""):
    return os.environ.get(name, default).strip()


class AI:
    def __init__(self, http):
        self.http = http
        self.openrouter = config("OPENROUTER_API_KEY")
        self.gemini = config("GEMINI_API_KEY")
        self.groq = config("GROQ_API_KEY")
        self.provider = config("AI_PROVIDER", "openrouter")
        self.study_model = config("AI_MODEL", "openai/gpt-6.3-astra")
        self.tab_model = config("AI_TAB_MODEL", self.study_model)
        self.fallback = config("AI_FALLBACK_MODEL")
        self.gemini_model = config("GEMINI_MODEL", "gemini-4-neon")
        self.model_slots = asyncio.Semaphore(5)

    async def complete(self, prompt, data, *, high=False, want_json=False):
        prompt = (PROMPTS / f"{prompt}.txt").read_text(encoding="utf-8")
        user_message = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        model = self.study_model if high else self.tab_model
        engines = [(self.provider, model)]
        if self.openrouter and self.fallback and self.fallback != model:
            engines.append(("openrouter", self.fallback))
        if self.provider == "openrouter" and self.gemini:
            engines.append(("gemini", self.gemini_model))
        if self.provider == "gemini" and self.openrouter:
            engines.append(("openrouter", model))
        for engine, selected in engines:
            try:
                async with self.model_slots:
                    if engine == "gemini":
                        value = await self._gemini(prompt,user_message,high,want_json)
                    else:
                        value = await self._openrouter(prompt,user_message,high,want_json,selected)
                value = value.strip() if isinstance(value, str) else ""
                if value:
                    return value
            except (httpx.HTTPError, KeyError, TypeError, IndexError, ValueError, ServiceError) as error:
                status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
                LOG.warning("AI %s (%s) returned %s%s", engine, selected, type(error).__name__,
                            f" ({status})" if status else "")
        raise ServiceError("AI unavailable or returned an empty answer")

    async def _openrouter(self, prompt, user_message, high, want_json, model):
        if not self.openrouter:
            raise ServiceError("OpenRouter credentials missing")
        body = {
            "model": model,
            "messages": [{"role":"system","content":prompt}, {"role":"user","content":user_message}],
            "reasoning": {"effort":"high" if high else "low", "exclude": True},
            "max_tokens": 13000 if high else 4200,
            "provider": {"require_parameters": True},
        }
        if want_json:
            body["response_format"] = {"type":"json_object"}
        response = await self.http.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.openrouter}"}, json=body,
            timeout=httpx.Timeout(165, connect=12)
        )
        response.raise_for_status()
        choice = response.json()["choices"][0]
        if choice.get("finish_reason") in {"length", "content_filter", "error"}:
            raise ServiceError("Incomplete model response")
        return choice["message"]["content"]

    async def _gemini(self, prompt, user_message, high, want_json):
        if not self.gemini:
            raise ServiceError("Gemini credentials missing")
        generation = {"maxOutputTokens":13000 if high else 4200,
                      "thinkingConfig":{"thinkingLevel":"HIGH" if high else "LOW"}}
        if want_json:
            generation["responseMimeType"] = "application/json"
        response = await self.http.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.gemini_model}:generateContent",
            headers={"x-goog-api-key": self.gemini},
            json={"systemInstruction":{"parts":[{"text":prompt}]},
                  "contents":[{"role":"user","parts":[{"text":user_message}]}],
                  "generationConfig":generation},
            timeout=httpx.Timeout(165, connect=12)
        )
        response.raise_for_status()
        parts = response.json()["candidates"][0]["content"]["parts"]
        return "\n".join(p.get("text", "") for p in parts if not p.get("thought"))

    async def transcribe(self, audio, filename, mime):
        if not self.groq:
            raise ServiceError("Groq credentials missing")
        try:
            response = await self.http.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {self.groq}"},
                files={"file": (filename,audio,mime)},
                data={"model":"whisper-large-v3","language":"ru","response_format":"json","temperature":"0"},
                timeout=httpx.Timeout(100, connect=12),
            )
            response.raise_for_status()
            return str(response.json()["text"]).strip()
        except (httpx.HTTPError, KeyError, ValueError) as error:
            status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
            LOG.warning("Voice transcription failed (%s)", status or type(error).__name__)
            raise ServiceError("Voice transcription failed") from None
