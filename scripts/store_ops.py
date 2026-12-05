"""بديل n8n: مهام المتجر المؤتمتة بتتنفذ هنا على GitHub Actions. حاليًا: تسجيل المهمة فقط، من غير أي إجراء خارجي."""
import json
import os

task = os.environ.get("APEX_TASK", "")
payload = json.loads(os.environ.get("APEX_PAYLOAD") or "{}")
os.makedirs("out", exist_ok=True)
json.dump({"ok": True, "task": task, "payload_keys": sorted(payload), "recorded_only": True, "note": "تسجيل فقط: لا إجراء خارجي متوصل"},
          open("out/result.json", "w"), ensure_ascii=False)
print("store_ops recorded:", task)
