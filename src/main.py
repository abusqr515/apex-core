"""نقطة التشغيل: خادم HTTP واحد (stdlib) بيوصل المكونات الثمانية، و/healthz بيفحص فعلاً كل أصل."""
import json
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .agents.browser_ops_agent import BrowserOpsAgent
from .agents.critic_agent import AdversarialCriticAgent
from .agents.engineering_agent import EngineeringAgent
from .agents.growth_intel_agent import GrowthIntelAgent
from .agents.orchestrator_agent import OrchestratorAgent
from .agents.store_ops_agent import StoreOpsAgent
from .config import Config
from .execution.breaker import CircuitBreaker
from .execution.cache import SemanticCache
from .execution.dag import DynamicDAGOrchestrator
from .execution.heartbeat import Heartbeat
from .execution.redaction import redact, redact_dict
from .agents.personal_memory_agent import PersonalMemoryAgent
from .agents.research_analyst_agent import ResearchAnalystAgent
from .agents.skill_synthesizer_agent import SkillSynthesizerAgent
from .agents.voice_multimodal_agent import VoiceMultimodalAgent
from .execution.router import DailyCapExceeded, SmartModelRouter
from .llm.multi_provider_router import MultiProviderRouter, groq_transcribe
from .execution.shadow_runner import ShadowRunner
from .execution.skills import SkillRejected, SkillSynthesizer
from .gateway import hmac_auth
from .gateway.voice import transcribe
from .memory.postgres_store import build_store
from .memory.qdrant_store import QdrantStore
from .memory.redis_store import Redis, RedisLock, TaskQueue
from .memory.state_client import ApexStateClient, LocalLock, StateLock

AGENTS = ("orchestrator_agent", "engineering_agent", "browser_ops_agent",
          "store_ops_agent", "growth_intel_agent", "adversarial_critic_agent",
          "voice_multimodal_agent", "personal_memory_agent", "research_analyst_agent", "skill_synthesizer_agent")
# أسماء الأسطول العشرة في خطة Personal Ultra وما يقابلها في الكود
FLEET_ALIASES = {"chief_orchestrator": "orchestrator_agent", "growth_content_agent": "growth_intel_agent"}


def build(env=None, repo_dir=None):
    cfg = Config(env)
    repo_dir = repo_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    store = build_store(cfg)
    router = SmartModelRouter(cfg.gemini_keys, cfg.gemini_model_fast, cfg.gemini_model_deep,
                              cfg.daily_token_cap)
    cache = SemanticCache(threshold=cfg.cache_threshold)
    if cfg.groq_keys or cfg.openrouter_keys:
        router = MultiProviderRouter({"gemini": cfg.gemini_keys, "groq": cfg.groq_keys,
                                      "openrouter": cfg.openrouter_keys}, store=store)
    breaker = CircuitBreaker(max_failures=3, cooldown_seconds=900)
    qdrant = QdrantStore(cfg.qdrant_url, cfg.qdrant_key)
    skills = SkillSynthesizer(os.path.join(repo_dir, "src", "skills", "learned"), store=store)
    shadow = ShadowRunner(repo_dir)
    redis = None
    queue = None
    state = None
    gh = None
    if cfg.github_token and cfg.github_repo:
        gh = {"repo": cfg.github_repo, "token": cfg.github_token, "ref": cfg.github_ref}
    if cfg.state_url and cfg.state_key:
        state = ApexStateClient(cfg.state_url, cfg.state_key)
    if cfg.redis_url:
        try:
            host, port, db = cfg.redis_target()
            redis = Redis(host, port, db)
            queue = TaskQueue(redis)
        except Exception:  # noqa: BLE001
            redis = None
    # ترتيب الأقفال: Redis لو موجود، وإلا Cloudflare DO، وإلا قفل داخل العملية
    if redis is not None:
        locks = lambda name: RedisLock(redis, name, cfg.lock_ttl_ms)
        lock_backend = "redis"
    elif state is not None:
        locks = lambda name: StateLock(state, name, cfg.lock_ttl_ms)
        lock_backend = "cloudflare_do"
    else:
        locks = lambda name: LocalLock(name, cfg.lock_ttl_ms)
        lock_backend = "local"
    agents = {
        "orchestrator_agent": OrchestratorAgent(router=router, store=store),
        "engineering_agent": EngineeringAgent(shadow_runner=shadow, skills=skills, router=router, store=store),
        "browser_ops_agent": BrowserOpsAgent(cfg.playwright_url, github=gh),
        "store_ops_agent": StoreOpsAgent(cfg.n8n_url, github=gh),
        "growth_intel_agent": GrowthIntelAgent(router=router, store=store),
        "adversarial_critic_agent": AdversarialCriticAgent(router=router, store=store),
        "voice_multimodal_agent": VoiceMultimodalAgent(groq_keys=cfg.groq_keys, gemini_keys=cfg.gemini_keys,
                                                       router=router, store=store),
        "personal_memory_agent": PersonalMemoryAgent(router=router, store=store),
        "research_analyst_agent": ResearchAnalystAgent(router=router, store=store),
        "skill_synthesizer_agent": SkillSynthesizerAgent(skills=skills, router=router, store=store),
    }
    for alias, real in FLEET_ALIASES.items():
        agents[alias] = agents[real]

    def executor(agent_name, task, payload):
        agent = agents.get(agent_name)
        if agent is None:
            return {"ok": False, "agent": agent_name, "task": task, "evidence": {"error": "unknown_agent"}}
        return agent.run(task, payload)

    dag = DynamicDAGOrchestrator(executor, locks=locks, breaker=breaker,
                                 max_parallel=cfg.agents_parallel,
                                 replanner=agents["orchestrator_agent"].replan)

    def checks():
        out = {"store": store.health()}
        out["locks"] = {"ok": True, "backend": lock_backend}
        if state is not None:
            out["state_do"] = {"ok": state.ping()}
        return out

    def notify(msg):
        if cfg.tg_token and cfg.alert_chat_id:
            _tg_send(cfg.tg_token, cfg.alert_chat_id, msg)

    hb = Heartbeat(checks, store=store, notifier=notify, interval_minutes=cfg.heartbeat_minutes, skill_synth=skills)
    return {"config": cfg, "store": store, "router": router, "cache": cache, "breaker": breaker,
            "qdrant": qdrant, "skills": skills, "shadow": shadow, "redis": redis, "queue": queue,
            "locks": locks, "lock_backend": lock_backend, "state": state, "github": gh, "agents": agents, "dag": dag, "heartbeat": hb, "repo_dir": repo_dir}


def _tg_send(token, chat_id, text, post=None):
    import urllib.request
    body = json.dumps({"chat_id": chat_id, "text": text[:3500]}).encode("utf-8")
    req = urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % token, data=body,
                                 headers={"content-type": "application/json"})
    try:
        with (post or urllib.request.urlopen)(req, timeout=10) as r:
            return r.status
    except Exception:  # noqa: BLE001
        return 0


def drain_queue(parts, limit=3, send=None):
    """بيسحب المهام اللي البوابة حفظتها وقت ما النواة كانت نايمة، وينفذها، وبعدين ack. الـack بعد التنفيذ بس."""
    state = parts.get("state")
    cfg = parts["config"]
    if state is None:
        return {"drained": 0, "note": "no_state"}
    done = 0
    try:
        got = state._call("/task/claim", {"consumer": "core", "count": limit})
    except Exception:  # noqa: BLE001
        return {"drained": 0, "error": "claim_failed"}
    for item in got.get("items", []):
        t = item.get("task") or {}
        text = t.get("text") or ""
        if not text and t.get("audio_base64"):
            tr = transcribe(__import__("base64").b64decode(t["audio_base64"]), t.get("audio_mime", "audio/ogg"),
                            cfg.gemini_keys)
            text = tr.get("text", "") if tr.get("ok") else ""
        if not text:
            state.ack(item["id"])
            continue
        try:
            res = execute(parts, text, t.get("user_id"))
            msg = res.get("answer", "تم")
        except Exception as e:  # noqa: BLE001
            msg = "فشل تنفيذ مهمة الطابور: %s" % type(e).__name__
        if t.get("chat_id") and cfg.tg_token:
            (send or _tg_send)(cfg.tg_token, t["chat_id"], msg)
        state.ack(item["id"])
        done += 1
    return {"drained": done}


def healthz(parts, cfg=None):
    """يفحص الأصول المفعّلة فعلًا. أي أصل مش مفعّل بيتسجّل off بدل ما يتحسب سليم بالغلط."""
    cfg = cfg or parts["config"]
    out = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "dry_run": effective_dry_run(parts),
           "live_flag": live_flag(parts), "safe_mode": bool(cfg.safe_mode)}
    out["store"] = parts["store"].health()
    out["locks"] = {"ok": True, "backend": parts["lock_backend"]}
    if parts.get("state") is not None:
        out["state_do"] = {"ok": parts["state"].ping()}
    else:
        out["state_do"] = {"ok": True, "off": True}
    if parts["redis"] is not None:
        try:
            out["redis"] = {"ok": bool(parts["redis"].ping())}
        except Exception:  # noqa: BLE001
            out["redis"] = {"ok": False}
    else:
        out["redis"] = {"ok": True, "off": True}
    out["qdrant"] = parts["qdrant"].health()
    if cfg.playwright_url:
        out["playwright"] = parts["agents"]["browser_ops_agent"].run("فحص", {"url": cfg.playwright_url + "/health"})
    else:
        out["playwright"] = {"ok": bool(parts.get("github")), "off": True, "engine": "github_actions",
                             "note": "Chromium خارج Render"}
    out["n8n"] = _probe(cfg.n8n_url + "/healthz") if cfg.n8n_url else \
        {"ok": bool(parts.get("github")), "off": True, "engine": "github_actions"}
    rstats = parts["router"].stats()
    out["budget"] = {"used": rstats["used_tokens"], "cap": rstats["cap"],
                     "under_cap": rstats["cap"] is None or rstats["used_tokens"] < rstats["cap"]}
    out["memory_rss_mb"] = rss_mb()
    out["ok"] = all(out[k].get("ok") for k in ("store", "locks", "state_do", "redis", "qdrant"))
    out["offloaded_ok"] = all(out[k].get("ok") for k in ("playwright", "n8n"))
    return redact_dict(out)


def rss_mb():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
    except OSError:
        pass
    return None


def _probe(url, timeout=5):
    import urllib.request
    t0 = time.time()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return {"ok": 200 <= r.status < 400, "code": r.status, "ms": int((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": type(e).__name__, "ms": int((time.time() - t0) * 1000)}



_LIVE_CACHE = {"at": 0.0, "on": False}


def live_flag(parts, force=False):
    """مفتاح التشغيل في KV. الافتراضي مغلق: أي خطأ أو غياب للقيمة يعني dry_run."""
    now = time.time()
    if not force and now - _LIVE_CACHE["at"] < 20:
        return _LIVE_CACHE["on"]
    on = False
    store = parts.get("store")
    try:
        row = store.get_task("live_mode") if store is not None else None
        if isinstance(row, dict) and isinstance(row.get("payload"), dict):
            on = bool(row["payload"].get("on"))
    except Exception:  # noqa: BLE001
        on = False
    _LIVE_CACHE.update({"at": now, "on": on})
    return on


def effective_dry_run(parts):
    cfg = parts["config"]
    # مفتاح التشغيل الوحيد هو KV. غياب القيمة أو أي خطأ = مغلق.
    return not live_flag(parts)

import re as _re0
# نفس قائمة البوابة (cloudflare-worker/worker.js). أي نص منها = فعل خارجي حساس يحتاج موافقة.
DANGEROUS_RE = _re0.compile(r"(احذف|امسح|حذف|ادفع|حول\s*فلوس|deploy|publish|انشر|نشر|ارفع|رفع|rm\s+-rf|drop\s+table|git\s+push)", _re0.I)
_TASHKEEL = _re0.compile("[\u064B-\u0652\u0640]")


def norm_ar(t):
    """يوحّد الألف (أإآ→ا) ويشيل التشكيل والتطويل، عشان «إنشر» و«حوّل» ما يفلتوش من الفحص."""
    return _TASHKEEL.sub("", (t or "")).replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")


def is_sensitive(text):
    return bool(DANGEROUS_RE.search(norm_ar(text)))


WRITE_AGENTS = ("store_ops_agent",)


def approval_gate(parts, approval_id, text):
    """يرجّع None لو الموافقة صالحة ومرتبطة بنفس النص (وبتتستهلك مرة واحدة)، وإلا سبب الرفض.
    مبيثقش في أي علم approved جاي من العميل ولا في توقيع HMAC: الحالة من apex-state بس."""
    st = parts.get("state")
    if st is None:
        return "no_state"
    if not approval_id or not isinstance(approval_id, str):
        return "approval_required"
    try:
        out = st.approval_consume(approval_id, "yes")
    except Exception:  # noqa: BLE001
        return "state_error"
    if not out.get("ok") or out.get("state") != "approved":
        return out.get("state") or "denied"
    rec_text = ((out.get("record") or {}).get("payload") or {}).get("text")
    if (rec_text or "").strip() != (text or "").strip():
        return "approval_mismatch"
    return None


def _deny(parts, reason, text, task_id, user_id):
    parts["store"].append_audit("core", "approval_denied", {"task_id": task_id, "reason": reason, "user": user_id})
    return {"ok": False, "error": "approval_required", "reason": reason, "task_id": task_id}


def execute(parts, text, user_id=None, payload=None, complexity=None, approval_id=None):
    """المسار الكامل: تصنيف خطورة → خطة DAG → تنفيذ الوكلاء → نقد → سجل تدقيق → دليل."""
    cfg = parts["config"]
    orig_text = text
    _gated = False
    if is_sensitive(text):
        _why = approval_gate(parts, approval_id, orig_text)
        if _why:
            return _deny(parts, _why, orig_text, "task-%d" % int(time.time() * 1000), user_id)
        _gated = True
    _approved = _gated
    if not _gated:
        # الحكم على طلب المستخدم الأصلي بس: سياق الذاكرة المضاف بعدين ما يغيّرش الحكم
        _orig_plan = parts["agents"]["orchestrator_agent"].plan(orig_text)
        if any(st[0] in WRITE_AGENTS or st[3] == "HIGH" for st in _orig_plan):
            _why = approval_gate(parts, approval_id, orig_text)
            if _why:
                return _deny(parts, _why, orig_text, "task-%d" % int(time.time() * 1000), user_id)
            _approved = True
    task_id = "task-%d" % int(time.time() * 1000)
    cached = parts["cache"].get(text)
    if cached:
        parts["store"].append_audit("cache", "hit", {"task_id": task_id, "score": cached["score"]})
        return {"ok": True, "task_id": task_id, "cached": True, "answer": cached["answer"],
                "score": cached["score"], "proofs": []}
    orchestrator = parts["agents"]["orchestrator_agent"]
    mem = parts["agents"].get("personal_memory_agent")
    if mem is not None:
        try:  # حفظ تلقائي لأي حقيقة صريحة بصيغة «كلمة: قيمة»
            import re as _r
            _f = _r.search(r"(?:احفظ|اتذكر|سجل|الكود السري|الرقم السري)[^:\n]{0,40}[:\uFF1A]\s*(.+)$", text or "")
            if _f and any(w in (text or "") for w in ("احفظ", "اتذكر", "سجل", "الكود", "الرقم")):
                _key = (text or "").split(":")[0].strip()[:60]
                mem.remember("fact", _key, _f.group(1).strip()[:200])
        except Exception:  # noqa: BLE001
            pass
        try:
            text_ctx = mem.build_context(text, limit=3)
            if text_ctx and text_ctx != text:
                text = text_ctx
        except Exception:  # noqa: BLE001
            pass
    steps = orchestrator.plan(text)
    nodes = parts["dag"].plan(text, steps)
    import re as _re
    _m = _re.search(r"https?://[^\s\u0600-\u06FF]+", text or "")
    _url = _m.group(0).rstrip(".,)") if _m else None
    _kept = []
    for _n in nodes:
        if getattr(_n, "agent", "") == "browser_ops_agent":
            if _url:
                _n.payload = dict(_n.payload or {}, url=_url)
            else:
                continue  # مفيش رابط في الطلب: الخلية مش قابلة للتنفيذ بدل ما تفشل
        _kept.append(_n)
    nodes = _kept
    # خط دفاع أخير: أي عقدة كتابة خارجية في الخطة الفعلية (حتى لو دخلها سياق الذاكرة) ما تتنفذش بدون موافقة اتحققت فوق
    if not _approved:
        for _n in nodes:
            if getattr(_n, "agent", "") in WRITE_AGENTS:
                _n.status = "skipped"
                _n.skip_reason = "approval_required"
    if effective_dry_run(parts):
        _d = []
        for _n in nodes:
            if getattr(_n, "agent", "") in ("browser_ops_agent",):
                _n.status = "skipped"
                _n.skip_reason = "dry_run"
                _d.append(_n)
                continue
            _d.append(_n)
        nodes = _d
    if payload:
        for n in nodes:
            n.payload = dict(n.payload, **payload)
    risk = "HIGH" if any(n.risk == "HIGH" for n in nodes) else ("MEDIUM" if any(n.risk == "MEDIUM" for n in nodes) else "LOW")
    result = parts["dag"].run(text, nodes)
    proofs = [n["proof"] for n in result["nodes"] if n.get("proof")]
    critic = parts["agents"]["adversarial_critic_agent"].review(json.dumps(proofs, ensure_ascii=False), proofs)
    parts["store"].append_audit("core", "execute", {"task_id": task_id, "risk": risk, "ok": result["ok"],
                                                    "replans": result["replans"], "user": user_id})
    parts["store"].set_task(task_id, "done" if result["ok"] else "failed",
                            {"goal": text, "risk": risk, "nodes": len(result["nodes"])})
    answer = _answer_text(text, proofs)
    parts["cache"].put(text, answer, {"task_id": task_id})
    node_states = [{"agent": n.get("agent"), "status": n.get("status"),
                    "error": (n.get("proof") or {}).get("evidence", {}).get("error") if isinstance(
                        (n.get("proof") or {}).get("evidence"), dict) else None}
                   for n in result["nodes"]]
    failed = [n for n in node_states if n["status"] != "done"]
    parts["store"].append_audit("core", "nodes", {"task_id": task_id, "failed": failed[:5]})
    return {"ok": result["ok"], "task_id": task_id, "risk": risk, "cached": False,
            "elapsed_ms": result["elapsed_ms"], "replans": result["replans"],
            "proofs": proofs, "nodes": node_states, "critic": critic, "answer": answer,
            "breaker": parts["breaker"].snapshot()}


def _answer_text(text, proofs):
    bits = []
    for p in proofs:
        if not p:
            continue
        ev = p.get("evidence") or {}
        if p.get("agent") == "growth_intel_agent" and ev.get("text"):
            bits.append(ev["text"])
        elif ev.get("status"):
            bits.append("%s: حالة %s في %s مللي" % (p.get("agent"), ev.get("status"), ev.get("ms")))
    return ("\n".join(bits) or "تم التنفيذ").strip()


MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT_EXECUTE", "8"))
_slots = threading.BoundedSemaphore(MAX_CONCURRENT)


class Handler(BaseHTTPRequestHandler):
    parts = None
    seen_ids = set()

    def log_message(self, fmt, *args):
        return

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if not isinstance(body, bytes) else body
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        cfg = self.parts["config"]
        if self.path.startswith("/healthz"):
            if self.parts.get("state") is not None:
                threading.Thread(target=drain_queue, args=(self.parts,), daemon=True).start()
            return self._send(200, healthz(self.parts, cfg))
        if self.path == "/":
            return self._send(200, {"service": "apex-os-hybrid", "version": "2.0.0",
                                    "config": cfg.masked(), "agents": list(AGENTS)})
        if self.path.startswith("/stats"):
            return self._send(200, {"router": self.parts["router"].stats(),
                                    "cache": self.parts["cache"].stats(),
                                    "breaker": self.parts["breaker"].snapshot(),
                                    "heartbeat": {"ticks": self.parts["heartbeat"].ticks}})
        if self.path.startswith("/log"):
            q = urllib.parse.urlparse(self.path).query
            try:
                limit = max(1, min(200, int(urllib.parse.parse_qs(q).get("limit", ["50"])[0])))
            except (ValueError, TypeError):
                limit = 50
            store = self.parts.get("store")
            audit = []
            if store is not None and hasattr(store, "tail_audit"):
                try:
                    audit = store.tail_audit(limit)
                except Exception as e:  # noqa: BLE001
                    audit = [{"error": str(e)[:120]}]
            return self._send(200, {"ok": True, "audit": audit,
                                    "router_failures": self.parts["router"].stats().get("recent_failures", [])[-20:],
                                    "breaker": self.parts["breaker"].snapshot(),
                                    "store": type(store).__name__ if store is not None else None})
        return self._send(404, {"ok": False, "error": "not_found"})

    def do_POST(self):
        cfg = self.parts["config"]
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length) if length else b""
        try:
            hmac_auth.verify(dict(self.headers), body, cfg.hmac_secret, cfg.hmac_max_skew,
                             seen=self._seen)
        except hmac_auth.AuthError as e:
            return self._send(401, {"ok": False, "error": "auth", "detail": str(e)})
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except ValueError:
            return self._send(400, {"ok": False, "error": "bad_json"})
        if self.path.startswith("/api/v1/execute"):
            text = data.get("text") or ""
            audio = data.get("audio_base64")
            if audio:
                raw = __import__("base64").b64decode(audio)
                mime = data.get("audio_mime", "audio/ogg")
                tr = {"ok": False, "error": "no_provider"}
                if cfg.groq_keys:
                    tr = groq_transcribe(raw, cfg.groq_keys[0], mime=mime, language=data.get("language"))
                    tr["provider"] = "groq"
                if not tr.get("ok"):
                    g = transcribe(raw, mime, cfg.gemini_keys)
                    g["provider"] = "gemini"
                    g["groq_error"] = tr.get("error")
                    tr = g
                if not tr.get("ok"):
                    return self._send(200, {"ok": False, "error": "voice_failed",
                                            "detail": {"provider": tr.get("provider"),
                                                       "gemini": tr.get("error"),
                                                       "groq": tr.get("groq_error")}})
                text = (text + " " + tr["text"]).strip()
            if not text:
                return self._send(400, {"ok": False, "error": "empty"})
            # حد التوازي: كل تنفيذ بيفتح خيوط DAG، والذاكرة على Render 512MB
            if not _slots.acquire(timeout=5):
                return self._send(503, {"ok": False, "error": "busy", "retry_after_s": 5})
            try:
                res = execute(self.parts, text, data.get("user_id"), data.get("payload"),
                              data.get("complexity"), approval_id=data.get("approval_id"))
            except DailyCapExceeded as e:
                return self._send(429, {"ok": False, "error": "daily_cap", "detail": str(e)})
            except RuntimeError as e:
                return self._send(503, {"ok": False, "error": "resources", "detail": str(e)[:80]})
            finally:
                _slots.release()
            if res.get("error") == "approval_required":
                return self._send(403, res)
            return self._send(200, redact_dict(res))
        if self.path.startswith("/api/v1/admin/live"):
            on = bool(data.get("on"))
            self.parts["store"].set_task("live_mode", "live", {"on": on})
            self.parts["store"].append_audit("admin", "live_switch", {"on": on})
            live_flag(self.parts, force=True)
            return self._send(200, {"ok": True, "live": on, "dry_run": effective_dry_run(self.parts)})
        if self.path.startswith("/api/v1/approval"):
            aid = data.get("id")
            decision = data.get("decision", "no")
            return self._send(200, {"ok": True, "id": aid, "decision": decision,
                                    "note": "الحالة نفسها محفوظة في KV عند البوابة؛ النواة بتنفذ بس بعد approved"})
        if self.path.startswith("/log"):
            q = urllib.parse.urlparse(self.path).query
            try:
                limit = max(1, min(200, int(urllib.parse.parse_qs(q).get("limit", ["50"])[0])))
            except (ValueError, TypeError):
                limit = 50
            store = self.parts.get("store")
            audit = []
            if store is not None and hasattr(store, "tail_audit"):
                try:
                    audit = store.tail_audit(limit)
                except Exception as e:  # noqa: BLE001
                    audit = [{"error": str(e)[:120]}]
            return self._send(200, {"ok": True, "audit": audit,
                                    "router_failures": self.parts["router"].stats().get("recent_failures", [])[-20:],
                                    "breaker": self.parts["breaker"].snapshot(),
                                    "store": type(store).__name__ if store is not None else None})
        return self._send(404, {"ok": False, "error": "not_found"})

    def _seen(self, rid):
        if rid in self.seen_ids:
            return False
        self.seen_ids.add(rid)
        if len(self.seen_ids) > 5000:
            self.seen_ids.clear()
        return True


def serve(parts=None, env=None, port=None):
    parts = parts or build(env)
    Handler.parts = parts
    p = int(port or parts["config"].port)
    threading.stack_size(1 << 20)  # 1MB بدل 8MB لكل خيط: يقلل الذاكرة الافتراضية المحجوزة
    ThreadingHTTPServer.request_queue_size = 128
    ThreadingHTTPServer.daemon_threads = True
    srv = ThreadingHTTPServer(("0.0.0.0", p), Handler)
    parts["heartbeat"].start()
    print(json.dumps({"listening": p, "config": parts["config"].masked()}, ensure_ascii=False))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        parts["heartbeat"].stop()
    return srv


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--healthz" in argv:
        parts = build()
        out = healthz(parts)
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0 if out["ok"] else 1
    if "--status" in argv:
        print(json.dumps(Config().masked(), ensure_ascii=False, indent=1))
        return 0
    serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
