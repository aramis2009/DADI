// Catalog: reads the mapping.json files the Mapping produces (mapper.py) and turns them into MCP tools.
// Nothing site-specific: everything comes from the mapping (actions, steps, dependencies, forms).
// Reads the English keys (actions, steps, verb, usage_pct, unexecuted_forms, action_id) and, for older
// mapping.json files, the Spanish ones (acciones, pasos, verbo, uso_pct, formularios_sin_ejecutar).
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { manualLoginSchema, type ManualLogin } from "./manual-login.js";

export type Dep = { field: string; from_har_index: number; response_path: string };
export type Step = {
  har_index: number; method: string; url: string; query: string[]; verb: string; role: string;
  body: unknown; depends_on: Dep[]; ui_trigger?: string;
  contentType?: string; // from the HAR, if present
};
export type Form = {
  page: string; page_title?: string; method: string; action: string; submits: string[];
  fields: { name: string; type: string; label?: string }[]; hidden_fields: string[];
  action_id?: string;
};
export type Param = { name: string; where: "path" | "query" | "body" | "page" | "filter"; description: string; required: boolean; example?: unknown };
export type ToolDef = {
  name: string; title: string; description: string; site: string; origin: string;
  effect: "read" | "write"; verb: string; usoPct?: number;
  actionId?: string; // stable id from the Mapping (<site>__<verb>_<resource>), shared with the API/MCP catalogs
  params: Param[];
  kind: "action" | "form";
  steps?: Step[]; form?: Form;
};
export type Site = { site: string; origin: string; source: string; decidedBy: string; login?: Step; manualLogin?: ManualLogin; tools: ToolDef[] };

const slug = (s: string) =>
  s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase()
    .replace(/^(intent|intenci[oó]n):\s*/, "").replace(/\{[^}]*\}/g, "").replace(/\.(php|aspx?|jsp|do|cgi|html?)\b/g, "")
    .replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 48) || "action";

const OPAQUE = /token|csrf|xsrf|viewstate|eventvalidation|nonce|__/i;
const SECRET = /pass|clave|pwd|contrase|secret/i;

function findMappings(dir: string, out: string[] = []): string[] {
  if (!existsSync(dir)) return out;
  for (const n of readdirSync(dir)) {
    const p = join(dir, n);
    if (statSync(p).isDirectory()) findMappings(p, out);
    else if (n === "mapping.json") out.push(p);
  }
  return out;
}

function harTypes(dir: string): Map<number, string> {
  const m = new Map<number, string>();
  const f = join(dir, "network.har");
  if (!existsSync(f)) return m;
  try {
    const entries = JSON.parse(readFileSync(f, "utf8")).log.entries as any[];
    entries.forEach((e, i) => { const t = e.request?.postData?.mimeType; if (t) m.set(i, t); });
  } catch { /* unreadable HAR: go on without types */ }
  return m;
}

function stepParams(st: Step, deps: Set<string>): Param[] {
  const u = new URL(st.url);
  const ps: Param[] = [];
  for (const m of u.pathname.matchAll(/\{([^}]*)\}/g)) {
    ps.push({ name: m[1] && m[1] !== "…" ? m[1] : "id", where: "path", required: true, description: `id in the path of ${st.method} ${u.pathname}` });
  }
  for (const q of st.query) {
    if (deps.has("query." + q)) continue;
    ps.push({ name: q, where: "query", required: false, description: `"${q}" parameter of ${st.method} ${u.pathname}` });
  }
  if (st.body && typeof st.body === "object" && !Array.isArray(st.body)) {
    for (const [k, v] of Object.entries(st.body as Record<string, unknown>)) {
      if (deps.has("body." + k) || OPAQUE.test(k)) continue;
      ps.push({ name: k, where: "body", required: false, example: typeof v === "string" && v.length < 60 ? v : undefined,
        description: `"${k}" field of ${st.method} ${u.pathname}` });
    }
  }
  return ps;
}

export function loadCatalog(dir: string): Site[] {
  const sites: Site[] = [];
  for (const file of findMappings(dir)) {
    let m: any;
    try { m = JSON.parse(readFileSync(file, "utf8")); } catch { continue; }
    const types = harTypes(dirname(file));
    const actions = m.actions || m.acciones || {};
    let origin = "";
    let login: Step | undefined;
    const tools: ToolDef[] = [];
    for (const [name, a] of Object.entries<any>(actions)) {
      const steps: Step[] = (a.steps || a.pasos || []).map((p: any) => ({ ...p, query: p.query || [], depends_on: p.depends_on || [], contentType: types.get(p.har_index) ?? p.contentType }));
      if (!steps.length) continue;
      origin ||= new URL(steps[0].url).origin;
      const auth = steps.filter((p) => p.verb === "auth" || p.role === "auth");
      if (auth.length && !login) login = auth[auth.length - 1];
      const biz = steps.filter((p) => !(p.verb === "auth" || p.role === "auth"));
      if (!biz.length) continue;
      const params = new Map<string, Param>();
      for (const st of biz) {
        const deps = new Set(st.depends_on.map((d) => d.field));
        for (const p of stepParams(st, deps)) if (!params.has(p.name)) params.set(p.name, p);
      }
      // Optional mapping annotations (reviewed reverse engineering): parameter descriptions and a row filter.
      const notes: Record<string, any> = a.params || a.parametros || {};
      for (const [k, n] of Object.entries<any>(notes)) {
        const p = params.get(k);
        if (!p) continue;
        const desc = n.description ?? n.descripcion, req = n.required ?? n.requerido, ex = n.example ?? n.ejemplo;
        if (desc) p.description = desc;
        if (req != null) p.required = req;
        if (ex) p.example = ex;
      }
      const filter = a.filter ?? a.filtro;
      if (filter) params.set("filter", { name: "filter", where: "filter", required: false,
        description: typeof filter === "string" ? filter : "Text to keep only the rows that contain it (ignoring case and accents)" });
      const verb = a.verb || a.verbo || biz[biz.length - 1].verb;
      const usage = a.usage_pct ?? a.uso_pct;
      const effect = ["create", "update", "delete"].includes(verb) ? "write" : "read";
      const stepsTxt = biz.map((s) => `${s.method} ${new URL(s.url).pathname}`).join(" → ");
      const title = name.replace(/^(intent|intención):\s*/, "");
      tools.push({
        name: a.tool ? slug(a.tool) : slug(name), title, site: m.site, origin, effect, verb, usoPct: usage, actionId: a.action_id,
        kind: "action", steps: biz, params: [...params.values()],
        description: (a.description || a.descripcion) ? `${a.description || a.descripcion} (site ${m.site}; HTTP steps: ${stepsTxt}).` :
          `${title} on ${m.site} (action mapped from the legacy portal; verb ${verb}; usage ${usage ?? "?"}%` +
          `${a.action_id ? `; action_id ${a.action_id}` : ""}). ` +
          `HTTP steps: ${stepsTxt}. A GET step with parameters only runs if you pass one of its parameters. ` +
          `Returns the useful content of each response (JSON, tables, text and links).`,
      });
    }
    for (const f of (m.unexecuted_forms || m.formularios_sin_ejecutar || []) as Form[]) {
      origin ||= new URL(f.action).origin;
      const label = f.submits?.[0] || f.page_title || new URL(f.action).pathname;
      const params: Param[] = [];
      for (const fl of f.fields) {
        if (!fl.name || ["submit", "button", "reset", "image", "hidden"].includes(fl.type)) continue;
        params.push({ name: fl.name, where: "body", required: false, description: `${fl.label || fl.name} (${fl.type})` });
      }
      for (const [k] of new URL(f.page).searchParams) {
        if (!params.some((p) => p.name === k))
          params.push({ name: k, where: "page", required: false, description: `"${k}" of the form page (${new URL(f.page).pathname}), e.g. the id of the record to edit` });
      }
      const verb = /elimin|borrar|anular|delete|remove/i.test(label) ? "delete" : /guardar|editar|actualizar|modificar|save|edit|update/i.test(label) && new URL(f.page).search ? "update" : "create";
      tools.push({
        name: slug(label), title: label, site: m.site, origin, effect: "write", verb, kind: "form", form: f, params, actionId: f.action_id,
        description: `${label}: write form found on "${f.page_title || f.page}" of ${m.site}. ` +
          `Opens the form page, takes its hidden fields (tokens, ViewState) and sends ${f.method} ${new URL(f.action).pathname}. It WRITES to the real system.`,
      });
    }
    if (!tools.length) continue;
    let manualLogin: ManualLogin | undefined;
    if (m.login_manual) {
      const r = manualLoginSchema.safeParse(m.login_manual);
      if (!r.success) { console.warn(`login_manual inválido en ${file}: ${r.error.message}`); continue; }
      manualLogin = r.data;
    }
    sites.push({ site: m.site, origin, source: file, decidedBy: m.decided_by || "?", login, manualLogin, tools });
  }
  // unique names (with the site as prefix when there is more than one site)
  const multi = new Set(sites.map((s) => s.origin)).size > 1;
  const seen = new Map<string, number>();
  for (const s of sites) for (const t of s.tools) {
    let n = multi ? `${slug(new URL(s.origin).host)}__${t.name}` : t.name;
    const c = seen.get(n) || 0; seen.set(n, c + 1);
    if (c) n = `${n}_${c + 1}`;
    t.name = n.slice(0, 64);
  }
  return sites;
}

export function inputSchema(t: ToolDef) {
  const properties: Record<string, any> = {};
  for (const p of t.params) properties[p.name] = { type: "string", description: p.description + (p.example ? ` (e.g. ${p.example})` : "") };
  return { type: "object" as const, properties, required: t.params.filter((p) => p.required).map((p) => p.name) };
}

export const isSecretField = (k: string) => SECRET.test(k);
