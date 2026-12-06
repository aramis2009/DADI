// dadi-run browser fallback: when the HTTP replay of an operation fails (a token built by JS, an anti-bot,
// a change in the site), the same operation is repeated in Chromium, filling the fields by name and clicking
// the same button or postback control. Generic: dadi_run.py builds the plan from replay.json.
// Input (stdin): {origin, login?: {page, user, pass, user_field, pass_field}, steps: [{open}|{fill, click, event}|{fetch}]}
// Output (stdout): {status, url, html, trace, file?}
const { chromium } = require('playwright');

const readStdin = () => new Promise(r => { let d = ''; process.stdin.on('data', c => d += c); process.stdin.on('end', () => r(d)); });
const esc = s => String(s).replace(/\\/g, '\\\\').replace(/"/g, '\\"');

(async () => {
  const plan = JSON.parse(await readStdin());
  const browser = await chromium.launch({ headless: process.env.DADI_HEADED !== '1' });
  // Invalid certificates only with an explicit opt-in (DADI_INSECURE_TLS=1, e.g. a lab portal): the login sends credentials.
  const context = await browser.newContext({ ignoreHTTPSErrors: process.env.DADI_INSECURE_TLS === '1', acceptDownloads: true, locale: 'es-CL' });
  const page = await context.newPage();
  page.on('dialog', d => d.accept().catch(() => {}));   // "Are you sure?" confirmations
  const trace = [];
  let status = 200, file = null;
  page.on('response', r => {
    if (r.request().isNavigationRequest() && r.frame() === page.mainFrame()) { status = r.status(); trace.push({ step: `${r.request().method()} ${new URL(r.url()).pathname}`, status }); }
  });
  const settle = async () => { await page.waitForLoadState('networkidle', { timeout: 8000 }).catch(() => {}); };
  const act = async fn => {   // a click may navigate, download a file or change nothing visible
    const dl = page.waitForEvent('download', { timeout: 1500 }).catch(() => null);
    await fn();
    const d = await dl;
    if (d) {
      const buf = await require('fs').promises.readFile(await d.path());
      file = { name: d.suggestedFilename(), bytes: buf.length, base64: buf.length <= 300000 ? buf.toString('base64') : undefined };
    }
    await settle();
  };
  const find = async name => {
    for (const sel of [`[name="${esc(name)}"]`, `[id="${esc(name)}"]`, `[id="${esc(name.replace(/[$:]/g, '_'))}"]`, `a[href*="${esc(name)}"]`]) {
      const l = page.locator(sel).first();
      if (await l.count()) return l;
    }
    return null;
  };
  try {
    if (plan.login) {
      const lg = plan.login;
      await page.goto(lg.page, { waitUntil: 'domcontentloaded' }); await settle();
      // a redirect may land on another site: credentials only go to the mapped origins, or to their https upgrade
      const at = new URL(page.url());
      const okOrigin = [plan.origin, lg.page].filter(Boolean).map(u => new URL(u))
        .some(u => u.origin === at.origin || (at.protocol === 'https:' && at.port === '' && u.hostname === at.hostname));
      if (!okOrigin) throw new Error(`login page redirected to ${at.origin}, not the mapped site; credentials not sent`);
      const pwd = lg.pass_field ? await find(lg.pass_field) : page.locator('input[type=password]').first();
      if (pwd && await pwd.count()) {
        const form = pwd.locator('xpath=ancestor::form[1]');
        const scope = (await form.count()) ? form : page;
        const user = lg.user_field ? await find(lg.user_field) : scope.locator('input[type=text],input[type=email],input:not([type])').first();
        if (user) await user.fill(String(lg.user || ''));
        await pwd.fill(String(lg.pass || ''));
        const btn = scope.locator('button[type=submit],input[type=submit],button:not([type]),input[type=image]').first();
        await act(async () => (await btn.count()) ? btn.click() : pwd.press('Enter'));
        trace.push({ step: 'login (browser)', status });
      }
    }
    for (const p of plan.steps) {
      if (p.open) {
        await act(() => page.goto(p.open, { waitUntil: 'domcontentloaded' }).catch(e => { if (!/Download is starting/.test(e.message)) throw e; }));
        continue;
      }
      if (p.fetch) {
        const r = await page.evaluate(async f => {
          const res = await fetch(f.url, { method: f.method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(f.json) });
          return { status: res.status, text: await res.text() };
        }, p.fetch);
        trace.push({ step: `${p.fetch.method} ${new URL(p.fetch.url).pathname} (fetch in the browser)`, status: r.status });
        continue;
      }
      let lastField = null, missing = false;
      for (const [name, value] of Object.entries(p.fill || {})) {
        const el = await find(name);
        if (!el) { trace.push({ step: `field ${name}`, error: 'not on the page' }); missing = true; continue; }
        lastField = el;
        const tag = await el.evaluate(e => e.tagName.toLowerCase());
        const type = await el.evaluate(e => (e.type || '').toLowerCase());
        if (tag === 'select') {
          await act(async () => { await el.selectOption({ label: String(value) }, { timeout: 3000 }).catch(() => el.selectOption(String(value), { timeout: 3000 })); });
        } else if (type === 'checkbox' || type === 'radio') {
          if (value && value !== 'false' && value !== '0') await el.check(); else await el.uncheck().catch(() => {});
        } else {
          await el.fill(String(value));
        }
      }
      if (missing) { trace.push({ step: 'submit', error: 'not sent: a field of the operation is not on the page' }); break; }
      const target = p.event ? await find(p.event) : p.click ? await find(p.click) : null;
      const isSelect = target ? await target.evaluate(e => e.tagName.toLowerCase() === 'select') : false;
      if (target && isSelect) {
        // the select already posted back when the option was chosen
      } else if (target) {
        await act(() => target.click({ timeout: 5000 }));
      } else if ((p.event || p.click) && !target) {
        trace.push({ step: `control ${p.event || p.click}`, error: 'not on the page' });
      } else if (lastField) {
        await act(() => lastField.evaluate(e => e.form && (e.form.requestSubmit ? e.form.requestSubmit() : e.form.submit())));
      }
    }
    const out = { status, url: page.url(), html: await page.content(), trace };
    if (file) out.file = file;
    process.stdout.write(JSON.stringify(out));
  } catch (e) {
    process.stderr.write(`browser_replay: ${e.message}\n`);
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
