// DADI generalist mapping: HAR (+ optional action log) + description of the person's job -> business actions.
//
// Principle: the code only holds universal rules (valid for any site and stack, in universal.ts). Everything that
// depends on the site is decided by a Decisions API (OpenAI gpt-6-luna, or Jev) from the HAR and the task.
//   1. Universal rules drop static assets, trackers, telemetry, anti-bot endpoints, language switches, polling.
//   2. Each remaining request is described compactly (request state).
//   3. The decider answers per request: role, critical, real verb, business action. Without a key: the baseline.
//   4. Dependency closure: whatever feeds a critical request is critical too.
//   5. Fields are classified with universal rules (parameter, page_state, dependency, session, button, ...).
//   6. Steps are grouped into business actions; each gets its act_N id and revision from the registry.
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { basename, join, resolve } from "node:path";
import { decodeHTML } from "entities";
import * as U from "./universal.js";
import * as D from "./deciders.js";
import { asciiFold, finditer, isDict, isScalar, isStr, parseQsl, pyDumps, pyStr, urlsplit } from "./py.js";

export const OPAQUE = 60; // values longer than this are treated as opaque tokens
const plen = (s: string) => Array.from(s).length;

export const ROLES: Record<string, string> = {
  business_write: "Changes business data: creates, modifies, deletes, submits, attaches, approves or voids something.",
  business_read: "Fetches business data the person needs: search, list, detail, download, report.",
  auth: "Log in or log out, tokens, session refresh.",
  form_page: "Loads a screen or form whose content (tokens, hidden fields, ids) is needed by the next step.",
  ui_support: "Interface helper: dependent dropdowns, UI autocomplete, menus, opening modals, translations, visual paging.",
  noise: "Telemetry, keepalive, polling, counters, assets, or nothing useful to automate.",
};
export const VERBS: Record<string, string> = {
  create: "Creates a new record.", read: "Only queries or downloads data.",
  update: "Modifies an existing record, including a status change.", delete: "Deletes or voids a record.",
  auth: "Session.", none: "Not a business operation.",
};
// Verbs of the action list the person gives (language, not site). Only the baseline (no decider) uses them.
const ACTION_VERBS: [string, RegExp][] = [
  ["auth", /iniciar sesi|cerrar sesi|log ?in|log ?out|ingresar al sistema|salir del sistema/],
  ["read", /^(buscar|ver|consultar|listar|exportar|imprimir|descargar|revisar|obtener|validar|search|get|list|view|export|print|download|find)\b/],
  ["create", /^(crear|agregar|ingresar|registrar|reservar|agendar|emitir|adjuntar|subir|nuevo|nueva|generar|create|add|new|book|upload)\b/],
  ["update", /^(editar|cambiar|modificar|actualizar|aprobar|asignar|reagendar|confirmar|update|edit|change|approve|assign)\b/],
  ["delete", /^(eliminar|anular|borrar|cancelar|rechazar|quitar|delete|remove|cancel|void|reject)\b/],
];

export function actionVerb(name: string | null | undefined): string | null {
  const n = (name || "").trim().toLowerCase();
  for (const [verb, rx] of ACTION_VERBS) if (rx.test(n)) return verb;
  return null;
}

/** Python truthiness. */
export const truthy = (v: any) =>
  !(v === null || v === undefined || v === false || v === 0 || v === "" || (Array.isArray(v) && !v.length) || (isDict(v) && !Object.keys(v).length));

// ---------------------------------------------------------------- loading
export type Entry = any;

/** Every .har in the folder (one or more passes) and their action logs. */
export function load(captureDir: string): { entries: Entry[]; actions: any[] } {
  const names = readdirSync(captureDir).sort();
  let hars = names.filter((f) => f.endsWith(".har"));
  if (hars.includes("network.har")) hars = ["network.har", ...hars.filter((h) => h !== "network.har")];
  const entries: Entry[] = [], actions: any[] = [];
  hars.forEach((hn, run) => {
    const har = JSON.parse(readFileSync(join(captureDir, hn), "utf8"));
    const es: Entry[] = har.log.entries;
    es.forEach((e, n) => {
      e._idx = run === 0 ? n : 100000 * run + n;
      e._run = run;
    });
    es.sort((a, b) => (a.startedDateTime < b.startedDateTime ? -1 : a.startedDateTime > b.startedDateTime ? 1 : 0));
    entries.push(...es);
    const stem = hn.slice(0, -4).replace("network", "");
    const ap = join(captureDir, `actions${stem}.jsonl`);
    if (existsSync(ap)) {
      readFileSync(ap, "utf8").split("\n").forEach((line, i) => {
        if (line.trim()) actions.push({ ...JSON.parse(line), _run: run, _line_index: i });
      });
    }
  });
  return { entries, actions };
}

export const isoMs = (s: string) => Date.parse(s);

export function bodyText(content: any): [string, Buffer] {
  const t: string = content?.text || "";
  if (content?.encoding === "base64") {
    try {
      const raw = Buffer.from(t, "base64");
      return [raw.toString("utf8"), raw];
    } catch {
      return ["", Buffer.alloc(0)];
    }
  }
  return [t, Buffer.from(t, "utf8")];
}

export function siteOf(host: string | null | undefined): string {
  const h = (host || "").split(":")[0];
  if (/^[\d.]+$/.test(h) || h === "localhost") return host || "";
  return h.split(".").slice(-2).join(".");
}

const hostnameOf = (netloc: string) => {
  let h = netloc.includes("@") ? netloc.slice(netloc.lastIndexOf("@") + 1) : netloc;
  if (h.startsWith("[")) return h.slice(1, h.indexOf("]")).toLowerCase();
  h = h.split(":")[0];
  return h.toLowerCase();
};

export function parseBody(req: any): [string | null, any] {
  const pd = req.postData || {};
  const txt: string = pd.text || "", mime: string = pd.mimeType || "";
  if (mime.includes("json") || txt.trim().startsWith("{") || txt.trim().startsWith("[")) {
    try {
      return ["json", JSON.parse(txt)];
    } catch { /* not JSON */ }
  }
  if (mime.includes("multipart/form-data")) {
    const fields: Record<string, string> = {};
    for (const m of finditer(/name="([^"]+)"\r?\n\r?\n([^\r\n]*)/, txt)) fields[m[1]] = m[2];
    const files = finditer(/filename="([^"]+)"/, txt).map((m) => m[1]);
    if (files.length) fields["<file>"] = files.join(", ");
    return ["multipart", fields];
  }
  if (mime.includes("x-www-form-urlencoded") || (txt && txt.includes("=") && !txt.includes("\n") && !txt.includes(" "))) {
    return ["form", Object.fromEntries(parseQsl(txt, true))];
  }
  if (pd.params && pd.params.length) {
    const o: Record<string, string> = {};
    for (const p of pd.params) o[p.name] = p.value ?? "";
    return ["form", o];
  }
  return txt ? ["raw", txt.slice(0, 2000)] : [null, null];
}

function beaconBody(req: any): Record<string, any> {
  const [kind, body] = parseBody(req);
  return kind === "form" && isDict(body) ? body : {};
}

export function universalFilter(entries: Entry[], siteHost: string): [Entry[], Record<string, number>] {
  const kept: Entry[] = [];
  const dropped: Record<string, number> = {};
  for (const e of entries) {
    const drop = (k: string) => { e._filter_reason = k; dropped[k] = (dropped[k] || 0) + 1; };
    const req = e.request, res = e.response;
    const url: string = req.url, method = String(req.method).toUpperCase();
    const sp = urlsplit(url);
    const mime: string = res.content?.mimeType || "";
    const rtxt: string = res.content?.text || "";
    let rj: any = null;
    if ((rtxt.trim().startsWith("{") || rtxt.trim().startsWith("[")) && rtxt.length < 200000) {
      try { rj = JSON.parse(rtxt); } catch { rj = null; }
    }
    if (!url.startsWith("http")) drop("no_http");
    else if (method === "OPTIONS") drop("preflight");
    else if (U.isTrackerHost(sp.netloc)) drop("tracker");
    else if (U.firstPartyTelemetry(method, sp.netloc, sp.path, sp.query, res.status, rtxt, rj) ||
      U.timingBeacon({ ...Object.fromEntries(parseQsl(sp.query, true)), ...beaconBody(req) })) drop("telemetry");
    else if (U.antibot(sp.path)) drop("antibot");
    else if (U.languageSwitch(method, sp.path, sp.query, res.status)) drop("language_switch");
    else if ((method === "GET" || method === "HEAD") && (U.STATIC_EXT.test(sp.path) || U.STATIC_MIME.test(mime) || U.staticDocument(sp.path, sp.query))) drop("static");
    else if (siteHost && siteOf(sp.netloc) !== siteOf(siteHost) && siteOf(hostnameOf(sp.netloc)) !== siteOf(siteHost)) drop("third_party");
    else if (res.status === 0 || res.status === -1) drop("failed");
    else if (method === "GET" && (res.status === 204 || res.status === 304)) drop("no_content");
    else kept.push(e);
  }
  return [kept, dropped];
}

/** Readable body for the decider and the report: trims opaque tokens, caps size. */
export function redact(obj: any, depth = 0): any {
  if (depth > 4) return "…";
  if (Array.isArray(obj)) return obj.slice(0, 3).map((x) => redact(x, depth + 1));
  if (isDict(obj)) {
    const o: Record<string, any> = {};
    for (const [k, v] of Object.entries(obj).slice(0, 40)) o[k] = redact(v, depth + 1);
    return o;
  }
  if (isStr(obj) && plen(obj) > OPAQUE) return `<opaque token ${plen(obj)} chars>`;
  return obj;
}

export function summarizeResponse(c: Call): string {
  if (c.res_json !== null && c.res_json !== undefined) return pyDumps(redact(c.res_json), { ensureAscii: false }).slice(0, 700);
  const t = c.res_text;
  if (c.res_mime.includes("html") || c.res_mime.includes("xml")) {
    const title = /<title>([\s\S]*?)<\/title>/i.exec(t);
    let visible = t.replace(/<(script|style)\b[^>]*>.*?<\/\1>/gis, " ").replace(/<[^>]+>/g, " ");
    visible = visible.replace(/<!\[CDATA\[|\]\]>/g, " ").replace(/\s+/g, " ").trim();
    const hidden = finditer(/<input[^>]*type=["']?hidden[^>]*name=["']([^"']+)/i, t).map((m) => m[1]);
    return pyDumps({ title: title ? title[1].trim() : null, visible_text: visible.slice(0, 400), hidden_inputs: hidden.slice(0, 10) }, { ensureAscii: false });
  }
  const extra: Record<string, string> = {};
  for (const k of ["location", "content-disposition"]) if (k in c.res_hdr) extra[k] = c.res_hdr[k];
  return pyDumps({ mime: c.res_mime, ...extra, text: t.replace(/<[^>]+>/g, " ").slice(0, 300) }, { ensureAscii: false });
}

// ---------------------------------------------------------------- correlation with the action log (optional)
/** The current intent (until the next one) wins; otherwise the last click/submit within the window. */
export function correlate(tMs: number, run: number, actions: any[], windowMs: number): any {
  let it: any = null, best: any = null;
  for (const a of actions) {
    if ((a._run ?? 0) !== run) continue;
    if (a.t > tMs + 150) break;
    if (a.kind === "intent") it = a;
    else if (["click", "submit", "navigate", "start"].includes(a.kind) && tMs - a.t <= windowMs) best = a;
  }
  return it || best;
}

export function actionLabel(a: any): string | null {
  if (!a) return null;
  if (a.kind === "intent") return `intent: ${String(a.intent).replace(/\s+/g, " ").trim()}`;
  if (a.kind === "navigate" || a.kind === "start") return `navigation to ${urlsplit(a.page).path}`;
  const el = a.el || {};
  const txt = el.text || el.field_label || el.name || el.id || el.tag;
  return `${a.kind} on ${pyStr(el.tag ?? null)} "${typeof txt === "string" ? txt.replace(/\s+/g, " ").trim() : pyStr(txt ?? null)}"`;
}

type Trigger = { run: number; action_index: number; kind: string; source: string; control?: Record<string, string> };

function requestTrigger(entry: Entry, recorded: any, actions: any[], referer: string | undefined, t: number, window: number): Trigger | null {
  const initiator = entry._initiator || {};
  if (["parser", "preload", "preflight"].includes(initiator.type)) return null;
  const { url, method } = entry.request;
  const normalized = (value: unknown, base = url, pathOnly = false) => {
    if (typeof value !== "string" || !value) return null;
    const target = withoutFragment(value, base);
    if (!target || !/^https?:/.test(target)) return null;
    return pathOnly ? target.split("?")[0] : target;
  };
  const destination = normalized(url);
  if (!destination) return null;
  const eventTarget = (event: any): [string | null, string | null] => {
    const el = event.el || {}, page = event.page || url;
    if (["navigate", "start"].includes(event.kind)) return [normalized(event.page), destination];
    const href = el.href || event.href;
    if (href) return [normalized(href, page), destination];
    const pathOnly = String(method).toUpperCase() === "GET";
    if (el.form && ["submit", "image"].includes(el.type)) {
      return [normalized(el.form, page, pathOnly), normalized(url, url, pathOnly)];
    }
    return [null, destination];
  };
  const targetMatches = (event: any) => {
    const [target, request] = eventTarget(event);
    return target !== null && target === request;
  };
  const hasNoTarget = (event: any) => eventTarget(event)[0] === null;
  const recent = actions.filter(a => a._run === entry._run &&
    (!entry._dadiPass || a.pass == null || a.pass === entry._dadiPass) && t - a.t >= -150 && t - a.t <= window);
  const controls = ["click", "submit", "change", "key"];
  let chosen: any, source = "";
  if (recent.includes(recorded) && (targetMatches(recorded) || (controls.includes(recorded.kind) && hasNoTarget(recorded)))) {
    chosen = recorded;
    source = targetMatches(recorded) ? "target" : "recorded";
    if (recorded.kind === "submit") {
      const click = recent.slice(0, recent.indexOf(recorded)).reverse().find(a =>
        a.kind === "click" && recorded.t - a.t >= 0 && recorded.t - a.t <= 150 &&
        a.page === recorded.page && targetMatches(a));
      if (click) { chosen = click; source = "submit_control"; }
    }
  } else {
    const sourcePage = normalized(referer || initiator.url);
    recent.reverse();
    chosen = recent.find(a => [...controls, "navigate", "start"].includes(a.kind) && targetMatches(a));
    if (chosen) source = "target";
    else if (sourcePage) {
      chosen = recent.find(a => ["click", "submit", "key"].includes(a.kind) && hasNoTarget(a) && normalized(a.page) === sourcePage);
      if (chosen) source = referer ? "referer" : "initiator";
    }
  }
  if (!chosen) return null;
  const el = chosen.el || {};
  const label = el.field_label || (el.tag !== "form" ? el.text : null);
  const control: Record<string, string> = {};
  for (const key of ["selector", "tag", "type", "id", "name"]) {
    if (typeof el[key] === "string" && el[key]) control[key] = el[key];
  }
  if (typeof label === "string" && label) control.label = label;
  return { run: entry._run, action_index: Number.isInteger(chosen.i) ? chosen.i : chosen._line_index, kind: chosen.kind, source,
    ...(Object.keys(control).length ? { control } : {}) };
}

// ---------------------------------------------------------------- dependencies (universal)
export const TOKEN_HEADER = /token|csrf|xsrf|authorization|api-key|apikey/i;

export type Call = {
  t: number; idx: number; run: number; method: string; url: string; scheme: string; host: string; path: string;
  req_headers: Record<string, string>; referer: string | null; content_type: string | null; req_kind: string | null; req_body: any;
  status: number; res_headers: [string, string][]; res_hdr: Record<string, string>; res_mime: string; res_json: any;
  res_text: string; res_size: number; sends_secret: boolean; ui_action: string | null; ui_event: string | null;
  trigger?: Trigger | null;
  /** "read" when the explorer submitted the triggering form because it judged it read-only (search, filter, calculator). */
  ui_effect?: string | null;
  ui_filter?: boolean;
  capture_pass?: string | null; resource_type?: string | null; targeted_ui?: boolean;
  html_evidence?: ReturnType<typeof htmlEvidence>; target_links?: Set<string>;
  form_state_only?: boolean;
  download_redirect_to?: number; download_redirect_from?: number;
  login_bootstrap?: boolean;
  selection_query?: boolean; selection_default?: boolean; selection_preparation?: boolean;
  response_context?: { content_type: string; redirect_lineage?: RedirectEvidence[];
    result_excerpt?: string; excerpt_basis?: string; changed_prose?: boolean;
    tables?: { columns: string[]; data_rows: number }[];
    result_diff?: { rows_added: number; rows_removed: number; fields_changed: string[] } };
  decider_trigger?: Omit<Trigger, "run">;
  decider_query?: Record<string, string>;
  record_links_from?: number[];
  linked_records_followed?: number;
  partial_interaction?: string; command_effect?: string; opens_dialog?: boolean;
  polling?: boolean; prev?: string | null; next?: string | null; depends_on?: { field: string; from_call: number; from_response_path: string }[];
  decision?: any; critical?: boolean; critical_reason?: string;
  route_sibling?: RouteSibling;
};

type RouteSibling = { position: number; path_prefix: string; path_suffix: string; sample: string; values: string[] };

function requestValues(c: Call): [string, string][] {
  const sp = urlsplit(c.url);
  const route = c.path.split("/");
  const vals: [string, string][] = sp.path.split("/").flatMap((s, i) => route[i] === "{id}" ? [[`path.${i}`, s]] : []);
  for (const [k, v] of parseQsl(sp.query)) vals.push(["query." + k, v]);
  if (c.req_body && typeof c.req_body === "object") for (const [p, v] of U.leafValues(c.req_body)) vals.push(["body." + p, v]);
  for (const [h, v] of Object.entries(c.req_headers)) if (TOKEN_HEADER.test(h)) vals.push(["header." + h, v.replace(/^(Bearer|Token|Basic)\s+/, "")]);
  return vals;
}

function withoutFragment(url: string, base?: string) {
  try { const u = new URL(url, base); u.hash = ""; return u.href; } catch { return null; }
}

function consumes(field: string, rpath: string, value: string, source: Call, consumer: Call) {
  if (rpath.startsWith("html.link.") || rpath.startsWith("location.")) {
    return /^(query|path)\./.test(field) && source.target_links!.has(withoutFragment(consumer.url) || "") &&
      (!rpath.startsWith("location.") || (source.status >= 300 && source.status < 400)) &&
      (!rpath.startsWith("html.link.") || !consumer.referer || consumer.referer === source.url) &&
      (field.startsWith("path.") || field.slice(6) === rpath.replace(/^(html\.link|location)\./, ""));
  }
  if (rpath === "set-cookie") return false;
  const fieldName = field.replace(/^(body|query|header)\./, "").toLowerCase();
  if (/^(html\.input|xml\.update|delta)\./.test(rpath)) {
    const name = rpath.replace(/^(html\.input|xml\.update|delta)\./, "").toLowerCase();
    return /^(body|query)\./.test(field) && fieldName === name &&
      (TOKEN_HEADER.test(name) || /^(?:__|javax\.faces\.|jakarta\.faces\.)/.test(name) ||
        ((source.url === consumer.referer || urlsplit(source.url).path === urlsplit(consumer.url).path) &&
          U.parseControls(source.res_text).some((control) => control.name.toLowerCase() === name && control.type === "hidden")));
  }
  const name = rpath.replace(/\]+$/, "").split(/[.\[\]]/).at(-1)!.toLowerCase();
  const identifier = /(?:^|[_-])(?:id|key|rut|uuid|guid)$|(?:Id|ID)$|token|csrf|xsrf/.test(rpath);
  return (identifier || TOKEN_HEADER.test(name)) &&
    (fieldName === name || field.startsWith("path.") || (field.startsWith("header.") && TOKEN_HEADER.test(name))) &&
    (/^\d+$/.test(value) || plen(value) >= 8);
}

export function findDependencies(calls: Call[]) {
  const seen = new Map<string, [number, string][]>();
  calls.forEach((c, i) => {
    const deps: Call["depends_on"] = [];
    const links = [...c.res_text.matchAll(/\bhref\s*=\s*(["'])(.*?)\1/gi)].map((m) => m[2]);
    if (c.res_hdr.location) links.push(c.res_hdr.location);
    c.target_links = new Set(links.map((link) => withoutFragment(decodeHTML(link), c.url)).filter((u): u is string => u !== null));
    const scope = (v: string) => JSON.stringify([c.run, c.capture_pass ?? null, v]);
    for (const [field, v] of requestValues(c)) {
      if (plen(v) < 4 || ["true", "false", "null", "none"].includes(v.toLowerCase()) || v === U.SECRET_MARK || v === U.USER_MARK) continue;
      const providers = seen.get(scope(v)) || [];
      for (let k = providers.length - 1; k >= 0; k--) {
        const [j, rpath] = providers[k];
        if (consumes(field, rpath, v, calls[j], c)) {
          deps.push({ field, from_call: j, from_response_path: rpath });
          break;
        }
      }
    }
    c.depends_on = deps;
    for (const [p, v] of U.responseValues(c.res_text, c.res_mime, c.res_headers)) {
      const key = scope(v);
      if (!seen.has(key)) seen.set(key, []);
      seen.get(key)!.push([i, p]);
    }
  });
  return calls;
}

// ---------------------------------------------------------------- decision: Decisions API or universal baseline
const words = (t: string | null | undefined) => new Set((t || "").toLowerCase().match(/[a-záéíóúñ]{4,}/g) || []);
const titleOf = (html: string) => Array.from(decodeHTML(/<title\b[^>]*>(.*?)<\/title>/is.exec(html)?.[1] || "").trim()).slice(0, 200).join("");
const NON_TASK = new Set("https porta pagin page para from with busca consu searc list mostr resul cargo datos using sobre duran".split(" "));
const taskTerms = (text: string) => new Set([...words(decodeHTML(text))].map((w) => w.slice(0, 5)).filter((w) => !NON_TASK.has(w)));
const acronyms = (text: string) => [...decodeHTML(text).matchAll(/(?<![\p{L}\p{N}_])[A-Z]{2,3}(?![\p{L}\p{N}_])/gu)]
  .map((m) => m[0].toLowerCase());

function observedFilter(event: any, url: string, method: string, resourceType: string | undefined, t: number, window: number) {
  if (!event || event.kind !== "intent" || event.effect !== "read" || t - event.t < -150 || t - event.t > window) return false;
  const target = urlsplit(url);
  if (event.navigation_action) {
    const source = urlsplit(event.page || "");
    return method === "GET" && resourceType === "document" && !!target.query &&
      source.scheme === target.scheme && source.netloc === target.netloc &&
      withoutFragment(event.navigation_action) === withoutFragment(url);
  }
  if (event.form_action) {
    const action = urlsplit(event.form_action);
    return event.form_method === method && action.scheme === target.scheme && action.netloc === target.netloc &&
      action.path === target.path && (method === "GET" || action.query === target.query);
  }
  const legacy = /^form ".*" (GET|POST) (\/.*)$/.exec(event.intent || "");
  return !!(legacy && legacy[1] === method && legacy[2] === target.path && resourceType === "document");
}

function resultRows(html: string) {
  const tables: string[][] = [];
  const results = new Map<number, string[][]>();
  let pos = 0;
  for (const m of html.matchAll(/<\/?table\b[^>]*>/gi)) {
    tables.at(-1)?.push(html.slice(pos, m.index));
    pos = m.index + m[0].length;
    if (m[0].toLowerCase().startsWith("<table")) tables.push([]);
    else if (tables.length) {
      let headings = false;
      const rows = new Map<number, string[][]>();
      for (const [, row] of tables.pop()!.join("").matchAll(/<tr\b[^>]*>(.*?)<\/tr>/gis)) {
        if (/<(?:input|select|textarea|button)\b/i.test(row)) continue;
        const cells = [...row.matchAll(/<(td|th)\b[^>]*>(.*?)<\/\1>/gis)];
        const values = cells.map(([, , value]) => decodeHTML(value.replace(/<[^>]+>/g, "")).trim());
        if (cells.length < 2 || !values.every(Boolean)) continue;
        if (cells.some(([, tag]) => tag.toLowerCase() === "th")) headings = true;
        else {
          if (!rows.has(cells.length)) rows.set(cells.length, []);
          rows.get(cells.length)!.push(values);
        }
      }
      for (const [width, values] of rows) {
        if (values.length >= (headings ? 1 : 3)) results.set(width, [...(results.get(width) || []), ...values]);
      }
    }
  }
  return results;
}

function hasResultRows(html: string) {
  return resultRows(html).size > 0;
}

function htmlEvidence(c: Call, task: string, actions: string[]): Partial<{
  title: string; tables: number; lists: number; has_form: boolean; task_terms: string[];
  targeted_ui: boolean; document_index: boolean; task_result: boolean; filter_result: boolean;
}> {
  if ((c.method !== "GET" && !c.ui_filter) || !c.res_mime.toLowerCase().includes("html") || !(c.status >= 200 && c.status < 300)) return {};
  const html = c.res_text.replace(/<(script|style|nav|footer|header)\b[^>]*>.*?<\/\1>/gis, " ");
  const title = titleOf(c.res_text);
  const tables = U.htmlTables(html, 2);
  const has_form = /<form\b/i.test(html);
  const lists = [...html.matchAll(/<(ul|ol)\b[^>]*>(.*?)<\/\1>/gis)].filter((m) => {
    const items = [...m[2].matchAll(/<li\b[^>]*>(.*?)<\/li>/gis)];
    const linked = new Map<string, Set<string>>();
    const documents = new Set<string>();
    const hrefs = [...m[2].matchAll(/\bhref\s*=\s*["']([^"']+)["']/gi)];
    for (const h of hrefs) {
      const href = decodeHTML(h[1]).split("#")[0], i = href.indexOf("?");
      const path = href.split("?")[0];
      if (/\.(?:pdf|docx?|xlsx?|odt|ods|csv|rtf)$/i.test(path)) documents.add(path);
      if (i < 0) continue;
      const query = href.slice(i + 1);
      const key = JSON.stringify([href.slice(0, i), parseQsl(query).map(([k]) => k)]);
      if (!linked.has(key)) linked.set(key, new Set());
      linked.get(key)!.add(query);
    }
    const descriptive = items.filter((item) => item[1].replace(/<a\b[^>]*>.*?<\/a>/gis, "").replace(/<[^>]+>/g, "").trim()).length;
    const prose = descriptive >= 2 && (m[1].toLowerCase() === "ol" || c.ui_filter);
    return items.length >= 2 && (prose || documents.size >= 2 || [...linked.values()].some((vs) => vs.size >= 2));
  }).map((m) => m[0]);
  const sp = urlsplit(c.url), subjects = actions.map(acronyms);
  const focus = subjects.length > 0 && subjects.every((s) => s.length);
  const terms = focus ? new Set(subjects.flat()) : taskTerms([task, ...actions].join(" "));
  const matching = (text: string) => {
    const plain = text.replace(/<[^>]+>/g, " ");
    return [...new Set(focus ? acronyms(plain) : taskTerms(plain))].filter((x) => terms.has(x)).sort();
  };
  const headings = [...html.matchAll(/<h[1-6]\b[^>]*>(.*?)<\/h[1-6]>/gis)].map((m) => m[1])
    .filter((h) => decodeHTML(h.replace(/<[^>]+>/g, "")).trim().toLowerCase() !== title.toLowerCase());
  const context = [...headings, sp.path, parseQsl(sp.query).map(([k]) => k).join(" ")].join(" ");
  const matched = matching([context, ...tables.map((t) => Object.keys(t[0]).join(" ")), ...lists.slice(0, 3).map((x) => x.slice(0, 1000))].join(" "));
  const targeted = !!c.targeted_ui;
  const filesLinked = new Set([...html.matchAll(/\bhref\s*=\s*["']([^"']+\.(?:pdf|docx?|xlsx?|odt|ods|csv|rtf)(?:[?#][^"']*)?)["']/gi)].map(m => m[1]));
  const document_index = !!(tables.length && filesLinked.size >= 2);
  const semanticValues = /<(?:output|data|dd)\b[^>]*>\s*[^<\s]/i.test(html);
  const structured = !!(tables.length || lists.length || semanticValues);
  const filter_result = !!(c.ui_filter && (hasResultRows(html) || lists.length || filesLinked.size >= 2));
  if (c.method !== "GET" && !filter_result) return {};
  const payload = html.replace(/<(head|h[1-6])\b[^>]*>.*?<\/\1>/gis, " ");
  const visible = decodeHTML(payload.replace(/<[^>]+>/g, " "));
  const content = payload.replace(/<(select|button)\b[^>]*>.*?<\/\1>/gis, " ");
  const queryValues = parseQsl(sp.query).map(([, v]) => v);
  const fields = new Set([...content.matchAll(/<(?:span|tr)\b[^>]*>([^<>]+)<\/(?:span|tr)>/gi)]
    .map(([, value]) => decodeHTML(value).trim()).filter(value => value && !queryValues.includes(value)));
  const renderedFields = queryValues.length && fields.size >= 2;
  const supported = matched.length || semanticValues && matching(visible).length || echoesQuery(visible, queryValues);
  const task_result = !!(filter_result || document_index || renderedFields || (structured && (
    supported && (!["fetch", "xhr"].includes(c.resource_type || "") || matching(context).length) ||
    !task.trim() && !actions.length && c.resource_type === "document" && title)));
  return { title, tables: tables.length, lists: lists.length, has_form, task_terms: matched, targeted_ui: targeted,
    document_index, task_result, ...(filter_result ? { filter_result: true } : {}) };
}

function markLinkedRecords(calls: Call[]) {
  const selected = new Map<string, [number, Set<string>][]>();
  const visited = new Map<number, Set<string>>();
  const text = (value: string) => decodeHTML(value.replace(/<[^>]+>/g, " ")).toLowerCase().trim().replace(/\s+/g, " ");
  for (const [i, c] of calls.entries()) {
    const url = captureUrl(c.url), scope = JSON.stringify([c.run, c.capture_pass]);
    const evidence = c.html_evidence;
    const sources = url && selected.get(scope + url.key);
    if (evidence && evidence.title !== undefined && url && sources) {
      const content = c.res_text.replace(/<(head|script|style|nav|footer|header)\b[^>]*>.*?<\/\1>/gis, " ");
      const titles = [...content.matchAll(/<(h[1-6]|span)\b[^>]*>(.*?)<\/\1>/gis)].map(([, , value]) => text(value));
      const matching = sources.filter(([, labels]) => titles.some(title => labels.has(title))).map(([src]) => src);
      if (matching.length) {
        evidence.task_result = true;
        c.record_links_from = matching.map(src => calls[src].idx);
        for (const src of matching) {
          if (!visited.has(src)) visited.set(src, new Set());
          visited.get(src)!.add(url.key);
        }
      }
    }
    if (!successful(c) || !c.res_mime.includes("html")) continue;
    const links = new Map<string, Map<string, Set<string>>>();
    for (const [, , href, value] of c.res_text.matchAll(/<a\b[^>]*\bhref\s*=\s*(["'])(.*?)\1[^>]*>(.*?)<\/a>/gis)) {
      const target = captureUrl(decodeHTML(href), c.url), label = text(value);
      if (!target?.query || target.origin !== url?.origin || !label) continue;
      if (!links.has(target.route)) links.set(target.route, new Map());
      const targets = links.get(target.route)!;
      if (!targets.has(target.key)) targets.set(target.key, new Set());
      targets.get(target.key)!.add(label);
    }
    for (const targets of links.values()) if (targets.size > 1) {
      for (const [target, names] of targets) {
        const key = scope + target;
        if (!selected.has(key)) selected.set(key, []);
        selected.get(key)!.push([i, names]);
      }
    }
  }
  for (const [i, targets] of visited) if (targets.size >= 2) calls[i].linked_records_followed = targets.size;
}

function incidentalForm(f: any, task: string) {
  const purpose = [f.id, f.title, ...(f.submits || [])].filter(Boolean).join(" ").replace(/[_-]+/g, " ");
  return /\b(?:feedback|satisfaction|satisfacci[oó]n|opini[oó]n|site\s+survey|encuesta\s+(?:del?\s+)?(?:sitio|web))\b/i.test(purpose) &&
    !/\b(?:feedback|survey|encuesta|satisfaction|satisfacci[oó]n)\b/i.test(task);
}

function guessAction(text: string, businessActions: string[]): string | null {
  let best: string | null = null, score = 0;
  const tw = words(text);
  for (const b of businessActions) {
    let sc = 0;
    for (const w of words(b)) if (tw.has(w)) sc++;
    if (sc > score) { best = b; score = sc; }
  }
  return best;
}

// POSTs that do not write, by universal naming (any stack, any language of the code): only the baseline uses them.
const SUGGEST = /suggest|autocomplet|typeahead|complete_?query|sugerenc/i;
const QUERY_POST = /(^|[/_.-])(search|query|lookup|find|filter|buscar|busqueda|búsqueda|consulta|calcul\w*|simula\w*|cotiza\w*|quote|preview|estimate)([/_.-]|$)/i;
const QUERY_KEY = /(^|[_:.\]])(q|query|term|keywords?|searchText|search)$/i;
export const RESOURCE_PHASE = /(^|&)p_p_lifecycle=2(&|$)/; // Liferay resource phase: serves data, never an action
export const READ_FORM = /search|buscar|busca|query|filtr|consult|find|lookup|calcul|convert|simula|estimat|indicador/i;
/** The effect of a form the explorer did not submit: read only by its words, and never when it destroys or its button or
 *  name says it saves (in safe mode those are exactly the forms the explorer skipped as risky). */
export function formEffect(f: any, editable: any[]): "read" | "write" {
  const text = [f.id || "", f.action || "", ...(f.submits || []), ...editable.map((x: any) => x.name)].join(" ");
  const label = [f.id || "", ...(f.submits || [])].join(" ");
  const looksRead = READ_FORM.test(text) || RESOURCE_PHASE.test(urlsplit(f.action || "").query);
  return looksRead && !U.DESTRUCTIVE.test(text) && !U.WRITE_LABEL.test(label) ? "read" : "write";
}
/** A query by its path, unless the path itself says it saves, creates or destroys (/cotizacion/guardar, /busqueda/eliminar). */
const queryPath = (path: string) => QUERY_POST.test(path) && !U.DESTRUCTIVE.test(path) && !U.WRITE_LABEL.test(path.replace(/[/_.-]+/g, " "));

const bodyKeys = (c: Call) => (isDict(c.req_body) ? Object.keys(c.req_body) : []);

function partialInteraction(c: Call): string | undefined {
  const body = c.req_body;
  if (c.method !== "POST" || !isDict(body)) return;
  for (const prefix of ["javax.faces.", "jakarta.faces."]) {
    const source = body[prefix + "source"];
    if (body[prefix + "partial.ajax"] !== "true" || typeof source !== "string" || !source) continue;
    const event = body[prefix + "behavior.event"];
    if (Object.hasOwn(body, source + "_query") && body[prefix + "partial.render"] === source) return "autocomplete";
    if (Object.hasOwn(body, source + "_pagination") && body[prefix + "partial.render"] === source) return "pagination";
    if (event === "rowSelect" && Object.hasOwn(body, source + "_instantSelection")) return "row_selection";
    if ((event === "change" || event === "valueChange") &&
        /^\s*<select\b[^>]*>.*?<\/select>\s*[^<>]*$/is.test(U.partialFragments(c.res_text))) return "dependent_select";
    if (/^poll(?:[A-Z_]|$)/.test(source.split(":").at(-1)!)) return "timer";
  }
  const target = body.__EVENTTARGET;
  if (body.__ASYNCPOST === "true" && typeof target === "string") {
    if (/^tmr(?:[A-Z_]|$)/.test(target.split("$").at(-1)!)) return "timer";
    const panel = /\|updatePanel\|[^|]+\|([^|]*)\|/.exec(c.res_text);
    if (Object.hasOwn(body, target) && panel &&
        /^\s*<select\b[^>]*>.*?<\/select>\s*$/is.test(panel[1])) return "dependent_select";
  }
}

const DIALOG = /^\s*<[\w-]+\s+[^>]*\b(?:class=["'][^"']*\b(?:ui-dialog|modal)\b|role=["'](?:alertdialog|dialog)["'])/i;

function opensDialog(c: Call): boolean {
  const body = c.req_body, text = c.res_text;
  if (c.method !== "POST" || !(c.status >= 200 && c.status < 300) || !isDict(body)) return false;
  if (["javax.faces.partial.ajax", "jakarta.faces.partial.ajax"].some((k) => body[k] === "true")) {
    if (!/<partial-response\b/.test(text) || /<(?:redirect|error|insert|delete|attributes)\b/.test(text)) return false;
    const content = [...text.matchAll(/<update\b[^>]*\bid=["']([^"']+)["'][^>]*>(.*?)<\/update>/gs)]
      .filter((m) => !/(?:javax|jakarta)\.faces\.ViewState/.test(m[1]));
    return content.length === 1 && (DIALOG.test(U.partialFragments(content[0][2])) ||
      /^(?:dlg|dialog)(?:[A-Z_]|$)/.test(content[0][1].split(":").at(-1)!));
  }
  if (body.__ASYNCPOST === "true") {
    const panels = [...text.matchAll(/\|updatePanel\|[^|]+\|([^|]*)/g)];
    return panels.length === 1 && DIALOG.test(panels[0][1]);
  }
  return false;
}

/** A postback to the same page from an image button (it sends the click coordinates name.x / name.y) that answers that page
 *  again with data and no message: paging, a year or a filter picked on the page, not a write. Universal. */
export function imagePostback(c: Call): boolean {
  const keys = bodyKeys(c);
  if (!keys.some((k) => k.endsWith(".x") && keys.includes(k.slice(0, -2) + ".y"))) return false;
  if (!c.referer || urlsplit(c.referer).path !== urlsplit(c.url).path) return false;
  if (c.status !== 200 || !c.res_mime.includes("html")) return false;
  return U.htmlTables(c.res_text).length > 0 && !U.userMessages(U.htmlMessages(c.res_text)).length;
}

function commandEffect(c: Call): string | undefined {
  const body = c.req_body;
  if (c.method !== "POST" || !isDict(body)) return;
  const argument = body.__EVENTARGUMENT;
  const grid = typeof argument === "string" ? /^(Edit|Update|Delete)\$\d+$/i.exec(argument) : null;
  if (grid && truthy(body.__EVENTTARGET)) return grid[1].toLowerCase() === "edit" ? "prepare" : grid[1].toLowerCase();
  const source = ["__EVENTTARGET", "javax.faces.source", "jakarta.faces.source"]
    .map((key) => body[key]).find((value): value is string => typeof value === "string" && !!value) || "";
  const base = source.split(/[$:]/).at(-1)!;
  const prefix = /^(btn|cmd|lnk|link|button|imgbtn|ibtn|bt)/i.exec(base)?.[0] || "";
  const control = (prefix && /[A-Z0-9_]/.test(base[prefix.length] || "") ? base.slice(prefix.length) : base.replace(/^(btn|lnk)/, "")) ||
    urlsplit(c.url).path.split("/").at(-1)!.split(".")[0];
  const tokens = U.snake(control.replace(/([a-z0-9])([A-Z])/g, "$1_$2")).split("_");
  const verb = tokens.find((t) => !["confirm", "confirmar", "yes", "si"].includes(t)) || "";
  if (/^(?:delete|remove|void|cancel\w*|anula\w*|elimin\w*|borrar)$/.test(verb)) return "delete";
  if (/^(?:update|change|edit|reschedule|actualiza\w*|modifica\w*|cambiar|reagend\w*)$/.test(verb)) return "update";
  if (["save", "guardar"].includes(verb) && c.status >= 200 && c.status < 300 &&
      />[^<>]*\b(?:updated|actualizad[oa]s?|modificad[oa]s?)\s*[.!]?\s*</i.test(U.partialFragments(c.res_text))) return "update";
  if (/^(?:search|find|query|lookup|filter|buscar|consultar|download|print|export\w*|descargar|imprimir)$/.test(verb)) return "read";
  if (["create", "add", "crear", "agregar", "register", "registrar", "upload", "subir"].includes(verb)) return "create";
}

function readRedirect(c: Call) {
  return ["GET", "HEAD"].includes(c.method) && [301, 302, 303, 307, 308].includes(c.status) && !!c.res_hdr?.location?.trim();
}

function fileResponse(c: Call) {
  const disposition = (c.res_hdr["content-disposition"] || "").split(";", 1)[0].trim().toLowerCase();
  const mediaType = (c.res_hdr["content-type"] || c.res_mime).split(";", 1)[0].trim().toLowerCase();
  return disposition === "attachment" || [
    "application/pdf", "application/octet-stream", "application/zip", "application/gzip",
    "application/msword", "application/vnd.ms-excel", "text/csv",
  ].includes(mediaType) || mediaType.startsWith("application/vnd.openxmlformats-officedocument.") ||
    mediaType.startsWith("application/vnd.oasis.opendocument.");
}

function captureUrl(value?: string | null, base?: string) {
  if (!value) return null;
  try {
    const url = new URL(value, base);
    if (!["http:", "https:"].includes(url.protocol)) return null;
    const route = url.origin + url.pathname;
    return { origin: url.origin, route, query: url.search, key: route + url.search };
  } catch { return null; }
}

function successful(c: Call) {
  return c.status >= 200 && c.status < 300;
}

function redirectedMethod(c: Call) {
  return c.status === 303 && c.method !== "HEAD" ||
    [301, 302].includes(c.status) && c.method === "POST" ? "GET" : c.method;
}

function redirectChain(calls: Call[], start: number) {
  const chain: number[] = [];
  let i = start;
  while ([301, 302, 303, 307, 308].includes(calls[i].status)) {
    const source = calls[i];
    const origin = captureUrl(source.url);
    const target = captureUrl(source.res_hdr.location, source.url);
    if (!origin || !target || origin.origin !== target.origin) return [];
    const method = redirectedMethod(source);
    const sameScope = (c: Call) => c.run === source.run && c.capture_pass === source.capture_pass;
    const producer = (c: Call) => [301, 302, 303, 307, 308].includes(c.status) && redirectedMethod(c) === method &&
      captureUrl(c.res_hdr.location, c.url)?.key === target.key;
    const destination = (c: Call, url?: string) => c.method === method && url === target.key;
    const candidates: number[] = [];
    let boundary = calls.length;
    for (let j = i + 1; j < calls.length; j++) {
      const candidate = calls[j];
      if (!sameScope(candidate)) continue;
      const url = captureUrl(candidate.url)?.key;
      if (producer(candidate)) boundary = Math.min(boundary, j);
      if (destination(candidate, url)) candidates.push(j);
      else if (candidate.method === source.method && url === origin.key) break;
    }
    const referred = candidates.filter(j => captureUrl(calls[j].referer)?.key === origin.key);
    const matches = referred.length ? referred : candidates.filter(j => j < boundary);
    if (matches.length !== 1) return [];
    if (!referred.length) for (let j = i - 1; j >= 0; j--) {
      const earlier = calls[j];
      if (!sameScope(earlier)) continue;
      if (destination(earlier, captureUrl(earlier.url)?.key)) break;
      if (producer(earlier)) return [];
    }
    i = matches[0];
    chain.push(i);
  }
  return successful(calls[i]) ? chain : [];
}

function markDownloadRedirects(calls: Call[]) {
  for (const [i, source] of calls.entries()) {
    if (!readRedirect(source) || !parseQsl(urlsplit(source.url).query).length) continue;
    const chain = redirectChain(calls, i);
    const end = chain.at(-1);
    if (end === undefined) continue;
    const dest = calls[end];
    if (dest.download_redirect_from === undefined && fileResponse(dest) && !dest.depends_on?.some(
      d => [i, ...chain].includes(d.from_call) && d.from_response_path.startsWith("location."))) {
      source.download_redirect_to = end;
      dest.download_redirect_from = i;
    }
  }
}

function markRecordLineage(calls: Call[]) {
  const redirectResults = new Set<number>();
  const artifacts = new Map<string, [number, string][]>();
  const key = (c: Call, url?: string) => JSON.stringify([c.run, c.capture_pass, url ?? null]);
  for (const [i, c] of calls.entries()) {
    if (!["GET", "HEAD"].includes(c.method) && !c.sends_secret && [301, 302, 303, 307, 308].includes(c.status)) {
      const end = redirectChain(calls, i).at(-1);
      if (end !== undefined) redirectResults.add(end);
    }
    const page = captureUrl(c.referer);
    if (c.method === "GET" && successful(c) && fileResponse(c) && page) {
      const scope = key(c, page.key);
      if (!artifacts.has(scope)) artifacts.set(scope, []);
      artifacts.get(scope)!.push([i, c.url]);
    }
  }

  const records = new Map<string, Set<string>>();
  for (const [i, c] of calls.entries()) {
    if (!successful(c) || !c.res_mime.includes("html")) continue;
    const url = captureUrl(c.url), referrer = captureUrl(c.referer);
    const evidence = c.html_evidence;
    const text = c.res_text.replace(/<(head|script|style|nav|footer|header)\b[^>]*>.*?<\/\1>/gis, " ");
    const query = parseQsl(urlsplit(c.url).query);
    const redirected = redirectResults.has(i);
    if (url && c.method === "GET" && evidence?.title !== undefined && query.length &&
        (redirected || records.get(key(c, referrer?.key))?.has(url.key))) {
      const fields = new Set([...text.matchAll(/<span\b[^>]*\bid\s*=[^>]*>(.*?)<\/span>/gis)]
        .map(([, value]) => decodeHTML(value.replace(/<[^>]+>/g, " ")).trim()));
      const links = new Set([...(c.target_links || [])].map(link => captureUrl(link)?.key));
      const visible = decodeHTML(text.replace(/<[^>]+>/g, " "));
      if (query.some(([, v]) => fields.has(v)) || redirected && (artifacts.get(key(c, url.key)) || []).some(([j, link]) => {
        const carried = new Set(parseQsl(urlsplit(link).query).map(pair => JSON.stringify(pair)));
        return j > i && links.has(captureUrl(link)?.key) &&
          echoesQuery(visible, query.filter(pair => carried.has(JSON.stringify(pair))).map(([, v]) => v));
      })) evidence.task_result = true;
    }
    if (url) {
      const cells = [...text.matchAll(/<td\b[^>]*>(.*?)<\/td>/gis)].map(([, cell]) => cell).join(" ");
      const targets = [...cells.matchAll(/\bhref\s*=\s*(["'])(.*?)\1/gi)]
        .map(([, , link]) => captureUrl(decodeHTML(link), c.url));
      records.set(key(c, url.key), new Set(targets.flatMap(target => target?.origin === url.origin ? [target.key] : [])));
    }
  }
}

function echoesQuery(text: string, values: string[]) {
  return values.some((value) => {
    if (!value) return false;
    const literal = value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return new RegExp("(?<![\\p{L}\\p{N}_])" + literal + "(?![\\p{L}\\p{N}_])", "u").test(text);
  });
}

function formStateOnly(c: Call, consumed: Set<string>) {
  const evidence = c.html_evidence;
  if (!evidence?.has_form || evidence.task_result || c.selection_default) return false;
  const controls = U.parseControls(c.res_text);
  return controls.some(x => x.type === "hidden" && consumed.has(x.name)) &&
    controls.some(x => x.type !== "hidden" && !BUTTON_TYPES.includes(x.type));
}

function markLoginBootstrap(calls: Call[]) {
  const consumed = new Set(calls.flatMap(c => (c.depends_on || []).map(d => d.from_call)));
  const landings = new Set(calls.flatMap((c, i) => c.sends_secret ? redirectChain(calls, i).slice(-1) : []));
  const active = new Map<string, NonNullable<ReturnType<typeof captureUrl>>>();
  for (const [i, c] of calls.entries()) {
    const scope = JSON.stringify([c.run, c.capture_pass]);
    if (c.sends_secret) {
      active.delete(scope);
    } else if (c.resource_type === "document" || !c.resource_type && c.method === "GET" && c.res_mime.includes("html")) {
      active.delete(scope);
      const url = captureUrl(c.url);
      if (url && landings.has(i) && successful(c) && c.res_mime.includes("html")) active.set(scope, url);
    } else {
      const landing = active.get(scope);
      if (landing && c.method === "GET" && successful(c) && c.res_json != null) {
        const xhr = ["xhr", "fetch"].includes(c.resource_type || "") ||
          c.req_headers["x-requested-with"]?.toLowerCase() === "xmlhttprequest";
        const referrer = captureUrl(c.referer);
        if (xhr && captureUrl(c.url)?.origin === landing.origin && (!referrer || referrer.key === landing.key) &&
            !["target", "submit_control"].includes(c.trigger?.source || "") && !c.ui_effect &&
            !consumed.has(i) && !c.depends_on?.length) c.login_bootstrap = true;
      }
    }
  }
}

function markSelectionQueries(calls: Call[]) {
  const pages = new Map<string, Call>();
  for (const c of calls) {
    if (!successful(c) || !c.res_mime.includes("html")) continue;
    const pageKey = (url: string | null) => JSON.stringify([c.run, url]);
    if (c.method === "GET") {
      pages.set(pageKey(c.url), c);
      continue;
    }
    const { name } = c.trigger?.control || {};
    const body = c.req_body;
    const page = pages.get(pageKey(c.referer));
    if (c.method !== "POST" || c.trigger?.source !== "submit_control" ||
        !isDict(body) || !name || !Object.hasOwn(body, name) || !page) continue;
    const selected = (x: Call) => new Map(U.parseControls(x.res_text).filter(k => k.type === "select").map(k => [k.name, k.value]));
    const before = selected(page), after = selected(c);
    const selections = Object.entries(body).filter(([key]) => key !== name);
    if (!selections.length || !selections.every(([k, v]) => typeof v === "string" && before.has(k) && after.get(k) === v) ||
        !selections.some(([k, v]) => before.get(k) !== v)) continue;
    const oldRows = resultRows(page.res_text), newRows = resultRows(c.res_text);
    if ([...newRows].some(([width, rows]) => oldRows.has(width) && JSON.stringify(oldRows.get(width)) !== JSON.stringify(rows))) {
      c.selection_query = true;
      page.selection_default = page.trigger?.source === "target" && ["click", "navigate"].includes(page.trigger.kind);
      page.selection_preparation = !(page.selection_default || page.ui_filter);
    }
  }
}

/** Universal HTTP rules only. This is the baseline the deciders are compared against. */
export function baseline(c: Call, businessActions: string[]) {
  const m = c.method, path = urlsplit(c.url).path.toLowerCase();
  const effect = c.command_effect;
  let role: string, verb: string;
  if (c.polling) [role, verb] = ["noise", "none"];
  else if (/login|logout|signin|signout|auth|session|token|ingreso|salir/.test(path) || c.sends_secret) [role, verb] = ["auth", "auth"];
  else if (c.download_redirect_to !== undefined) [role, verb] = ["business_read", "read"];
  else if (c.login_bootstrap) [role, verb] = ["ui_support", "none"];
  else if (readRedirect(c) || c.form_state_only || c.selection_preparation) [role, verb] = ["form_page", "read"];
  else if (m === "DELETE") [role, verb] = ["business_write", "delete"];
  else if (m === "PUT" || m === "PATCH") [role, verb] = ["business_write", "update"];
  else if (c.partial_interaction || (m === "POST" && (SUGGEST.test(path) || bodyKeys(c).some((k) => SUGGEST.test(k))))) [role, verb] = ["ui_support", "none"];
  else if (c.opens_dialog || effect === "prepare") [role, verb] = ["form_page", "none"];
  else if (effect) [role, verb] = [effect === "read" ? "business_read" : "business_write", effect];
  else if (m === "POST" && (queryPath(path) || RESOURCE_PHASE.test(urlsplit(c.url).query || "") || bodyKeys(c).some((k) => QUERY_KEY.test(k))))
    [role, verb] = ["business_read", "read"];
  else if (m === "POST" && (c.ui_effect === "read" || c.selection_query || imagePostback(c))) [role, verb] = ["business_read", "read"]; // filters/navigation, not writes
  else if (m === "POST") [role, verb] = ["business_write", "create"];
  else if (c.res_json != null || (successful(c) && fileResponse(c))) [role, verb] = ["business_read", "read"];
  else if (c.html_evidence?.task_result || c.selection_default) [role, verb] = ["business_read", "read"];
  else if (c.res_mime.includes("html")) [role, verb] = ["form_page", "read"];
  else [role, verb] = ["noise", "none"];
  const text = [c.ui_action, c.url, truthy(c.req_body) ? pyDumps(c.req_body, { ensureAscii: false }) : ""].filter(Boolean).join(" ");
  const act = guessAction(text, businessActions);
  const av = actionVerb(act);
  if (av && av !== "auth" && !effect && role === "business_write" && m === "POST") {
    verb = av;
    role = av === "read" ? "business_read" : "business_write";
  }
  const crit = ({ business_write: 0.85, business_read: 0.7, auth: 0.8, form_page: 0.3, ui_support: 0.2, noise: 0.05 } as any)[role];
  return { role, critical: crit, verb, business_action: act, source: "baseline" } as Record<string, any>;
}

type RedirectEvidence = { method: string; status: number; direction: "from" | "to" };

function resultBlocks(html: string): [string, string][] {
  html = html.replace(/<!--.*?-->|<(head|script|style|template|nav|header|footer|aside|select|textarea|button)\b[^>]*>.*?<\/\1>/gis, " ");
  const main = [...html.matchAll(/<main\b[^>]*>(.*?)<\/main\s*>/gis)];
  if (main.length) html = main.map(m => m[1]).join(" ");
  return html.split(/(?=<(?:p|h[1-6]|tr|li|div|section|article|br)\b)/i).flatMap(block => {
    const plain = decodeHTML(block.replace(/<[^>]*>/g, " ")).replace(/\s+/g, " ").trim();
    return plain ? [[/^<p\b/i.test(block) ? "p" : "", plain]] : [];
  });
}

function tableShapes(html: string, clip: (value: string, limit: number) => string) {
  const shapes: { columns: string[]; data_rows: number }[] = [];
  for (const [, table] of html.matchAll(/<table\b[^>]*>(.*?)<\/table\s*>/gis)) {
    let columns: string[] = [], data_rows = 0;
    for (const [, row] of table.matchAll(/<tr\b[^>]*>(.*?)<\/tr\s*>/gis)) {
      if (/<(?:input|select|textarea|button)\b/i.test(row)) continue;
      const cells = [...row.matchAll(/<(td|th)\b[^>]*>(.*?)<\/\1>/gis)];
      if (cells.length && cells.every(([, tag]) => tag.toLowerCase() === "th") && !columns.length) {
        columns = cells.slice(0, 12).map(([, , value]) => clip(decodeHTML(value.replace(/<[^>]*>/g, " ")).trim().replace(/\s+/g, " "), 80));
      } else if (cells.some(([, tag]) => tag.toLowerCase() === "td")) data_rows++;
    }
    if (columns.some(Boolean)) {
      shapes.push({ columns, data_rows });
      if (shapes.length === 3) break;
    }
  }
  return shapes;
}

function responseContext(calls: Call[], credentials: string[]) {
  const clip = (value: string, limit: number) => {
    for (const credential of credentials) if (credential) value = value.split(credential).join("[redacted]");
    return Array.from(value.replace(/\S{61,}/gu, "[opaque]")).slice(0, limit).join("");
  };
  const incoming = new Map<number, RedirectEvidence[]>();
  const add = (index: number, event: RedirectEvidence) => {
    if (!incoming.has(index)) incoming.set(index, []);
    incoming.get(index)!.push(event);
  };
  for (const [i, c] of calls.entries()) {
    if (![301, 302, 303, 307, 308].includes(c.status)) continue;
    const first = redirectChain(calls, i)[0];
    if (first === undefined) continue;
    add(first, { method: c.method, status: c.status, direction: "from" });
    add(i, { method: calls[first].method, status: calls[first].status, direction: "to" });
  }
  type Page = { blocks: [string, string][]; rows: Map<string, number>; fields: Map<string, string | null> };
  const pages = new Map<string, Page>();
  const key = (c: Call, url: string) => JSON.stringify([c.run, url]);
  const rowDelta = (now: Map<string, number>, before: Map<string, number>) =>
    [...now].reduce((n, [row, count]) => n + Math.max(0, count - (before.get(row) || 0)), 0);
  for (const [i, c] of calls.entries()) {
    const context: NonNullable<Call["response_context"]> = { content_type: clip(c.res_hdr["content-type"] || c.res_mime, 120) };
    if (incoming.has(i)) context.redirect_lineage = incoming.get(i)!.slice(0, 5);
    c.response_context = context;
    c.decider_query = redact(U.maskSecrets(Object.fromEntries(parseQsl(urlsplit(c.url).query)), credentials));
    if (!successful(c) || !context.content_type.toLowerCase().includes("html") || c.sends_secret) continue;
    const url = captureUrl(c.url), referrer = captureUrl(c.referer);
    if (!url) continue;
    const submitted = c.method !== "GET" || c.trigger?.kind === "submit" || c.trigger?.source === "submit_control";
    const scopedLookup = c.form_state_only && !!url.query;
    const prep = (referrer?.origin === url.origin && (submitted || scopedLookup || referrer.route === url.route) ? pages.get(key(c, referrer.key)) : undefined) ??
      pages.get(key(c, url.key)) ?? pages.get(key(c, url.route));
    const blocks = resultBlocks(c.res_text), rows = new Map<string, number>(), fields = new Map<string, string | null>();
    for (const group of resultRows(c.res_text).values()) for (const row of group) {
      const id = JSON.stringify(row);
      rows.set(id, (rows.get(id) || 0) + 1);
    }
    for (const field of U.parseControls(c.res_text)) {
      if (![...BUTTON_TYPES, "hidden", "password", "file"].includes(field.type)) fields.set(field.name, field.value);
    }
    const content = [...blocks.filter(([kind]) => kind === "p"), ...blocks.filter(([kind]) => kind !== "p")].map(([, value]) => value);
    let changed: string[] = [];
    if (prep) {
      const oldText = new Set(prep.blocks.map(([, value]) => value));
      changed = content.filter(value => !oldText.has(value));
      if (scopedLookup && blocks.some(([kind, value]) => kind === "p" && !oldText.has(value))) context.changed_prose = true;
      context.result_diff = {
        rows_added: rowDelta(rows, prep.rows), rows_removed: rowDelta(prep.rows, rows),
        fields_changed: [...new Set([...fields.keys(), ...prep.fields.keys()])].sort()
          .filter(name => fields.get(name) !== prep.fields.get(name)).slice(0, 12).map(name => clip(name, 80)),
      };
    }
    context.result_excerpt = clip([...new Set(changed.length ? changed : content)].join("\n"), 800);
    context.excerpt_basis = changed.length ? "changed_blocks" : "visible_content";
    const tables = tableShapes(c.res_text, clip);
    if (tables.length) context.tables = tables;
    if (c.method === "GET") {
      pages.set(key(c, url.key), { blocks, rows, fields });
      pages.set(key(c, url.route), { blocks, rows, fields });
    }
    if (c.trigger) {
      const { kind, source, action_index, control } = c.trigger;
      c.decider_trigger = { kind, source, action_index, control: Object.fromEntries(Object.entries(control || {})
        .filter(([name]) => ["tag", "type", "name", "label"].includes(name)).map(([name, value]) => [name, clip(value, 120)])) };
    }
  }
}

function uncertainResult(c: Call, role?: string) {
  const evidence = c.html_evidence;
  if (selectionEffectUncertain(c)) return true;
  return !!(c.response_context?.result_excerpt && !(c.selection_query || c.selection_default || c.record_links_from ||
    c.linked_records_followed ||
    evidence?.filter_result || evidence?.document_index || c.form_state_only && !c.response_context?.changed_prose || c.command_effect) &&
    (role === "form_page" || c.method === "GET" && role === "business_read" && evidence?.has_form));
}

/** The evidence every decider gets about one request (the task is added by the decider). */
export function requestState(c: Call, decider?: D.Decider, role?: string) {
  const sp = urlsplit(c.url);
  const rh: Record<string, string> = {};
  for (const [k, v] of Object.entries(c.req_headers)) {
    if (k === "content-type" || k === "accept" || k.startsWith("x-") || k.startsWith("faces")) rh[k] = plen(v) < OPAQUE ? v : "<opaque>";
  }
  const context = decider === "openai" ? c.response_context : undefined;
  const trigger = context ? c.decider_trigger : undefined;
  return {
    request: { method: c.method, url: `${sp.netloc}${c.path}`, query: context ? c.decider_query : redact(Object.fromEntries(parseQsl(sp.query))),
      relevant_headers: context ? Object.fromEntries(Object.entries(rh).filter(([k]) => ["accept", "content-type"].includes(k))) : rh,
      body: redact(c.req_body) },
    response: { status: c.status, ...(!context?.content_type.toLowerCase().includes("html") ? { summary: summarizeResponse(c) } : {}), ...context },
    ...(trigger ? { trigger } : { triggering_ui_action: c.ui_action }),
    ...(context && uncertainResult(c, role) ? { result_assessment: "uncertain" } : {}),
    capture: { resource_type: c.resource_type ?? null, pass: c.capture_pass ?? null, targeted_ui: !!c.targeted_ui },
    html_evidence: c.html_evidence || {},
    ...(c.selection_preparation ? { selection_preparation: true } : {}),
    ...(c.partial_interaction ? { partial_interaction: c.partial_interaction } : {}),
    ...(c.command_effect ? { command_effect: c.command_effect } : {}),
    ...(c.opens_dialog ? { opens_dialog: true } : {}),
    consumed_fields: (c.depends_on || []).map((d) => d.field),
    ...(c.ui_effect ? { explorer_verdict: "the explorer submitted this form as read-only (search, filter or calculator) while writes were not allowed" } : {}),
    prev_request: c.prev, next_request: c.next,
  };
}

/** The decider answers; any question it declines (or answers out of range) keeps the baseline answer. */
function fallback(c: Call, actions: string[], reason: string) {
  const out = baseline(c, actions);
  out.field_sources = Object.fromEntries(D.fieldNames(actions).map((name) => [name, { source: "baseline", reason }]));
  return out;
}

function decisionSkip(c: Call, decider?: D.Decider) {
  return c.polling ? "polling" : readRedirect(c) ? "read_redirect" :
    c.form_state_only && !(decider === "openai" && c.response_context?.changed_prose) ? "form_state_only" :
    ["GET", "HEAD"].includes(c.method) && c.res_mime.includes("html") && !successful(c) ? "unsuccessful_html" : null;
}

function selectionEffectUncertain(c: Call) {
  return !!c.selection_query && !c.ui_filter;
}

export async function decideWith(decider: D.Decider, c: Call, task: string, businessActions: string[], site: string, cacheDir?: string) {
  const reason = decisionSkip(c, decider);
  const out = fallback(c, businessActions, reason || "rules_requested");
  if (decider === "rules" || reason) return out;
  const state = requestState(c, decider, out.role);
  const ans = await D.ask(decider, state, task, businessActions, ROLES, VERBS, site, cacheDir);
  return mergeDecision(decider, c, out, state.result_assessment === "uncertain", ans);
}

function mergeDecision(decider: D.Decider, c: Call, out: Record<string, any>, uncertain: boolean, ans: Record<string, any>) {
  const evidence = c.html_evidence || {};
  const settledRead = !uncertain && (evidence.task_result || decider === "openai" && (c.selection_query || c.selection_default ||
    c.record_links_from || c.linked_records_followed));
  const ungroundedNavigation = !!(evidence.title !== undefined && !evidence.task_result && !urlsplit(c.url).query &&
    out.role === "form_page" && (evidence.has_form || (c.resource_type && !evidence.targeted_ui)));
  for (const [name, meta] of Object.entries(ans.fields as Record<string, any>)) {
    let guarded = settledRead && ["role", "verb", "critical"].includes(name) && out.role === "business_read" &&
      (name === "critical" ? (ans[name] ?? out[name]) < 0.5 : (ans[name] ?? out[name]) !== out[name]);
    guarded ||= ungroundedNavigation && ((!uncertain && name === "critical" && (ans[name] || 0) >= 0.5) ||
      (name === "role" && (ans[name] === "business_write" || !uncertain && ans[name] === "business_read")) ||
      (name === "verb" && ["create", "update", "delete"].includes(ans[name])));
    if (guarded) out.field_sources[name] = { ...meta, source: "baseline",
      reason: settledRead ? (evidence.task_result ? "task_result" : "selection_result") : "navigation_without_result" };
    else if (name in ans) {
      out[name] = ans[name];
      out.field_sources[name] = { ...meta, source: decider };
    } else out.field_sources[name] = { ...meta, source: "baseline" };
  }
  for (const k of ["cost", "usage", "cache_hit", "decision_evidence"]) if (k in ans) out[k] = ans[k];
  const sources = new Set(Object.values(out.field_sources).map((m: any) => m.source));
  out.source = sources.size > 1 ? "mixed" : sources.values().next().value;
  return out;
}

function renderedCommand(c: Call) {
  const body = c.req_body, text = c.res_text;
  if (!c.command_effect || !successful(c) || !isDict(body) ||
      !/<partial-response\b/.test(text) || /<(?:error|redirect)\b/.test(text)) return false;
  const targets = new Set(["javax.faces.", "jakarta.faces."].flatMap(prefix =>
    body[prefix + "partial.ajax"] === "true" ? String(body[prefix + "partial.render"] || "").split(/\s+/).filter(Boolean) : []));
  return [...text.matchAll(/<update\b[^>]*\bid=(['"])([^'"]+)\1[^>]*>\s*<!\[CDATA\[(.*?)\]\]>\s*<\/update>/gs)]
    .some(([, , key, fragment]) => targets.has(key) && /<[a-z][\w:-]*\b/i.test(fragment));
}

function formInputValue(value: string) {
  return /^[0-9]+(?:[ .-][0-9]+)*$/.test(value) ? value.replace(/[ .-]/g, "") : value;
}

function sharesFormInput(calls: Call[], i: number, referrer: NonNullable<ReturnType<typeof captureUrl>>) {
  const c = calls[i];
  const inherited = new Set([...urlsplit(referrer.key).path.split("/"), ...parseQsl(referrer.query.slice(1)).map(([, v]) => v)]
    .map(formInputValue));
  const inputs = new Set(requestValues(c).filter(([k, v]) =>
    /^(query|path)\./.test(k) && v !== U.USER_MARK && v !== U.SECRET_MARK).map(([, v]) => formInputValue(v))
    .filter(v => !inherited.has(v) && plen(v) >= 4 && !/^(true|false|null|none)$/i.test(v)));
  if (!inputs.size) return false;
  for (let j = i + 1; j < calls.length; j++) {
    const candidate = calls[j];
    if (candidate.run !== c.run) break;
    if (candidate.capture_pass !== c.capture_pass) continue;
    if (candidate.method === "POST" && ["form", "multipart"].includes(candidate.req_kind || "") && successful(candidate) &&
        captureUrl(candidate.referer)?.key === referrer.key &&
        [...U.leafValues(candidate.req_body)].some(([, v]) => inputs.has(formInputValue(v)))) return true;
    if (candidate.resource_type === "document" || candidate.method === "GET" && successful(candidate) &&
        candidate.res_mime.toLowerCase().includes("html") && !["xhr", "fetch"].includes(candidate.resource_type || "") &&
        candidate.req_headers["x-requested-with"]?.toLowerCase() !== "xmlhttprequest") break;
  }
  return false;
}

function observedResult(calls: Call[], pos: number, role: string, verb: string, rendered: boolean, commandProviders: Set<number>) {
  const c = calls[pos];
  if (!successful(c) || !["business_read", "business_write"].includes(role)) return null;
  if (rendered && c.command_effect === verb) return "observed_command";
  if (role !== "business_read") return null;
  const html = c.html_evidence;
  if (c.record_links_from || c.linked_records_followed || c.selection_query && !selectionEffectUncertain(c) || c.selection_default ||
      html?.filter_result || html?.document_index) return "observed_result";
  const url = captureUrl(c.url), referrer = captureUrl(c.referer);
  if (c.method !== "GET" || !url || !parseQsl(url.query.slice(1)).length) return null;
  if (commandProviders.has(c.idx) && html?.task_result) return "observed_result";
  const mime = c.res_mime.split(";", 1)[0].trim().toLowerCase();
  const prefetch = ["sec-purpose", "purpose"].some(header => /\bprefetch\b/i.test(c.req_headers[header] || ""));
  const asyncFetch = ["fetch", "xhr"].includes(c.resource_type || "") ||
    c.req_headers["x-requested-with"]?.toLowerCase() === "xmlhttprequest";
  const targeted = c.ui_filter || ["target", "submit_control"].includes(c.trigger?.source || "");
  if (referrer?.origin === url.origin && (fileResponse(c) ||
      mime === "application/json" && (isDict(c.res_json) || Array.isArray(c.res_json)) &&
      Object.keys(c.res_json).length && !prefetch && (!asyncFetch || targeted || sharesFormInput(calls, pos, referrer)))) {
    return "observed_result";
  }
  return null;
}

async function traceDecisions(calls: Call[], task: string, actions: string[], site: string, log: (message: string) => void,
    cacheDir?: string, dump?: (entry: any) => void, execute = true) {
  const decisions: Record<string, any>[] = [];
  let failures = 0, answered = false;
  const rendered = new Set(calls.filter(renderedCommand).map(c => c.idx));
  const commandProviders = new Set(calls.filter(c => rendered.has(c.idx)).flatMap(c => (c.depends_on || [])
    .filter(d => d.from_response_path.startsWith("html.input.")).map(d => calls[d.from_call].idx)));
  for (let start = 0; start < calls.length; start += D.TRACE_WINDOW) {
    const window = calls.slice(start, start + D.TRACE_WINDOW);
    const trace: Record<string, any>[] = [], targets: [number, string[]][] = [];
    const states = new Map<number, [Call, Record<string, any>, boolean]>();
    for (const c of window) {
      const index = c.idx, reason = decisionSkip(c, "openai"), out = fallback(c, actions, reason || "rules_requested");
      decisions.push(out);
      const role = out.role;
      const pos = start + trace.length;
      const observed = observedResult(calls, pos, role, out.verb, rendered.has(index), commandProviders);
      const fields = D.fieldNames(actions).filter(f => !reason && (!observed || f === "business_action"));
      const summary: Record<string, any> = { index, run: c.run, method: c.method, route: c.path.slice(0, 160), status: c.status ?? null };
      if (c.record_links_from) summary.record_links_from = c.record_links_from.slice(-8);
      if (c.linked_records_followed) summary.linked_records_followed = c.linked_records_followed;
      if (c.depends_on?.length) summary.depends_on = [...new Set(c.depends_on.map(d => calls[d.from_call].idx))].sort((a, b) => a - b).slice(0, 8);
      if (fields.length || observed) {
        const state = requestState(c, "openai", role);
        if (observed) delete state.result_assessment;
        const prep = c.method !== "GET" || Object.keys(state.request.query || {}).length ? pageFor(calls, pos) : null;
        const controls = prep != null && calls[prep].run === c.run ? {
          submitted_controls: U.parseControls(calls[prep].res_text)
            .filter(f => Object.hasOwn(state.request.query || {}, f.name) ||
              isDict(state.request.body) && Object.hasOwn(state.request.body, f.name))
            .slice(0, 12).map(f => ({ field: Array.from(f.name).slice(0, 80).join(""), type: f.type })),
        } : {};
        summary.evidence = { ...state, ...controls };
      }
      if (fields.length) {
        targets.push([index, fields]);
        states.set(index, [c, out, summary.evidence.result_assessment === "uncertain"]);
      }
      if (observed) for (const field of ["role", "verb", "critical"]) out.field_sources[field].reason = observed;
      trace.push(summary);
    }
    if (!targets.length) continue;
    const body = D.openaiTraceBody(trace, targets, task, actions, ROLES, VERBS, site);
    dump?.({ har_indices: targets.map(([index]) => index), body });
    if (!execute) continue;
    if (failures >= 5 && !answered) {
      for (const [, out] of states.values()) for (const meta of Object.values<any>(out.field_sources)) {
        if (meta.reason === "rules_requested") meta.reason = "circuit_open";
      }
      continue;
    }
    let answers: Awaited<ReturnType<typeof D.askOpenaiTrace>>;
    try {
      answers = await D.askOpenaiTrace(body, actions, ROLES, VERBS, cacheDir);
    } catch (ex) {
      failures++;
      log(`openai trace failed at #${window[0].idx}, using the baseline: ${ex}`);
      for (const [, out] of states.values()) for (const meta of Object.values<any>(out.field_sources)) {
        if (meta.reason === "rules_requested") meta.reason = "transport_error";
      }
      continue;
    }
    for (const [index, answer] of answers) {
      if (!answer.cache_hit) answered = true;
      const [c, out, uncertain] = states.get(index)!;
      mergeDecision("openai", c, out, uncertain, answer);
    }
  }
  if (failures) log(`openai: ${failures} trace batches fell back to the baseline`);
  return decisions;
}

// ---------------------------------------------------------------- fields: parameter, page_state, etc.
const FRAMEWORK = /^(__|javax\.faces|jakarta\.faces|_csrf|csrf|_token|authenticity_token|struts|org\.apache)/i;
const BUTTON_TYPES = ["submit", "button", "image", "reset"];

export function isTimestamp(k: string, v: string, tMs: number): boolean {
  if (["_", "_t", "ts", "nocache", "cachebuster", "rnd", "rand"].includes(k)) return true;
  if (/^\d{13}$/.test(v || "") && Math.abs(parseInt(v, 10) - tMs) < 86400000) return true;
  if (/^\d{10}$/.test(v || "") && Math.abs(parseInt(v, 10) * 1000 - tMs) < 86400000) return true;
  return false;
}

export function cleanField(name: string): string {
  const parts = name.split(/[$:.]/);
  let base = parts[parts.length - 1];
  base = base.replace(/\[\d+\]/g, "").replace(/_input$/, "");
  return base.replace(/[^A-Za-z0-9_]/g, "_") || "field";
}

export function slug(text: string | null | undefined, maxlen = 40): string {
  let t = asciiFold(text || "").toLowerCase();
  t = t.replace(/\(.*?\)/g, "").replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  return t.slice(0, maxlen).replace(/^_+|_+$/g, "");
}

type SigValues = Map<string, any[]>;
const svKey = (loc: string, k: string) => `${loc}\u0000${k}`;
const uniq = <T>(a: T[]) => Array.from(new Set(a));

/** For each field of the step: what it is and where its value comes from on replay. Universal rules. */
export function classifyFields(c: Call, ctrls: U.Control[], sigValues: SigValues, opCallIds: Set<number>, loginIds: Set<number>) {
  const deps: Record<string, any> = {};
  for (const d of c.depends_on || []) deps[d.field] = d;
  const byName = new Map<string, U.Control>();
  for (const x of ctrls) if (!byName.has(x.name)) byName.set(x.name, x);
  const out: Record<string, any> = {};
  const depKind = (field: string) => {
    const d = deps[field];
    if (!d) return null;
    if (loginIds.has(d.from_call)) return "session";
    return opCallIds.has(d.from_call) ? "dependency" : "external";
  };
  if (isDict(c.req_body)) {
    for (const [k, v] of Object.entries(c.req_body)) {
      const sv = isScalar(v) || v === undefined ? (v ?? null) : pyDumps(v, { ensureAscii: false });
      const ctrl = byName.get(k);
      const vals = sigValues.get(svKey("body", k)) || [];
      const varies = new Set(vals.map(pyStr)).size > 1;
      const dk = depKind("body." + k);
      const info: Record<string, any> = { field: k, location: "body", sample: sv, values: uniq(vals.map(pyStr)).slice(0, 5) };
      if (v === U.SECRET_MARK) info.kind = "secret";
      else if (v === U.USER_MARK) info.kind = "user";
      else if (ctrl && BUTTON_TYPES.includes(ctrl.type)) info.kind = "button";
      else if (ctrl && ctrl.type === "hidden") {
        const def = ctrl.value || "";
        if (pyStr(sv) === def || (isStr(sv) && plen(sv) > OPAQUE)) info.kind = "page_state";
        else if (varies && !dk && !FRAMEWORK.test(k)) info.kind = "parameter";
        else info.kind = "constant"; // set by JS on click (e.g. the control that posted back: __EVENTTARGET)
      } else if (ctrl) {
        const def = ctrl.value || "";
        const touched = pyStr(sv) !== def; // compared with the page's own value: if the person did not change it, it is not an input
        Object.assign(info, { kind: touched ? "parameter" : "page_state", label: ctrl.label || "", control: ctrl.type, default: def });
        if (ctrl.type === "select") info.options = (ctrl.options || []).map((o) => ({ value: o.value, text: o.label })).slice(0, 100);
        if (ctrl.type === "checkbox" || ctrl.type === "radio") info.kind = varies ? "parameter" : "constant";
      } else if (dk === "dependency" || dk === "session") {
        info.kind = dk;
        info.source = deps["body." + k].from_response_path;
      } else if (isStr(sv) && (plen(sv) > OPAQUE || FRAMEWORK.test(k))) {
        info.kind = dk === "external" || plen(sv) > OPAQUE ? "page_state" : "constant";
      } else if (dk === "external") {
        info.kind = "parameter";
        info.origin = "previous_response";
      } else if (k === "<file>") {
        info.kind = "file";
      } else if (varies || !vals.length || vals.length === 1) {
        info.kind = !(isStr(sv) && sv === k) ? "parameter" : "constant";
      } else {
        info.kind = "constant";
      }
      if ((info.kind === "dependency" || info.kind === "session") && !("source" in info)) info.source = deps["body." + k].from_response_path;
      if (info.kind === "parameter" && !("label" in info)) info.label = "";
      out["body." + k] = info;
    }
  } else if (c.req_body !== null && c.req_body !== undefined) {
    out.body = { field: "body", location: "raw", kind: "constant", sample: c.req_body };
  }

  for (const [k, v] of parseQsl(urlsplit(c.url).query, true)) {
    const dk = depKind("query." + k);
    const vals = (sigValues.get(svKey("query", k)) || []) as string[];
    const info: Record<string, any> = { field: k, location: "query", sample: v, values: uniq(vals).slice(0, 5) };
    if (isTimestamp(k, v, c.t)) info.kind = "timestamp";
    else if (dk === "dependency" || dk === "session") Object.assign(info, { kind: dk, source: deps["query." + k].from_response_path });
    else if (byName.has(k) && !["hidden", ...BUTTON_TYPES].includes(byName.get(k)!.type)) {
      // a GET form: a control the person sees (select, text, date...) is an input even if the capture used one value
      const ctrl = byName.get(k)!;
      Object.assign(info, { kind: "parameter", label: ctrl.label || "", control: ctrl.type, default: ctrl.value || "" });
      if (ctrl.type === "select") info.options = (ctrl.options || []).map((o) => ({ value: o.value, text: o.label })).slice(0, 100);
    }
    else if (new Set(vals).size <= 1 && vals.length > 1 && !dk) info.kind = "constant";
    else {
      info.kind = "parameter";
      info.label = "";
      if (dk === "external") info.origin = "previous_response";
    }
    out["query." + k] = info;
  }

  const segs = urlsplit(c.url).path.split("/"), route = c.path.split("/");
  segs.forEach((s, i) => {
    if (c.route_sibling?.position === i) {
      out[`path.${i}`] = { field: "route_value", location: "path", kind: "parameter", label: "", ...c.route_sibling };
    } else if (route[i] === "{id}") {
      const dk = depKind(`path.${i}`);
      const prev = i ? segs[i - 1].replace(/s$/, "") : "id";
      const info: Record<string, any> = { field: `${prev || "id"}_id`, location: "path", position: i, sample: s,
        kind: dk === "dependency" || dk === "session" ? dk : "parameter", label: "" };
      if (dk === "dependency" || dk === "session") info.source = deps[`path.${i}`].from_response_path;
      out[`path.${i}`] = info;
    }
  });

  for (const [h, v] of Object.entries(c.req_headers)) {
    if (TOKEN_HEADER.test(h)) {
      const dk = depKind("header." + h);
      const pre = /^(Bearer|Token|Basic)\s+/.exec(v);
      out["header." + h] = { field: h, location: "header", sample: plen(v) > 12 ? "<opaque>" : v, prefix: pre ? pre[0] : "",
        kind: dk === "dependency" || dk === "session" ? dk : "constant",
        ...(dk === "dependency" || dk === "session" ? { source: deps["header." + h].from_response_path } : {}) };
    }
  }
  for (const f of Object.values(out)) { // long opaque values are not stored: the runner takes them fresh
    if (isStr(f.sample) && plen(f.sample) > 200) f.sample = `<opaque ${plen(f.sample)}>`;
    if (f.kind !== "parameter" || (f.values || []).some((x: any) => plen(pyStr(x)) > 200)) delete f.values;
  }
  return out;
}

// ---------------------------------------------------------------- mapping
/** The HTML page where the form of request i lived: the latest HTML response with the same path as the referer
 * or as the request itself; otherwise the latest HTML. Universal. */
export function pageFor(calls: Call[], i: number): number | null {
  const c = calls[i];
  const want = c.referer ? [urlsplit(c.referer).path] : [];
  want.push(urlsplit(c.url).path);
  let lastHtml: number | null = null;
  for (let j = i - 1; j >= 0; j--) {
    const p = calls[j];
    if (p.status && p.status >= 200 && p.status < 300 && (p.res_text.includes("<form") || p.res_text.includes("<input"))) {
      if (want.includes(urlsplit(p.url).path)) return j;
      lastHtml = lastHtml === null ? j : lastHtml;
    }
  }
  return lastHtml;
}

const notEmpty = (v: any) => !(v === null || v === undefined || v === "" || (Array.isArray(v) && !v.length));

/** What the recorded response shows, for the outcome evidence of the handoff (values are templated there). */
export function responseEvidence(c: Call, fields: Record<string, any>, includeTraceShape = false) {
  const txt = c.res_text || "", mime = c.res_mime || "";
  const tm = /<title>([\s\S]*?)<\/title>/i.exec(txt);
  const out: Record<string, any> = { status: c.status, mime, bytes: c.res_size, title: (tm ? tm[1] : "").trim() || null };
  const loc = c.res_hdr.location;
  if (loc) out.location = loc;
  const disp = c.res_hdr["content-disposition"] || "";
  const fn = /filename\*?=(?:UTF-8'')?"?([^";]+)/.exec(disp);
  if (fn) out.file = fn[1];
  if (mime.includes("html") || mime.includes("xml")) {
    out.messages = U.htmlMessages(txt).map((m) => m.slice(0, 160)).slice(0, 3);
    out.tables = U.htmlTables(txt).filter((t) => t.length).map((t) => Object.keys(t[0]).slice(0, 12)).slice(0, 3);
    if (includeTraceShape) {
      const columns = (c.response_context?.tables || []).filter(shape => !shape.data_rows).map(shape => shape.columns);
      if (columns.length && out.tables.every((table: string[]) => table.every(k => /^col\d+$/.test(k)))) out.tables = columns;
    }
  }
  if (c.res_json !== null && c.res_json !== undefined) {
    let j = c.res_json;
    if (isDict(j) && Object.keys(j).length === 1 && "d" in j) j = j.d; // ASP.NET page methods wrap in {"d": ...}
    out.json_keys = isDict(j) ? Object.keys(j).slice(0, 20) : Array.isArray(j) && j.length && isDict(j[0]) ? Object.keys(j[0]).slice(0, 20) : [];
  }
  // caller values the response shows back (e.g. the requested id): evidence that it answered that request
  out.echoes = Object.entries(fields).filter(([, f]) => f.kind === "parameter" && isStr(f.sample) && plen(f.sample) >= 3 && txt.includes(f.sample)).map(([k]) => k);
  return Object.fromEntries(Object.entries(out).filter(([, v]) => notEmpty(v)));
}

/** Cookie names the site sets (names only, never values), and whether an anti-bot service is in front. */
export function sessionInfo(entries: Entry[], site: string) {
  const names = new Set<string>(), waf = new Set<string>();
  for (const e of entries) {
    if (siteOf(urlsplit(e.request.url).netloc) !== siteOf(site)) continue;
    for (const h of e.response.headers || []) {
      if (String(h.name).toLowerCase() === "set-cookie") {
        const n = String(h.value).split("=")[0].trim();
        if (n) {
          names.add(n);
          if (U.WAF_COOKIE.test(n + "=")) waf.add(n);
        }
      }
    }
    const p = urlsplit(e.request.url).path;
    if (U.antibot(p)) waf.add(p.replace(/^\/+|\/+$/g, "").split("/")[0]);
  }
  const cmp = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
  return { cookies: [...names].filter((n) => !waf.has(n)).sort(cmp), anti_bot: [...waf].sort(cmp) };
}

const requestShape = (c: Call) => {
  const bk = isDict(c.req_body) ? Object.keys(c.req_body).sort() : [];
  const qk = parseQsl(urlsplit(c.url).query).map(([k]) => k).sort();
  return [c.method, c.host, c.path, bk, qk];
};
const sigOf = (c: Call) => JSON.stringify([...requestShape(c), c.req_kind]);
const round3 = (x: number) => Math.round(x * 1000) / 1000;

export function inferSiblingRoutes(calls: Call[]) {
  const consumed = new Set(calls.flatMap(c => (c.depends_on || []).map(d => d.from_call)));
  const groups = new Map<string, { pos: number; shape: string; contract: string; responseType: string; variants: Map<string, [number, string][]> }>();
  calls.forEach((c, i) => {
    const action = c.decision.business_action, url = urlsplit(c.url);
    if (!action || !c.critical || c.decision.role !== "business_read" || c.decision.verb !== "read" ||
        c.method !== "GET" || c.status !== 200 || c.path !== url.path || url.query ||
        !/^\/[A-Za-z0-9._~/-]+$/.test(url.path) || c.depends_on?.length || consumed.has(i)) return;
    const mime = c.res_mime.split(";")[0].trim().toLowerCase();
    let body = c.res_json, schema: unknown;
    if (isDict(body) && Object.keys(body).length &&
        Object.values(body).every(v => ["string", "number", "boolean"].includes(typeof v))) {
      body = Object.fromEntries(Object.keys(body).sort().map(k => [k, body[k]]));
      schema = Object.entries(body).map(([k, v]) => [k, typeof v]);
    } else if (mime.includes("html") && c.html_evidence?.task_result) {
      body = U.htmlTables(c.res_text, 200).filter(table => Object.keys(table[0]).length > 1);
      if (!body.length || U.antibotChallenge(c.res_text)) return;
      schema = body.map((table: Record<string, string>[]) => Object.keys(table[0]).sort());
    } else return;
    const segments = url.path.split("/"), content = JSON.stringify(body);
    segments.forEach((segment, pos) => {
      const file = /^([a-zA-Z][a-zA-Z_-]*?)(\d{1,12}|\d{4}-\d{2}-\d{2})(\.[a-zA-Z][a-zA-Z0-9]{0,9})$/.exec(segment);
      if (!file && (!/^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(segment) || /^v\d+$/i.test(segment))) return;
      const [prefix, value, suffix] = file?.slice(1) || ["", segment, ""];
      const kind = /^\d+$/.test(value) ? "integer" : file ? "date" : "slug";
      const shape = [...segments.slice(0, pos), prefix + "{route_value}" + suffix, ...segments.slice(pos + 1)].join("/");
      const contract = JSON.stringify([url.scheme, url.netloc, action, shape]);
      const responseType = JSON.stringify([mime, schema, kind]);
      const key = JSON.stringify([c.run, c.capture_pass, contract, responseType, pos]);
      const { variants } = groups.get(key) || groups.set(key, { pos, shape, contract, responseType, variants: new Map() }).get(key)!;
      const entries = variants.get(value) || variants.set(value, []).get(value)!;
      entries.push([i, content]);
    });
  });
  const matches = new Map<number, { contract: string; shape: string; field: RouteSibling }[]>();
  const schemas = new Map<string, Set<string>>();
  for (const { pos, shape, contract, responseType, variants } of groups.values()) {
    const fingerprints = [...variants.values()].map(rows => new Set(rows.map(([, content]) => content)));
    if (variants.size < 2 || fingerprints.some(ds => ds.size !== 1) ||
        new Set(fingerprints.flatMap(ds => [...ds])).size !== variants.size) continue;
    const types = schemas.get(contract) || schemas.set(contract, new Set()).get(contract)!;
    types.add(responseType);
    const [prefix, suffix] = shape.split("/")[pos].split("{route_value}");
    const values = [...variants.keys()].sort();
    for (const [sample, entries] of variants) for (const [i] of entries) {
      const options = matches.get(i) || matches.set(i, []).get(i)!;
      options.push({ contract, shape, field: { position: pos, path_prefix: prefix, path_suffix: suffix, sample, values } });
    }
  }
  const ambiguous = new Set([...matches.values()].filter(options => options.length > 1).flatMap(options => options.map(o => o.contract)));
  for (const [i, [{ contract, shape, field }]] of matches) {
    if (!ambiguous.has(contract) && schemas.get(contract)!.size === 1) {
      calls[i].path = shape;
      calls[i].route_sibling = field;
    }
  }
}

export function buildMapping(calls: Call[], site: string, dropped: Record<string, number>, entries: Entry[], kept: Entry[], decider: string) {
  inferSiblingRoutes(calls);
  // login: the request that sends the password (universal)
  const loginIds = new Set<number>();
  calls.forEach((c, i) => c.sends_secret && loginIds.add(i));
  const usedSigs = new Set<string>();
  const uniqueSig = (sg: string) => { // two actions on the very same request: keep both, in order of appearance
    const base = sg;
    let n = 2;
    while (usedSigs.has(sg)) sg = `${base}_${n++}`;
    usedSigs.add(sg);
    return sg;
  };
  const sigValues = new Map<string, SigValues>();
  for (const c of calls) {
    const s = sigOf(c);
    if (!sigValues.has(s)) sigValues.set(s, new Map());
    const m = sigValues.get(s)!;
    const push = (k: string, v: any) => (m.get(k) || m.set(k, []).get(k)!).push(v);
    if (isDict(c.req_body)) {
      for (const [k, v] of Object.entries(c.req_body)) push(svKey("body", k), isScalar(v) || v === undefined ? (v ?? null) : pyDumps(v));
    }
    for (const [k, v] of parseQsl(urlsplit(c.url).query, true)) push(svKey("query", k), v);
  }

  // instances: consecutive critical steps with the same action (no login or logout)
  const preparation = (x: Call) => x.decision.role === "form_page" && !!x.html_evidence?.has_form;
  const instances: { action: string; ids: number[]; named_by: string }[] = [];
  calls.forEach((c, i) => {
    if (!c.critical || loginIds.has(i) || c.decision.role === "auth") return;
    if (c.download_redirect_from !== undefined && calls[c.download_redirect_from].critical) return;
    const namedBy = c.decision.business_action ? "business_action" : c.ui_action ? "ui" : "request";
    const name = c.decision.business_action || c.ui_action || `${c.decision.verb} ${c.path}`;
    const first = instances.length ? calls[instances[instances.length - 1].ids[0]] : null;
    // the same action again from a new UI event that repeats its first request (e.g. opening one detail page after
    // another) is a new occurrence of the action, not one more step of it
    const previousIds = instances.at(-1)?.ids || [];
    const previous = previousIds.length ? calls[previousIds[previousIds.length - 1]] : null;
    const differentEvent = first !== null && c.ui_event !== null && c.ui_event !== first.ui_event;
    const repeat = differentEvent && (sigOf(c) === sigOf(first) || (
      c.decision.role === "business_write" && first.decision.role === "business_write" &&
      JSON.stringify(requestShape(c)) === JSON.stringify(requestShape(first)) &&
      !c.depends_on?.some((d) => previousIds.includes(d.from_call))));
    const separate = previous && preparation(previous) !== preparation(c) &&
      !c.depends_on?.some((d) => previousIds.includes(d.from_call));
    const independentSelection = previous && (previous.selection_default && c.selection_query ||
      previous.selection_query && c.selection_default);
    if (!instances.length || instances[instances.length - 1].action !== name || repeat || separate || independentSelection || c.route_sibling || previous?.route_sibling)
      instances.push({ action: name, ids: [], named_by: namedBy });
    instances[instances.length - 1].ids.push(i);
  });
  const total = instances.length || 1;
  const byAction = new Map<string, typeof instances>();
  for (const inst of instances) (byAction.get(inst.action) || byAction.set(inst.action, []).get(inst.action)!).push(inst);

  // The most frequent sequence represents the action. Keep variants that cover another route
  // or a different write request shape at the same route.
  const routeOf = (i: number) => {
    const c = calls[i];
    return c.decision.role === "business_write" ? sigOf(c) : JSON.stringify([c.method, c.host, c.path]);
  };
  const seqOf = (inst: (typeof instances)[number]) => JSON.stringify(inst.ids.map((i) => sigOf(calls[i])));
  const variants: { name: string; insts: typeof instances; ids: number[]; variantOf: string | null }[] = [];
  for (const [name, insts] of byAction) {
    const seqs = new Map<string, number>();
    for (const inst of insts) seqs.set(seqOf(inst), (seqs.get(seqOf(inst)) || 0) + 1);
    const ordered = [...seqs.entries()].sort((a, b) => b[1] - a[1] || JSON.parse(b[0]).length - JSON.parse(a[0]).length);
    const groups: { insts: typeof instances; ids: number[]; routes: Set<string>; order: string[] }[] = [];
    for (const [seq] of ordered) {
      const members = insts.filter((inst) => seqOf(inst) === seq);
      const routes = members[0].ids.map(routeOf);
      const home = groups.find((g) => routes.every((r) => g.routes.has(r)));
      if (home) home.insts.push(...members);
      else groups.push({ insts: members, ids: members[0].ids, routes: new Set(routes), order: routes });
    }
    groups.forEach((g, k) => {
      let label = name;
      if (k) {
        const newPath: string = JSON.parse(g.order.find((r) => !groups[0].routes.has(r))!)[2];
        const base = `${name} (${newPath.replace(/\/+$/, "").split("/").pop() || newPath})`;
        label = base;
        let n = 2;
        while (byAction.has(label) || variants.some((v) => v.name === label)) label = `${base} ${n++}`;
      }
      variants.push({ name: label, insts: g.insts, ids: g.ids, variantOf: k ? name : null });
    });
  }

  const actions: Record<string, any> = {};
  for (const { name, insts, ids, variantOf } of variants) {
    // a GET that only follows the previous step's redirect is not a step: the runner does it
    const stepsIds: number[] = [];
    for (const i of ids) {
      const c = calls[i];
      if (stepsIds.length && c.method === "GET") {
        const p = calls[stepsIds[stepsIds.length - 1]];
        const loc = p.res_hdr.location;
        if ([301, 302, 303, 307, 308].includes(p.status) && loc && urlsplit(loc).path === urlsplit(c.url).path) continue;
      }
      stepsIds.push(i);
    }
    const opIds = new Set(stepsIds);
    const stepsOut: any[] = [];
    for (const i of stepsIds) {
      const c = calls[i];
      // the page that held the form; for a GET only when it carries a query (a GET form), for its controls
      let pj = c.method !== "GET" || urlsplit(c.url).query ? pageFor(calls, i) : null;
      if (pj !== null && c.method === "GET" && !(c.referer && urlsplit(calls[pj].url).path === urlsplit(c.referer).path)) pj = null;
      const ctrls = pj !== null ? U.parseControls(calls[pj].res_text + "\n" + U.partialFragments(calls[pj].res_text)) : [];
      const fields = classifyFields(c, ctrls, sigValues.get(sigOf(c)) || new Map(), opIds, loginIds);
      const needsPage = c.method !== "GET" && Object.values(fields).some((f: any) => f.kind === "page_state") && (pj === null || !opIds.has(pj));
      let pageUrl: string | null = null;
      if (needsPage) pageUrl = pj !== null ? calls[pj].url : c.referer || c.url;
      const headers: Record<string, string> = {};
      for (const [k, v] of Object.entries(c.req_headers)) {
        if (["x-requested-with", "faces-request", "x-microsoftajax", "accept"].includes(k) || TOKEN_HEADER.test(k)) headers[k] = v;
      }
      stepsOut.push({
        har_index: c.idx, method: c.method, url: `${c.scheme}://${c.host}${c.path}`, recorded_url: c.url,
        query: parseQsl(urlsplit(c.url).query).map(([k]) => k), path_template: c.path,
        content_type: c.method !== "GET" ? c.content_type : null, body_kind: c.req_kind,
        headers, referer: c.referer, page: pageUrl,
        verb: c.decision.verb, role: c.decision.role, p_critical: round3(c.decision.critical),
        decided_by: c.decision.source, critical_reason: c.critical_reason ?? null,
        body: redact(c.req_body), ui_trigger: c.ui_action,
        ...(c.trigger ? { trigger: c.trigger } : {}),
        status: c.status, response: responseEvidence(calls[c.download_redirect_to ?? i], fields, decider === "openai"),
        fields,
        depends_on: (c.depends_on || []).map((d) => ({ field: d.field, from_har_index: calls[d.from_call].idx, response_path: d.from_response_path,
          in_operation: opIds.has(d.from_call) })),
      });
    }
    const verbs = stepsOut.map((st) => st.verb).filter((v) => ["create", "update", "delete"].includes(v));
    const verb = verbs.length ? verbs[verbs.length - 1] : stepsOut.length ? stepsOut[stepsOut.length - 1].verb : "read";
    const ms = U.mainStep(stepsOut);
    actions[name] = { signature: uniqueSig(U.requestSignature(site, verb, ms.path_template, ms.fields)), named_by: insts[0].named_by,
      usage_pct: Math.round(1000 * insts.length / total) / 10, count: insts.length,
      passes: new Set(insts.flatMap((inst) => inst.ids.map((i) => calls[i].run))).size, verb, steps: stepsOut };
    if (variantOf) actions[name].variant_of = variantOf;
  }

  let login: any = null;
  if (loginIds.size) {
    const i = Math.min(...loginIds);
    const c = calls[i];
    const pj = pageFor(calls, i);
    const ctrls = pj !== null ? U.parseControls(calls[pj].res_text) : [];
    const fields = classifyFields(c, ctrls, new Map(), new Set(), new Set());
    for (const f of Object.values(fields)) { // without the env var, the user is the visible field that is not the password
      if (f.kind === "parameter" && (U.USER_NAME.test(f.field) || ["text", "email"].includes(f.control))) f.kind = "user";
    }
    login = { har_index: c.idx, page: pj !== null ? calls[pj].url : c.referer, method: c.method, url: c.url,
      content_type: c.content_type, body_kind: c.req_kind, fields,
      headers: Object.fromEntries(Object.entries(c.req_headers).filter(([k]) => ["x-requested-with", "accept", "content-type"].includes(k))) };
    // MCP connector compatibility: the login also goes as an action with role auth
    actions["log in"] = { signature: uniqueSig(U.requestSignature(site, "auth", c.path, fields)), named_by: "rule",
      usage_pct: 0, count: 1, passes: 1, verb: "auth", steps: [{
        har_index: c.idx, method: c.method, url: c.url, recorded_url: c.url, query: [], path_template: c.path,
        content_type: c.content_type, body_kind: c.req_kind, headers: {}, referer: c.referer, page: login.page,
        verb: "auth", role: "auth", p_critical: 1.0, decided_by: c.decision.source, critical_reason: null,
        body: redact(c.req_body), ui_trigger: c.ui_action, status: c.status, response: {}, fields, depends_on: [],
        ...(c.trigger ? { trigger: c.trigger } : {}) }] };
  }
  const cost = calls.reduce((s, c) => s + (c.decision.cost || 0), 0);
  return {
    site, origin: calls.length ? `${calls[0].scheme}://${site}` : `https://${site}`,
    decided_by: decider !== "rules" ? decider : "baseline",
    stats: { har_entries: entries.length, after_universal_rules: kept.length, dropped,
      critical: calls.filter((c) => c.critical).length, passes: new Set(calls.map((c) => c.run)).size,
      decider_cost_usd: Math.round(cost * 1e6) / 1e6,
      decider_fallbacks: decider !== "rules" ? calls.filter((c) => c.decision.source === "baseline").length : 0 },
    login, session: sessionInfo(entries, site), actions,
  } as Record<string, any>;
}

export function report(out: Record<string, any>): string {
  const s = out.stats;
  const lines = [`# Mapping of ${out.site} (decided by: ${out.decided_by})`, "",
    `${s.har_entries} requests in the HAR, ${s.after_universal_rules} after universal rules, ${s.critical} critical.`,
    `Dropped by universal rules: ${pyDumps(s.dropped, { ensureAscii: false }).replace(/"/g, "'")}`, ""];
  if (out.login) {
    const lg = out.login;
    lines.push(`Login: ${lg.method} \`${lg.url}\` (page ${lg.page}); fields: ` +
      Object.values(lg.fields).map((f: any) => `${String(f.field).slice(-30)}=${f.kind}`).join(", "));
    lines.push("");
  }
  const acts = Object.entries(out.actions).sort((a: any, b: any) => b[1].usage_pct - a[1].usage_pct);
  for (const [name, a] of acts as [string, any][]) {
    const tag = a.action_id ? `\`${a.action_id}\` r${a.revision}` : "connection";
    lines.push(`## ${name}  (${tag}, verb: ${a.verb}, usage ${pyNum(a.usage_pct)}%)`);
    for (const st of a.steps) {
      const why = st.critical_reason ? ` [${st.critical_reason}]` : "";
      lines.push(`- #${st.har_index} **${st.method}** \`${String(st.url).slice(0, 110)}\` ${st.role}/${st.verb} p=${pyNum(st.p_critical)}${why}`);
      const params = Object.values(st.fields).filter((f: any) => f.kind === "parameter").map((f: any) => String(f.label || f.field).slice(0, 30));
      const others: Record<string, number> = {};
      for (const f of Object.values(st.fields) as any[]) if (f.kind !== "parameter") others[f.kind] = (others[f.kind] || 0) + 1;
      lines.push(`  - parameters: ${params.join(", ") || "-"}; other fields: ${Object.keys(others).length ? pyDumps(others, { ensureAscii: false }).replace(/"/g, "'") : "-"}` +
        (st.page ? `; opens first ${String(st.page).slice(0, 80)}` : ""));
    }
    lines.push("");
  }
  const pend = out.unexecuted_forms || [];
  if (pend.length) {
    lines.push("## Forms detected but not submitted (safe mode)");
    for (const f of pend) {
      const names = f.fields.filter((x: any) => x.name).map((x: any) => x.name).join(", ").slice(0, 120);
      lines.push(`- **${f.method}** \`${f.action}\` on "${f.page_title}" button ${pyDumps((f.submits || []).slice(0, 2), { ensureAscii: false }).replace(/"/g, "'")} fields: ${names}` +
        ` (\`${f.action_id}\` r${f.revision}, ${f.effect})`);
    }
    lines.push("");
  }
  return lines.join("\n");
}

const pyNum = (x: number) => (Number.isInteger(x) ? `${x}.0` : String(x));

// ---------------------------------------------------------------- the whole pipeline on one capture folder
export type MapOptions = {
  captureDir: string; task?: string; taskFile?: string; actions?: string | string[]; site?: string; windowMs?: number;
  minCritical?: number; decider?: string; workers?: number; dump?: string; noDecisionCache?: boolean; decisionCacheDir?: string;
  secretValues?: string[]; userValues?: string[]; log?: (msg: string) => void;
};

export function parseBusinessActions(actions: string | string[] | undefined, task: string): string[] {
  let biz = Array.isArray(actions) ? actions.map((x) => x.trim()).filter(Boolean) : (actions || "").split(",").map((x) => x.trim()).filter(Boolean);
  if (!biz.length && task) { // the action list may come at the end of the task description
    const m = /(?:business actions|acciones de negocio)\**\s*(?:\([^)]*\))?\s*:?\**\s*:?\s*\n?(.+)/i.exec(task);
    if (m) biz = m[1].split(",").map((x) => x.replace(/^[ .*]+|[ .*]+$/g, "")).filter(Boolean);
  }
  return biz;
}

async function pool<T, R>(items: T[], n: number, fn: (x: T) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array(items.length);
  let next = 0;
  await Promise.all(Array.from({ length: Math.max(1, Math.min(n, items.length)) }, async () => {
    while (next < items.length) {
      const i = next++;
      out[i] = await fn(items[i]);
    }
  }));
  return out;
}

/** Steps 1-5: load, filter, describe, decide, close dependencies and build mapping.json (without ids yet). */
export async function mapCapture(o: MapOptions) {
  const log = o.log || ((m: string) => process.stderr.write(m + "\n"));
  const task = o.taskFile ? readFileSync(o.taskFile, "utf8") : o.task || "";
  const biz = parseBusinessActions(o.actions, task);
  const { entries, actions } = load(o.captureDir);
  const site = o.site || actions.map((x) => (String(x.page || "").startsWith("http") ? urlsplit(x.page).netloc : null)).find(Boolean)
    || urlsplit(entries[0].request.url).netloc;
  const [kept, dropped] = universalFilter(entries, site);
  const secretVals = o.secretValues ?? [process.env.DADI_PASS || ""];
  const userVals = o.userValues ?? [process.env.DADI_USER || ""];
  const windowMs = o.windowMs ?? 3000;

  const calls: Call[] = [];
  const captureActions = new Map(actions.filter((a) => "i" in a).map((a) => [JSON.stringify([a._run, a.i]), a]));
  for (const e of kept) {
    const req = e.request, res = e.response;
    const t = isoMs(e.startedDateTime);
    let [kind, b] = parseBody(req);
    if (b && typeof b === "object") b = U.maskSecrets(b, secretVals, userVals);
    const [rtxt, rraw] = bodyText(res.content);
    let rj: any = null;
    if (rtxt.trim().startsWith("{") || rtxt.trim().startsWith("[")) {
      try { rj = JSON.parse(rtxt); } catch { rj = null; }
    }
    const rh: [string, string][] = (res.headers || []).map((h: any) => [h.name, h.value]);
    const sp = urlsplit(req.url);
    const qh: Record<string, string> = {};
    for (const h of req.headers || []) {
      const n = String(h.name).toLowerCase();
      if (n !== "cookie" && n !== "user-agent") qh[n] = h.value;
    }
    const pass = e._dadiPass ?? null;
    let recorded = captureActions.get(JSON.stringify([e._run, e._dadiAction]));
    if (recorded && pass && recorded.pass != null && recorded.pass !== pass) recorded = null;
    const ev = recorded || correlate(t, e._run, actions, windowMs);
    const target = ev && (ev.el?.href || ev.href || (ev.kind === "navigate" ? ev.page : null));
    const targeted = !!(ev && ["click", "submit", "navigate"].includes(ev.kind) &&
      ((target && withoutFragment(target, ev.page || req.url) === withoutFragment(req.url)) ||
        (!target && recorded && e._resourceType === "document" && ["click", "submit"].includes(ev.kind) &&
          ev.page === qh.referer && t - ev.t >= -150 && t - ev.t <= windowMs)));
    calls.push({
      t, idx: e._idx, run: e._run, method: String(req.method).toUpperCase(), url: req.url, scheme: sp.scheme,
      host: sp.netloc, path: sp.path, req_headers: qh, referer: qh.referer ?? null,
      content_type: req.postData?.mimeType || qh["content-type"] || null,
      req_kind: kind, req_body: b, status: res.status, res_headers: rh,
      res_hdr: Object.fromEntries(rh.map(([k, v]) => [k.toLowerCase(), v])), res_mime: res.content?.mimeType || "",
      res_json: rj, res_text: rtxt, res_size: rraw.length,
      sends_secret: truthy(b) ? pyDumps(b, { ensureAscii: false }).includes(U.SECRET_MARK) : false,
      ui_action: actionLabel(ev), ui_event: ev ? JSON.stringify([e._run, ev.t, ev.kind]) : null,
      trigger: requestTrigger(e, recorded, actions, qh.referer, t, windowMs),
      capture_pass: pass, resource_type: e._resourceType ?? null, targeted_ui: targeted,
      ui_effect: ev && ev.kind === "intent" && ev.effect === "read" ? "read" : null,
      ui_filter: observedFilter(ev, req.url, String(req.method).toUpperCase(), e._resourceType, t, windowMs),
    });
  }
  for (const c of calls) {
    c.path = U.templatePath(c.path);
    c.html_evidence = htmlEvidence(c, task, biz);
    c.partial_interaction = partialInteraction(c);
    c.command_effect = commandEffect(c);
    c.opens_dialog = opensDialog(c);
  }
  // polling (universal): the same request repeated at regular intervals, or a repeated GET with only a cache-buster
  const groups = new Map<string, Call[]>();
  for (const c of calls) {
    const sig = c.req_body !== null && c.req_body !== undefined ? pyDumps(redact(c.req_body), { sortKeys: true }) : "";
    const key = JSON.stringify([c.method, c.host, c.path, sig]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(c);
  }
  for (const cs of groups.values()) {
    if (cs.every((c) => /<html|<!doctype/i.test(c.res_text.slice(0, 500)))) {
      for (const c of cs) c.polling = false; // a full page opened again is navigation, not polling
      continue;
    }
    const ts = cs.map((c) => c.t);
    const gaps = ts.slice(1).map((y, i) => y - ts[i]);
    const regular = cs.length >= 4 && Math.max(...gaps) - Math.min(...gaps) < 0.6 * (gaps.reduce((a, b) => a + b, 0) / gaps.length) + 500;
    const busted = cs.length >= 2 && cs.every((c) => c.method === "GET" && parseQsl(urlsplit(c.url).query).length > 0 &&
      parseQsl(urlsplit(c.url).query).every(([k, v]) => isTimestamp(k, v, c.t)));
    for (const c of cs) c.polling = regular || busted;
  }
  calls.forEach((c, i) => {
    c.prev = i && calls[i - 1].run === c.run ? `${calls[i - 1].method} ${calls[i - 1].path}` : null;
    c.next = i + 1 < calls.length && calls[i + 1].run === c.run ? `${calls[i + 1].method} ${calls[i + 1].path}` : null;
  });
  findDependencies(calls);
  markLinkedRecords(calls);
  markRecordLineage(calls);
  markDownloadRedirects(calls);
  markLoginBootstrap(calls);
  markSelectionQueries(calls);

  const stateProviders = new Map<number, Set<string>>();
  for (const c of calls) {
    for (const d of c.depends_on || []) {
      const prefix = "html.input.";
      if (!d.from_response_path.startsWith(prefix)) continue;
      if (!stateProviders.has(d.from_call)) stateProviders.set(d.from_call, new Set());
      stateProviders.get(d.from_call)!.add(d.from_response_path.slice(prefix.length));
    }
  }
  for (const [i, fields] of stateProviders) calls[i].form_state_only = formStateOnly(calls[i], fields);

  const decider = D.pick(o.decider);
  if (decider === "openai" || (o.dump && decider !== "jev")) responseContext(calls, [...secretVals, ...userVals]);
  if (o.dump) {
    const lines: string[] = [];
    if (decider === "jev") {
      for (const c of calls) lines.push(JSON.stringify({ har_index: c.idx,
        body: D.bodyFor("jev", requestState(c), task, biz, ROLES, VERBS, site) }));
    } else {
      await traceDecisions(calls, task, biz, site, log, undefined, entry => lines.push(JSON.stringify(entry)), false);
    }
    writeFileSync(o.dump, lines.join("\n") + "\n");
  }
  log(`decider: ${decider}` + (decider !== "rules" ? ` (${D.modelFor(decider)})` : " (no OPENAI_API_KEY / OPENROUTER_API_KEY: universal HTTP rules only)"));
  const failures: string[] = [];
  let answered = 0;
  const cacheDir = o.noDecisionCache ? undefined : o.decisionCacheDir || join(process.env.XDG_CACHE_HOME || join(homedir(), ".cache"), "dadi", "decisions");
  const decisions = decider === "openai" ? await traceDecisions(calls, task, biz, site, log, cacheDir) :
    await pool(calls, o.workers ?? 8, async (c) => {
    if (decider === "rules" || c.polling) return fallback(c, biz, c.polling ? "polling" : "rules_requested");
    if (failures.length >= 5 && !answered) return fallback(c, biz, "circuit_open");
    try {
      const d = await decideWith(decider, c, task, biz, site, cacheDir);
      if (!d.cache_hit) answered++;
      return d;
    } catch (ex: any) {
      failures.push(String(ex?.message || ex));
      if (failures.length <= 3) log(`${decider} failed on #${c.idx}, using the baseline: ${ex?.message || ex}`);
      return fallback(c, biz, "transport_error");
    }
  });
  const minCritical = o.minCritical ?? 0.5;
  calls.forEach((c, i) => {
    c.decision = decisions[i];
    c.critical = c.decision.critical >= minCritical && c.decision.role !== "noise";
  });
  // dependency closure: whatever feeds a critical request is critical too
  let changed = true;
  while (changed) {
    changed = false;
    for (const c of calls) {
      if (!c.critical) continue;
      for (const d of c.depends_on || []) {
        const src = calls[d.from_call];
        if (!src.critical) {
          src.critical = changed = true;
          src.critical_reason = `feeds #${c.idx} ${c.method} ${c.path} (${d.field.slice(0, 40)})`;
          if (!src.decision.business_action) {
            src.decision.business_action = c.decision.business_action;
            if (c.decision.business_action) src.decision.field_sources.business_action = { source: "dependency", reason: "inherited_action" };
          }
        }
      }
    }
  }
  if (failures.length) log(`${decider}: ${failures.length} of ${calls.length} requests fell back to the baseline`);
  const out = buildMapping(calls, site, dropped, entries, kept, decider);
  const perRequest = [
    ...calls.map((c) => ({ index: c.idx, critical: c.critical, role: c.decision.role, verb: c.decision.verb,
      business_action: c.decision.business_action, p_critical: c.decision.critical, decided_by: c.decision.source,
      path_template: c.path, reason: c.critical_reason || (c.polling ? "polling" : c.critical ? "above_threshold"
        : c.decision.role === "noise" ? "noise" : "below_threshold"),
      field_sources: c.decision.field_sources || {}, cache_hit: !!c.decision.cache_hit,
      ...(c.decision.decision_evidence ? { decision_evidence: c.decision.decision_evidence } : {}),
      ...(c.trigger ? { trigger: c.trigger } : {}) })),
    ...entries.filter((e) => e._filter_reason).map((e) => ({ index: e._idx, critical: false, role: "filtered", verb: "none",
      decided_by: "filter", reason: e._filter_reason })),
  ].sort((a, b) => a.index - b.index);

  const fp = join(o.captureDir, "forms.json");
  if (existsSync(fp)) { // from the explorer: forms seen but not submitted (safe mode)
    out.unexecuted_forms = [];
    for (const f of JSON.parse(readFileSync(fp, "utf8"))) {
      const editable = (f.fields || []).filter((x: any) => x.name && !["submit", "button", "image", "reset", "hidden"].includes(x.type));
      if (f.executed || !editable.length || incidentalForm(f, task)) continue; // nothing a person types or picks (action="#", hidden-only): not an action
      f.effect = formEffect(f, editable);
      out.unexecuted_forms.push(f);
    }
    const taken = new Set(Object.values(out.actions).map((x: any) => x.signature));
    for (const f of out.unexecuted_forms) {
      const base = U.formSignature(site, f, f.effect);
      let sg = base, n = 2;
      while (taken.has(sg)) sg = `${base}_${n++}`; // the same form on two pages: keep both, in order
      f.signature = sg;
      taken.add(sg);
    }
  }
  return { mapping: out, perRequest, site, task, businessActions: biz, decider, runName: basename(resolve(o.captureDir)) };
}
