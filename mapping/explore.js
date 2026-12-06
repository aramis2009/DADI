// DADI explorer: takes the link of a legacy site, walks it on its own and records a HAR + an action log.
// Generic: knows nothing about the site. Safe by default: it does not submit forms that write data.
//
// Usage: node explore.js <url> [outDir] [--max-pages=20] [--login-url=URL] [--allow-writes] [--headed]
// Optional login: DADI_USER and DADI_PASS as environment variables (never on the command line).
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const { INIT } = require('./instrument');

const args = process.argv.slice(2);
const pos = args.filter(a => !a.startsWith('--'));
const opt = (k, d) => { const a = args.find(x => x.startsWith(`--${k}=`)); return a ? a.split('=').slice(1).join('=') : d; };
const startUrl = pos[0];
const outDir = pos[1] || 'capture';
const maxPages = parseInt(opt('max-pages', '20'), 10);
const loginUrl = opt('login-url', null);
const allowWrites = args.includes('--allow-writes');
const headless = !args.includes('--headed');
if (!startUrl) { console.error('usage: node explore.js <url> [outDir] [--max-pages=20] [--login-url=URL] [--allow-writes] [--headed]'); process.exit(1); }

// Universal safety rules
const DANGEROUS = /logout|log-out|signout|sign-out|salir|cerrar.?sesi|delete|eliminar|borrar|anular|remove|destroy|unsubscribe|desuscrib/i;
const SAFE_FORM = /search|buscar|busca|query|filtr|consult|find|lookup|\bq\b|keyword|palabra/i;
const FILE_EXT = /\.(pdf|zip|rar|7z|exe|msi|dmg|docx?|xlsx?|pptx?|csv|mp4|mp3|jpg|jpeg|png|gif)(\?|$)/i;

fs.mkdirSync(outDir, { recursive: true });
const actionsFile = path.join(outDir, 'actions.jsonl');
fs.writeFileSync(actionsFile, '');
const log = a => fs.appendFileSync(actionsFile, JSON.stringify(a) + '\n');
const intent = text => log({ kind: 'intent', t: Date.now(), intent: text });
const formsSeen = [];

function sameSite(u, base) {
  try { const a = new URL(u), b = new URL(base); return a.hostname.split('.').slice(-2).join('.') === b.hostname.split('.').slice(-2).join('.'); }
  catch { return false; }
}
const normUrl = u => { try { const x = new URL(u); x.hash = ''; return x.toString(); } catch { return null; } };

function dummyValue(f) {
  const k = `${f.type} ${f.name} ${f.id} ${f.label} ${f.placeholder}`.toLowerCase();
  if (/mail/.test(k)) return 'test@example.com';
  if (/rut|run\b|dni|documento/.test(k)) return '11.111.111-1';
  if (/fecha|date|desde|hasta/.test(k) || f.type === 'date') return new Date().toISOString().slice(0, 10);
  if (/tel|phone|fono|celular/.test(k)) return '+56911111111';
  if (f.type === 'number' || /cantidad|monto|qty|numero|n[uú]m/.test(k)) return '1';
  return 'test';
}

async function describeForms(page) {
  return page.$$eval('form', forms => forms.map((f, i) => {
    const fields = [...f.querySelectorAll('input,select,textarea')].map(e => {
      const lbl = e.id && document.querySelector(`label[for="${e.id}"]`);
      return { tag: e.tagName.toLowerCase(), type: (e.type || '').toLowerCase(), name: e.name || '', id: e.id || '',
               placeholder: e.placeholder || '', label: lbl ? lbl.innerText.trim() : '', hidden: e.type === 'hidden' };
    });
    const submits = [...f.querySelectorAll('button,input[type=submit],input[type=image]')].map(b => (b.innerText || b.value || b.name || '').trim()).filter(Boolean);
    return { index: i, method: (f.getAttribute('method') || 'GET').toUpperCase(), action: f.action || location.href,
             id: f.id || f.getAttribute('name') || '', fields, submits, hasPassword: fields.some(x => x.type === 'password') };
  }));
}

async function fillAndSubmit(page, form) {
  const loc = page.locator('form').nth(form.index);
  for (const f of form.fields) {
    if (f.hidden || !f.name || ['submit', 'button', 'image', 'reset', 'file', 'password'].includes(f.type)) continue;
    const el = loc.locator(`[name="${f.name.replace(/"/g, '\\"')}"]`).first();
    try {
      if (f.tag === 'select') {
        const vals = await el.locator('option').evaluateAll(os => os.map(o => o.value).filter(v => v !== ''));
        if (vals.length) await el.selectOption(vals[Math.min(1, vals.length - 1)], { timeout: 1500 });
      } else if (f.type === 'checkbox' || f.type === 'radio') {
        await el.check({ timeout: 1500 });
      } else if (await el.isVisible()) {
        await el.fill(dummyValue(f), { timeout: 1500 });
      }
    } catch { /* field not interactable: skipped */ }
  }
  const btn = loc.locator('button[type=submit],input[type=submit],button:not([type]),input[type=image]').first();
  await Promise.all([
    page.waitForLoadState('networkidle', { timeout: 8000 }).catch(() => {}),
    (await btn.count()) ? btn.click({ timeout: 3000 }).catch(() => loc.evaluate(f => f.submit())) : loc.evaluate(f => f.submit()),
  ]);
  await page.waitForTimeout(800);
}

async function login(page) {
  const user = process.env.DADI_USER, pass = process.env.DADI_PASS;
  if (!user || !pass) return false;
  await page.goto(loginUrl || startUrl, { waitUntil: 'domcontentloaded' });
  const pwd = page.locator('input[type=password]').first();
  if (!(await pwd.count())) { console.log('No password field found; continuing without login.'); return false; }
  intent('log in');
  const form = pwd.locator('xpath=ancestor::form[1]');
  const scope = (await form.count()) ? form : page;
  const userField = scope.locator('input[type=email],input[type=text],input:not([type])').first();
  await userField.fill(user);
  await pwd.fill(pass);
  const btn = scope.locator('button[type=submit],input[type=submit],button:not([type])').first();
  await Promise.all([page.waitForLoadState('networkidle', { timeout: 10000 }).catch(() => {}),
    (await btn.count()) ? btn.click() : pwd.press('Enter')]);
  await page.waitForTimeout(1000);
  console.log('Login submitted. Current page:', page.url());
  return true;
}

(async () => {
  const browser = await chromium.launch({ headless });
  const context = await browser.newContext({ recordHar: { path: path.join(outDir, 'network.har'), content: 'embed' },
                                             ignoreHTTPSErrors: true, locale: 'es-CL' });
  await context.exposeBinding('__dadiLog', (_s, a) => log(a));
  await context.addInitScript(INIT);
  const page = await context.newPage();
  page.on('dialog', d => d.dismiss().catch(() => {}));
  log({ kind: 'start', t: Date.now(), page: startUrl });

  await login(page);
  const queue = [startUrl], visited = new Set(), formsDone = new Set();
  if (page.url() !== 'about:blank') queue.unshift(page.url());
  while (queue.length && visited.size < maxPages) {
    const url = normUrl(queue.shift());
    if (!url || visited.has(url) || DANGEROUS.test(url) || FILE_EXT.test(url) || !sameSite(url, startUrl)) continue;
    visited.add(url);
    const u0 = new URL(url);
    const qk = [...u0.searchParams.keys()];
    intent(`view ${u0.pathname}${qk.length ? '?' + qk.map(k => k + '={…}').join('&') : ''}`);
    try {
      const resp = await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 20000 });
      await page.waitForLoadState('networkidle', { timeout: 6000 }).catch(() => {});
      const title = (await page.title()).trim() || new URL(url).pathname;
      console.log(`[${visited.size}/${maxPages}] ${resp ? resp.status() : '?'} ${url}`);

      const links = await page.$$eval('a[href]', as => as.map(a => ({ href: a.href, text: (a.innerText || a.title || '').trim().slice(0, 60) })));
      for (const l of links) {
        const n = normUrl(l.href);
        if (n && !visited.has(n) && sameSite(n, startUrl) && !DANGEROUS.test(n + ' ' + l.text) && !FILE_EXT.test(n) && /^https?:/.test(n)) queue.push(n);
      }

      const forms = await describeForms(page);
      for (const form of forms) {
        const sig = `${form.method} ${form.action.split('?')[0]} ${form.fields.map(f => f.name).sort().join(',')}`;
        if (formsDone.has(sig) || form.hasPassword) continue;
        formsDone.add(sig);
        const text = `${form.id} ${form.action} ${form.submits.join(' ')} ${form.fields.map(f => f.name + ' ' + f.label + ' ' + f.placeholder).join(' ')}`;
        const safe = form.method === 'GET' || SAFE_FORM.test(text);
        const risky = DANGEROUS.test(text);
        const record = { page: url, page_title: title, method: form.method, action: form.action, id: form.id,
                         submits: form.submits, fields: form.fields.filter(f => !f.hidden).map(f => ({ name: f.name, type: f.type, label: f.label || f.placeholder })),
                         hidden_fields: form.fields.filter(f => f.hidden).map(f => f.name), executed: false };
        if ((safe && !risky) || (allowWrites && !risky)) {
          intent(`form "${form.submits[0] || form.id || 'unnamed'}" ${form.method} ${new URL(form.action).pathname}`);
          await fillAndSubmit(page, form);
          record.executed = true;
          if (page.url() !== url) { intent(`view ${u0.pathname}`); await page.goto(url, { waitUntil: 'domcontentloaded' }).catch(() => {}); }
        }
        formsSeen.push(record);
      }
    } catch (e) {
      console.log(`  error on ${url}: ${e.message.split('\n')[0]}`);
    }
  }
  fs.writeFileSync(path.join(outDir, 'forms.json'), JSON.stringify(formsSeen, null, 1));
  await context.close();
  await browser.close();
  require('./scrub').scrubRun(outDir);
  const writes = formsSeen.filter(f => !f.executed).length;
  console.log(`Done: ${visited.size} pages, ${formsSeen.length} forms (${writes} write forms not submitted, see forms.json) -> ${outDir}`);
})();
