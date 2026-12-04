"""voice_multimodal_agent: تفريغ الصوت عبر Groq Whisper (احتياطي Gemini) وتحليل الصور عبر Gemini."""
import base64

from ..gateway.voice import transcribe as gemini_transcribe
from ..llm.multi_provider_router import gemini_vision, groq_transcribe
from .base import Agent


class VoiceMultimodalAgent(Agent):
    name = "voice_multimodal_agent"
    risk = "LOW"

    def __init__(self, groq_keys=None, gemini_keys=None, post=None, **kw):
        super().__init__(**kw)
        self.groq_keys = list(groq_keys or [])
        self.gemini_keys = list(gemini_keys or [])
        self._post = post

    def transcribe(self, audio_bytes, mime="audio/ogg", language=None):
        self.language = language
        if self.groq_keys:
            r = groq_transcribe(audio_bytes, self.groq_keys[0], mime=mime, language=self.language, post=self._post)
            if r["ok"]:
                r["provider"] = "groq"
                return r
        r = gemini_transcribe(audio_bytes, mime, keys=self.gemini_keys, post=self._post)
        r["provider"] = "gemini"
        return r

    def run(self, task, payload=None):
        payload = payload or {}
        if payload.get("audio_b64"):
            r = self.transcribe(base64.b64decode(payload["audio_b64"]), payload.get("mime", "audio/ogg"))
            return self.proof(task, r["ok"], {"provider": r.get("provider"), "model": r.get("model"),
                                              "chars": len(r.get("text", "")), "text": r.get("text", "")[:300],
                                              "error": r.get("error")})
        if payload.get("image_b64") and self.gemini_keys:
            r = gemini_vision(base64.b64decode(payload["image_b64"]), payload.get("prompt") or task,
                              self.gemini_keys[0], mime=payload.get("mime", "image/png"), post=self._post)
            return self.proof(task, r["ok"], {"provider": "gemini", "model": r["model"], "text": r["text"][:300],
                                              "error": r["error"]})
        return self.proof(task, False, {"error": "no_audio_or_image"})
