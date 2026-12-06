// Catálogo: lee los mapping.json que produce el Mapping (mapper.py) y los convierte en tools MCP.
// Nada específico de un sitio: todo sale del mapping (acciones, pasos, dependencias, formularios).
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { manualLoginSchema, type ManualLogin } from "./manual-login.js";

export type Dep = { field: string; from_har_index: number; response_path: string };
export type Step = {
  har_index: number; method: string; url: string; query: string[]; verb: string; role: string;
  body: unknown; depends_on: Dep[]; ui_trigger?: string;
  contentType?: string; // del HAR, si está
};
export type Form = {
  page: string; page_title?: string; method: string; action: string; submits: string[];
  fields: { name: string; type: string; label?: string }[]; hidden_fields: string[];
};
export type Param = { name: string; where: "path" | "query" | "body" | "page" | "filter"; description: string; required: boolean; example?: unknown };
export type ToolDef = {
  name: string; title: string; description: string; site: string; origin: string;
  effect: "read" | "write"; verb: string; usoPct?: number;
  params: Param[];
  kind: "action" | "form";
  steps?: Step[]; form?: Form;
};
export type Site = { site: string; origin: string; source: string; decidedBy: string; login?: Step; manualLogin?: ManualLogin; tools: ToolDef[] };

const slug = (s: string) =>
  s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase()
    .replace(/^intenci[oó]n:\s*/, "").replace(/\{[^}]*\}/g, "").replace(/\.(php|aspx?|jsp|do|cgi|html?)\b/g, "")
    .replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 48) || "accion";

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
  } catch { /* HAR ilegible: seguimos sin tipos */ }
  return m;
}

function stepParams(st: Step, deps: Set<string>): Param[] {
  const u = new URL(st.url);
  const ps: Param[] = [];
  for (const m of u.pathname.matchAll(/\{([^}]*)\}/g)) {
    ps.push({ name: m[1] && m[1] !== "…" ? m[1] : "id", where: "path", required: true, description: `id en la ruta de ${st.method} ${u.pathname}` });
  }
  for (const q of st.query) {
    if (deps.has("query." + q)) continue;
    ps.push({ name: q, where: "query", required: false, description: `parámetro "${q}" de ${st.method} ${u.pathname}` });
  }
  if (st.body && typeof st.body === "object" && !Array.isArray(st.body)) {
    for (const [k, v] of Object.entries(st.body as Record<string, unknown>)) {
      if (deps.has("body." + k) || OPAQUE.test(k)) continue;
      ps.push({ name: k, where: "body", required: false, example: typeof v === "string" && v.length < 60 ? v : undefined,
        description: `campo "${k}" del ${st.method} ${u.pathname}` });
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
    const acciones = m.acciones || m.actions || {};
    let origin = "";
    let login: Step | undefined;
    const tools: ToolDef[] = [];
    for (const [name, a] of Object.entries<any>(acciones)) {
      const pasos: Step[] = (a.pasos || []).map((p: any) => ({ ...p, query: p.query || [], depends_on: p.depends_on || [], contentType: types.get(p.har_index) ?? p.contentType }));
      if (!pasos.length) continue;
      origin ||= new URL(pasos[0].url).origin;
      const auth = pasos.filter((p) => p.verb === "auth" || p.role === "auth");
      if (auth.length && !login) login = auth[auth.length - 1];
      const biz = pasos.filter((p) => !(p.verb === "auth" || p.role === "auth"));
      if (!biz.length) continue;
      const params = new Map<string, Param>();
      for (const st of biz) {
        const deps = new Set(st.depends_on.map((d) => d.field));
        for (const p of stepParams(st, deps)) if (!params.has(p.name)) params.set(p.name, p);
      }
      // Anotaciones opcionales del mapping (reverse engineering revisado): descripción, parámetros y filtro de filas.
      const notas: Record<string, { descripcion?: string; requerido?: boolean; ejemplo?: string }> = a.parametros || {};
      for (const [k, n] of Object.entries(notas)) {
        const p = params.get(k);
        if (!p) continue;
        if (n.descripcion) p.description = n.descripcion;
        if (n.requerido != null) p.required = n.requerido;
        if (n.ejemplo) p.example = n.ejemplo;
      }
      if (a.filtro) params.set("filtro", { name: "filtro", where: "filter", required: false,
        description: typeof a.filtro === "string" ? a.filtro : "Texto para dejar solo las filas que lo contienen (sin distinguir mayúsculas ni tildes)" });
      const verb = a.verbo || biz[biz.length - 1].verb;
      const effect = ["create", "update", "delete"].includes(verb) ? "write" : "read";
      const pasosTxt = biz.map((s) => `${s.method} ${new URL(s.url).pathname}`).join(" → ");
      tools.push({
        name: a.tool ? slug(a.tool) : slug(name), title: name.replace(/^intención:\s*/, ""), site: m.site, origin, effect, verb, usoPct: a.uso_pct,
        kind: "action", steps: biz, params: [...params.values()],
        description: a.descripcion ? `${a.descripcion} (sitio ${m.site}; pasos HTTP: ${pasosTxt}).` : `${name.replace(/^intención:\s*/, "")} en ${m.site} (acción mapeada del portal legacy; verbo ${verb}; uso ${a.uso_pct ?? "?"}%). ` +
          `Pasos HTTP: ${pasosTxt}. Cada paso GET con parámetros corre solo si le pasas alguno de sus parámetros. ` +
          `Devuelve el contenido útil de cada respuesta (JSON, tablas, texto y links).`,
      });
    }
    for (const f of (m.formularios_sin_ejecutar || []) as Form[]) {
      origin ||= new URL(f.action).origin;
      const label = f.submits?.[0] || f.page_title || new URL(f.action).pathname;
      const params: Param[] = [];
      for (const fl of f.fields) {
        if (!fl.name || ["submit", "button", "reset", "image", "hidden"].includes(fl.type)) continue;
        params.push({ name: fl.name, where: "body", required: false, description: `${fl.label || fl.name} (${fl.type})` });
      }
      for (const [k] of new URL(f.page).searchParams) {
        if (!params.some((p) => p.name === k))
          params.push({ name: k, where: "page", required: false, description: `"${k}" de la página del formulario (${new URL(f.page).pathname}), p. ej. el id del registro a editar` });
      }
      const verb = /elimin|borrar|anular|delete/i.test(label) ? "delete" : /guardar|editar|actualizar|modificar|update/i.test(label) && new URL(f.page).search ? "update" : "create";
      tools.push({
        name: slug(label), title: label, site: m.site, origin, effect: "write", verb, kind: "form", form: f, params,
        description: `${label}: formulario de escritura detectado en "${f.page_title || f.page}" de ${m.site}. ` +
          `Abre la página del formulario, toma sus campos ocultos (tokens, ViewState) y envía ${f.method} ${new URL(f.action).pathname}. ESCRIBE en el sistema real.`,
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
  // nombres únicos (con prefijo del sitio si hay más de uno)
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
  for (const p of t.params) properties[p.name] = { type: "string", description: p.description + (p.example ? ` (ej.: ${p.example})` : "") };
  return { type: "object" as const, properties, required: t.params.filter((p) => p.required).map((p) => p.name) };
}

export const isSecretField = (k: string) => SECRET.test(k);
