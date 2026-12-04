"""الوضع المحلي (DRY_RUN): SQLite WAL بسلسلة hash، بنفس واجهة Postgres عشان الاختبارات تشتغل بلا شبكة."""
import hashlib
import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
  detail TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_state (
  task_id TEXT PRIMARY KEY, status TEXT NOT NULL, payload TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS learned_skills (
  name TEXT PRIMARY KEY, code TEXT NOT NULL, tests TEXT NOT NULL,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS episodic_lessons (
  id INTEGER PRIMARY KEY AUTOINCREMENT, lesson TEXT NOT NULL, context TEXT NOT NULL,
  created_at INTEGER NOT NULL
);
"""
GENESIS = "0" * 64


class SqliteStore:
    def __init__(self, path=":memory:"):
        self.path = str(path)
        if self.path != ":memory:" and os.path.dirname(self.path):
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        self._mu = threading.RLock()
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def _last_hash(self):
        row = self.conn.execute("SELECT hash FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
        return row[0] if row else GENESIS

    def append_audit(self, actor, action, detail):
        prev = self._last_hash()
        ts = int(time.time())
        body = json.dumps({"ts": ts, "actor": actor, "action": action, "detail": detail},
                          ensure_ascii=False, sort_keys=True)
        h = hashlib.sha256((prev + body).encode("utf-8")).hexdigest()
        cur = self.conn.execute(
            "INSERT INTO audit_events (ts, actor, action, detail, prev_hash, hash) VALUES (?,?,?,?,?,?)",
            (ts, actor, action, json.dumps(detail, ensure_ascii=False), prev, h))
        self.conn.commit()
        return cur.lastrowid

    def tail_audit(self, limit=50):
        rows = self.conn.execute("SELECT ts, actor, action, detail FROM audit_events ORDER BY id DESC LIMIT ?",
                                 (int(limit),)).fetchall()
        return [{"ts": r[0], "actor": r[1], "action": r[2], "detail": r[3]} for r in rows]

    def audit_count(self):
        return self.conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]

    def verify_audit(self):
        prev, n = GENESIS, 0
        for rid, ts, actor, action, detail, prev_hash, h in self.conn.execute(
                "SELECT id, ts, actor, action, detail, prev_hash, hash FROM audit_events ORDER BY id"):
            n += 1
            if prev_hash != prev:
                return False, n, rid
            body = json.dumps({"ts": ts, "actor": actor, "action": action,
                               "detail": json.loads(detail)}, ensure_ascii=False, sort_keys=True)
            if hashlib.sha256((prev + body).encode("utf-8")).hexdigest() != h:
                return False, n, rid
            prev = h
        return True, n, None

    def set_task(self, task_id, status, payload):
        self.conn.execute(
            "INSERT INTO task_state (task_id, status, payload, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(task_id) DO UPDATE SET status=excluded.status, payload=excluded.payload, updated_at=excluded.updated_at",
            (task_id, status, json.dumps(payload, ensure_ascii=False), int(time.time())))
        self.conn.commit()

    def get_task(self, task_id):
        row = self.conn.execute("SELECT status, payload FROM task_state WHERE task_id=?", (task_id,)).fetchone()
        return {"status": row[0], "payload": json.loads(row[1])} if row else None

    def save_skill(self, name, code, tests=""):
        self.conn.execute(
            "INSERT INTO learned_skills (name, code, tests, created_at) VALUES (?,?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET code=excluded.code, tests=excluded.tests",
            (name, code, tests, int(time.time())))
        self.conn.commit()

    def list_skills(self):
        return [{"name": r[0], "created_at": r[1]} for r in
                self.conn.execute("SELECT name, created_at FROM learned_skills ORDER BY name")]

    def get_skill(self, name):
        row = self.conn.execute("SELECT code, tests FROM learned_skills WHERE name=?", (name,)).fetchone()
        return {"code": row[0], "tests": row[1]} if row else None

    def add_lesson(self, lesson, context=""):
        cur = self.conn.execute(
            "INSERT INTO episodic_lessons (lesson, context, created_at) VALUES (?,?,?)",
            (lesson, json.dumps(context, ensure_ascii=False), int(time.time())))
        self.conn.commit()
        return cur.lastrowid

    def list_lessons(self, limit=20):
        return [{"lesson": r[0], "context": json.loads(r[1])} for r in
                self.conn.execute("SELECT lesson, context FROM episodic_lessons ORDER BY id DESC LIMIT ?", (limit,))]

    def health(self):
        try:
            self.conn.execute("SELECT 1").fetchone()
            return {"ok": True, "backend": "sqlite", "audit_rows": self.audit_count()}
        except sqlite3.Error as e:
            return {"ok": False, "backend": "sqlite", "error": str(e)}


def _locked(fn):
    def wrap(self, *a, **k):
        with self._mu:
            return fn(self, *a, **k)
    wrap.__name__ = fn.__name__
    return wrap


for _n in ("append_audit", "audit_count", "verify_audit", "set_task", "get_task", "save_skill",
           "list_skills", "get_skill", "add_lesson", "list_lessons", "health"):
    setattr(SqliteStore, _n, _locked(getattr(SqliteStore, _n)))
