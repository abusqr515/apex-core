"""browser_ops_agent: متصفح Playwright حقيقي — نص الصفحة أو لقطة، مع زمن مقاس."""
import json
import urllib.parse
import urllib.request


class BrowserOpsAgent:
    name = "browser_ops_agent"
    risk = "LOW"

    def __init__(self, base_url="", http_get=None, timeout=30, github=None):
        self.base = (base_url or "").rstrip("/")
        self.github = github  # dict: repo, token, ref (أو None)
        self.timeout = timeout
        self._get = http_get or self._default_get

    def _default_get(self, url, timeout):
        import time
        t0 = time.time()
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return r.status, r.read(4000), int((time.time() - t0) * 1000)
        except Exception as e:  # noqa: BLE001
            return 0, str(e).encode(), int((time.time() - t0) * 1000)

    def proof(self, task, ok, evidence, **extra):
        out = {"ok": bool(ok), "agent": self.name, "task": task, "risk": self.risk, "evidence": evidence}
        out.update(extra)
        return out

    def run(self, task, payload=None):
        payload = payload or {}
        target = payload.get("url")
        if not target:
            return self.proof(task, False, {"error": "no_url", "note": "المتصفح محتاج رابط"})
        mode = payload.get("mode", "text")
        if not self.base:
            # Render 512MB: مفيش Chromium محلي. الحمل بيتحوّل لـGitHub Actions (غير متزامن).
            if not self.github:
                return self.proof(task, False, {"error": "no_browser_backend",
                                                "note": "لا PLAYWRIGHT_URL ولا GitHub Actions متوصل"}, url=target)
            from .actions_dispatch import dispatch
            r = dispatch(self.github["repo"], self.github["token"], "playwright.yml",
                         self.github.get("ref", "main"), {"url": target, "mode": mode},
                         post=self.github.get("post"))
            return self.proof(task, r["ok"], {"status": r["status"], "ms": r["ms"], "engine": "github_actions",
                                              "async": True}, url=target)
        url = "%s/%s?url=%s" % (self.base, "shot" if mode == "shot" else "text",
                                urllib.parse.quote(target, safe=""))
        status, body, ms = self._get(url, self.timeout)
        if mode == "shot":
            return self.proof(task, status == 200, {"status": status, "ms": ms, "bytes": len(body or b"")},
                              url=target)
        try:
            data = json.loads((body or b"{}").decode("utf-8", "replace"))
        except ValueError:
            data = {}
        return self.proof(task, status == 200 and data.get("ok", False),
                          {"status": status, "ms": ms, "page_ms": data.get("ms"),
                           "text": (data.get("text") or "")[:300]}, url=target)
