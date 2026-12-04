"""حجب الأسرار من أي سجل أو رسالة: مفاتيح، توكنات، سلاسل اتصال، ترويسات توقيع."""
import re

PATTERNS = [
    (re.compile(r"(bot\d{6,}:[A-Za-z0-9_-]{20,})"), "[TG_TOKEN]"),
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{12,})"), "[API_KEY]"),
    (re.compile(r"\b(AIza[0-9A-Za-z_-]{20,})"), "[GEMINI_KEY]"),
    (re.compile(r"(postgres(?:ql)?://[^\s:@]+):[^\s@]+@"), r"\1:[DB_PASSWORD]@"),
    (re.compile(r"(?i)(authorization:\s*bearer\s+)\S+"), r"\1[BEARER]"),
    (re.compile(r"(?i)(x-apex-signature:\s*)\S+"), r"\1[SIG]"),
    (re.compile(r"\b([0-9a-f]{32,})\b"), "[HEX_SECRET]"),
    (re.compile(r"(?i)(eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"), "[JWT]"),
]


def redact(text):
    if text is None:
        return None
    s = str(text)
    for pat, repl in PATTERNS:
        s = pat.sub(repl, s)
    return s


def redact_dict(obj):
    if isinstance(obj, dict):
        return {k: ("[REDACTED]" if _sensitive_key(k) else redact_dict(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_dict(v) for v in obj]
    if isinstance(obj, str):
        return redact(obj)
    return obj


def _sensitive_key(k):
    k = str(k).lower()
    return any(t in k for t in ("token", "secret", "password", "api_key", "apikey", "authorization", "key"))
