"""research_analyst_agent: يجمع المعطيات ويقارن الخيارات بتفكير منظم عبر السلسلة العميقة."""
from .base import Agent


class ResearchAnalystAgent(Agent):
    name = "research_analyst_agent"
    risk = "LOW"

    def run(self, task, payload=None):
        payload = payload or {}
        if self.router is None:
            return self.proof(task, False, {"error": "no_router"})
        prompt = payload.get("prompt") or ("حلل بالمقارنة وبنقاط مرقمة، وحدد أي رقم بلا مصدر كـ «محتاج مصدر»: " + task)
        res = self.router.generate(prompt, complexity="deep")
        return self.proof(task, bool(res.get("ok")),
                          {"provider": res.get("provider"), "model": res.get("model"), "tokens": res.get("tokens"),
                           "text": (res.get("text") or "")[:500], "error": res.get("error")},
                          provider=res.get("provider"))
