#!/bin/bash
# نشر بوابة APEX. أسرار من ملفات خاصة فقط، بلا طباعة. يستبدل الـbindings كلها (D-TOOLS-029)، فكلها هنا.
set -u
cd /downloads
CF="$(cat /home/sandbox/.vault/cloudflare-api-mcp-deploy-c34ba9/password)"; ACC=2a07167215e8db6a37b19e52e01aa04b
CORE_URL_VAL="${CORE_URL_VAL:-https://apex-core.invalid}"
META=$(CORE_URL_VAL="$CORE_URL_VAL" OWNER_ID="$OWNER_ID" python3 - <<'PY'
import json, os
def sec(n, f): return {"type": "secret_text", "name": n, "text": open(f).read().strip()}
def val(n, v): return {"type": "secret_text", "name": n, "text": v}
print(json.dumps({"main_module": "worker.js", "compatibility_date": "2026-11-01", "observability": {"enabled": True},
 "bindings": [{"type": "service", "name": "STATE", "service": "apex-state"}, {"type": "service", "name": "BELL", "service": "technolobia-bell"},
  sec("APEX_KEY", ".private/apex-state-key"), sec("INTERNAL_HMAC_SECRET", ".private/apex-gw-hmac"), sec("TG_WEBHOOK_SECRET", ".private/apex-gw-whsec"),
  sec("TG_TOKEN", "/home/sandbox/.vault/technolobia-bell-bot-token-f0f000/password"), sec("BELL_SECRET", ".private/bell-webhook-secret"),
  val("OWNER_USER_ID", os.environ["OWNER_ID"]), val("ALERT_CHAT_ID", os.environ["OWNER_ID"]),
  {"type": "plain_text", "name": "CORE_URL", "text": os.environ["CORE_URL_VAL"]}]}))
PY
)
curl -s -X PUT "https://api.cloudflare.com/client/v4/accounts/$ACC/workers/scripts/apex-gateway" -H "Authorization: Bearer $CF" -F "metadata=$META;type=application/json" -F "worker.js=@apex-hybrid/cloudflare-worker/worker.js;type=application/javascript+module" | python3 -c 'import sys,json;d=json.load(sys.stdin);print({"success":d.get("success"),"errors":d.get("errors")})'
