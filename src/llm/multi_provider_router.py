"""شبكة النماذج المجانية: Gemini وGroq وOpenRouter بسلسلة تبديل تلقائي عند 429 أو 5xx.

أسماء النماذج هنا اتحققت من قوائم المزودين الحية يوم 2026-12-04:
- Gemini: GET /v1beta/models (مفتاح حقيقي). gemini-3.8-flash وgemini-4-hydrogen وgemini-3.5-flash-lite موجودة.
- Groq: GET /openai/v1/models. openai/gpt-oss-20b وgpt-oss-120b وqwen/qwen3.8-27b وwhisper-large-v3 موجودة.
- OpenRouter: GET /api/v1/models. الاسم الفعلي nvidia/nemotron-3-ultra-550b-a55b:free (مش nemotron-3-ultra)
  وgoogle/gemma-4-31b-it:free (مش gemma-4-31b)، والموجّه المجاني openrouter/free.
حدود الاستهلاك اليومي (50 لـOpenRouter و1000 لـGroq) من طلب المالك. حد Gemini غير مثبت: محتاج مصدر، فمتروك بلا حد.
"""
import base64
import json
from collections import deque
import time
import urllib.error
import urllib.request
import uuid

from ..execution.cache import SemanticCache
from ..execution.router import DailyCapExceeded  # noqa: F401  (متاح للمستهلكين)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

DEFAULT_CHAINS = {
    "deep": [("gemini", "gemini-3.5-flash-lite"), ("groq", "openai/gpt-oss-120b"),
             ("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free")],
    "fast": [("groq", "openai/gpt-oss-20b"), ("gemini", "gemini-3.5-flash-lite"),
             ("openrouter", "openrouter/free")],
    "draft": [("groq", "qwen/qwen3.8-27b"), ("groq", "openai/gpt-oss-20b"),
              ("openrouter", "google/gemma-4-31b-it:free")],
}
DAILY_LIMITS = {"openrouter": 50, "groq": 1000}
# مهلة لكل مزود بالثواني: Gemini قصيرة لأن 503 عنده كانت بتاخد 14 إلى 20 ثانية قبل التبديل (قياس حي 2026-12-04)
TIMEOUTS = {"gemini": 18, "groq": 15, "openrouter": 20}
MIN_INTERVAL = {"gemini": 0.0, "groq": 0.05, "openrouter": 1.0}  # تباعد استرشادي من اختياري
RETRY_STATUS = (0, 408, 429, 500, 502, 503, 504)


def http_post(url, headers, body_bytes, timeout=45):
    h = dict(headers)
    h.setdefault("User-Agent", "apex-core/2.1")
    req = urllib.request.Request(url, data=body_bytes, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            return e.code, {}
    except Exception as e:  # noqa: BLE001
        return 0, {"error": type(e).__name__}


def _openai_text(data):
    try:
        msg = data["choices"][0]["message"]
        return (msg.get("content") or "").strip(), int((data.get("usage") or {}).get("total_tokens", 0) or 0)
    except (KeyError, IndexError, TypeError):
        return "", 0


def _gemini_text(data):
    try:
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts).strip()
    except (KeyError, IndexError, TypeError):
        text = ""
    return text, int((data.get("usageMetadata") or {}).get("totalTokenCount", 0) or 0)


class MultiProviderRouter:
    """نفس واجهة SmartModelRouter (generate/stats) لكن عبر ثلاثة مزودين مع تبديل تلقائي."""

    def __init__(self, keys, chains=None, limits=None, post=None, clock=None, sleeper=None,
                 day=None, store=None, cache=None, min_interval=None):
        self.keys = {p: list(v or []) for p, v in (keys or {}).items()}
        self.chains = chains or DEFAULT_CHAINS
        self.limits = dict(DAILY_LIMITS if limits is None else limits)
        self._post = post or http_post
        self._clock = clock or time.time
        self._sleep = sleeper or time.sleep
        self._day = day or (lambda: time.strftime("%Y-%m-%d", time.gmtime()))
        self.store = store
        self.cache = cache if cache is not None else SemanticCache(threshold=0.9)
        self.min_interval = dict(MIN_INTERVAL if min_interval is None else min_interval)
        self.used_day = self._day()
        self.usage = {}      # provider -> {"calls":n, "tokens":n, "fails":n}
        self.last_call = {}
        self.failovers = 0
        self.calls = 0
        self.cache_hits = 0
        self.recent_failures = deque(maxlen=20)
        self._load_usage()

    # ---- تتبع الاستهلاك اليومي (يثبت في Supabase/SQLite لو فيه store) ----
    def _usage_key(self):
        return "llm_usage:" + self.used_day

    def _load_usage(self):
        if self.store is None:
            return
        try:
            row = self.store.get_task(self._usage_key())
            if row and isinstance(row.get("payload"), dict):
                self.usage = row["payload"]
        except Exception:  # noqa: BLE001
            pass

    def _save_usage(self):
        if self.store is None:
            return
        try:
            self.store.set_task(self._usage_key(), "usage", self.usage)
        except Exception:  # noqa: BLE001
            pass

    def _roll_day(self):
        today = self._day()
        if today != self.used_day:
            self.used_day = today
            self.usage = {}
            self._load_usage()

    def _u(self, provider):
        return self.usage.setdefault(provider, {"calls": 0, "tokens": 0, "fails": 0})

    def _guard(self, provider):
        """Rate-Limit Guard: حد يومي + تباعد بين الطلبات."""
        lim = self.limits.get(provider)
        if lim is not None and self._u(provider)["calls"] >= lim:
            return False
        gap = self.min_interval.get(provider, 0.0)
        last = self.last_call.get(provider)
        if gap and last is not None:
            wait = gap - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        return True

    # ---- نداء مزود واحد ----
    def _call(self, provider, model, prompt, max_output, key):
        if provider == "gemini":
            body = {"contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"maxOutputTokens": max_output, "temperature": 0.3}}
            status, data = self._post(GEMINI_URL % model, {"content-type": "application/json", "x-goog-api-key": key},
                                      json.dumps(body, ensure_ascii=False).encode("utf-8"), TIMEOUTS["gemini"])
            text, tokens = _gemini_text(data) if status == 200 else ("", 0)
        else:
            url = GROQ_URL if provider == "groq" else OPENROUTER_URL
            body = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": max_output,
                    "temperature": 0.3}
            status, data = self._post(url, {"content-type": "application/json", "authorization": "Bearer " + key},
                                      json.dumps(body, ensure_ascii=False).encode("utf-8"), TIMEOUTS[provider])
            text, tokens = _openai_text(data) if status == 200 else ("", 0)
        return status, text, tokens

    def choose(self, task, complexity=None):
        if complexity in self.chains:
            return complexity
        t = str(task or "")
        deep_signals = ("خطة", "معمار", "حلل", "قارن", "راجع كود", "تصميم", "اشرح بالتفصيل", "DAG")
        return "deep" if (len(t) > 220 or any(s in t for s in deep_signals)) else "fast"

    def generate(self, prompt, complexity=None, max_output=1024, exclude_providers=(), use_cache=True):
        self._roll_day()
        tier = self.choose(prompt, complexity)
        cache_on = use_cache and not exclude_providers
        if cache_on and self.cache is not None:
            hit = self.cache.get(prompt)
            if hit:
                self.cache_hits += 1
                return {"ok": True, "text": hit["answer"], "provider": "cache", "model": "semantic-cache",
                        "tier": tier, "tokens": 0, "attempts": [], "cached": True}
        attempts = []
        for provider, model in self.chains.get(tier, []):
            if provider in exclude_providers:
                continue
            keys = self.keys.get(provider) or []
            if not keys:
                attempts.append({"provider": provider, "model": model, "status": "no_key"})
                continue
            if not self._guard(provider):
                attempts.append({"provider": provider, "model": model, "status": "daily_limit"})
                continue
            for ki, key in enumerate(keys):
                self.last_call[provider] = self._clock()
                status, text, tokens = self._call(provider, model, prompt, max_output, key)
                self.calls += 1
                u = self._u(provider)
                u["calls"] += 1
                attempts.append({"provider": provider, "model": model, "status": status, "key_index": ki})
                if status == 200 and text:
                    u["tokens"] += tokens
                    if len(attempts) > 1:
                        self.failovers += 1
                    self._save_usage()
                    if cache_on and self.cache is not None:
                        self.cache.put(prompt, text, {"provider": provider, "model": model})
                    return {"ok": True, "text": text, "provider": provider, "model": model, "tier": tier,
                            "tokens": tokens, "attempts": attempts, "cached": False}
                u["fails"] += 1
                self.recent_failures.append({"ts": int(self._clock()), "provider": provider, "model": model,
                                             "status": status, "text": str(text)[:120]})
                if status in RETRY_STATUS:
                    continue  # المفتاح التالي لنفس المزود، وبعدها المزود التالي
                break
        self._save_usage()
        return {"ok": False, "error": "all_providers_failed", "text": "", "tier": tier, "attempts": attempts}

    # ---- مراجعة متقاطعة: مزود مختلف عن المنفذ ----
    def cross_review(self, output_text, executor_provider, task=""):
        prompt = ("أنت مراجع خصم. راجع المخرج التالي للمهمة وابحث عن هلوسة أو نواقص أو TODO أو ادعاء بلا دليل. "
                  "ابدأ ردك بكلمة PASS أو FAIL ثم سطر سبب واحد.\nالمهمة: %s\nالمخرج:\n%s" % (task, str(output_text)[:3000]))
        res = self.generate(prompt, complexity="deep", max_output=300,
                            exclude_providers=(executor_provider,), use_cache=False)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error"), "reviewer": None}
        verdict = "PASS" if res["text"].strip().upper().startswith("PASS") else "FAIL"
        return {"ok": True, "verdict": verdict, "reviewer": res["provider"], "model": res["model"],
                "executor": executor_provider, "reason": res["text"][:200]}

    def stats(self):
        self._roll_day()
        return {"calls": self.calls, "failovers": self.failovers, "cache_hits": self.cache_hits,
                "usage": self.usage, "limits": self.limits, "day": self.used_day,
                "providers": {p: len(k) for p, k in self.keys.items()},
                "used_tokens": sum(v.get("tokens", 0) for v in self.usage.values()), "cap": None,
                "recent_failures": list(self.recent_failures)}


def _multipart(fields, file_field, filename, mime, data):
    b = uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (b, k, v)).encode())
    out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n"
                % (b, file_field, filename, mime)).encode() + data + b"\r\n")
    out.append(("--%s--\r\n" % b).encode())
    return b"".join(out), "multipart/form-data; boundary=" + b


def groq_transcribe(audio_bytes, key, mime="audio/ogg", model="whisper-large-v3", language=None, post=None, timeout=60):
    """تفريغ صوت عبر Groq Whisper. بيرجع {ok, text, model, error}."""
    if not key:
        return {"ok": False, "text": "", "error": "no_key"}
    fields = {"model": model, "response_format": "json"}
    if language:
        fields["language"] = language
    body, ctype = _multipart(fields,
                             "file", "voice.ogg", mime, audio_bytes)
    status, data = (post or http_post)(GROQ_STT_URL, {"authorization": "Bearer " + key, "content-type": ctype}, body)
    if status == 200 and isinstance(data, dict) and data.get("text") is not None:
        return {"ok": bool(str(data["text"]).strip()), "text": str(data["text"]).strip(), "model": model, "error": None}
    return {"ok": False, "text": "", "model": model, "error": "http_%s" % status}


def gemini_vision(image_bytes, prompt, key, mime="image/png", model="gemini-3.5-flash-lite", post=None):
    body = {"contents": [{"parts": [{"text": prompt}, {"inline_data": {"mime_type": mime,
            "data": base64.b64encode(image_bytes).decode("ascii")}}]}]}
    status, data = (post or http_post)(GEMINI_URL % model, {"content-type": "application/json", "x-goog-api-key": key},
                                       json.dumps(body).encode("utf-8"))
    text, tokens = _gemini_text(data) if status == 200 else ("", 0)
    return {"ok": bool(text), "text": text, "model": model, "error": None if text else "http_%s" % status}
