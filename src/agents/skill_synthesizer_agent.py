"""skill_synthesizer_agent: يحوّل مهمة متكررة ناجحة لمهارة Python مختبرة في src/skills/learned/ ويحفظها في المخزن."""
from .base import Agent


class SkillSynthesizerAgent(Agent):
    name = "skill_synthesizer_agent"
    risk = "MEDIUM"

    def __init__(self, skills=None, **kw):
        super().__init__(**kw)
        self.skills = skills

    def run(self, task, payload=None):
        payload = payload or {}
        if self.skills is None:
            return self.proof(task, False, {"error": "no_synthesizer"})
        name, code, tests = payload.get("name"), payload.get("code"), payload.get("tests", "")
        if not (name and code):
            return self.proof(task, False, {"error": "name_and_code_required"})
        try:
            res = self.skills.synth(name, code, tests=tests, description=task)
        except Exception as e:  # noqa: BLE001
            return self.proof(task, False, {"error": type(e).__name__, "detail": str(e)[:200]})
        return self.proof(task, True, {"skill": name, "result": str(res)[:200]})
