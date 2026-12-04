"""growth_intel_agent: تحليل عبر موزّع النماذج، مع تسجيل الموديل والتوكنات (دليل مقاس)."""
from .base import Agent


class GrowthIntelAgent(Agent):
    name = "growth_intel_agent"
    risk = "LOW"

    def run(self, task, payload=None):
        payload = payload or {}
        if self.router is None:
            return self.proof(task, False, {"error": "no_router"})
        prompt = payload.get("prompt") or ("حلل الطلب ده باختصار وبأرقام لو فيها أرقام: " + task)
        excl = tuple(x for x in (payload.get("exclude_providers") or []) if x in ("gemini", "groq", "openrouter"))
        res = self.router.generate(prompt, complexity=payload.get("complexity"), exclude_providers=excl)
        return self.proof(task, bool(res.get("ok")),
                          {"provider": res.get("provider"), "model": res.get("model"), "attempts": res.get("attempts"), "tier": res.get("tier"),
                           "tokens": res.get("tokens"), "text": (res.get("text") or "")[:400],
                           "error": res.get("error")})
