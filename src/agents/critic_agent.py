"""adversarial_critic_agent: خصم على المخرجات — بيرفض TODO، الادعاء بلا دليل، والأسرار المكشوفة."""
import re

from .base import Agent

SECRET_PAT = re.compile(r"(sk-[A-Za-z0-9_-]{12,}|bot\d{6,}:[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{20,})")
CLAIM_PAT = re.compile(r"(تم|خلص|اتنفذ|نجح)")


class AdversarialCriticAgent(Agent):
    name = "adversarial_critic_agent"
    risk = "LOW"

    def review(self, text, proofs=None):
        issues = []
        t = str(text or "")
        for marker in ("TODO", "FIXME", "XXX"):
            if marker in t:
                issues.append({"kind": "placeholder", "detail": marker})
        if SECRET_PAT.search(t):
            issues.append({"kind": "secret_leak", "detail": "مفتاح ظاهر في النص"})
        if CLAIM_PAT.search(t) and not (proofs or re.search(r"\d", t)):
            issues.append({"kind": "claim_without_evidence", "detail": "ادعاء تنفيذ بلا رقم أو دليل"})
        if proofs is not None:
            for p in proofs:
                if p and p.get("ok") and not p.get("evidence"):
                    issues.append({"kind": "proof_without_evidence", "agent": p.get("agent")})
        return {"ok": not issues, "issues": issues, "checked": len(proofs or [])}

    def review_cross(self, text, proofs=None, high_importance=False, task=""):
        """مراجعة حتمية أولًا، وللمهام عالية الأهمية صوت ثانٍ من مزود مختلف عن اللي نفّذ."""
        res = self.review(text, proofs)
        if high_importance and not proofs:
            res["issues"].append({"kind": "missing_execution_proof", "detail": "مهمة عالية الأهمية بلا ExecutionProof"})
            res["ok"] = False
        cross = None
        if high_importance and self.router is not None and hasattr(self.router, "cross_review"):
            executors = [p.get("provider") for p in (proofs or []) if p and p.get("provider")]
            executor = executors[0] if executors else None
            cross = self.router.cross_review(text, executor, task=task)
            if cross.get("ok") and cross.get("verdict") == "FAIL":
                res["issues"].append({"kind": "cross_model_fail", "reviewer": cross.get("reviewer"),
                                      "detail": cross.get("reason")})
                res["ok"] = False
            elif not cross.get("ok"):
                res["issues"].append({"kind": "cross_review_unavailable", "detail": str(cross.get("error"))})
                res["ok"] = False
        res["cross"] = cross
        return res

    def run(self, task, payload=None):
        payload = payload or {}
        text = payload.get("text") or task
        high = payload.get("risk") in ("HIGH", "CRITICAL") or bool(payload.get("cross"))
        res = self.review_cross(text, payload.get("proofs"), high_importance=high, task=task) if high \
            else self.review(text, payload.get("proofs"))
        ev = {"issues": res["issues"], "checked": res["checked"]}
        if res.get("cross"):
            ev["cross"] = {k: res["cross"].get(k) for k in ("verdict", "reviewer", "executor", "model")}
        return self.proof(task, res["ok"], ev)
