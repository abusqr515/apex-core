"""توقيع HMAC-SHA256 بين بوابة Cloudflare والنواة: رفض أي طلب مش موقّع أو وقته قديم أو مكرر."""
import hashlib
import hmac
import json
import time

HEADER_SIG = "x-apex-signature"
HEADER_TS = "x-apex-timestamp"
HEADER_ID = "x-apex-request-id"


class AuthError(Exception):
    pass


def sign(body, secret, ts=None, request_id=None):
    """بيرجع الترويسات المطلوبة. body: bytes أو str."""
    if isinstance(body, str):
        body = body.encode("utf-8")
    ts = str(int(ts if ts is not None else time.time()))
    rid = request_id or hashlib.sha256(body + ts.encode()).hexdigest()[:16]
    mac = hmac.new(secret.encode("utf-8"), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return {HEADER_SIG: mac, HEADER_TS: ts, HEADER_ID: rid}


def verify(headers, body, secret, max_skew=300, now=None, seen=None):
    """يرمي AuthError لو التوقيع غلط. seen: دالة/مجموعة لتسجيل الـrequest_id ومنع التكرار."""
    if not secret:
        raise AuthError("secret not configured")
    h = {k.lower(): v for k, v in (headers or {}).items()}
    sig = h.get(HEADER_SIG, "")
    ts = h.get(HEADER_TS, "")
    rid = h.get(HEADER_ID, "")
    if not sig or not ts:
        raise AuthError("missing signature")
    try:
        ts_i = int(ts)
    except ValueError:
        raise AuthError("bad timestamp")
    now_i = int(now if now is not None else time.time())
    if abs(now_i - ts_i) > int(max_skew):
        raise AuthError("stale request")
    if isinstance(body, str):
        body = body.encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), str(ts_i).encode() + b"." + (body or b""), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        raise AuthError("bad signature")
    if seen is not None and rid:
        if callable(seen):
            if not seen(rid):
                raise AuthError("replay")
        else:
            if rid in seen:
                raise AuthError("replay")
            seen.add(rid)
    return {"ts": ts_i, "request_id": rid}


def canonical_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
