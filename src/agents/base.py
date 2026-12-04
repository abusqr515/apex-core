"""عقد التنفيذ الموحد: كل وكيل لازم يرجع دليل، ومفيش ادعاء نجاح بلا دليل."""
import time


class Agent:
    name = "base"
    risk = "LOW"

    def __init__(self, router=None, store=None, http=None):
        self.router = router
        self.store = store
        self.http = http

    def proof(self, task, ok, evidence, **extra):
        out = {"ok": bool(ok), "agent": self.name, "task": task, "risk": self.risk,
               "evidence": evidence, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        out.update(extra)
        return out

    def run(self, task, payload=None):
        raise NotImplementedError("واجهة مجردة: كل وكيل بينفذها")  # audit-ok: واجهة مجردة
