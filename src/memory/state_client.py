"""عميل حالة Cloudflare Durable Object (apex-state): أقفال وطابور مهام وموافقات.
بديل Redis المحلي بعد نقل الأحمال الثقيلة من Render (512MB). مجرّب حيًا على apex-state يوم 2026-12-04."""
import json
import time
import urllib.error
import urllib.request
import uuid


class StateError(Exception):
    pass


class ApexStateClient:
    def __init__(self, base_url, key, timeout=10, opener=None):
        self.base = base_url.rstrip("/")
        self.key = key
        self.timeout = timeout
        self._open = opener or urllib.request.urlopen

    def _call(self, route, body=None, method="POST"):
        data = json.dumps(body or {}).encode("utf-8") if method == "POST" else None
        req = urllib.request.Request(self.base + route, data=data, method=method,
                                     headers={"x-apex-key": self.key, "content-type": "application/json"})
        try:
            with self._open(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read().decode("utf-8") or "{}")
            except ValueError:
                return {"ok": False, "error": "http_%s" % e.code}
        except Exception as e:  # noqa: BLE001
            raise StateError(type(e).__name__)

    def ping(self):
        try:
            return bool(self._call("/stats", method="GET").get("ok"))
        except StateError:
            return False

    def stats(self):
        return self._call("/stats", method="GET")

    def approval_create(self, kind, payload, chat_id=None, ttl=600):
        return self._call("/approval/create", {"kind": kind, "payload": payload, "chat_id": chat_id, "ttl": ttl})

    def approval_consume(self, aid, decision):
        return self._call("/approval/consume", {"id": aid, "decision": decision})

    def push(self, task):
        return self._call("/task/push", task)

    def claim(self, consumer="core"):
        return self._call("/task/claim", {"consumer": consumer})

    def ack(self, task_id):
        return self._call("/task/ack", {"id": task_id})


class StateLock:
    """نفس واجهة RedisLock (acquire/release) فوق الـDO."""

    def __init__(self, client, name, ttl_ms=30000, token=None):
        self.c = client
        self.name = name
        self.ttl_ms = int(ttl_ms)
        self.token = token or uuid.uuid4().hex

    def acquire(self, wait_ms=0):
        deadline = time.time() + wait_ms / 1000.0
        while True:
            try:
                r = self.c._call("/lock/acquire", {"name": self.name, "token": self.token, "ttl_ms": self.ttl_ms})
            except StateError:
                return False
            if r.get("ok"):
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.1)

    def release(self):
        try:
            return bool(self.c._call("/lock/release", {"name": self.name, "token": self.token}).get("ok"))
        except StateError:
            return False


class LocalLock:
    """قفل داخل العملية: آخر حل لو مفيش Redis ولا DO. بيحمي بين خيوط نفس النسخة بس."""
    import threading as _t
    _held = {}
    _mu = _t.Lock()

    def __init__(self, name, ttl_ms=30000, token=None):
        self.name = name
        self.ttl = ttl_ms / 1000.0
        self.token = token or uuid.uuid4().hex

    def acquire(self, wait_ms=0):
        deadline = time.time() + wait_ms / 1000.0
        while True:
            with LocalLock._mu:
                cur = LocalLock._held.get(self.name)
                if not cur or cur[1] <= time.time():
                    LocalLock._held[self.name] = (self.token, time.time() + self.ttl)
                    return True
            if time.time() >= deadline:
                return False
            time.sleep(0.02)

    def release(self):
        with LocalLock._mu:
            cur = LocalLock._held.get(self.name)
            if cur and cur[0] == self.token:
                del LocalLock._held[self.name]
                return True
        return False
