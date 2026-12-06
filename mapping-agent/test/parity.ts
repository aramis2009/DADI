// Parity test: the TypeScript pipeline must produce exactly what the Python mapper produces (mapping.json, replay.json,
// integration_definition.json, handoff.json, decisions_per_request.json and the act_N registry) on the captures in the repo.
// Uses the rules decider (no network). Run: npm test
import { spawnSync } from "node:child_process";
import { strict as assert } from "node:assert";
import { copyFileSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { ROOT } from "../src/core/envfile.js";
import { runPipeline } from "../src/core/pipeline.js";
import { readOpenaiTrace } from "../src/core/deciders.js";
import { ROLES, VERBS } from "../src/core/mapper.js";

const REPO = join(ROOT, "..");
const M = join(REPO, "mapping");
const lastLine = (p: string) => readFileSync(p, "utf8").trim().split("\n").pop()!;
const CASES = [
  { name: "operator", files: [[join(M, "dataset", "operator_workday.har"), "network.har"]], site: "intranet.transportes-ejemplo.cl",
    taskFile: join(M, "dataset", "task_operator.md") },
  { name: "admissions", files: [[join(M, "dataset2", "admissions_workday.har"), "network.har"]], site: "sistemas.centromedico-ejemplo.cl",
    taskFile: join(M, "dataset2", "task_admissions.md") },
  { name: "portal_php", files: [[join(REPO, "connector", "catalog", "portal_php", "network.har"), "network.har"],
    [join(REPO, "connector", "catalog", "portal_php", "forms.json"), "forms.json"]] },
  { name: "literal-pages", files: [], task: "Consult the supervised institution directory" },
  { name: "sibling-routes", files: [], task: "Read rate records", actions: "Read rate records" },
  { name: "acronym-focus", files: [], task: "Consult values without entering personal data", actions: "consult annual XY table" },
  { name: "shared-label", files: [], task: "Search regulations and view records", actions: "search regulations,view record" },
  { name: "filter-result", files: [], task: "Consult editions by date and search rates" },
  { name: "mapper-regressions", files: [], task: "Check account balance" },
  { name: "generalist-results", files: [], task: "Show both the default and adjusted results" },
  { name: "selection-trigger", files: ["network.har", "actions.jsonl"].map(f =>
    [join(M, "eval", "captures", "pensiones_filters", f), f]), task: readFileSync(join(M, "eval", "captures", "pensiones_filters", "task.md"), "utf8") },
] as { name: string; files: string[][]; site?: string; taskFile?: string; task?: string; actions?: string }[];
const FILES = ["decisions_per_request.json", "mapping.json", "replay.json", "integration_definition.json", "handoff.json"];

function diff(a: any, b: any, path = "", out: string[] = [], limit = 12): string[] {
  if (out.length >= limit) return out;
  if (a && b && typeof a === "object" && typeof b === "object" && !Array.isArray(a) && !Array.isArray(b)) {
    for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) {
      if (!(k in a)) out.push(`${path}/${k}: only in ts`);
      else if (!(k in b)) out.push(`${path}/${k}: only in py`);
      else diff(a[k], b[k], `${path}/${k}`, out, limit);
    }
  } else if (Array.isArray(a) && Array.isArray(b)) {
    if (a.length !== b.length) out.push(`${path}: length py=${a.length} ts=${b.length}`);
    a.slice(0, b.length).forEach((x, i) => diff(x, b[i], `${path}[${i}]`, out, limit));
  } else if (a !== b && !(typeof a === "number" && typeof b === "number" && Math.abs(a - b) < 1e-9)) {
    out.push(`${path}: py=${JSON.stringify(a)?.slice(0, 120)} ts=${JSON.stringify(b)?.slice(0, 120)}`);
  }
  return out;
}

const python = spawnSync("python3", ["--version"]).status === 0;
if (!python) {
  console.log("SKIPPED: python3 is not available, nothing to compare with");
  process.exit(0);
}
const base = join(tmpdir(), `dadi_parity_${process.pid}`);
let failures = 0;
for (const impl of ["py", "ts"]) mkdirSync(join(base, impl), { recursive: true });

function writeLiteralPages(dir: string) {
  const table = "<table><tr><th>Institution</th><th>Status</th></tr><tr><td>Example bank</td><td>Active</td></tr></table>";
  const page = (title: string, body: string) => `<!doctype html><title>${title}</title><main>${body}</main>`;
  const paths = [
    ["/article-1234.html", page("About us", "<p>Website terms and history.</p>")],
    ["/entidad.php", page("Supervised institution directory", table)],
    ["/records/company-1234.html", page("Institution record", table)],
    ["/records/company-5678.html", page("Institution record", table)],
    ["/article-5678.html", page("Partners", "<p>Our community.</p>")],
    ["/layout.css", "body { color: red }"],
    ["/fees", page("Supervised institution directory", "<h1>Supervised institution directory</h1><table><tr><th>Fee</th><th>Amount</th></tr><tr><td>Filing</td><td>30</td></tr></table>")],
    ["/downloads", page("Site", '<h2>Institution documents</h2><ul><li><a href="/a.pdf">Notice A</a></li><li><a href="/b.pdf">Notice B</a></li></ul>')],
    ["/institutions/filter", page("Site", '<h2>Filter institutions</h2><ul><li>Choose an institution</li><li>Pick a date</li></ul><form><input name="q"></form>')],
    ["/news", page("Site", "<h2>Supervised institutions</h2><ul><li>New rules for an institution.</li><li>The rest of the proposal.</li></ul>")],
    ["/info", page("Site", "<h2>Personal data</h2><table><tr><th>Year</th><th>Amount</th></tr><tr><td>2026</td><td>42</td></tr></table>")],
    ["/annual-report", page("Site", "<h2>XY</h2><table><tr><th>Year</th><th>Amount</th></tr><tr><td>2026</td><td>42</td></tr></table>")],
  ];
  const entries = paths.map(([path, text], i) => ({
    startedDateTime: new Date(Date.UTC(2026, 0, 1, 0, 0, i)).toISOString(),
    _resourceType: i === 5 ? "stylesheet" : "document", _dadiPass: "pass1", _dadiAction: i === 1 ? 1 : 0,
    request: { method: "GET", url: "https://portal.example.com" + path, headers: i ? [{ name: "Cookie", value: "browser=sample-value" }] : [] },
    response: { status: 200, headers: i ? [] : [{ name: "Set-Cookie", value: "browser=sample-value; Path=/" }],
      content: { mimeType: i === 5 ? "text/css" : "text/html", text } },
  }));
  writeFileSync(join(dir, "network.har"), JSON.stringify({ log: { entries } }));
  const start = Date.UTC(2026, 0, 1);
  const actions = [{ i: 0, t: start, pass: "pass1", kind: "start", page: "https://portal.example.com/article-1234.html" },
    { i: 1, t: start + 980, pass: "pass1", kind: "click", page: "https://portal.example.com/article-1234.html",
      el: { tag: "a", text: "Directory", href: "/entidad.php" } }];
  writeFileSync(join(dir, "actions.jsonl"), actions.map((a) => JSON.stringify(a)).join("\n"));
}

// one business label over two routes: the less frequent route must stay in the catalog as its own (partial) action
function writeSharedLabel(dir: string) {
  const table = (h: string) => `<table><tr><th>${h}</th><th>Date</th></tr><tr><td>Example</td><td>2026-01-01</td></tr></table>`;
  const page = (title: string, body: string) => `<!doctype html><title>${title}</title><main><h1>${title}</h1>${body}</main>`;
  const paths = [
    ["/regulations/search.php?type=law", page("Regulations", table("Regulation"))],
    ["/records/view.php?id=7", page("Record", table("Field"))],
    ["/regulations/search.php?type=decree", page("Regulations", table("Regulation"))],
    ["/records/view.php?id=9", page("Record", table("Field"))],
    ["/regulations/resolutions.php?year=2025", page("Resolutions", table("Resolution"))],
  ];
  const entries = paths.map(([path, text], i) => ({
    startedDateTime: new Date(Date.UTC(2026, 0, 1, 0, 0, i)).toISOString(), _resourceType: "document", _dadiPass: "pass1", _dadiAction: 0,
    request: { method: "GET", url: "https://portal.example.com" + path, headers: [] },
    response: { status: 200, headers: [], content: { mimeType: "text/html", text } },
  }));
  writeFileSync(join(dir, "network.har"), JSON.stringify({ log: { entries } }));
  writeFileSync(join(dir, "actions.jsonl"), JSON.stringify({ i: 0, t: Date.UTC(2026, 0, 1), pass: "pass1", kind: "start", page: "https://portal.example.com/" }));
}

function writeSiblingRoutes(dir: string) {
  const pages = [
    ["/rates/rate2025.html", "Annual rate", "42"],
    ["/rates/rate2026.html", "Annual rate", "43"],
    ["/rates/rate2027.html", "Other schema", "44"],
    ["/archive/rate2028.html", "Annual rate", "45"],
    ["/article-1234.html", "Annual rate", "46"],
  ];
  const site = "https://example.com";
  writeFileSync(join(dir, "network.har"), JSON.stringify({ log: { entries: pages.map(([path, header, value], i) => ({
    _resourceType: "document", startedDateTime: new Date(Date.UTC(2026, 0, 1, 0, 0, i)).toISOString(),
    request: { method: "GET", url: site + path, headers: [] },
    response: { status: 200, headers: [], content: { mimeType: "text/html",
      text: `<h1>Rate records</h1><table><tr><th>Period</th><th>${header}</th></tr><tr><td>January</td><td>${value}</td></tr></table>` } },
  })) } }));
}

function writeFilterResult(dir: string) {
  const start = Date.UTC(2026, 0, 5);
  const site = "https://portal.example.com";
  const table = '<table><tr><th>Name</th><th>Rate</th></tr><tr><td>Sample</td><td>10</td></tr>' +
    '<tr><td><table><tr><td><input name="download"></td></tr></table></td></tr></table>';
  const documents = '<a href="/a.pdf">Document A</a><a href="/b.pdf">Document B</a>';
  const rows = [
    { method: "POST", url: site + "/rate", body: "period=recent", text: table },
    { method: "GET", url: site + "/editions?when=04-01-2026", body: "", text: documents },
  ];
  const entries = rows.map((r, i) => ({
    _resourceType: "document", startedDateTime: new Date(start + 100 + i * 2000).toISOString(),
    request: { method: r.method, url: r.url, headers: [],
      ...(r.body ? { postData: { mimeType: "application/x-www-form-urlencoded", text: r.body } } : {}) },
    response: { status: 200, headers: [], content: { mimeType: "text/html", text: r.text } },
  }));
  const actions = [
    { kind: "start", t: start - 50, page: site + "/" },
    { kind: "intent", t: start, effect: "read", intent: "filter rates", form_action: site + "/rate", form_method: "POST" },
    { kind: "intent", t: start + 2000, effect: "read", intent: "filter by calendar date", navigation_action: rows[1].url, page: site + "/editions" },
  ];
  writeFileSync(join(dir, "network.har"), JSON.stringify({ log: { entries } }));
  writeFileSync(join(dir, "actions.jsonl"), actions.map(a => JSON.stringify(a)).join("\n"));
}

function writeMapperRegressions(dir: string) {
  const site = "https://example.com";
  const start = Date.parse("2026-01-01T00:00:00Z");
  const form = "application/x-www-form-urlencoded", json = "application/json";
  const entries = [
    { method: "POST", path: "/records", postData: { mimeType: form, text: "name=sample" }, mimeType: json, text: '{"saved":true}' },
    { method: "POST", path: "/records", postData: { mimeType: json, text: '{"name":"sample"}' }, mimeType: json, text: '{"saved":true}' },
    { method: "GET", path: "/download?report=annual", mimeType: "text/html", text: "", location: "/artifact/opaque" },
    { method: "GET", path: "/artifact/opaque", mimeType: "application/pdf", text: "" },
    { method: "GET", path: "/lookup?id=89", mimeType: "text/html",
      text: '<form><input name="search"><input type="hidden" name="csrf" value="nonce123"><p>Account balance is <output>42</output>.</p></form>' },
    { method: "POST", path: "/lookup", postData: { mimeType: form,
      text: "csrf=nonce123&javax.faces.source=search&javax.faces.partial.ajax=true&javax.faces.partial.render=search&search_query=sample" },
      mimeType: "application/xml", text: "<partial-response/>" },
  ].map((r, i) => ({
    _dadiAction: i, startedDateTime: new Date(start + i * 1000).toISOString(),
    request: { method: r.method, url: site + r.path, headers: [], ...(r.postData ? { postData: r.postData } : {}) },
    response: { status: r.location ? 302 : 200, headers: r.location ? [{ name: "Location", value: r.location }] : [],
      content: { mimeType: r.mimeType, text: r.text } },
  }));
  const actions = ["Save", "Save", "Download", "Open file", "Lookup", "Suggest"].map((text, i) => ({
    i, t: start + i * 1000, kind: i < 2 ? "submit" : "click", el: { tag: i < 2 ? "form" : "a", text },
  }));
  writeFileSync(join(dir, "network.har"), JSON.stringify({ log: { entries } }));
  writeFileSync(join(dir, "actions.jsonl"), actions.map(a => JSON.stringify(a)).join("\n"));
}

function writeGeneralistResults(dir: string) {
  const site = "https://example.test", start = Date.parse("2026-01-01T00:00:00Z");
  const html = "text/html", json = "application/json", form = "application/x-www-form-urlencoded";
  const content = (option: string, result: number) =>
    `<form><select name="period"><option value="red" ${option === "red" ? "selected" : ""}>Red</option>
    <option value="blue" ${option === "blue" ? "selected" : ""}>Blue</option></select>
    <button name="apply" value="submit-variant">Afficher</button></form>
    <table><tr><th>Name</th><th>Count</th></tr><tr><td>Sample</td><td>${result}</td></tr></table>`;
  type Recorded = [number, string, string, number, string, string, string?, number?, string?, Record<string, string>?];
  const rows: Recorded[] = [
    [0, "POST", "/entry", 303, html, "", "key=%3Csecret%3E", 0, undefined, { Location: "/home" }],
    [1, "GET", "/home", 200, html, "", undefined, 0, "document"],
    [30, "GET", "/widget", 200, json, "{}", undefined, 0, "xhr"],
    [31, "GET", "/status?k=42", 200, html, '<p>Results for 42 unavailable</p><a href="/">Return</a>', undefined, 1, "document"],
    [32, "GET", "/failed?k=42", 500, html, "<output>42</output>", undefined, 1, "document"],
    [33, "GET", "/records", 200, html, content("red", 30), undefined, 2, "document"],
    [34, "POST", "/records", 200, html, content("blue", 17), "period=blue&apply=submit-variant", 4, "document"],
    [35, "GET", "/export?variant=complete", 302, html, "", undefined, 5, "document", { Location: "/objects" }],
    [36, "GET", "/unrelated", 200, json, "{}"],
    [37, "GET", "/objects", 200, "application/zip", "", undefined, undefined, "document",
      { "Content-Type": "Application/ZIP; name=bundle" }],
    [38, "POST", "/submit", 303, html, "", "sample=1", undefined, undefined, { Location: "/result?id=217" }],
    [39, "GET", "/result?id=217", 200, html, '<p>Record 217</p><a href="/copy?id=217">Copy</a>'],
    [40, "GET", "/copy?id=217", 200, "application/pdf", ""],
    [41, "GET", "/directory", 200, html, '<table><tr><td><a href="/record?id=12">A</a></td></tr></table>'],
    [42, "GET", "/record?id=12", 200, html, '<span id="record">12</span>'],
    [43, "GET", "/record?id=43", 200, html, '<span id="record">43</span>'],
    [44, "GET", "/data?item=12", 200, json, '{"value":16}'],
    [45, "GET", "/widget?item=12", 200, json, "{}"],
    [46, "GET", "/file?item=12", 200, "application/pdf", ""],
    [47, "POST", "/records", 200, "text/xml",
      '<partial-response><changes><update id="result"><![CDATA[<span>42</span>]]></update></changes></partial-response>',
      "javax.faces.partial.ajax=true&javax.faces.source=box%3AbtnUpdate&javax.faces.partial.render=result"],
    [48, "POST", "/records", 200, "text/xml",
      '<partial-response><error/></partial-response>',
      "javax.faces.partial.ajax=true&javax.faces.source=box%3AbtnUpdate&javax.faces.partial.render=result"],
    [49, "GET", "/report?id=17", 302, html, "", undefined, undefined, "document", { Location: "/file" }],
    [50, "GET", "/file", 200, "application/pdf", ""],
    [51, "GET", "/report?id=22", 302, html, "", undefined, undefined, "document", { Location: "/file" }],
    [52, "GET", "/file", 200, "application/pdf", ""],
    [53, "GET", "/widget?item=13", 200, json, '{"value":17}', undefined, undefined, "fetch"],
    [54, "GET", "/lookup", 200, html, '<form><input name="entry"></form><p>Choose an entry.</p>'],
    [55, "GET", "/lookup?id=17", 200, html,
      '<form><input name="entry"><input type="hidden" name="state" value="nonce123"></form><p>The account has a credit of 42.</p>'],
    [56, "POST", "/lookup", 200, "text/xml", "<partial-response/>",
      "state=nonce123&javax.faces.source=entry&javax.faces.partial.ajax=true&javax.faces.partial.render=entry"],
    [57, "GET", "/quote?quantity=5200", 200, json, '{"value":42}', undefined, undefined, "xhr"],
    [58, "GET", "/quote/45601?at=2026-01-01", 200, json, '{"value":42}', undefined, undefined, "xhr"],
    [59, "GET", "/widget?record=9134", 200, json, '{"value":42}', undefined, undefined, "fetch"],
    [60, "POST", "/entry?record=9134", 200, html, "<p>Submitted.</p>",
      "quantity=5200&reference=45-601&record=9134", undefined, "document"],
  ];
  const referrers = new Map([[2, "/home"], [6, "/records"], [12, "/result?id=217"], [14, "/directory"], [15, "/directory"],
    [16, "/directory"], [17, "/directory"], [18, "/directory"], [25, "/directory"], [27, "/lookup"],
    ...[29, 30, 31, 32].map(i => [i, "/entry?record=9134"] as [number, string])]);
  const entries = rows.map(([seconds, method, path, status, mimeType, text, body, action, resource, headers], i) => ({
    _dadiAction: action, _resourceType: resource, startedDateTime: new Date(start + seconds * 1000).toISOString(),
    request: { method, url: site + path, headers: referrers.has(i) ?
      [{ name: "Referer", value: site + referrers.get(i) }] : [],
      ...(body ? { postData: { mimeType: form, text: body } } : {}) },
    response: { status, headers: Object.entries(headers || {}).map(([name, value]) => ({ name, value })),
      content: { mimeType, text } },
  }));
  const actions = [
    { t: start + 29000, kind: "click", page: site + "/home", el: { tag: "button", text: "Submit" } },
    { t: start + 31000, kind: "click", page: site + "/home", el: { tag: "a", href: "/other" } },
    { t: start + 33000, kind: "click", page: site + "/home", el: { tag: "a", href: "/records" } },
    { t: start + 34000, kind: "click", page: site + "/records",
      el: { tag: "button", type: "submit", form: "/records", name: "apply", text: "Afficher" } },
    { t: start + 34001, kind: "submit", page: site + "/records", el: { tag: "form" } },
    { t: start + 35000, kind: "click", page: site + "/records", el: { tag: "a", href: "/export?variant=complete" } },
  ];
  writeFileSync(join(dir, "network.har"), JSON.stringify({ log: { entries } }));
  writeFileSync(join(dir, "actions.jsonl"), actions.map((action, i) => JSON.stringify({ ...action, i })).join("\n"));
}

for (const c of CASES) {
  if (c.files.some(([src]) => !existsSync(src))) { console.log(`${c.name}: capture missing, skipped`); continue; }
  const task = c.taskFile ? readFileSync(c.taskFile, "utf8") : c.task;
  const actions = c.taskFile ? lastLine(c.taskFile) : c.actions;
  for (const impl of ["py", "ts"]) {
    const dir = join(base, impl, c.name);
    mkdirSync(dir, { recursive: true });
    for (const [src, dst] of c.files) copyFileSync(src, join(dir, dst));
    if (c.name === "literal-pages" || c.name === "acronym-focus") writeLiteralPages(dir);
    if (c.name === "shared-label") writeSharedLabel(dir);
    if (c.name === "filter-result") writeFilterResult(dir);
    if (c.name === "sibling-routes") writeSiblingRoutes(dir);
    if (c.name === "mapper-regressions") writeMapperRegressions(dir);
    if (c.name === "generalist-results") writeGeneralistResults(dir);
    const registry = join(base, impl, "registry.json");
    const dump = c.name === "generalist-results" ? join(dir, "openai-payloads.jsonl") : undefined;
    if (impl === "py") {
      const args = [join(M, "mapper.py"), dir, "--decider", "rules", "--quiet", "--registry", registry];
      if (dump) args.push("--dump-decisions", dump);
      if (c.site) args.push("--site", c.site);
      if (c.taskFile) args.push("--task-file", c.taskFile, "--actions", actions!);
      else if (task) args.push("--task", task);
      if (!c.taskFile && actions) args.push("--actions", actions);
      const p = spawnSync("python3", args, { encoding: "utf8", env: { ...process.env, OPENAI_API_KEY: "", OPENROUTER_API_KEY: "" } });
      if (p.status !== 0) { console.log(`${c.name}: python mapper failed\n${p.stderr.slice(-800)}`); failures++; }
    } else {
      await runPipeline({ captureDir: dir, task, actions, site: c.site, decider: "rules", quiet: true, registry, dump, log: () => {} });
    }
  }
  if (c.name === "generalist-results") {
    const [py, ts] = ["py", "ts"].map(impl => JSON.parse(readFileSync(join(base, impl, c.name, "openai-payloads.jsonl"), "utf8")));
    assert.deepEqual(ts, py);
    const { body } = ts, trace = body.input[1].content[1].data.trace;
    const state = (i: number) => trace.find((row: any) => row.index === i).evidence;
    assert.deepEqual(state(6).response.result_diff, { rows_added: 1, rows_removed: 1, fields_changed: ["period"] });
    assert.match(state(6).response.result_excerpt, /Sample 17/);
    assert.equal(state(6).request.body.period, "blue");
    assert.equal(state(6).trigger.source, "submit_control");
    assert.deepEqual(state(6).response.tables, [{ columns: ["Name", "Count"], data_rows: 1 }]);
    assert.ok(state(6).submitted_controls.some((field: any) => field.field === "period" && field.type === "select"));
    assert.equal(state(3).result_assessment, "uncertain");
    assert.deepEqual(state(9).response.redirect_lineage, [{ method: "GET", status: 302, direction: "from" }]);
    assert.equal(state(11).response.result_excerpt, "Record 217 Copy");
    assert.equal(state(6).result_assessment, "uncertain");
    assert.ok(body.questions.some((q: any) => q.name === "r6_critical"));
    assert.equal(state(27).result_assessment, "uncertain");
    assert.equal(state(27).response.result_excerpt, "The account has a credit of 42.");
    assert.ok(body.questions.some((q: any) => q.name === "r27_critical"));
    for (const index of [16, 18, 19, 29, 30]) assert.ok(!body.questions.some((q: any) => q.name === `r${index}_critical`));
    for (const index of [17, 20, 25, 31]) assert.ok(body.questions.some((q: any) => q.name === `r${index}_critical`));
    const parsed = readOpenaiTrace({ answers: [
      { name: "r3_role", type: "choice", choice: "business_read", confidence: 0.9 },
      { name: "r3_critical", type: "predicate", probability: false },
      { name: "r3_evidence", type: "choice", choice: "response", confidence: 0.8 },
      { name: "r6_critical", type: "predicate", probability: 0.1 },
    ] }, body, [], ROLES, VERBS);
    assert.equal(parsed.get(3)?.role, "business_read");
    assert.equal(parsed.get(3)?.fields.critical.reason, "invalid_probability");
    assert.deepEqual(parsed.get(3)?.decision_evidence, { kind: "response", confidence: 0.8 });
    assert.equal(parsed.get(6)?.critical, 0.1);
  }
  for (const f of FILES) {
    const a = JSON.parse(readFileSync(join(base, "py", c.name, f), "utf8"));
    const b = JSON.parse(readFileSync(join(base, "ts", c.name, f), "utf8"));
    if (c.name === "literal-pages" && f === "decisions_per_request.json") {
      assert.deepEqual(a.map((r: any) => [r.path_template ?? "", r.critical, r.role]), [
        ["/article-1234.html", false, "form_page"],
        ["/entidad.php", true, "business_read"],
        ["/records/company-1234.html", true, "business_read"],
        ["/records/company-5678.html", true, "business_read"],
        ["/article-5678.html", false, "form_page"],
        ["", false, "filtered"],
        ["/fees", false, "form_page"],
        ["/downloads", true, "business_read"],
        ["/institutions/filter", false, "form_page"],
        ["/news", false, "form_page"],
        ["/info", false, "form_page"],
        ["/annual-report", false, "form_page"],
      ]);
      assert.equal(a[5].reason, "static");
    }
    if (c.name === "sibling-routes" && f === "decisions_per_request.json")
      assert.deepEqual(a.map((r: any) => r.path_template), [
        "/rates/rate{route_value}.html", "/rates/rate{route_value}.html", "/rates/rate2027.html",
        "/archive/rate2028.html", "/article-1234.html",
      ]);
    if (c.name === "sibling-routes" && f === "replay.json") {
      const operation: any = Object.values(a.operations).find((op: any) => op.inputs.route_value);
      assert.deepEqual(operation.inputs.route_value.values, ["2025", "2026"]);
      assert.equal(operation.steps.filter((s: any) => s.fields["path.2"]).length, 1);
    }
    if (c.name === "acronym-focus" && f === "decisions_per_request.json") {
      assert.deepEqual(a.slice(-2).map((r: any) => [r.path_template, r.critical]), [
        ["/info", false],
        ["/annual-report", true],
      ]);
    }
    if (c.name === "shared-label" && f === "handoff.json") {
      assert.deepEqual(a.actions.map((x: any) => [x.meaning.name, x.status, x.requests.map((r: any) => r.url)]), [
        ["search regulations", "complete", ["https://portal.example.com/regulations/search.php"]],
        ["search regulations (resolutions.php)", "partial", ["https://portal.example.com/regulations/resolutions.php"]],
        ["view record", "complete", ["https://portal.example.com/records/view.php"]],
      ]);
      assert.match(a.actions[1].gaps[0], /same business action as act_\d+ \("search regulations"\)/);
    }
    if (c.name === "filter-result" && f === "decisions_per_request.json") {
      assert.deepEqual(a.map((r: any) => [r.critical, r.verb]), [[true, "read"], [true, "read"]]);
    }
    if (c.name === "filter-result" && f === "handoff.json") {
      assert.ok(a.actions.some((action: any) => action.bindings.some(
        (binding: any) => binding.source === "caller" && binding.target.endsWith(".query.when")
      )));
    }
    if (c.name === "mapper-regressions" && f === "replay.json") {
      for (const replay of [a, b]) {
        const operations: any[] = Object.values(replay.operations);
        assert.deepEqual(operations.filter(op => op.steps.length).map(op => op.steps.map((s: any) => s.har_index)),
          [[0], [1], [2], [4]]);
        const download = operations.find(op => op.steps[0]?.har_index === 2);
        assert.ok(download.inputs.report);
        assert.equal(download.steps[0].response.mime, "application/pdf");
      }
    }
    if (c.name === "selection-trigger" && f === "decisions_per_request.json") {
      for (const rows of [a, b]) {
        assert.deepEqual([0, 14, 28, 42].map(i => [rows[i].role, rows[i].verb, rows[i].critical]),
          [["form_page", "read", false], ["business_read", "read", true],
            ["form_page", "read", false], ["business_read", "read", true]]);
      }
    }
    if (c.name === "selection-trigger" && f === "handoff.json") {
      for (const handoff of [a, b]) {
        const requests = handoff.actions.flatMap((action: any) => action.requests).filter((r: any) => r.har_index != null);
        assert.deepEqual(requests.filter((r: any) => [14, 42].includes(r.har_index))
          .map((r: any) => [r.har_index, r.trigger.action_index, r.trigger.source, r.trigger.control.label]),
          [[14, 6, "submit_control", "Buscar"], [42, 14, "submit_control", "Buscar"]]);
      }
    }
    if (c.name === "generalist-results" && f === "decisions_per_request.json") {
      for (const rows of [a, b]) {
        assert.deepEqual([2, 3, 4, 5, 6, 7].map(i => rows[i].role),
          ["ui_support", "form_page", "form_page", "business_read", "business_read", "business_read"]);
        assert.equal(rows[2].trigger.source, "recorded");
        assert.equal(rows[3].trigger, undefined);
        assert.equal(rows[6].trigger.source, "submit_control");
        assert.deepEqual([11, 14, 15].map(i => rows[i].role), ["business_read", "business_read", "form_page"]);
        assert.deepEqual([21, 23].map(i => rows[i].critical), [true, true]);
      }
    }
    if (c.name === "generalist-results" && f === "replay.json") {
      for (const replay of [a, b]) {
        const operations: any[] = Object.values(replay.operations);
        assert.ok(operations.some(op => op.steps.map((s: any) => s.har_index).join() === "5"));
        assert.ok(operations.some(op => op.steps.map((s: any) => s.har_index).join() === "6"));
        const download = operations.find(op => op.steps[0]?.har_index === 7);
        assert.equal(download.steps[0].response.mime, "application/zip");
        assert.ok(!operations.some(op => op.steps.some((step: any) => step.har_index === 9)));
      }
    }
    if (f === "decisions_per_request.json" && (c.name === "operator" || c.name === "admissions")) {
      const index = c.name === "operator" ? 19 : 15;
      for (const rows of [a, b]) assert.deepEqual([rows[index].role, rows[index].critical], ["ui_support", false]);
    }
    if (f === "mapping.json") { delete a.registry; delete b.registry; }
    const ds = diff(a, b);
    failures += ds.length ? 1 : 0;
    console.log(`${c.name}/${f}: ${ds.length ? `${ds.length}+ differences` : "OK"}`);
    for (const d of ds.slice(0, 6)) console.log("   ", d);
  }
}
const ds = diff(JSON.parse(readFileSync(join(base, "py", "registry.json"), "utf8")), JSON.parse(readFileSync(join(base, "ts", "registry.json"), "utf8")));
failures += ds.length ? 1 : 0;
console.log(`registry: ${ds.length ? ds.slice(0, 6).join("; ") : "OK"}`);
rmSync(base, { recursive: true, force: true });
console.log(failures ? `PARITY FAILED (${failures})` : "PARITY OK");
process.exitCode = failures ? 1 : 0;
