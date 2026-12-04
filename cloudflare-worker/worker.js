// APEX gateway (Cloudflare Worker). نص وصوت من تليجرام، توقيع HMAC للنواة على Render،
// موافقات بزر لمرة واحدة، Cron كل 10 دقايق يحافظ على النواة صاحية، وطابور احتياطي في Durable Object لو النواة وقعت.
const enc = new TextEncoder();
const DANGEROUS = /(احذف|امسح|حذف|ادفع|حول\s*فلوس|deploy|publish|انشر|نشر|ارفع|رفع|rm\s+-rf|drop\s+table|git\s+push)/i;
const normAr = (t) => String(t || '').replace(/[\u064B-\u0652\u0640]/g, '').replace(/[أإآ]/g, 'ا');

export async function hmacHex(secret, ts, body) {
  const key = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const sig = await crypto.subtle.sign('HMAC', key, enc.encode(`${ts}.${body}`));
  return [...new Uint8Array(sig)].map(b => b.toString(16).padStart(2, '0')).join('');
}

export async function signedHeaders(secret, body, now = Date.now(), rid = null) {
  const ts = String(Math.floor(now / 1000));
  const id = rid || crypto.randomUUID().replace(/-/g, '').slice(0, 16);
  return { 'content-type': 'application/json', 'x-apex-timestamp': ts, 'x-apex-request-id': id, 'x-apex-signature': await hmacHex(secret, ts, body) };
}

const j = (o, c = 200) => new Response(JSON.stringify(o), { status: c, headers: { 'content-type': 'application/json; charset=utf-8' } });

async function tg(env, method, body) {
  const r = await (env.fetchImpl || fetch)(`https://api.telegram.org/bot${env.TG_TOKEN}/${method}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
  return r.json().catch(() => ({}));
}

async function state(env, route, body) {
  // service binding فقط: workers.dev ما بيكلمش worker تاني بنفس الحساب (خطأ 1042)
  const r = await env.STATE.fetch('https://state' + route, { method: 'POST', headers: { 'x-apex-key': env.APEX_KEY, 'content-type': 'application/json' }, body: JSON.stringify(body || {}) });
  return r.json();
}

async function callCore(env, payload, timeoutMs = 25000) {
  const body = JSON.stringify(payload);
  const f = env.fetchImpl || fetch;
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const r = await f(env.CORE_URL.replace(/\/$/, '') + '/api/v1/execute', { method: 'POST', headers: await signedHeaders(env.INTERNAL_HMAC_SECRET, body), body, signal: ctl.signal });
    const data = await r.json().catch(() => ({}));
    return { status: r.status, data };
  } finally { clearTimeout(t); }
}

async function fetchVoice(env, fileId) {
  const f = env.fetchImpl || fetch;
  const meta = await (await f(`https://api.telegram.org/bot${env.TG_TOKEN}/getFile?file_id=${encodeURIComponent(fileId)}`)).json();
  const path = meta && meta.result && meta.result.file_path;
  if (!path) return null;
  const buf = await (await f(`https://api.telegram.org/file/bot${env.TG_TOKEN}/${path}`)).arrayBuffer();
  if (buf.byteLength > 5 * 1024 * 1024) return null;
  let s = ''; const u = new Uint8Array(buf);
  for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode.apply(null, u.subarray(i, i + 0x8000));
  return btoa(s);
}

async function run(env, chatId, userId, payload) {
  let res;
  try { res = await callCore(env, payload); } catch (e) { res = { status: 0, data: {} }; }
  if (res.status === 200 && res.data.ok !== undefined) {
    await tg(env, 'sendMessage', { chat_id: chatId, text: (res.data.answer || 'تم').slice(0, 3500) });
    return { via: 'core', status: 200 };
  }
  if (res.status === 429) {
    await tg(env, 'sendMessage', { chat_id: chatId, text: 'وصلنا للحد اليومي للتوكنز. هيرجع بكرة.' });
    return { via: 'core', status: 429 };
  }
  // النواة وقعت أو بتفوق (Render بياخد حوالي دقيقة): احفظ في الطابور وبلّغ
  let queued = false;
  if (env.STATE) { try { queued = !!(await state(env, '/task/push', { task: { text: payload.text || '', audio_base64: payload.audio_base64 || null, audio_mime: payload.audio_mime || null, user_id: userId, chat_id: chatId } })).ok; } catch (e) { /* */ } }
  await tg(env, 'sendMessage', { chat_id: chatId, text: queued ? 'النواة بتصحى (حوالي دقيقة). المهمة اتحفظت في الطابور وهتتنفذ.' : 'النواة مش متاحة دلوقتي ومقدرتش أحفظ المهمة. جرّب بعد دقيقة.' });
  return { via: 'fallback', queued, status: res.status };
}

// توجيه: أي تحديث مش لـAPEX بيتمرر لبوت Bell بدون تعديل، فكل ردود Bell الحالية بتفضل زي ما هي.
// APEX بياخد بس: رسائل بتبدأ بـ apex أو /apex، وأزرار الموافقة y:/n:.
// مفتاح الإيقاف: true = APEX متوقف تمامًا (كل التحديثات تتمرر لـBell وكرون النواة واقف). أمر المالك 22:26.
export const APEX_OFF = false;
export function isApex(update) {
  if (APEX_OFF) return false;
  const m = update.message;
  if (m && typeof m.text === 'string' && /^\/?apex(\s|$)/i.test(m.text.trim())) return true;
  const cb = update.callback_query;
  if (cb && /^[yn]:/.test(String(cb.data || ''))) return true;
  return false;
}

export async function forwardBell(env, update) {
  if (!env.BELL) return { forwarded: false, error: 'no_bell_binding' };
  const r = await env.BELL.fetch('https://bell/tg', { method: 'POST', headers: { 'content-type': 'application/json', 'x-telegram-bot-api-secret-token': env.BELL_SECRET || '' }, body: JSON.stringify(update) });
  return { forwarded: true, status: r.status };
}

export async function route(env, update) {
  if (!isApex(update)) return forwardBell(env, update);
  if (update.message && typeof update.message.text === 'string') {
    update = { ...update, message: { ...update.message, text: update.message.text.trim().replace(/^\/?apex\s*/i, '') } };
  }
  return handleTelegram(env, update);
}

export async function handleTelegram(env, update) {
  const msg = update.message;
  const cb = update.callback_query;
  if (cb) {
    const uid = String(cb.from && cb.from.id);
    if (String(env.OWNER_USER_ID || '') !== uid) return { ignored: 'not_owner' };
    const [action, aid] = String(cb.data || '').split(':');
    if (action !== 'y') {
      const out = await state(env, '/approval/consume', { id: aid, decision: 'no' });
      await tg(env, 'answerCallbackQuery', { callback_query_id: cb.id, text: out.state });
      await tg(env, 'sendMessage', { chat_id: cb.message.chat.id, text: out.state === 'denied' ? 'اتلغى.' : `الموافقة ${out.state === 'already_used' ? 'اتستخدمت قبل كده' : 'انتهت'}.` });
      return { approval: out.state };
    }
    // الموافقة بتتستهلك في النواة نفسها (مرة واحدة ومربوطة بالنص)، مش هنا
    const got = await state(env, '/approval/get', { id: aid });
    if (got.state !== 'active' || !got.record) {
      await tg(env, 'answerCallbackQuery', { callback_query_id: cb.id, text: got.state });
      await tg(env, 'sendMessage', { chat_id: cb.message.chat.id, text: `الموافقة ${got.state === 'used' ? 'اتستخدمت قبل كده' : 'انتهت'}.` });
      return { approval: got.state === 'used' ? 'already_used' : 'expired' };
    }
    await tg(env, 'answerCallbackQuery', { callback_query_id: cb.id, text: 'approved' });
    const r = await run(env, cb.message.chat.id, uid, { text: got.record.payload.text, user_id: uid, approval_id: aid });
    return { approval: 'approved', run: r };
  }
  if (!msg) return { ignored: 'no_message' };
  const uid = String(msg.from && msg.from.id);
  if (!env.OWNER_USER_ID) {
    if (msg.text && msg.text.trim() === '/id') { await tg(env, 'sendMessage', { chat_id: msg.chat.id, text: `معرّفك: ${uid}` }); return { id_reply: true }; }
    return { ignored: 'owner_unset' };
  }
  if (String(env.OWNER_USER_ID) !== uid) return { ignored: 'not_owner' };
  const payload = { user_id: uid };
  if (msg.voice || msg.audio) {
    const a = await fetchVoice(env, (msg.voice || msg.audio).file_id);
    if (!a) { await tg(env, 'sendMessage', { chat_id: msg.chat.id, text: 'مقدرتش أقرأ الرسالة الصوتية (كبيرة أو مش متاحة).' }); return { voice: 'failed' }; }
    payload.audio_base64 = a; payload.audio_mime = (msg.voice || msg.audio).mime_type || 'audio/ogg';
    return run(env, msg.chat.id, uid, payload);
  }
  const text = (msg.text || '').trim();
  if (!text) return { ignored: 'empty' };
  if (DANGEROUS.test(normAr(text)) && env.STATE) {
    const a = await state(env, '/approval/create', { kind: 'task', payload: { text }, chat_id: msg.chat.id, ttl: 600 });
    await tg(env, 'sendMessage', { chat_id: msg.chat.id, text: `أمر حساس:\n${text.slice(0, 300)}\nتوافق؟ (10 دقايق، مرة واحدة)`, reply_markup: { inline_keyboard: [[{ text: 'نفّذ', callback_data: `y:${a.id}` }, { text: 'لا', callback_data: `n:${a.id}` }]] } });
    return { approval: 'asked', id: a.id };
  }
  payload.text = text;
  return run(env, msg.chat.id, uid, payload);
}

export async function keepAlive(env) {
  const f = env.fetchImpl || fetch;
  const t0 = Date.now();
  let ok = false, code = 0;
  try { const r = await f(env.CORE_URL.replace(/\/$/, '') + '/healthz'); code = r.status; ok = r.status === 200; } catch (e) { /* */ }
  const rec = { ok, code, ms: Date.now() - t0, at: new Date().toISOString() };
  if (env.KV) {
    const prev = JSON.parse((await env.KV.get('core_health')) || '{"fails":0}');
    rec.fails = ok ? 0 : (prev.fails || 0) + 1;
    await env.KV.put('core_health', JSON.stringify(rec));
  } else if (env.STATE) {
    // بدون KV (توكن النشر الحالي ما عندوش صلاحية KV): السجل على Durable Object، والفشل المتتالي من آخر 4 سجلات
    await state(env, '/log/append', { rec: { kind: 'core_health', ok, code, ms: rec.ms } });
    const lg = (await state(env, '/log?limit=4', {})).log || [];
    const hs = lg.filter((x) => x.kind === 'core_health');
    let f = 0; for (const x of hs) { if (x.ok) break; f++; }
    rec.fails = f;
  }
  if (rec.fails === 3 && env.ALERT_CHAT_ID && env.TG_TOKEN) await tg(env, 'sendMessage', { chat_id: env.ALERT_CHAT_ID, text: 'تنبيه: النواة على Render مش بترد 3 فحوصات ورا بعض.' });
  return rec;
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname === '/health') return j({ ok: true, at: new Date().toISOString() });
    if ((url.pathname === '/tg' || url.pathname === '/telegram') && req.method === 'POST') {
      if (!env.TG_WEBHOOK_SECRET || req.headers.get('x-telegram-bot-api-secret-token') !== env.TG_WEBHOOK_SECRET) return j({ ok: false }, 403);
      const update = await req.json().catch(() => null);
      if (!update) return j({ ok: false }, 400);
      const out = await route(env, update);
      return j({ ok: true, r: out });
    }
    return j({ ok: false, error: 'not_found' }, 404);
  },
  async scheduled(event, env, ctx) { if (APEX_OFF) return; ctx.waitUntil(keepAlive(env)); },
};
