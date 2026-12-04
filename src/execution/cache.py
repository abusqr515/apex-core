"""Semantic Cache: إجابة متشابهة لسؤال متشابه من غير ما ندفع توكنات تاني.

التضمين محلي (ثلاثيات حروف + هاشنج) مش تضمين دلالي حقيقي: بيمسك الصياغات المتقاربة حرفيًا
ومش بيمسك إعادة الصياغة الكاملة. الحد الافتراضي 0.86."""
import hashlib
import math
import re
import time

DIM = 256


def embed_text(text, dim=DIM):
    """تضمين محلي بلا أي API: هاشنج لثلاثيات الحروف ثم تطبيع L2."""
    s = re.sub(r"\s+", " ", str(text or "").strip().lower())
    vec = [0.0] * dim
    if not s:
        return vec
    padded = "  " + s + "  "
    for i in range(len(padded) - 2):
        tri = padded[i:i + 3]
        h = int(hashlib.md5(tri.encode("utf-8")).hexdigest()[:8], 16)
        vec[h % dim] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b))


class SemanticCache:
    def __init__(self, embed=None, threshold=0.86, ttl_seconds=3600, max_entries=500, clock=None):
        self.embed = embed or embed_text
        self.threshold = float(threshold)
        self.ttl = int(ttl_seconds)
        self.max_entries = int(max_entries)
        self._clock = clock or time.time
        self._items = []
        self.hits = 0
        self.misses = 0
        self.evictions = 0

    def put(self, query, answer, meta=None):
        now = self._clock()
        self._items = [it for it in self._items if it["exp"] > now]
        self._items.append({"q": str(query), "vec": self.embed(query), "a": answer,
                            "meta": meta or {}, "exp": now + self.ttl, "hits": 0})
        while len(self._items) > self.max_entries:
            self._items.pop(0)
            self.evictions += 1
        return True

    def get(self, query):
        now = self._clock()
        self._items = [it for it in self._items if it["exp"] > now]
        qv = self.embed(query)
        best, best_score = None, 0.0
        for it in self._items:
            score = cosine(qv, it["vec"])
            if score > best_score:
                best, best_score = it, score
        if best is not None and best_score >= self.threshold:
            best["hits"] += 1
            self.hits += 1
            return {"answer": best["a"], "score": round(best_score, 4), "meta": best["meta"]}
        self.misses += 1
        return None

    def stats(self):
        total = self.hits + self.misses
        return {"entries": len(self._items), "hits": self.hits, "misses": self.misses,
                "hit_rate": round(self.hits / total, 3) if total else 0.0,
                "evictions": self.evictions, "threshold": self.threshold}
