// Prueba del login manual contra un portal de prueba local. La página de login "inicia sesión sola" después de 1,5 s
// para simular a la persona; el conector solo abre la ventana y espera. Requiere DADI_CHROME_PATH y una pantalla.
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";

const tmp = mkdtempSync(join(tmpdir(), "dadi-manual-"));
process.env.DADI_DATA_DIR = join(tmp, "data");
process.env.DADI_SECRET = "prueba-local";

const hits = { login: 0, refresh: 0, data: 0 };
let valid = new Set<string>(), refreshOk = true, n = 0;
const jwt = () => {
  const b = (o: object) => Buffer.from(JSON.stringify(o)).toString("base64url");
  const t = `${b({ alg: "none" })}.${b({ exp: Math.floor(Date.now() / 1000) + 600, n: ++n })}.firma`;
  valid.add(t);
  return t;
};
const json = (res: any, status: number, body: object, extra: Record<string, string> = {}) => { res.writeHead(status, { "content-type": "application/json", ...extra }); res.end(JSON.stringify(body)); };
const page = `<!doctype html><title>Login</title><form><input name=u><input type=password name=p></form><script>
setTimeout(async () => {
  const { token } = await (await fetch("/api/login", { method: "POST" })).json();
  document.cookie = "auth_tok=" + JSON.stringify(token) + "; path=/";
  await fetch("/api/me", { method: "POST", headers: { Authorization: "Bearer " + token } });
  location.href = "/panel";
}, 1500);</script>`;
const srv = createServer((req, res) => {
  const bearer = /^Bearer (.+)$/.exec(req.headers.authorization || "")?.[1];
  if (req.url === "/login") { hits.login++; res.writeHead(200, { "content-type": "text/html" }); return res.end(page); }
  if (req.url === "/panel") { res.writeHead(200, { "content-type": "text/html" }); return res.end(`<h1 id="ok">Hola</h1>`); }
  if (req.url === "/api/login") return json(res, 200, { token: jwt() }, { "set-cookie": "refresh=r1; Path=/; HttpOnly" });
  if (req.url === "/api/refresh") {
    hits.refresh++;
    return refreshOk && /refresh=r1/.test(req.headers.cookie || "") ? json(res, 200, { token: jwt() }) : json(res, 401, { error: "refresh" });
  }
  if (req.url === "/api/me" || req.url === "/api/data" || req.url === "/api/captcha") {
    if (req.url === "/api/data") hits.data++;
    return bearer && valid.has(bearer) ? json(res, 200, { ok: true, cliente: "Ana" }) : json(res, 401, { error: "Debe iniciar sesión" });
  }
  res.writeHead(404); res.end();
});
await new Promise<void>((r) => srv.listen(0, "127.0.0.1", r));
const origin = `http://127.0.0.1:${(srv.address() as any).port}`;

const cat = join(tmp, "catalog", "portal");
mkdirSync(cat, { recursive: true });
const paso = (method: string, path: string) => ({ har_index: 0, method, url: origin + path, query: [], verb: "read", role: "business_read", body: null, depends_on: [] });
writeFileSync(join(cat, "mapping.json"), JSON.stringify({
  site: "portal de prueba", decided_by: "test",
  acciones: { "ver datos": { verbo: "read", pasos: [paso("GET", "/api/data")] }, "consulta con captcha": { verbo: "read", pasos: [paso("GET", "/api/captcha")] } },
  login_manual: {
    pagina: "/login", exito: { url: "/panel", request: { metodo: "POST", ruta: "/api/me" } }, headers: ["authorization"],
    renovar: { ruta: "/api/refresh", campo_token: "token", cookie: "auth_tok" }, rutas_con_captcha: ["/api/captcha"], espera_min: 1,
  },
}));

const { loadCatalog } = await import("../src/catalog.js");
const { execute, manualSessionInfo } = await import("../src/executor.js");
const [site] = loadCatalog(join(tmp, "catalog"));
const [ver, captcha] = site.tools;
const avisos: string[] = [];
const opts = { onOpen: (m: string) => avisos.push(m) };
const ok = (r: any) => assert.equal(r.pasos[0].json?.cliente, "Ana", JSON.stringify(r));

ok(await execute("u1", site, ver, {}, opts));
assert.equal(hits.login, 1); assert.equal(avisos.length, 1);
console.log("1. sin sesión: abrió el navegador, esperó el login y siguió con la acción");

ok(await execute("u1", site, ver, {}, opts));
assert.equal(hits.login, 1);
console.log("2. con sesión guardada: no volvió a abrir el navegador");

valid = new Set();
ok(await execute("u1", site, ver, {}, opts));
assert.equal(hits.login, 1); assert.equal(hits.refresh, 1);
console.log("3. token vencido: lo renovó con la cookie guardada, sin navegador, y reintentó");

valid = new Set(); refreshOk = false;
ok(await execute("u1", site, ver, {}, opts));
assert.equal(hits.login, 2); assert.equal(avisos.length, 2);
console.log("4. sesión caída del todo: volvió a abrir el login y retomó la acción");

const c = await execute("u1", site, captcha, {}, opts) as any;
assert.match(c.pasos[0].omitido, /captcha/);
console.log("5. ruta con captcha por consulta: no se llama ni se intenta resolver");

const db = readFileSync(join(process.env.DADI_DATA_DIR!, "db.json"), "utf8");
assert.ok(!db.includes("firma") && !db.includes("r1") && db.includes("sessions"));
assert.equal(manualSessionInfo("u1", site)?.estado, "guardada");
assert.equal(manualSessionInfo("otro", site)?.estado.startsWith("sin sesión"), true);
console.log("6. la sesión queda cifrada en disco y asociada al usuario y al sitio");
srv.close();
