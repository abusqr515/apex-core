"""Qdrant للذاكرة المتجهية: مجموعتين project_knowledge (المعرفة الدلالية) وepisodic_lessons (الدروس العرضية)."""
import json
import urllib.error
import urllib.request

DIM = 256


def _req(method, url, body=None, headers=None, timeout=20):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=dict({"content-type": "application/json"}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8") or "{}"
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode("utf-8", "replace")[:200]}
    except Exception as e:  # noqa: BLE001
        return 0, {"error": type(e).__name__}


class QdrantStore:
    COLLECTIONS = ("project_knowledge", "episodic_lessons")

    def __init__(self, url, api_key="", dim=DIM, timeout=20):
        self.url = url.rstrip("/")
        self.key = api_key
        self.dim = dim
        self.timeout = timeout

    def _h(self):
        return {"api-key": self.key} if self.key else {}

    def ensure_collections(self):
        out = {}
        for name in self.COLLECTIONS:
            status, data = _req("PUT", "%s/collections/%s" % (self.url, name),
                                {"vectors": {"size": self.dim, "distance": "Cosine"}}, self._h(), self.timeout)
            out[name] = status in (200, 201) or "already exists" in str(data).lower()
        return out

    def upsert(self, collection, point_id, vector, payload=None):
        body = {"points": [{"id": point_id, "vector": list(vector), "payload": payload or {}}]}
        status, data = _req("PUT", "%s/collections/%s/points?wait=true" % (self.url, collection),
                            body, self._h(), self.timeout)
        return {"ok": status in (200, 201), "status": status, "data": data}

    def search(self, collection, vector, limit=5, score_threshold=None):
        body = {"vector": list(vector), "limit": int(limit), "with_payload": True}
        if score_threshold is not None:
            body["score_threshold"] = float(score_threshold)
        status, data = _req("POST", "%s/collections/%s/points/search" % (self.url, collection),
                            body, self._h(), self.timeout)
        if status != 200:
            return []
        return [{"id": r.get("id"), "score": r.get("score"), "payload": r.get("payload")}
                for r in (data.get("result") or [])]

    def health(self):
        if not self.url:
            return {"ok": True, "off": True, "note": "Qdrant مش مفعّل: الدلالة بالكاش داخل العملية"}
        status, data = _req("GET", "%s/collections" % self.url, None, self._h(), self.timeout, )
        names = [c.get("name") for c in (data.get("result", {}).get("collections") or [])] if status == 200 else []
        return {"ok": status == 200, "collections": names,
                "has_project_knowledge": "project_knowledge" in names,
                "has_episodic_lessons": "episodic_lessons" in names}
