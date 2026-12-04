// apex-state: حالة المساعد الدائمة على Durable Object (SQLite) — موافقات بـTTL، أقفال، طابور مهام، سجل، ونبضة alarm.
// كل الطلبات داخلية ومحمية بمفتاح مشترك في الهيدر x-apex-key (مش بيتطبع ومش في الكود).

const SCHEMA = [
  `CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)`,
  `CREATE TABLE IF NOT EXISTS approvals (id TEXT PRIMARY KEY, rec TEXT NOT NULL, created INTEGER NOT NULL, exp INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0)`,
  `CREATE TABLE IF NOT EXISTS locks (name TEXT PRIMARY KEY, token TEXT NOT NULL, exp INTEGER NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL, state TEXT NOT NULL, consumer TEXT, created INTEGER NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, rec TEXT NOT NULL)`,
];

function json(body, code = 200) {
  return new Response(JSON.stringify(body), { status: code, headers: { 'content-type': 'application/json; charset=utf-8' } });
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname === '/health') return json({ ok: true, at: new Date().toISOString() });
    if (env.APEX_KEY && req.headers.get('x-apex-key') !== env.APEX_KEY) return json({ ok: false, error: 'forbidden' }, 403);
    const id = env.APEX.idFromName('main');
    return env.APEX.get(id).fetch(req);
  },
};

export class Apex {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    const sql = state.storage.sql;
    for (const stmt of SCHEMA) sql.exec(stmt);
  }

  async fetch(req) {
    const url = new URL(req.url);
    const sql = this.state.storage.sql;
    const now = Date.now();
    let body = {};
    if (req.method === 'POST') {
      try { body = await req.json(); } catch (e) { body = {}; }
    }
    const route = url.pathname;

    if (route === '/approval/create') {
      const id = `${now}-${Math.random().toString(36).slice(2, 8)}`;
      const ttl = Number(body.ttl || 600);
      const rec = { id, kind: body.kind || 'task', payload: body.payload || {}, chat_id: body.chat_id ? String(body.chat_id) : null, created_at: Math.floor(now / 1000), edited: 0 };
      sql.exec('INSERT INTO approvals (id, rec, created, exp) VALUES (?,?,?,?)', id, JSON.stringify(rec), now, now + ttl * 1000);
      return json({ ok: true, id, ttl });
    }

    if (route === '/approval/get') {
      const id = url.searchParams.get('id') || body.id;
      const rows = [...sql.exec('SELECT rec, exp, used FROM approvals WHERE id=?', id)];
      if (!rows.length) return json({ ok: true, record: null, state: 'missing' });
      const r = rows[0];
      if (r.used) return json({ ok: true, record: JSON.parse(r.rec), state: 'used' });
      if (r.exp <= now) return json({ ok: true, record: null, state: 'expired' });
      return json({ ok: true, record: JSON.parse(r.rec), state: 'active', ttl_left: Math.round((r.exp - now) / 1000) });
    }

    if (route === '/approval/edit') {
      const id = body.id;
      const rows = [...sql.exec('SELECT rec, exp, used FROM approvals WHERE id=?', id)];
      if (!rows.length) return json({ ok: false, state: 'missing' });
      const r = rows[0];
      if (r.used) return json({ ok: false, state: 'used' });
      if (r.exp <= now) return json({ ok: false, state: 'expired' });
      const rec = JSON.parse(r.rec);
      rec.payload.text = String(body.text || '').slice(0, 2000);
      rec.edited = (rec.edited || 0) + 1;
      sql.exec('UPDATE approvals SET rec=? WHERE id=?', JSON.stringify(rec), id);
      return json({ ok: true, record: rec, ttl_left: Math.round((r.exp - now) / 1000) });
    }

    if (route === '/approval/consume') {
      const id = body.id;
      const decision = body.decision === 'yes' ? 'yes' : 'no';
      const rows = [...sql.exec('SELECT rec, exp, used FROM approvals WHERE id=?', id)];
      if (!rows.length) return json({ ok: false, state: 'expired' });
      const r = rows[0];
      if (r.used) return json({ ok: false, state: 'already_used' });
      if (r.exp <= now) return json({ ok: false, state: 'expired' });
      const changed = sql.exec('UPDATE approvals SET used=1 WHERE id=? AND used=0', id).rowsWritten;
      if (!changed) return json({ ok: false, state: 'already_used' });
      return json({ ok: decision === 'yes', state: decision === 'yes' ? 'approved' : 'denied', record: JSON.parse(r.rec) });
    }

    if (route === '/lock/acquire') {
      const name = String(body.name || '');
      const token = String(body.token || '');
      const ttl = Number(body.ttl_ms || 30000);
      const rows = [...sql.exec('SELECT token, exp FROM locks WHERE name=?', name)];
      if (rows.length && rows[0].exp > now && rows[0].token !== token) return json({ ok: false, holder: rows[0].token, state: 'busy' });
      sql.exec('INSERT INTO locks (name, token, exp) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET token=excluded.token, exp=excluded.exp', name, token, now + ttl);
      return json({ ok: true, name, ttl_ms: ttl });
    }

    if (route === '/lock/release') {
      const rows = [...sql.exec('SELECT token FROM locks WHERE name=?', String(body.name || ''))];
      if (!rows.length) return json({ ok: true, state: 'absent' });
      if (rows[0].token !== String(body.token || '')) return json({ ok: false, state: 'not_owner' });
      sql.exec('DELETE FROM locks WHERE name=?', String(body.name || ''));
      return json({ ok: true, state: 'released' });
    }

    if (route === '/task/push') {
      sql.exec('INSERT INTO tasks (body, state, created) VALUES (?,?,?)', JSON.stringify(body.task || {}), 'queued', now);
      const rows = [...sql.exec('SELECT last_insert_rowid() AS id')];
      return json({ ok: true, id: rows[0].id, depth: this.depth() });
    }

    if (route === '/task/claim') {
      const count = Math.min(Number(body.count || 1), 10);
      const consumer = String(body.consumer || 'agent');
      const rows = [...sql.exec("SELECT id, body FROM tasks WHERE state='queued' ORDER BY id LIMIT ?", count)];
      const items = [];
      for (const row of rows) {
        sql.exec("UPDATE tasks SET state='claimed', consumer=? WHERE id=? AND state='queued'", consumer, row.id);
        items.push({ id: row.id, task: JSON.parse(row.body) });
      }
      return json({ ok: true, items });
    }

    if (route === '/task/ack') {
      sql.exec("UPDATE tasks SET state='done' WHERE id=?", Number(body.id));
      return json({ ok: true });
    }

    if (route === '/log/append') {
      sql.exec('INSERT INTO log (at, rec) VALUES (?,?)', new Date().toISOString(), JSON.stringify(body.rec || {}));
      return json({ ok: true, count: this.logCount() });
    }

    if (route === '/log') {
      const limit = Math.min(Number(url.searchParams.get('limit') || 30), 200);
      const rows = [...sql.exec('SELECT at, rec FROM log ORDER BY id DESC LIMIT ?', limit)];
      return json({ ok: true, source: 'do-sqlite', count: this.logCount(), log: rows.map((r) => Object.assign({ at: r.at }, JSON.parse(r.rec))) });
    }

    if (route === '/stats') {
      return json({
        ok: true,
        approvals_active: [...sql.exec('SELECT COUNT(*) AS n FROM approvals WHERE used=0 AND exp>?', now)][0].n,
        tasks_queued: [...sql.exec("SELECT COUNT(*) AS n FROM tasks WHERE state='queued'")][0].n,
        tasks_done: [...sql.exec("SELECT COUNT(*) AS n FROM tasks WHERE state='done'")][0].n,
        log_rows: this.logCount(),
        ticks: this.kvNum('ticks'),
        last_tick: this.kvGet('last_tick'),
        alarm_at: await this.state.storage.getAlarm(),
      });
    }

    if (route === '/heartbeat/arm') {
      const minutes = Number(body.minutes || 60);
      await this.state.storage.setAlarm(Date.now() + minutes * 60000);
      return json({ ok: true, minutes, at: new Date(Date.now() + minutes * 60000).toISOString() });
    }

    return json({ ok: false, error: 'unknown route', route }, 404);
  }

  depth() {
    return [...this.state.storage.sql.exec("SELECT COUNT(*) AS n FROM tasks WHERE state='queued'")][0].n;
  }

  logCount() {
    return [...this.state.storage.sql.exec('SELECT COUNT(*) AS n FROM log')][0].n;
  }

  kvGet(k) {
    const rows = [...this.state.storage.sql.exec('SELECT v FROM kv WHERE k=?', k)];
    return rows.length ? rows[0].v : null;
  }

  kvNum(k) {
    const v = this.kvGet(k);
    return v === null ? 0 : Number(v);
  }

  kvSet(k, v) {
    this.state.storage.sql.exec('INSERT INTO kv (k,v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v', k, String(v));
  }

  // ===== النبضة: بتعيد جدولة نفسها كل ساعة، وبتسجل في السجل، وبتبعت تنبيه للمالك لو العداد تعدى حد =====
  async alarm() {
    const sql = this.state.storage.sql;
    const ticks = this.kvNum('ticks') + 1;
    this.kvSet('ticks', ticks);
    this.kvSet('last_tick', new Date().toISOString());
    sql.exec('INSERT INTO log (at, rec) VALUES (?,?)', new Date().toISOString(),
      JSON.stringify({ kind: 'heartbeat', ticks, queued: this.depth() }));
    if (this.env.TG_TOKEN && this.env.ALERT_CHAT_ID) {
      try {
        await fetch(`https://api.telegram.org/bot${this.env.TG_TOKEN}/sendMessage`, {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({ chat_id: this.env.ALERT_CHAT_ID, text: `APEX-OS نبضة ${ticks} · طابور ${this.depth()}` }),
        });
      } catch (e) { /* فشل التنبيه مش بيوقف النبضة */ }
    }
    await this.state.storage.setAlarm(Date.now() + 60 * 60 * 1000);
  }
}
