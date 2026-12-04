"""الرسائل الصوتية: تحويل الصوت لنص عبر Gemini Multimodal (inline audio) بلا أي مكتبة خارجية."""
import base64
import json

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"


def transcribe(audio_bytes, mime_type="audio/ogg", keys=None, model="gemini-3.5-flash-lite",
               post=None, prompt="حوّل الرسالة الصوتية دي لنص عربي زي ما هي، من غير أي تعليق."):
    """بيرجع {ok, text, model, error}. بيجرب المفاتيح بالترتيب."""
    from ..execution.router import default_post
    post = post or default_post
    keys = list(keys or [])
    if not keys:
        return {"ok": False, "text": "", "error": "no_keys"}
    body = {"contents": [{"parts": [
        {"text": prompt},
        {"inline_data": {"mime_type": mime_type, "data": base64.b64encode(audio_bytes).decode("ascii")}},
    ]}], "generationConfig": {"temperature": 0.0, "maxOutputTokens": 512}}
    payload = json.dumps(body).encode("utf-8")
    last = "unknown"
    for key in keys:
        status, data = post(GEMINI_URL % (model, key), {"content-type": "application/json"}, payload)
        if status == 200:
            try:
                text = data["candidates"][0]["content"]["parts"][0]["text"]
            except (KeyError, IndexError, TypeError):
                text = ""
            return {"ok": bool(text.strip()), "text": text.strip(), "model": model, "error": None}
        last = "http_%s" % status
    return {"ok": False, "text": "", "error": last}
