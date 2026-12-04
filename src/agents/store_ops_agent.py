"""store_ops_agent: تشغيل أتمتة n8n عبر Webhook، ورد بالحالة والزمن."""
import json
import time
import urllib.request


class StoreOpsAgent:
    name = "store_ops_agent"
    risk = "MEDIUM"

    def __init__(self, n8n_url="", webhook_path="/webhook/apex", http_post=None, timeout=30, github=None):
        self.github = github
        self.n8n = (n8n_url or "").rstrip("/")
        self.path = webhook_path
        self.timeout = timeout
        self._post = http_post or self._default_post

    def _default_post(self, url, payload, timeout):
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     headers={"content-type": "application/json"})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read(500).decode("utf-8", "replace"), int((time.time() - t0) * 1000)
        except Exception as e:  # noqa: BLE001
            return 0, type(e).__name__, int((time.time() - t0) * 1000)

    def run(self, task, payload=None):
        payload = payload or {}
        body = {"task": task, "payload": payload, "source": "apex-core"}
        if not self.n8n:
            # n8n الثقيل مش على Render. البديل: workflow في GitHub Actions بيستدعي نفس الـwebhooks/APIs.
            if not self.github:
                return {"ok": False, "agent": self.name, "task": task, "risk": self.risk,
                        "evidence": {"error": "no_automation_backend", "engine": "none"}}
            from .actions_dispatch import dispatch
            r = dispatch(self.github["repo"], self.github["token"], "store_ops.yml",
                         self.github.get("ref", "main"), {"task": task, "payload": json.dumps(payload)[:400]},
                         post=self.github.get("post"))
            return {"ok": r["ok"], "agent": self.name, "task": task, "risk": self.risk,
                    "evidence": {"status": r["status"], "ms": r["ms"], "engine": "github_actions", "async": True}}
        status, text, ms = self._post(self.n8n + self.path, body, self.timeout)
        ok = status in (200, 201, 204)
        return {"ok": ok, "agent": self.name, "task": task, "risk": self.risk,
                "evidence": {"status": status, "ms": ms, "reply": (text or "")[:200], "engine": "n8n"}}
