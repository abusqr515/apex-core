"""إطلاق GitHub Actions (workflow_dispatch) للأحمال الثقيلة: Playwright وأتمتة المتجر.
مش مختبر حيًا: محتاج GITHUB_TOKEN وGITHUB_REPO حقيقيين. الاختبارات بتستخدم مرسل وهمي."""
import json
import time
import urllib.error
import urllib.request


def dispatch(repo, token, workflow, ref, inputs, post=None, timeout=20):
    url = "https://api.github.com/repos/%s/actions/workflows/%s/dispatches" % (repo, workflow)
    body = json.dumps({"ref": ref, "inputs": {k: str(v)[:500] for k, v in (inputs or {}).items()}}).encode("utf-8")
    t0 = time.time()
    if post:
        status = post(url, body)
    else:
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "authorization": "Bearer " + token, "accept": "application/vnd.github+json",
            "x-github-api-version": "2022-11-28", "content-type": "application/json",
            "user-agent": "apex-core"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status = r.status
        except urllib.error.HTTPError as e:
            status = e.code
        except Exception:  # noqa: BLE001
            status = 0
    return {"status": status, "ok": status == 204, "ms": int((time.time() - t0) * 1000)}
