"""orchestrator_agent: يخطط DAG ديناميكي، ويعيد التخطيط عند تعثر عقدة."""
from .base import Agent

PLAN_RULES = [
    (("انشر", "نشر", "ارفع"), "engineering_agent", "HIGH"),
    (("صفحة", "موقع", "افحص", "اختبر"), "browser_ops_agent", "LOW"),
    (("متجر", "طلب", "مخزون", "منتج"), "store_ops_agent", "MEDIUM"),
    (("سوق", "منافس", "بحث", "تحليل"), "growth_intel_agent", "LOW"),
    (("قارن", "مقارنة", "ابحث"), "research_analyst_agent", "LOW"),
    (("صوت", "فرّغ", "فرغ", "صورة"), "voice_multimodal_agent", "LOW"),
    (("تفضيل", "اتذكر", "افتكر", "احفظ"), "personal_memory_agent", "LOW"),
    (("مهارة", "كرر", "متكرر"), "skill_synthesizer_agent", "MEDIUM"),
]


class OrchestratorAgent(Agent):
    name = "orchestrator_agent"
    risk = "LOW"

    def plan(self, goal):
        """يطلع خطوات DAG: تحليل → تنفيذ حسب الكلمات → نقد خصم في الآخر."""
        steps = [("growth_intel_agent", "حلل الهدف: %s" % goal, [], "LOW")]
        picked = []
        for keys, agent, risk in PLAN_RULES:
            if any(k in goal for k in keys):
                picked.append((agent, "نفّذ: %s" % goal, ["1"], risk))
        if not picked:
            picked.append(("engineering_agent", "نفّذ: %s" % goal, ["1"], "MEDIUM"))
        for i, item in enumerate(picked):
            steps.append(item)
        deps = ["1"] + ["%d" % (i + 2) for i in range(len(picked))]
        steps.append(("adversarial_critic_agent", "راجع مخرجات الخطة: %s" % goal, deps, "LOW"))
        return steps

    def replan(self, node, proof):
        """عند فشل عقدة: عقدة بديلة على وكيل مختلف + مراجعة."""
        alt = "engineering_agent" if node.agent != "engineering_agent" else "browser_ops_agent"
        from ..execution.dag import Node
        return [Node("replan", alt, "محاولة بديلة: %s" % node.task, node.depends_on, node.risk)]

    def run(self, task, payload=None):
        steps = self.plan(task)
        return self.proof(task, True, {"steps": len(steps), "agents": sorted({s[0] for s in steps})},
                          plan=[{"agent": a, "task": t, "deps": d, "risk": r} for a, t, d, r in steps])
