// DADI mapping: records a HAR + the person's action log (clicks, submits, inputs).
// Usage: node capture.js <url> [outDir] [--headless] [--script=flow.js] [--repeat=2]
//   Without --script the browser opens and you do the work; close the window to finish.
//   Mark business intents from the browser console: __dadiMark("create order")
//   --repeat=2 runs the flow twice with different inputs (the flow receives {run}); the mapper compares
//   both passes to tell parameters from constants.
//   The DADI_PASS password is removed from the HAR and the action log at the end.
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const args = process.argv.slice(2);
const url = args.find(a => !a.startsWith('--'));
const outDir = args.filter(a => !a.startsWith('--'))[1] || 'capture';
const headless = args.includes('--headless');
const scriptArg = args.find(a => a.startsWith('--script='));
const repeat = parseInt((args.find(a => a.startsWith('--repeat=')) || '--repeat=1').split('=')[1], 10);
const { scrubRun } = require('./scrub');
if (!url) { console.error('usage: node capture.js <url> [outDir] [--headless] [--script=flow.js] [--repeat=2]'); process.exit(1); }
fs.mkdirSync(outDir, { recursive: true });

const actionsFile = path.join(outDir, 'actions.jsonl');
fs.writeFileSync(actionsFile, '');
const log = a => fs.appendFileSync(actionsFile, JSON.stringify(a) + '\n');

const { INIT } = require('./instrument');

(async () => {
  const browser = await chromium.launch({ headless });
  const context = await browser.newContext({ recordHar: { path: path.join(outDir, 'network.har'), content: 'embed' } });
  await context.exposeBinding('__dadiLog', (_src, a) => log(a));
  await context.addInitScript(INIT);
  context.on('page', p => p.on('framenavigated', f => { if (f === p.mainFrame()) log({ kind: 'navigate', t: Date.now(), page: f.url() }); }));
  const page = await context.newPage();
  log({ kind: 'start', t: Date.now(), page: url });
  await page.goto(url);
  if (scriptArg) {
    const flow = require(path.resolve(scriptArg.split('=')[1]));
    for (let run = 0; run < repeat; run++) {
      if (run) await page.goto(url);
      await flow(page, intent => log({ kind: 'intent', t: Date.now(), intent }), { run, repeat });
    }
  } else {
    console.log('Do the work in the browser. Close the window to finish.');
    await new Promise(r => page.on('close', r));
  }
  await context.close();
  await browser.close();
  const n = scrubRun(outDir);
  console.log('done:', outDir, n ? `(${n} occurrences of the credentials replaced in the HAR and action log)` : '');
})();
