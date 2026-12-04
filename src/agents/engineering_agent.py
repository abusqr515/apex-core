"""engineering_agent: تنفيذ كود في ShadowRunner، واختبار إلزامي، وتراجع لحظي عند الفشل."""
from .base import Agent


class EngineeringAgent(Agent):
    name = "engineering_agent"
    risk = "MEDIUM"

    def __init__(self, shadow_runner=None, skills=None, **kw):
        super().__init__(**kw)
        self.shadow = shadow_runner
        self.skills = skills

    def run(self, task, payload=None):
        payload = payload or {}
        if payload.get("code") and self.shadow is not None:
            res = self.shadow.apply(payload.get("path", "generated/skill.py"), payload["code"],
                                    payload.get("test_cmd"), "engineering: %s" % task[:60])
            return self.proof(task, res.get("ok"), {"applied": res.get("applied"),
                                                    "rolled_back": res.get("rolled_back"),
                                                    "test": res.get("test"), "diff": res.get("diff", "")[:400]})
        if payload.get("skill") and self.skills is not None:
            try:
                out = self.skills.synth(payload["skill"]["name"], payload["skill"]["code"],
                                        payload["skill"].get("tests", ""), task[:120])
                return self.proof(task, True, {"skill": out["name"], "functions": out["functions"],
                                               "saved": out["saved"]})
            except Exception as e:  # noqa: BLE001
                return self.proof(task, False, {"error": type(e).__name__, "detail": str(e)[:200]})
        # مفيش كود ولا مهارة: الوكيل بيرجع خطة تنفيذ مكتوبة، ومش بيدّعي تنفيذ
        return self.proof(task, True, {"mode": "plan_only", "note": "مفيش كود في الطلب فمفيش تعديل ملفات"})
