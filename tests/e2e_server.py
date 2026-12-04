"""اختبار حي على الخادم الحقيقي: توقيع، رفض، replay، ضغط، وقياس ذاكرة. بيطبع JSON."""
import json, os, subprocess, sys, time, urllib.request, urllib.error, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.gateway import hmac_auth
PORT = 18080; SEC = "sec"
env = dict(os.environ, DRY_RUN="1", SQLITE_PATH=os.path.join("/tmp", "e2e.sqlite3"), INTERNAL_HMAC_SECRET=SEC, PORT=str(PORT))
if os.path.exists(env["SQLITE_PATH"]): os.remove(env["SQLITE_PATH"])
cmd = ["bash", "-c", "ulimit -v 786432; exec python3 -m src.main"]  # سقف ذاكرة افتراضية 768MB (رقم تقريبي لقيد 512MB RSS)
p = subprocess.Popen(cmd, env=env, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
def rss():
    for l in open("/proc/%d/status" % p.pid):
        if l.startswith(("VmRSS", "VmHWM")): pass
    out = {}
    for l in open("/proc/%d/status" % p.pid):
        if l.startswith("VmRSS:"): out["rss"] = int(l.split()[1]) / 1024
        if l.startswith("VmHWM:"): out["peak"] = int(l.split()[1]) / 1024
    return out
def call(path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path), data=data, headers=headers or {}, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, {}
for _ in range(50):
    try: call("/healthz"); break
    except Exception: time.sleep(0.2)
res = {}
res["rss_idle_mb"] = rss().get("rss")
res["healthz"] = call("/healthz")[0]
b = json.dumps({"text": "اشرح حالة النظام"}).encode()
res["unsigned"] = call("/api/v1/execute", {"text": "x"})[0]
h = hmac_auth.sign(b, SEC)
req = lambda hh, bb: call("/api/v1/execute", json.loads(bb), hh)
res["signed"] = req(h, b)[0]
res["replay"] = req(h, b)[0]
res["wrong_secret"] = req(hmac_auth.sign(b, "bad"), b)[0]
res["stale"] = req(hmac_auth.sign(b, SEC, ts=int(time.time()) - 4000), b)[0]
t0 = time.time(); okc = 0; codes = {}
def one(i):
    global okc
    bb = json.dumps({"text": "مهمة رقم %d عن موضوع %s" % (i, "x" * (i % 7))}).encode()
    try: s, _ = req(hmac_auth.sign(bb, SEC), bb)
    except Exception as e: s = type(e).__name__
    codes[s] = codes.get(s, 0) + 1
    if s == 200: okc += 1
ths = [threading.Thread(target=one, args=(i,)) for i in range(60)]
[t.start() for t in ths]; [t.join() for t in ths]
res["load_60_ok"] = okc; res["codes"] = codes; res["load_s"] = round(time.time() - t0, 2)
m = rss(); res["rss_after_load_mb"] = round(m["rss"], 1); res["rss_peak_mb"] = round(m["peak"], 1)
res["stats"] = call("/stats")[0]
p.terminate(); p.wait(timeout=10)
res["stderr_tail"] = (p.stderr.read().decode()[-1500:] if p.stderr else ""); res["limit_512mb_ok"] = res["rss_peak_mb"] < 512
print(json.dumps(res, ensure_ascii=False))
