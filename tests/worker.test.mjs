import assert from 'node:assert/strict';
import { signedHeaders, handleTelegram, keepAlive } from '../cloudflare-worker/worker.js';
import { isApex, route } from '../cloudflare-worker/worker.js';
import worker from '../cloudflare-worker/worker.js';

const sent = []; const coreCalls = []; let coreMode = 'up';
const logs = []; const approvals = new Map(); const queue = [];
const STATE = { async fetch(url, init) {
  const route = new URL(url).pathname; const b = JSON.parse(init.body || '{}');
  const J = (o) => new Response(JSON.stringify(o));
  if (init.headers['x-apex-key'] !== 'K') return new Response('{}', { status: 403 });
  if (route === '/approval/create') { const id = 'a' + approvals.size; approvals.set(id, { rec: b, used: false }); return J({ ok: true, id }); }
  if (route === '/approval/consume') { const a = approvals.get(b.id); if (!a) return J({ ok: false, state: 'expired' }); if (a.used) return J({ ok: false, state: 'already_used' }); a.used = true; return J({ ok: b.decision === 'yes', state: b.decision === 'yes' ? 'approved' : 'denied', record: a.rec }); }
  if (route === '/approval/get') { const a = approvals.get(b.id); if (!a) return J({ ok: true, record: null, state: 'missing' }); return J({ ok: true, record: a.rec, state: a.used ? 'used' : 'active' }); }
  if (route === '/log/append') { logs.unshift({ ...b.rec }); return J({ ok: true }); }
  if (route === '/log') { return J({ ok: true, log: logs.slice(0, 4) }); }
  if (route === '/task/push') { queue.push(b.task); return J({ ok: true, id: queue.length }); }
}};
const fetchImpl = async (url, init) => {
  if (url.includes('api.telegram.org/bot') && url.endsWith('/sendMessage')) { sent.push(JSON.parse(init.body)); return new Response('{"ok":true}'); }
  if (url.includes('/getFile')) return new Response(JSON.stringify({ result: { file_path: 'v/1.oga' } }));
  if (url.includes('/file/bot')) return new Response(new Uint8Array([1, 2, 3]).buffer);
  if (url.endsWith('/api/v1/execute')) { coreCalls.push({ h: init.headers, b: JSON.parse(init.body) }); { const bb = JSON.parse(init.body); if (bb.approval_id && approvals.get(bb.approval_id)) approvals.get(bb.approval_id).used = true; } if (coreMode === 'down') throw new Error('down'); return new Response(JSON.stringify({ ok: true, answer: 'جواب' })); }
  if (url.endsWith('/healthz')) { if (coreMode === 'down') throw new Error('down'); return new Response('{}'); }
  return new Response('{}', { status: 200 });
};
const kvStore = new Map(); const KV = { get: async (k) => kvStore.get(k) ?? null, put: async (k, v) => { kvStore.set(k, v); } };
const env = { TG_TOKEN: 'T', OWNER_USER_ID: '42', INTERNAL_HMAC_SECRET: 'sec', CORE_URL: 'https://core.example', STATE, APEX_KEY: 'K', fetchImpl, KV, ALERT_CHAT_ID: '9', TG_WEBHOOK_SECRET: 'W' };
const msg = (text, from = 42, extra = {}) => ({ message: { from: { id: from }, chat: { id: 5 }, text, ...extra } });
let n = 0; const ok = (name) => console.log('PASS', ++n, name);

// 1 HMAC معروف (python بيتحقق من نفس القيمة)
const h = await signedHeaders('sec', '{"a":1}', 1000000, 'rid1');
console.log('HMAC_VECTOR', JSON.stringify({ ts: h['x-apex-timestamp'], sig: h['x-apex-signature'] })); ok('hmac vector');
// 2 غير المالك يتجاهل
assert.deepEqual(await handleTelegram(env, msg('اهلا', 7)), { ignored: 'not_owner' }); ok('non-owner ignored');
// 3 نص عادي يوصل للنواة موقّع
let r = await handleTelegram(env, msg('افحص الموقع'));
assert.equal(r.via, 'core'); assert.ok(coreCalls[0].h['x-apex-signature']); assert.equal(sent.at(-1).text, 'جواب'); ok('text signed to core');
// 4 صوت
r = await handleTelegram(env, msg(undefined, 42, { text: undefined, voice: { file_id: 'f', mime_type: 'audio/ogg' } }));
assert.equal(r.via, 'core'); assert.equal(coreCalls.at(-1).b.audio_base64, 'AQID'); ok('voice base64 forwarded');
// 5 أمر حساس: موافقة مرة واحدة
r = await handleTelegram(env, msg('احذف الملفات القديمة'));
assert.equal(r.approval, 'asked'); const before = coreCalls.length; assert.equal(before, 2); assert.ok(sent.at(-1).reply_markup);
const cb = (data) => ({ callback_query: { id: 'c', from: { id: 42 }, data, message: { chat: { id: 5 } } } });
r = await handleTelegram(env, cb('y:' + r.id)); assert.equal(r.approval, 'approved'); assert.equal(coreCalls.length, before + 1); assert.ok(coreCalls.at(-1).b.approval_id); assert.equal(coreCalls.at(-1).b.payload, undefined); ok('approval approved runs once');
r = await handleTelegram(env, cb('y:a0')); assert.equal(r.approval, 'already_used'); assert.equal(coreCalls.length, before + 1); ok('second consume refused');
r = await handleTelegram(env, msg('إنشر الصفحة')); assert.equal(r.approval, 'asked'); r = await handleTelegram(env, msg('نشر اختبار')); assert.equal(r.approval, 'asked'); assert.equal(coreCalls.length, before + 1); ok('variant spellings need approval');
// 6 رفض
r = await handleTelegram(env, msg('امسح كل حاجة')); r = await handleTelegram(env, cb('n:' + r.id)); assert.equal(r.approval, 'denied'); assert.equal(coreCalls.length, before + 1); ok('deny does not run');
// 7 callback من غير المالك
assert.deepEqual(await handleTelegram(env, { callback_query: { id: 'c', from: { id: 1 }, data: 'y:a0', message: { chat: { id: 5 } } } }), { ignored: 'not_owner' }); ok('callback non-owner ignored');
// 8 النواة واقعة: طابور احتياطي
coreMode = 'down'; r = await handleTelegram(env, msg('اشرح الحالة')); assert.equal(r.via, 'fallback'); assert.equal(r.queued, true); assert.equal(queue[0].text, 'اشرح الحالة'); ok('core down -> DO queue');
// 9 keep-alive: 3 فشل = تنبيه واحد
await keepAlive(env); await keepAlive(env); const s0 = sent.length; const k3 = await keepAlive(env); assert.equal(k3.fails, 3); assert.equal(sent.length, s0 + 1); ok('keepalive alert at 3 fails');
coreMode = 'up'; const k4 = await keepAlive(env); assert.equal(k4.ok, true); assert.equal(k4.fails, 0); ok('keepalive recovers');
// 10 webhook secret
let res = await worker.fetch(new Request('https://g/telegram', { method: 'POST', body: '{}' }), env); assert.equal(res.status, 403);
res = await worker.fetch(new Request('https://g/telegram', { method: 'POST', headers: { 'x-telegram-bot-api-secret-token': 'W' }, body: JSON.stringify(msg('/x', 7)) }), env); assert.equal(res.status, 200); ok('webhook secret enforced');
// 11 /id قبل ضبط المالك
const env2 = { ...env, OWNER_USER_ID: '' }; r = await handleTelegram(env2, msg('/id', 77)); assert.equal(r.id_reply, true); assert.match(sent.at(-1).text, /77/); ok('/id works when owner unset');
console.log('ALL', n, 'PASS');

// 12 keep-alive بدون KV (على الـDO): تنبيه مرة واحدة عند الفشل الثالث
const env3 = { ...env, KV: undefined }; logs.length = 0; coreMode = 'down';
await keepAlive(env3); await keepAlive(env3); const s1 = sent.length; const q3 = await keepAlive(env3); assert.equal(q3.fails, 3); assert.equal(sent.length, s1 + 1);
const q4 = await keepAlive(env3); assert.equal(q4.fails, 4); assert.equal(sent.length, s1 + 1);
coreMode = 'up'; const q5 = await keepAlive(env3); assert.equal(q5.fails, 0); console.log('PASS 14 keepalive on DO without KV, single alert');

// 15 توجيه Bell: غير APEX يتمرر كما هو، APEX يتعالج
const bellCalls = []; env.BELL = { async fetch(u, init) { bellCalls.push({ u, h: init.headers, b: JSON.parse(init.body) }); return new Response('ok'); } }; env.BELL_SECRET = 'bs';
let u1 = msg('سعر الدولار كام'); let rr = await route(env, u1); assert.equal(rr.forwarded, true); assert.equal(bellCalls.length, 1); assert.equal(bellCalls[0].b.message.text, 'سعر الدولار كام'); assert.equal(bellCalls[0].h['x-telegram-bot-api-secret-token'], 'bs');
const cbBell = { callback_query: { id: 'c', from: { id: 42 }, data: 'ap:77:yes', message: { chat: { id: 5 } } } }; rr = await route(env, cbBell); assert.equal(rr.forwarded, true); assert.equal(bellCalls.length, 2);
assert.equal(isApex(msg('apex افحص')), true); assert.equal(isApex(msg('/apex افحص')), true); assert.equal(isApex(msg('apexx')), false);
coreMode = 'up'; const cc = coreCalls.length; rr = await route(env, msg('apex اشرح الحالة')); assert.equal(rr.via, 'core'); assert.equal(coreCalls.at(-1).b.text, 'اشرح الحالة'); assert.equal(bellCalls.length, 2);
console.log('PASS 15 bell passthrough + apex prefix routing');
