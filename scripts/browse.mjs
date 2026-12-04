import { chromium } from 'playwright';
import fs from 'node:fs';
const [url, mode = 'text'] = process.argv.slice(2);
if (!/^https?:\/\//.test(url || '')) { console.error('bad url'); process.exit(2); }
fs.mkdirSync('out', { recursive: true });
const t0 = Date.now();
const b = await chromium.launch();
const p = await b.newPage({ viewport: { width: 390, height: 844 } });
await p.goto(url, { timeout: 30000, waitUntil: 'load' });
if (mode === 'shot') await p.screenshot({ path: 'out/shot.png' });
fs.writeFileSync('out/result.json', JSON.stringify({ ok: true, url, ms: Date.now() - t0, text: (await p.innerText('body')).slice(0, 2000) }));
await b.close();
