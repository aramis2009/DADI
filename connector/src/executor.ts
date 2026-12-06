// Ejecutor: repite las requests mapeadas contra el sitio legacy, con una sesión (cookies) por usuario y sitio,
// login automático con las credenciales cifradas del usuario o login manual con sesión guardada, y resolución de dependencias.
import * as cheerio from "cheerio";
import { CookieJar } from "tough-cookie";
import { getSiteCreds, getSiteSession, setSiteSession, type SiteSession } from "./store.js";
import { jwtExpiry, manualLogin } from "./manual-login.js";
import { isSecretField, Site, Step, ToolDef } from "./catalog.js";

type Auth = { jar: CookieJar; headers: Record<string, string>; savedAt: number; expiresAt?: number };
type Session = { cookies: Map<string, string>; ctx: Map<string, string>; loggedIn: boolean; last: number; auth?: Auth };
export type ExecOpts = { signal?: AbortSignal; onOpen?: (msg: string) => void };
const sessions = new Map<string, Session>();
const TIMEOUT = Number(process.env.DADI_HTTP_TIMEOUT_MS || 20000);

function session(userId: string, site: Site): Session {
  const k = userId + "|" + site.origin;
  let s = sessions.get(k);
  if (!s || Date.now() - s.last > 20 * 60_000) { s = { cookies: new Map(), ctx: new Map(), loggedIn: false, last: Date.now() }; sessions.set(k, s); }
  s.last = Date.now();
  return s;
}

type Res = { status: number; url: string; type: string; text: string };

async function request(s: Session, site: Site, method: string, url: string, body?: { type: string; data: string }): Promise<Res> {
  let cur = url, m = method, b = body;
  for (let hop = 0; hop < 6; hop++) {
    const u = new URL(cur);
    if (u.origin !== site.origin) throw new Error(`Bloqueado: ${u.origin} no es el sitio mapeado (${site.origin})`);
    const headers: Record<string, string> = { "user-agent": "Mozilla/5.0 (DADI connector)", accept: "text/html,application/json;q=0.9,*/*;q=0.8" };
    if (s.auth) {
      Object.assign(headers, s.auth.headers);
      const c = s.auth.jar.getCookieStringSync(cur);
      if (c) headers.cookie = c;
    } else if (s.cookies.size) headers.cookie = [...s.cookies].map(([k, v]) => `${k}=${v}`).join("; ");
    if (b) headers["content-type"] = b.type;
    const r = await fetch(cur, { method: m, headers, body: b?.data, redirect: "manual", signal: AbortSignal.timeout(TIMEOUT) });
    if (s.auth) for (const c of r.headers.getSetCookie()) s.auth.jar.setCookieSync(c, cur, { ignoreError: true });
    else for (const c of r.headers.getSetCookie()) { const [kv] = c.split(";"); const i = kv.indexOf("="); if (i > 0) s.cookies.set(kv.slice(0, i).trim(), kv.slice(i + 1).trim()); }
    const loc = r.headers.get("location");
    if (r.status >= 300 && r.status < 400 && loc) {
      cur = new URL(loc, cur).toString();
      if (r.status !== 307 && r.status !== 308) { m = "GET"; b = undefined; }
      continue;
    }
    const type = r.headers.get("content-type") || "";
    const buf = Buffer.from(await r.arrayBuffer());
    let cs = /charset=([\w-]+)/i.exec(type)?.[1] || /<meta[^>]+charset=["']?([\w-]+)/i.exec(buf.subarray(0, 2048).toString("latin1"))?.[1] || "utf-8";
    let text: string;
    try { text = new TextDecoder(cs.toLowerCase()).decode(buf); } catch { text = buf.toString("utf8"); }
    return { status: r.status, url: cur, type, text };
  }
  throw new Error("Demasiadas redirecciones");
}

// Lo que se aprende de cada respuesta queda en el contexto de la sesión (mismos nombres que usa mapper.py).
function learn(s: Session, res: Res) {
  if (res.type.includes("json") || /^\s*[\[{]/.test(res.text)) {
    try {
      const walk = (o: any, p: string) => {
        if (o && typeof o === "object") for (const [k, v] of Object.entries(o)) walk(v, Array.isArray(o) ? `${p}[${k}]` : p ? `${p}.${k}` : k);
        else if (o != null) s.ctx.set(p, String(o));
      };
      walk(JSON.parse(res.text), "");
    } catch { /* no era JSON */ }
    return;
  }
  const $ = cheerio.load(res.text);
  $("input[name]").each((_, el) => { const v = $(el).attr("value"); if (v) s.ctx.set("html.input." + $(el).attr("name"), v); });
  $("a[href]").each((_, el) => {
    try { for (const [k, v] of new URL($(el).attr("href")!, res.url).searchParams) if (!s.ctx.has("html.link." + k)) s.ctx.set("html.link." + k, v); } catch { /* href raro */ }
  });
}

const needsLogin = (res: Res) => res.status === 401 || (/html/.test(res.type) && /<input[^>]+type=["']?password/i.test(res.text));
// Con login manual también cuenta un 403 de la API o terminar en la página de login.
const relogNeeded = (site: Site, res: Res) => site.manualLogin
  ? needsLogin(res) || (res.status === 403 && (/json/.test(res.type) || !res.text.trim())) || new URL(res.url).pathname === site.manualLogin.pagina
  : !!site.login && needsLogin(res);

const toAuth = (st: SiteSession): Auth => ({ jar: CookieJar.deserializeSync(st.cookies), headers: { ...st.headers }, savedAt: st.savedAt, expiresAt: st.expiresAt });
function persist(userId: string, site: Site, s: Session) {
  if (s.auth) setSiteSession(userId, site.origin, { cookies: s.auth.jar.serializeSync()!, headers: s.auth.headers, savedAt: s.auth.savedAt, expiresAt: s.auth.expiresAt });
}

// Renovación que el propio sitio ofrece (por ejemplo POST /auth/refresh con la cookie guardada). No abre el navegador.
async function renew(userId: string, site: Site, s: Session): Promise<boolean> {
  const cfg = site.manualLogin?.renovar;
  if (!cfg || !s.auth) return false;
  try {
    const res = await request(s, site, "POST", site.origin + cfg.ruta, { type: "application/json", data: "{}" });
    if (res.status >= 300) return false;
    const tok = cfg.campo_token.split(".").reduce((o: any, k) => o?.[k], JSON.parse(res.text));
    if (typeof tok !== "string" || !tok) return false;
    s.auth.headers.authorization = "Bearer " + tok;
    s.auth.expiresAt = jwtExpiry(s.auth.headers.authorization);
    if (cfg.cookie) s.auth.jar.setCookieSync(`${cfg.cookie}=${JSON.stringify(tok)}; Path=/`, site.origin + "/", { ignoreError: true });
    persist(userId, site, s);
    return true;
  } catch { return false; }
}

async function ensureAuth(userId: string, site: Site, s: Session, opts: ExecOpts, force = false) {
  if (!s.auth) { const st = getSiteSession(userId, site.origin); if (st) s.auth = toAuth(st); }
  const fresh = s.auth && (!s.auth.expiresAt || s.auth.expiresAt > Date.now() + 30_000);
  if (fresh && !force) return;
  if (await renew(userId, site, s)) return;
  s.auth = toAuth(await manualLogin(userId, site, opts));
}

export function manualSessionInfo(userId: string, site: Site) {
  if (!site.manualLogin) return undefined;
  const st = getSiteSession(userId, site.origin);
  if (!st) return { estado: "sin sesión: la primera acción abre el navegador para que inicies sesión" };
  const vence = st.expiresAt ? new Date(st.expiresAt).toISOString() : undefined;
  return { estado: st.expiresAt && st.expiresAt < Date.now() ? (site.manualLogin.renovar ? "token vencido: se intentará renovar" : "vencida") : "guardada",
    guardada: new Date(st.savedAt).toISOString(), token_vence: vence };
}

// Resumen legible para el agente: JSON tal cual; HTML -> título, tablas, texto visible, links y formularios.
const fold = (t: string) => t.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();

export function summarize(res: Res, filtro?: string) {
  const f = filtro ? fold(filtro) : "";
  if (res.type.includes("json") || /^\s*[\[{]/.test(res.text)) {
    try { return { status: res.status, url: res.url, json: JSON.parse(res.text) }; } catch { /* sigue */ }
  }
  if (!/html|xml/.test(res.type) && !/^\s*</.test(res.text)) {
    if (!f) return { status: res.status, url: res.url, texto: res.text.slice(0, 3000) };
    const lineas = res.text.split(/\r?\n/);
    return { status: res.status, url: res.url, filtro, texto: [lineas[0], ...lineas.slice(1).filter((l) => fold(l).includes(f))].join("\n").slice(0, 6000) };
  }
  const $ = cheerio.load(res.text.replace(/<\/(td|th|div|p|li|h\d|tr|label|option|span|a)>|<br\s*\/?>/gi, (m) => m + " "));
  $("script,style,noscript").remove();
  const tablas = $("table").slice(0, 5).map((_, t) => {
    let filas: string[][] = $(t).find("tr").map((_, tr) => [$(tr).find("th,td").map((_, c) => $(c).text().trim().replace(/\s+/g, " ")).get()]).get();
    if (f) filas = filas.filter((r, i) => i === 0 || fold(r.join(" ")).includes(f));
    return [filas.slice(0, 60)];
  }).get().filter((t: string[][]) => t.length);
  const links = $("a[href]").map((_, a) => ({ texto: $(a).text().trim().replace(/\s+/g, " "), href: new URL($(a).attr("href")!, res.url).toString() })).get()
    .filter((l) => l.texto && !/^(javascript|mailto):/.test(l.href)).slice(0, 30);
  const formularios = $("form").map((_, f) => ({
    accion: $(f).attr("action") || "", metodo: ($(f).attr("method") || "GET").toUpperCase(),
    campos: $(f).find("input[name],select[name],textarea[name]").filter((_, i) => $(i).attr("type") !== "hidden").map((_, i) => $(i).attr("name")).get(),
  })).get();
  const texto = $("body").text().replace(/\s+/g, " ").trim().slice(0, 2500);
  return { status: res.status, url: res.url, titulo: $("title").text().trim(), texto, tablas, links, formularios };
}

function encode(body: Record<string, string>, ct: string | undefined) {
  if (ct?.includes("json")) return { type: "application/json", data: JSON.stringify(body) };
  return { type: "application/x-www-form-urlencoded", data: new URLSearchParams(body).toString() };
}

async function login(userId: string, site: Site, s: Session) {
  if (!site.login) return;
  const creds = getSiteCreds(userId, new URL(site.origin).host);
  if (!creds) throw new Error(`El sitio ${site.origin} pide login y no hay credenciales guardadas para tu token. Guárdalas en la página de DADI (POST /api/credentials).`);
  // abrir la página de login para tomar campos ocultos (CSRF, ViewState)
  let page: Res | undefined;
  for (const u of [site.login.url, site.origin + "/"]) {
    try { page = await request(s, site, "GET", u); if (page.status < 400) break; } catch { /* intenta el siguiente */ }
  }
  if (page) learn(s, page);
  const rec = (site.login.body && typeof site.login.body === "object" ? site.login.body : {}) as Record<string, unknown>;
  const body: Record<string, string> = {};
  let userSet = false;
  for (const [k, v] of Object.entries(rec)) {
    if (isSecretField(k)) body[k] = creds.pass;
    else if (!userSet && /user|usuario|login|email|correo|rut|name|nombre|cuenta/i.test(k)) { body[k] = creds.user; userSet = true; }
    else body[k] = s.ctx.get("html.input." + k) ?? String(v ?? "");
  }
  if (!userSet) { const k = Object.keys(rec).find((x) => !isSecretField(x)); if (k) body[k] = creds.user; }
  const res = await request(s, site, site.login.method, site.login.url, encode(body, site.login.contentType));
  learn(s, res);
  if (needsLogin(res)) throw new Error("El login en el sitio legacy falló: revisa las credenciales guardadas.");
  s.loggedIn = true;
}

function resolveDep(s: Session, st: Step, field: string, input: Record<string, string>): string | undefined {
  const d = st.depends_on.find((x) => x.field === field);
  const key = field.split(".").slice(1).join(".");
  if (input[key] != null) return input[key];
  if (d) return s.ctx.get(d.response_path) ?? s.ctx.get("html.input." + key);
  return undefined;
}

async function runStep(s: Session, site: Site, st: Step, input: Record<string, string>): Promise<Res | { omitido: string }> {
  let url = new URL(st.url);
  let path = url.pathname;
  const ids = [...path.matchAll(/\{([^}]*)\}/g)];
  for (const m of ids) {
    const name = m[1] && m[1] !== "…" ? m[1] : "id";
    const v = input[name] ?? resolveDep(s, st, "path", input);
    if (v == null) return { omitido: `falta "${name}"` };
    path = path.replace(m[0], encodeURIComponent(v));
  }
  url.pathname = path;
  let anyQuery = st.query.length === 0;
  for (const q of st.query) {
    const v = input[q] ?? resolveDep(s, st, "query." + q, input);
    if (v != null) { url.searchParams.set(q, v); anyQuery = true; }
  }
  if (st.method === "GET" && !anyQuery) return { omitido: `sin parámetros (${st.query.join(", ")})` };
  if (site.manualLogin?.rutas_con_captcha.includes(path)) return { omitido: "el sitio pide un captcha nuevo en cada consulta de esta ruta; hazla en el navegador" };
  let body;
  if (st.method !== "GET" && st.body && typeof st.body === "object") {
    const b: Record<string, string> = {};
    for (const [k, v] of Object.entries(st.body as Record<string, unknown>)) {
      b[k] = input[k] ?? resolveDep(s, st, "body." + k, input) ?? s.ctx.get("html.input." + k) ?? (typeof v === "object" ? JSON.stringify(v) : String(v ?? ""));
    }
    body = encode(b, st.contentType);
  }
  const res = await request(s, site, st.method, url.toString(), body);
  learn(s, res);
  return res;
}

async function withLogin<T>(userId: string, site: Site, s: Session, fn: () => Promise<T & { _res?: Res }>, check: (r: T) => boolean, opts: ExecOpts = {}): Promise<T> {
  if (site.manualLogin) {
    await ensureAuth(userId, site, s, opts);
    let r = await fn();
    if (check(r)) { await ensureAuth(userId, site, s, opts, true); r = await fn(); }
    persist(userId, site, s);
    return r;
  }
  if (site.login && !s.loggedIn) await login(userId, site, s);
  let r = await fn();
  if (site.login && check(r)) { s.loggedIn = false; await login(userId, site, s); r = await fn(); }
  return r;
}

export async function execute(userId: string, site: Site, tool: ToolDef, args: Record<string, unknown>, opts: ExecOpts = {}) {
  const input: Record<string, string> = {};
  for (const [k, v] of Object.entries(args || {})) if (v != null && v !== "") input[k] = String(v);
  const s = session(userId, site);

  if (tool.kind === "form" && tool.form) {
    const f = tool.form;
    return withLogin(userId, site, s, async () => {
      const page = new URL(f.page);
      for (const p of tool.params.filter((x) => x.where === "page")) if (input[p.name] != null) page.searchParams.set(p.name, input[p.name]);
      const pr = await request(s, site, "GET", page.toString());
      if (relogNeeded(site, pr)) return { needsLogin: true } as any;
      const $ = cheerio.load(pr.text);
      const actionPath = new URL(f.action).pathname;
      const form = $("form").filter((_, el) => { try { return new URL($(el).attr("action") || "", pr.url).pathname === actionPath; } catch { return false; } }).first();
      const body: Record<string, string> = {};
      (form.length ? form : $("form").first()).find("input[name],select[name],textarea[name]").each((_, el) => {
        const n = $(el).attr("name")!, t = ($(el).attr("type") || "").toLowerCase();
        if (["submit", "button", "image", "reset"].includes(t)) return;
        body[n] = ($(el).is("select") ? $(el).find("option[selected]").attr("value") : $(el).attr("value")) || "";
      });
      for (const p of tool.params.filter((x) => x.where === "body")) if (input[p.name] != null) body[p.name] = input[p.name];
      const res = await request(s, site, f.method.toUpperCase(), new URL(form.attr("action") || f.action, pr.url).toString(), encode(body, undefined));
      learn(s, res);
      return { enviado: { metodo: f.method, accion: actionPath, campos: Object.keys(body) }, respuesta: summarize(res), needsLogin: relogNeeded(site, res) } as any;
    }, (r: any) => r.needsLogin, opts);
  }

  return withLogin(userId, site, s, async () => {
    const pasos: unknown[] = [];
    let relog = false;
    for (const st of tool.steps || []) {
      const r = await runStep(s, site, st, input);
      if ("omitido" in r) { pasos.push({ paso: `${st.method} ${new URL(st.url).pathname}`, omitido: r.omitido }); continue; }
      if (relogNeeded(site, r)) { relog = true; break; }
      pasos.push({ paso: `${st.method} ${new URL(st.url).pathname}`, ...summarize(r, input.filtro) });
    }
    return { pasos, relog } as any;
  }, (r: any) => r.relog, opts);
}
