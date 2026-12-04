"""موزّع النماذج: اختيار سريع/عميق، تدوير مفاتيح، تراجع تصاعدي، وسقف توكنات يومي."""
import json
import time
import urllib.error
import urllib.request

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"


def default_post(url, headers, body_bytes, timeout=30):
    req = urllib.request.Request(url, data=body_bytes, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return e.code, {}
    except Exception as e:  # noqa: BLE001
        return 0, {"error": type(e).__name__}


class DailyCapExceeded(Exception):
    pass


class SmartModelRouter:
    """بيختار الموديل حسب تعقيد الطلب، وبيبدّل المفتاح عند 429/5xx، وبيمنع تعدي السقف اليومي."""

    def __init__(self, keys, fast="gemini-flash-lite", deep="gemini-flash",
                 daily_token_cap=200000, post=None, clock=None, sleeper=None, day=None):
        self.keys = list(keys or [])
        self.fast = fast
        self.deep = deep
        self.cap = int(daily_token_cap)
        self._post = post or default_post
        self._clock = clock or time.time
        self._sleep = sleeper or time.sleep
        self._day = day or (lambda: time.strftime("%Y-%m-%d", time.gmtime()))
        self.used_tokens = 0
        self.used_day = self._day()
        self.calls = 0
        self.failovers = 0

    def choose(self, task, complexity=None):
        if complexity in ("fast", "deep"):
            return complexity
        t = str(task or "")
        deep_signals = ("خطة", "معمار", "حلل", "قارن", "راجع كود", "تصميم", "اشرح بالتفصيل", "DAG")
        return "deep" if (len(t) > 220 or any(s in t for s in deep_signals)) else "fast"

    def _roll_day(self):
        today = self._day()
        if today != self.used_day:
            self.used_day = today
            self.used_tokens = 0

    def generate(self, prompt, complexity=None, max_output=1024):
        self._roll_day()
        if self.used_tokens >= self.cap:
            raise DailyCapExceeded("السقف اليومي %d توكن اتعدى" % self.cap)
        if not self.keys:
            return {"ok": False, "error": "no_keys", "text": ""}
        tier = self.choose(prompt, complexity)
        model = self.fast if tier == "fast" else self.deep
        body = {"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"maxOutputTokens": max_output, "temperature": 0.3}}
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        last_err = None
        for attempt, key in enumerate(self.keys):
            status, data = self._post(GEMINI_URL % (model, key),
                                      {"content-type": "application/json"}, payload)
            self.calls += 1
            if status == 200:
                text = ""
                try:
                    text = data["candidates"][0]["content"]["parts"][0]["text"]
                except (KeyError, IndexError, TypeError):
                    text = ""
                usage = (data.get("usageMetadata") or {})
                self.used_tokens += int(usage.get("totalTokenCount", 0) or 0)
                if attempt:
                    self.failovers += 1
                return {"ok": True, "text": text, "model": model, "tier": tier,
                        "key_index": attempt, "tokens": int(usage.get("totalTokenCount", 0) or 0)}
            last_err = "http_%s" % status
            if status in (429, 500, 502, 503, 504) or status == 0:
                self._sleep(min(2 ** attempt, 8))
                continue
            break
        return {"ok": False, "error": last_err or "unknown", "text": "", "model": model, "tier": tier}

    def stats(self):
        self._roll_day()
        return {"calls": self.calls, "used_tokens": self.used_tokens, "cap": self.cap,
                "failovers": self.failovers, "keys": len(self.keys), "day": self.used_day}
