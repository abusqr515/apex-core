"""personal_memory_agent: يحفظ تفضيلات المالك ومشاريعه وقراراته ويسترجعها قبل أي رد (Supabase أو SQLite)."""
import time

from ..execution.cache import cosine, embed_text
from .base import Agent

KINDS = ("preference", "project", "style", "decision", "fact")
INDEX_KEY = "mem:index"


class PersonalMemoryAgent(Agent):
    name = "personal_memory_agent"
    risk = "LOW"

    def _index(self):
        row = self.store.get_task(INDEX_KEY) if self.store else None
        return list((row or {}).get("payload", {}).get("keys", []))

    def remember(self, kind, key, value):
        if kind not in KINDS:
            return {"ok": False, "error": "kind_not_allowed"}
        if self.store is None:
            return {"ok": False, "error": "no_store"}
        mkey = "mem:%s:%s" % (kind, key)
        self.store.set_task(mkey, "memory", {"kind": kind, "key": key, "value": value, "at": int(time.time())})
        keys = self._index()
        if mkey not in keys:
            keys.append(mkey)
            self.store.set_task(INDEX_KEY, "memory_index", {"keys": keys[-200:]})
        return {"ok": True, "key": mkey}

    def recall(self, query, limit=5, min_score=0.15):
        if self.store is None:
            return []
        qv = embed_text(query)
        scored = []
        for mkey in self._index():
            row = self.store.get_task(mkey)
            item = (row or {}).get("payload")
            if not item:
                continue
            text = "%s %s" % (item.get("key", ""), item.get("value", ""))
            score = cosine(qv, embed_text(text))
            if score >= min_score:
                scored.append((score, item))
        scored.sort(key=lambda x: -x[0])
        return [dict(i, score=round(s, 3)) for s, i in scored[:limit]]

    def build_context(self, prompt, limit=3):
        hits = self.recall(prompt, limit=limit)
        if not hits:
            return prompt
        lines = ["- %s: %s" % (h["key"], h["value"]) for h in hits]
        return "معلومات محفوظة عن المالك (استعملها لو مفيدة):\n" + "\n".join(lines) + "\n\nالطلب: " + prompt

    def run(self, task, payload=None):
        payload = payload or {}
        if payload.get("remember"):
            r = payload["remember"]
            res = self.remember(r.get("kind"), r.get("key"), r.get("value"))
            return self.proof(task, res["ok"], res)
        hits = self.recall(task)
        return self.proof(task, True, {"hits": len(hits), "items": [{"key": h["key"], "score": h["score"]} for h in hits]})
