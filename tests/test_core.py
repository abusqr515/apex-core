import base64, json, os, subprocess, tempfile, threading, time, unittest

from src.agents.actions_dispatch import dispatch
from src.agents.browser_ops_agent import BrowserOpsAgent
from src.agents.critic_agent import AdversarialCriticAgent
from src.agents.store_ops_agent import StoreOpsAgent
from src.execution.breaker import CircuitBreaker, CircuitOpen
from src.execution.cache import SemanticCache
from src.execution.dag import DynamicDAGOrchestrator, Node
from src.execution.redaction import redact, redact_dict
from src.execution.shadow_runner import ShadowRunner
from src.execution.skills import SkillRejected, SkillSynthesizer
from src.gateway import hmac_auth
from src.gateway.voice import transcribe
from src.main import build, drain_queue, execute, healthz
from src.memory.sqlite_store import SqliteStore
from src.memory.state_client import ApexStateClient, LocalLock, StateLock

ENV = {"DRY_RUN": "1", "SQLITE_PATH": ":memory:", "INTERNAL_HMAC_SECRET": "s3cret"}


class FakeResp:
    def __init__(self, body, status=200):
        self._b = json.dumps(body).encode(); self.status = status
    def read(self): return self._b
    def __enter__(self): return self
    def __exit__(self, *a): return False


class TestHmac(unittest.TestCase):
    def test_valid_stale_tamper_replay(self):
        body = b'{"text":"x"}'
        h = hmac_auth.sign(body, "k", ts=1000, request_id="r1")
        hmac_auth.verify(h, body, "k", now=1010)
        with self.assertRaises(hmac_auth.AuthError): hmac_auth.verify(h, body, "k", now=5000)
        with self.assertRaises(hmac_auth.AuthError): hmac_auth.verify(h, b'{"text":"y"}', "k", now=1010)
        with self.assertRaises(hmac_auth.AuthError): hmac_auth.verify(h, body, "wrong", now=1010)
        seen = set(); hmac_auth.verify(h, body, "k", now=1010, seen=seen)
        with self.assertRaises(hmac_auth.AuthError): hmac_auth.verify(h, body, "k", now=1010, seen=seen)
        with self.assertRaises(hmac_auth.AuthError): hmac_auth.verify({}, body, "k")


class TestPersistence(unittest.TestCase):
    def test_sqlite_survives_reopen_and_chain(self):
        p = os.path.join(tempfile.mkdtemp(), "a.db")
        s = SqliteStore(p); s.append_audit("a", "x", {"n": 1}); s.set_task("t1", "done", {"g": 1})
        s.save_skill("sk", "def f(): return 1", ""); s.add_lesson("درس", {})
        s2 = SqliteStore(p)
        self.assertEqual(s2.audit_count(), 1); self.assertEqual(s2.get_task("t1")["status"], "done")
        self.assertEqual(len(s2.list_skills()), 1); self.assertEqual(len(s2.list_lessons()), 1)
        self.assertEqual(s2.verify_audit(), (True, 1, None))

    def test_audit_tamper_detected(self):
        import sqlite3
        p = os.path.join(tempfile.mkdtemp(), "b.db")
        s = SqliteStore(p); s.append_audit("a", "x", {}); s.append_audit("a", "y", {})
        c = sqlite3.connect(p); c.execute("UPDATE audit_events SET action='z' WHERE id=1"); c.commit(); c.close()
        self.assertFalse(SqliteStore(p).verify_audit()[0])


class TestLoopBreaking(unittest.TestCase):
    def test_breaker_opens_and_guards(self):
        t = [0]; b = CircuitBreaker(3, 900, clock=lambda: t[0])
        for _ in range(3): b.record_failure()
        self.assertEqual(b.state, "open")
        with self.assertRaises(CircuitOpen): b.guard()
        t[0] = 1000; self.assertEqual(b.state, "half_open")

    def test_dag_stops_on_repeated_failure(self):
        calls = []
        def ex(agent, task, payload): calls.append(agent); return {"ok": False, "error": "boom"}
        b = CircuitBreaker(3, 900)
        d = DynamicDAGOrchestrator(ex, breaker=b, max_parallel=1)
        r = d.run("g", [Node("n1", "engineering_agent", "t")])
        self.assertFalse(r["ok"]); self.assertLessEqual(len(calls), 10)

    def test_replan_runs_alternative(self):
        seen = []
        def ex(agent, task, payload):
            seen.append(agent); return {"ok": agent == "browser_ops_agent", "agent": agent}
        def rp(node, proof): return [Node("alt", "browser_ops_agent", "alt", [], "LOW")]
        d = DynamicDAGOrchestrator(ex, max_parallel=1, replanner=rp)
        r = d.run("g", [Node("n1", "engineering_agent", "t")])
        self.assertIn("browser_ops_agent", seen); self.assertGreaterEqual(r["replans"], 1)


class TestLocks(unittest.TestCase):
    def test_local_lock_exclusion(self):
        a, b = LocalLock("x"), LocalLock("x")
        self.assertTrue(a.acquire()); self.assertFalse(b.acquire()); self.assertTrue(a.release()); self.assertTrue(b.acquire())
        b.release()

    def test_state_lock_over_mock_do(self):
        held = {}
        def opener(req, timeout=0):
            body = json.loads(req.data or b"{}"); r = req.full_url
            if r.endswith("/lock/acquire"):
                cur = held.get(body["name"])
                if cur and cur != body["token"]: return FakeResp({"ok": False, "state": "busy"})
                held[body["name"]] = body["token"]; return FakeResp({"ok": True})
            if r.endswith("/lock/release"):
                if held.get(body["name"]) != body["token"]: return FakeResp({"ok": False, "state": "not_owner"})
                del held[body["name"]]; return FakeResp({"ok": True, "state": "released"})
        c = ApexStateClient("https://x", "k", opener=opener)
        a, b = StateLock(c, "n"), StateLock(c, "n")
        self.assertTrue(a.acquire()); self.assertFalse(b.acquire()); self.assertFalse(b.release())
        self.assertTrue(a.release()); self.assertTrue(b.acquire())


class TestShadowAndCritic(unittest.TestCase):
    def _repo(self):
        d = tempfile.mkdtemp()
        for c in (["git", "init", "-q"], ["git", "config", "user.email", "a@b.c"], ["git", "config", "user.name", "t"]):
            subprocess.run(c, cwd=d, check=True)
        open(os.path.join(d, "f.txt"), "w").write("old"); subprocess.run(["git", "add", "-A"], cwd=d, check=True)
        subprocess.run(["git", "commit", "-qm", "i"], cwd=d, check=True); return d

    def test_rollback_on_failing_tests(self):
        d = self._repo(); r = ShadowRunner(d).apply("f.txt", "new", test_cmd="false")
        self.assertTrue(r["rolled_back"]); self.assertEqual(open(os.path.join(d, "f.txt")).read(), "old")

    def test_commit_on_passing_tests(self):
        d = self._repo(); r = ShadowRunner(d).apply("g.txt", "ok", test_cmd="true")
        self.assertTrue(r["ok"]); self.assertEqual(open(os.path.join(d, "f.txt")).read(), "old")

    def test_critic_rejects(self):
        c = AdversarialCriticAgent()
        self.assertFalse(c.review("TODO later")["ok"])
        self.assertFalse(c.review("key AIzaSyA1234567890123456789012345678901234")["ok"])
        self.assertFalse(c.review("x", [{"ok": True, "agent": "a", "evidence": {}}])["ok"])
        self.assertTrue(c.review("تم بنتيجة 3", [{"ok": True, "agent": "a", "evidence": {"n": 1}}])["ok"])


class TestSkills(unittest.TestCase):
    def test_synth_and_reject(self):
        st = SqliteStore(":memory:"); s = SkillSynthesizer(tempfile.mkdtemp(), store=st)
        s.synth("add", "def add(a, b):\n    return a + b\n", "")
        self.assertEqual(s.call("add", "add", 2, 3), 5); self.assertEqual(len(st.list_skills()), 1)
        with self.assertRaises(SkillRejected): s.synth("bad", "import os\ndef f():\n    return os.getcwd()\n")
        with self.assertRaises(SkillRejected): s.synth("bad2", "def f():\n    return eval('1')\n")
        with self.assertRaises(SkillRejected): s.synth("bad3", "def f():\n    return (1).__class__.__mro__\n")
        with self.assertRaises(SkillRejected): s.synth("bad4", "import sys\ndef f():\n    return sys.modules\n")
        s.synth("okmath", "import math\ndef f(x):\n    return math.sqrt(x)\n")


class TestCacheRedactionVoice(unittest.TestCase):
    def test_cache_hit_and_miss(self):
        c = SemanticCache(threshold=0.9); c.put("افحص صحة الموقع", "سليم")
        self.assertIsNotNone(c.get("افحص صحة الموقع")); self.assertIsNone(c.get("حاجة مختلفة تمامًا عن الطقس"))

    def test_redaction(self):
        self.assertNotIn("AIzaSyA1234567890123456789012345678901234", redact("k=AIzaSyA1234567890123456789012345678901234"))
        self.assertEqual(redact_dict({"api_key": "abc"})["api_key"], "[REDACTED]")

    def test_voice_ok_and_fail(self):
        post = lambda url, h, b: (200, {"candidates": [{"content": {"parts": [{"text": " افتح الموقع "}]}}]})
        self.assertEqual(transcribe(b"x", "audio/ogg", ["k"], post=post)["text"], "افتح الموقع")
        self.assertFalse(transcribe(b"x", "audio/ogg", [], post=post)["ok"])
        self.assertEqual(transcribe(b"x", "audio/ogg", ["k"], post=lambda *a: (500, {}))["error"], "http_500")


class TestOffload(unittest.TestCase):
    def test_dispatch_browser_and_store(self):
        got = []
        gh = {"repo": "o/r", "token": "t", "ref": "main", "post": lambda url, body: got.append((url, body)) or 204}
        r = BrowserOpsAgent("", github=gh).run("t", {"url": "https://example.com"})
        self.assertTrue(r["ok"]); self.assertEqual(r["evidence"]["engine"], "github_actions")
        self.assertTrue(got[0][0].endswith("/workflows/playwright.yml/dispatches"))
        r2 = StoreOpsAgent("", github=gh).run("sync", {"a": 1})
        self.assertTrue(r2["ok"]); self.assertTrue(got[1][0].endswith("/workflows/store_ops.yml/dispatches"))
        self.assertFalse(BrowserOpsAgent("").run("t", {"url": "https://e.com"})["ok"])
        self.assertFalse(dispatch("o/r", "t", "w.yml", "main", {}, post=lambda u, b: 404)["ok"])


class TestCoreEndToEnd(unittest.TestCase):
    def test_healthz_marks_off_and_budget_visible(self):
        p = build(ENV); h = healthz(p)
        self.assertTrue(h["ok"]); self.assertTrue(h["redis"]["off"]); self.assertEqual(h["locks"]["backend"], "local")
        self.assertIn("budget", h); self.assertIsInstance(h["memory_rss_mb"], float)
        self.assertFalse(h["offloaded_ok"])  # لا GitHub متوصل: صراحةً مش سليم

    def test_execute_writes_audit_and_cache(self):
        p = build(ENV); r = execute(p, "اشرح حالة النظام"); self.assertIn("task_id", r)
        self.assertGreaterEqual(p["store"].audit_count(), 1)

    def test_drain_queue_executes_then_acks(self):
        p = build(dict(ENV, APEX_STATE_URL="https://x", APEX_STATE_KEY="k"))
        calls = []
        class S:
            def _call(self, route, body=None, method="POST"):
                return {"items": [{"id": 7, "task": {"text": "اشرح حالة النظام", "user_id": "1"}}]}
            def ack(self, i): calls.append(i)
        p["state"] = S()
        self.assertEqual(drain_queue(p)["drained"], 1); self.assertEqual(calls, [7])


class FakeApprovalState:
    """يحاكي apex-state: موافقة مرة واحدة، منتهية، مربوطة بالـid."""
    def __init__(self): self.recs = {}; self.used = set()
    def add(self, aid, text, expired=False): self.recs[aid] = (text, expired)
    def approval_consume(self, aid, decision):
        if aid not in self.recs: return {"ok": False, "state": "expired"}
        if aid in self.used: return {"ok": False, "state": "already_used"}
        if self.recs[aid][1]: return {"ok": False, "state": "expired"}
        self.used.add(aid)
        return {"ok": decision == "yes", "state": "approved" if decision == "yes" else "denied",
                "record": {"payload": {"text": self.recs[aid][0]}}}


class TestCoreApprovalGate(unittest.TestCase):
    """D-HYB-048: /execute يرفض أي فعل خارجي بدون approval_id صالح لنفس النص، حتى بعد HMAC صحيح."""
    def setUp(self):
        self.p = build(ENV); self.st = FakeApprovalState(); self.p["state"] = self.st
        self.t = "انشر الصفحة الجديدة https://example.com"

    def test_no_approval_rejected(self):
        r = execute(self.p, self.t); self.assertFalse(r["ok"]); self.assertEqual(r["error"], "approval_required")
        self.assertEqual(r["reason"], "approval_required")

    def test_unknown_expired_and_mismatch_rejected(self):
        self.assertEqual(execute(self.p, self.t, approval_id="nope")["reason"], "expired")
        self.st.add("e1", self.t, expired=True); self.assertEqual(execute(self.p, self.t, approval_id="e1")["reason"], "expired")
        self.st.add("m1", "احذف حاجة تانية"); self.assertEqual(execute(self.p, self.t, approval_id="m1")["reason"], "approval_mismatch")

    def test_client_flag_is_not_approval(self):
        r = execute(self.p, self.t, payload={"approved": True}); self.assertEqual(r["error"], "approval_required")

    def test_no_state_means_closed(self):
        self.p["state"] = None; self.assertEqual(execute(self.p, self.t, approval_id="x")["reason"], "no_state")

    def test_valid_approval_runs_once(self):
        self.st.add("ok1", self.t)
        r = execute(self.p, self.t, approval_id="ok1"); self.assertNotEqual(r.get("error"), "approval_required")
        self.assertEqual(execute(self.p, self.t, approval_id="ok1")["reason"], "already_used")

    def test_store_write_node_gated_even_without_danger_words(self):
        r = execute(self.p, "حدّث مخزون المنتج"); self.assertEqual(r["error"], "approval_required")

    def test_memory_context_cannot_trigger_gate(self):
        # حقيقة محفوظة فيها كلمة "منتج": طلب القراءة ما ينقلبش فعل كتابة
        self.p["agents"]["personal_memory_agent"].build_context = lambda t, limit=3: t + " [سياق: طلب منتج متجر مخزون]"
        r = execute(self.p, "اشرح حالة النظام"); self.assertNotEqual(r.get("error"), "approval_required")

    def test_variant_spellings_gated(self):
        # D-HYB-052: «نشر» و«إنشر» و«ارفع» و«حوّل فلوس» كانوا بيفلتوا من الفحص
        for t in ("نشر اختبار", "إنشر الصفحة", "أنشر الصفحة", "ارفع الملف", "حوّل فلوس لفلان", "رفع المحتوى"):
            r = execute(self.p, t); self.assertEqual(r.get("error"), "approval_required", t)

    def test_polluted_plan_cannot_run_store_write(self):
        # D-HYB-053: سياق الذاكرة أدخل store_ops في خطة طلب قراءة ونفّذ dispatch حي بدون موافقة
        calls = []
        so = self.p["agents"]["store_ops_agent"]; orig = so.run
        so.run = lambda task, payload=None: calls.append(task) or orig(task, payload)
        self.p["agents"]["personal_memory_agent"].build_context = lambda t, limit=3: t + " [سياق: متجر طلب مخزون]"
        r = execute(self.p, "افحص الصفحة https://example.com")
        self.assertEqual(calls, [])
        self.assertTrue(any(n["agent"] == "store_ops_agent" and n["status"] != "done" for n in r["nodes"]))

    def test_read_only_unaffected(self):
        r = execute(self.p, "اشرح حالة النظام"); self.assertNotEqual(r.get("error"), "approval_required")


if __name__ == "__main__":
    unittest.main()
