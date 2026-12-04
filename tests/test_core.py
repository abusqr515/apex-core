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


if __name__ == "__main__":
    unittest.main()
