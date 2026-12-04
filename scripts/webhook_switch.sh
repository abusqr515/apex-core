#!/bin/bash
# usage: webhook_switch.sh gateway|bell   (الأسرار من ملفات خاصة، بلا طباعة)
set -u
cd /downloads
TK=$(cat /home/sandbox/.vault/technolobia-bell-bot-token-f0f000/password)
if [ "$1" = "gateway" ]; then URL=https://apex-gateway.2ldolar7.workers.dev/tg; SEC=$(cat .private/apex-gw-whsec); else URL=https://technolobia-bell.2ldolar7.workers.dev/tg; SEC=$(cat .private/bell-webhook-secret); fi
curl -s -m 20 "https://api.telegram.org/bot$TK/setWebhook" --data-urlencode "url=$URL" --data-urlencode "secret_token=$SEC" --data-urlencode 'allowed_updates=["message","edited_message","callback_query"]' | python3 -c 'import sys,json;d=json.load(sys.stdin);print("set",d.get("ok"),d.get("description"))'
curl -s -m 20 "https://api.telegram.org/bot$TK/getWebhookInfo" | python3 -c 'import sys,json;d=json.load(sys.stdin)["result"];print({k:d.get(k) for k in ("url","pending_update_count","last_error_message")})'
