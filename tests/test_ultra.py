"""اختبارات Personal Ultra: كلها بمحاكاة شبكة (لا تستهلك حصص حقيقية)."""
import json
import sys
import os
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.agents.critic_agent import AdversarialCriticAgent  # noqa: E402
from src.agents.personal_memory_agent import PersonalMemoryAgent  # noqa: E402
from src.agents.voice_multimodal_agent import VoiceMultimodalAgent  # noqa: E402
from src.llm.multi_provider_router import DEFAULT_CHAINS, MultiProviderRouter  # noqa: E402
from src.main import AGENTS, FLEET_ALIASES, build  # noqa: E402
from src.memory.sqlite_store import SqliteStore  # noqa: E402

KEYS = {"gemini": ["g1"], "groq": ["q1"], "openrouter": ["o1"]}


def scripted(plan, log=None):
    """plan: provider -> قائمة حالات؛ كل نداء بياخد الحالة التالية."""
    seq = {k: list(v) for k, v in plan.items()}

    def post(url, headers, body, *a):
        prov = "gemini" if "googleapis" in url else ("groq" if "groq" in url else "openrouter")
        if log is not None:
            log.append(prov)
        st = seq[prov].pop(0) if seq.get(prov) else 200
        if st != 200:
            return st, {}
        if prov == "gemini":
            return 200, {"candidates": [{"content": {"parts": [{"text": "رد gemini"}]}}], "usageMetadata": {"totalTokenCount": 7}}
        return 200, {"choices": [{"message": {"content": "رد " + prov}}], "usage": {"total_tokens": 5}}
    return post


def mk(plan, **kw):
    log = []
    r = MultiProviderRouter(KEYS, post=scripted(plan, log), sleeper=lambda s: None, **kw)
    return r, log


class Failover(unittest.TestCase):
    def test_gemini_429_then_groq(self):
        r, log = mk({"gemini": [429]})
        res = r.generate("خطة معمارية لنظام كبير", complexity="deep")
        self.assertTrue(res["ok"]); self.assertEqual(res["provider"], "groq"); self.assertEqual(log, ["gemini", "groq"])

    def test_gemini_groq_429_then_openrouter(self):
        r, log = mk({"gemini": [429], "groq": [429]})
        res = r.generate("حلل خطة", complexity="deep")
        self.assertEqual(res["provider"], "openrouter"); self.assertEqual(log, ["gemini", "groq", "openrouter"])
        self.assertEqual(r.failovers, 1)

    def test_5xx_failover_and_all_fail(self):
        r, _ = mk({"gemini": [503], "groq": [500], "openrouter": [502]})
        res = r.generate("حلل", complexity="deep")
        self.assertFalse(res["ok"]); self.assertEqual(res["error"], "all_providers_failed"); self.assertEqual(len(res["attempts"]), 3)

    def test_401_does_not_retry_same_provider_keys(self):
        r = MultiProviderRouter({"gemini": ["a", "b"], "groq": ["q"]}, post=scripted({"gemini": [401]}), sleeper=lambda s: None)
        res = r.generate("حلل", complexity="deep")
        self.assertEqual(res["provider"], "groq")
        self.assertEqual(r.usage["gemini"]["calls"], 1)  # 401 ما جرّبش المفتاح التاني

    def test_names_are_live_verified(self):
        names = {m for ch in DEFAULT_CHAINS.values() for _, m in ch}
        self.assertIn("nvidia/nemotron-3-ultra-550b-a55b:free", names)
        self.assertNotIn("nvidia/nemotron-3-ultra", names)


class Guard(unittest.TestCase):
    def test_openrouter_daily_limit_50(self):
        log = []
        r = MultiProviderRouter({"openrouter": ["o"]}, post=scripted({}, log), sleeper=lambda s: None,
                                cache=type("C", (), {"get": lambda s, q: None, "put": lambda *a: None})())
        r.chains = {"fast": [("openrouter", "openrouter/free")]}
        ok = sum(1 for i in range(60) if r.generate("سؤال %d" % i, complexity="fast")["ok"])
        self.assertEqual(ok, 50); self.assertEqual(len(log), 50)

    def test_usage_persists_in_store(self):
        st = SqliteStore(":memory:")
        r, _ = mk({}, store=st)
        r.generate("سؤال بسيط", complexity="fast")
        r2 = MultiProviderRouter(KEYS, post=scripted({}), store=st, sleeper=lambda s: None)
        self.assertEqual(r2.usage["groq"]["calls"], 1)

    def test_semantic_cache_saves_a_call(self):
        r, log = mk({})
        r.generate("اشرح خطة النشر", complexity="fast"); r.generate("اشرح خطة النشر", complexity="fast")
        self.assertEqual(len(log), 1); self.assertEqual(r.cache_hits, 1)


class Critic(unittest.TestCase):
    def test_cross_model_uses_other_provider(self):
        log = []
        r = MultiProviderRouter(KEYS, post=scripted({"groq": [200]}, log), sleeper=lambda s: None)
        out = r.cross_review("مخرج", "gemini", task="t")
        self.assertEqual(out["reviewer"], "groq"); self.assertNotEqual(out["reviewer"], out["executor"])
        self.assertNotIn("gemini", log)

    def test_fail_verdict_blocks(self):
        def post(url, h, b, *a):
            return 200, {"choices": [{"message": {"content": "FAIL ناقص"}}], "usage": {}}
        r = MultiProviderRouter({"groq": ["q"]}, post=post, sleeper=lambda s: None)
        c = AdversarialCriticAgent(router=r)
        p = c.run("t", {"text": "نتيجة 5", "risk": "HIGH", "proofs": [{"ok": True, "agent": "x", "evidence": {"n": 1}, "provider": "gemini"}]})
        self.assertFalse(p["ok"]); self.assertIn("cross_model_fail", [i["kind"] for i in p["evidence"]["issues"]])

    def test_high_risk_without_proof_rejected_and_todo_rejected(self):
        c = AdversarialCriticAgent(router=None)
        self.assertFalse(c.review_cross("نتيجة", [], high_importance=True)["ok"])
        self.assertFalse(c.review("TODO لسه")["ok"])


class Memory(unittest.TestCase):
    def test_remember_recall_and_context(self):
        m = PersonalMemoryAgent(store=SqliteStore(":memory:"))
        self.assertTrue(m.remember("preference", "ردود", "عربي مصري مختصر بلا em dash")["ok"])
        m.remember("project", "تكنولوبيا", "متجر وبوت Bell")
        self.assertEqual(m.recall("عاوز ردود بالعربي المصري")[0]["key"], "ردود")
        self.assertIn("معلومات محفوظة", m.build_context("اكتب ردود بالعربي المصري"))
        self.assertFalse(m.remember("secret", "k", "v")["ok"])


class Voice(unittest.TestCase):
    def test_groq_whisper_then_gemini_fallback(self):
        calls = []

        def post(url, h, b, *a):
            calls.append(url)
            if "audio/transcriptions" in url:
                return 200, {"text": "اطلب ١٠ قطع"}
            return 200, {}
        v = VoiceMultimodalAgent(groq_keys=["q"], gemini_keys=["g"], post=post)
        r = v.run("t", {"audio_b64": "AAAA"})
        self.assertTrue(r["ok"]); self.assertEqual(r["evidence"]["provider"], "groq"); self.assertEqual(r["evidence"]["model"], "whisper-large-v3")
        calls.clear()
        post2 = lambda url, h, b, *a: (500, {}) if "groq" in url else (200, {"candidates": [{"content": {"parts": [{"text": "نص"}]}}]})
        v2 = VoiceMultimodalAgent(groq_keys=["q"], gemini_keys=["g"], post=post2)
        self.assertEqual(v2.run("t", {"audio_b64": "AAAA"})["evidence"]["provider"], "gemini")


class Fleet(unittest.TestCase):
    def test_ten_agents_dry_run(self):
        env = {"DRY_RUN": "true", "SQLITE_PATH": ":memory:", "GROQ_API_KEY": "q", "GEMINI_KEYS": "g"}
        parts = build(env)
        names = set(parts["agents"])
        fleet = {"chief_orchestrator", "voice_multimodal_agent", "personal_memory_agent", "engineering_agent",
                 "browser_ops_agent", "store_ops_agent", "growth_content_agent", "research_analyst_agent",
                 "adversarial_critic_agent", "skill_synthesizer_agent"}
        self.assertTrue(fleet <= names, fleet - names)
        self.assertEqual(len(AGENTS), 10); self.assertEqual(len(fleet), 10)
        self.assertIsInstance(parts["router"], MultiProviderRouter)
        for n in fleet:
            self.assertTrue(callable(parts["agents"][n].run))
        from src.main import healthz
        h = healthz(parts)
        self.assertTrue(h["budget"]["under_cap"]); self.assertTrue(h["ok"])
        pr = parts["agents"]["personal_memory_agent"].run("ردود")
        self.assertTrue(pr["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
