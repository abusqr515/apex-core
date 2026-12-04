"""الذاكرة الدائمة: Supabase Postgres.

ثلاث طبقات بالترتيب:
1) لو `psycopg` متاح و`DATABASE_URL` موجود → اتصال Postgres مباشر (Pooler على 6543) مع إعادة محاولة.
2) لو `SUPABASE_URL` + `SUPABASE_SERVICE_KEY` موجودين → REST API بتاع Supabase (بيشتغل على IPv4 بلا مشاكل).
3) غير كده → SQLite محلي (DRY_RUN) عشان الاختبارات والبيئة المحلية.

سجل التدقيق append-only من ناحية العميل (سلسلة hash)، والـTrigger في `scripts/supabase_schema.sql`
بيمنع التعديل والحذف على مستوى قاعدة البيانات نفسها.
"""
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request

GENESIS = "0" * 64


def _post_json(url, headers, body, timeout=20, retries=3):
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                         headers=dict(headers, **{"content-type": "application/json"}))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8") or "[]"
                return r.status, json.loads(raw)
        except urllib.error.HTTPError as e:
            body_txt = e.read().decode("utf-8", "replace")[:200]
            last = (e.code, body_txt)
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(min(2 ** attempt, 8))
                continue
            return e.code, {"error": body_txt}
        except Exception as e:  # noqa: BLE001
            last = (0, type(e).__name__)
            time.sleep(min(2 ** attempt, 8))
    return last or (0, "unknown")


def _get_json(url, headers, timeout=20, retries=3):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "[]")
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(min(2 ** attempt, 8))
                continue
            return e.code, {"error": e.read().decode("utf-8", "replace")[:200]}
        except Exception as e:  # noqa: BLE001
            time.sleep(min(2 ** attempt, 8))
    return 0, {"error": "unreachable"}


class SupabaseRestStore:
    """واجهة موحدة فوق REST بتاع Supabase. الأسماء نفس أسماء الجداول في scripts/supabase_schema.sql."""

    def __init__(self, url, key, timeout=20):
        self.url = url.rstrip("/")
        self.key = key
        self.timeout = timeout
        self.backend = "supabase-rest"

    def _headers(self, extra=None):
        h = {"apikey": self.key, "authorization": "Bearer " + self.key, "accept": "application/json"}
        if extra:
            h.update(extra)
        return h

    def _table(self, name, query=""):
        return "%s/rest/v1/%s%s" % (self.url, name, query)

    # ===== سجل التدقيق =====
    def _last_hash(self):
        status, data = _get_json(self._table("audit_events", "?select=hash&order=id.desc&limit=1"),
                                 self._headers(), self.timeout)
        if status == 200 and isinstance(data, list) and data:
            return data[0].get("hash") or GENESIS
        return GENESIS

    def append_audit(self, actor, action, detail):
        prev = self._last_hash()
        ts = int(time.time())
        body = json.dumps({"ts": ts, "actor": actor, "action": action, "detail": detail},
                          ensure_ascii=False, sort_keys=True)
        h = hashlib.sha256((prev + body).encode("utf-8")).hexdigest()
        row = {"ts": ts, "actor": actor, "action": action, "detail": detail,
               "prev_hash": prev, "hash": h}
        status, data = _post_json(self._table("audit_events"), self._headers({"prefer": "return=representation"}),
                                  [row], self.timeout)
        if status not in (200, 201):
            raise RuntimeError("audit insert failed: %s %s" % (status, data))
        return h

    def tail_audit(self, limit=50):
        status, data = _get_json(self._table("audit_events", "?select=ts,actor,action,detail&order=id.desc&limit=%d" % int(limit)),
                                 self._headers(), self.timeout)
        return data if status == 200 and isinstance(data, list) else []

    def audit_count(self):
        status, data = _get_json(self._table("audit_events", "?select=id"), self._headers(), self.timeout)
        return len(data) if status == 200 and isinstance(data, list) else 0

    def verify_audit(self):
        status, data = _get_json(self._table("audit_events", "?select=*&order=id"), self._headers(), self.timeout)
        if status != 200 or not isinstance(data, list):
            return False, 0, None
        prev, n = GENESIS, 0
        for row in data:
            n += 1
            if row.get("prev_hash") != prev:
                return False, n, row.get("id")
            body = json.dumps({"ts": row.get("ts"), "actor": row.get("actor"), "action": row.get("action"),
                               "detail": row.get("detail")}, ensure_ascii=False, sort_keys=True)
            if hashlib.sha256((prev + body).encode("utf-8")).hexdigest() != row.get("hash"):
                return False, n, row.get("id")
            prev = row.get("hash")
        return True, n, None

    # ===== المهام =====
    def set_task(self, task_id, status, payload):
        row = {"task_id": task_id, "status": status, "payload": payload, "updated_at": int(time.time())}
        status_code, data = _post_json(self._table("task_state"), self._headers({"prefer": "resolution=merge-duplicates"}),
                                       [row], self.timeout)
        if status_code not in (200, 201):
            raise RuntimeError("task upsert failed: %s %s" % (status_code, data))
        return True

    def get_task(self, task_id):
        q = "?select=status,payload&task_id=eq.%s" % urllib.parse.quote(str(task_id))
        status, data = _get_json(self._table("task_state", q), self._headers(), self.timeout)
        if status == 200 and isinstance(data, list) and data:
            return {"status": data[0].get("status"), "payload": data[0].get("payload")}
        return None

    # ===== المهارات =====
    def save_skill(self, name, code, tests=""):
        row = {"name": name, "code": code, "tests": tests, "created_at": int(time.time())}
        status, data = _post_json(self._table("learned_skills"), self._headers({"prefer": "resolution=merge-duplicates"}),
                                  [row], self.timeout)
        if status not in (200, 201):
            raise RuntimeError("skill save failed: %s %s" % (status, data))
        return True

    def list_skills(self):
        status, data = _get_json(self._table("learned_skills", "?select=name,created_at&order=name"),
                                 self._headers(), self.timeout)
        return data if status == 200 and isinstance(data, list) else []

    def get_skill(self, name):
        q = "?select=code,tests&name=eq.%s" % urllib.parse.quote(str(name))
        status, data = _get_json(self._table("learned_skills", q), self._headers(), self.timeout)
        if status == 200 and isinstance(data, list) and data:
            return {"code": data[0].get("code"), "tests": data[0].get("tests")}
        return None

    # ===== الدروس العرضية =====
    def add_lesson(self, lesson, context=""):
        row = {"lesson": lesson, "context": context, "created_at": int(time.time())}
        status, data = _post_json(self._table("episodic_lessons"), self._headers({"prefer": "return=representation"}),
                                  [row], self.timeout)
        if status not in (200, 201):
            raise RuntimeError("lesson insert failed: %s %s" % (status, data))
        return True

    def list_lessons(self, limit=20):
        q = "?select=lesson,context&order=id.desc&limit=%d" % int(limit)
        status, data = _get_json(self._table("episodic_lessons", q), self._headers(), self.timeout)
        return data if status == 200 and isinstance(data, list) else []

    def health(self):
        status, _ = _get_json(self._table("audit_events", "?select=id&limit=1"), self._headers(), self.timeout, retries=1)
        return {"ok": status == 200, "backend": self.backend, "code": status}


class PostgresDirectStore:
    """اتصال Postgres مباشر لو psycopg متاح (Pooler على 6543)."""

    def __init__(self, dsn):
        import psycopg  # noqa: F401  (اختياري: بيتحمل بس لو متاح)
        self._psycopg = psycopg
        self.dsn = dsn
        self.backend = "postgres-direct"
        self._conn = None

    def _c(self):
        if self._conn is None or getattr(self._conn, "closed", False):
            self._conn = self._psycopg.connect(self.dsn, connect_timeout=15)
        return self._conn

    def append_audit(self, actor, action, detail):
        prev = self._last_hash()
        ts = int(time.time())
        body = json.dumps({"ts": ts, "actor": actor, "action": action, "detail": detail},
                          ensure_ascii=False, sort_keys=True)
        h = hashlib.sha256((prev + body).encode("utf-8")).hexdigest()
        with self._c() as c, c.cursor() as cur:
            cur.execute("INSERT INTO audit_events (ts, actor, action, detail, prev_hash, hash) "
                        "VALUES (%s,%s,%s,%s,%s,%s)", (ts, actor, action, json.dumps(detail, ensure_ascii=False), prev, h))
        return h

    def _last_hash(self):
        with self._c() as c, c.cursor() as cur:
            cur.execute("SELECT hash FROM audit_events ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
            return row[0] if row else GENESIS

    def audit_count(self):
        with self._c() as c, c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM audit_events")
            return int(cur.fetchone()[0])

    def set_task(self, task_id, status, payload):
        with self._c() as c, c.cursor() as cur:
            cur.execute("INSERT INTO task_state (task_id, status, payload, updated_at) VALUES (%s,%s,%s,%s) "
                        "ON CONFLICT (task_id) DO UPDATE SET status=EXCLUDED.status, payload=EXCLUDED.payload, "
                        "updated_at=EXCLUDED.updated_at",
                        (task_id, status, json.dumps(payload, ensure_ascii=False), int(time.time())))
        return True

    def get_task(self, task_id):
        with self._c() as c, c.cursor() as cur:
            cur.execute("SELECT status, payload FROM task_state WHERE task_id=%s", (task_id,))
            row = cur.fetchone()
            return {"status": row[0], "payload": row[1]} if row else None

    def save_skill(self, name, code, tests=""):
        with self._c() as c, c.cursor() as cur:
            cur.execute("INSERT INTO learned_skills (name, code, tests, created_at) VALUES (%s,%s,%s,%s) "
                        "ON CONFLICT (name) DO UPDATE SET code=EXCLUDED.code, tests=EXCLUDED.tests",
                        (name, code, tests, int(time.time())))
        return True

    def list_skills(self):
        with self._c() as c, c.cursor() as cur:
            cur.execute("SELECT name, created_at FROM learned_skills ORDER BY name")
            return [{"name": r[0], "created_at": r[1]} for r in cur.fetchall()]

    def add_lesson(self, lesson, context=""):
        with self._c() as c, c.cursor() as cur:
            cur.execute("INSERT INTO episodic_lessons (lesson, context, created_at) VALUES (%s,%s,%s)",
                        (lesson, json.dumps(context, ensure_ascii=False), int(time.time())))
        return True

    def list_lessons(self, limit=20):
        with self._c() as c, c.cursor() as cur:
            cur.execute("SELECT lesson, context FROM episodic_lessons ORDER BY id DESC LIMIT %s", (limit,))
            return [{"lesson": r[0], "context": r[1]} for r in cur.fetchall()]

    def health(self):
        try:
            with self._c() as c, c.cursor() as cur:
                cur.execute("SELECT 1")
            return {"ok": True, "backend": self.backend}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "backend": self.backend, "error": type(e).__name__}


def build_store(cfg, sqlite_fallback=None):
    """يختار الطبقة المتاحة بالترتيب: psycopg+DSN → Supabase REST → SQLite محلي."""
    if cfg.database_url:
        try:
            return PostgresDirectStore(cfg.database_url)
        except Exception:  # noqa: BLE001 - psycopg مش متاح؟ نكمل للـREST
            pass
    if cfg.supabase_url and cfg.supabase_key:
        return SupabaseRestStore(cfg.supabase_url, cfg.supabase_key)
    from .sqlite_store import SqliteStore
    return sqlite_fallback or SqliteStore(cfg.sqlite_path if cfg.sqlite_path != ":memory:" else ":memory:")
