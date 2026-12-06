// Offline unit tests: catalog loading (English and Spanish mapping keys), summaries and step skipping. No network.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { inputSchema, isSecretField, loadCatalog } from "../src/catalog.js";
import { execute, summarize } from "../src/executor.js";

const CATALOG = new URL("../catalog", import.meta.url).pathname;
const one = (dir: string) => { const s = loadCatalog(dir); assert.equal(s.length, 1); return s[0]; };
const tool = (dir: string, name: string) => one(dir).tools.find((t) => t.name === name)!;
const res = (type: string, text: string, status = 200) => ({ status, url: "https://sitio.cl/p", type, text });

function tmpCatalog(mapping: object) {
  const dir = mkdtempSync(join(tmpdir(), "dadi-unit-"));
  mkdirSync(join(dir, "site"));
  writeFileSync(join(dir, "site", "mapping.json"), JSON.stringify(mapping));
  return dir;
}
const step = (method: string, url: string, query: string[] = [], body: object | null = null, verb = "read") =>
  ({ har_index: 0, method, url, query, verb, role: verb === "auth" ? "auth" : "business_read", body, depends_on: [] });

test("CMF Chile: 8 read tools with annotated params and a row filter", () => {
  const s = one(join(CATALOG, "cmf_chile"));
  assert.equal(s.origin, "https://www.cmfchile.cl");
  assert.deepEqual(s.tools.map((t) => t.name), ["buscar_entidad", "ver_ficha_entidad", "ver_hechos_esenciales_entidad",
    "ver_mayores_accionistas", "ver_sanciones_entidad", "ver_directores_entidad", "hechos_esenciales_recientes", "listar_sanciones_cmf"]);
  assert.ok(s.tools.every((t) => t.effect === "read"));
  const withFilter = s.tools.filter((t) => t.params.some((p) => p.name === "filter" && p.where === "filter")).map((t) => t.name);
  assert.deepEqual(withFilter, ["buscar_entidad", "ver_hechos_esenciales_entidad", "hechos_esenciales_recientes", "listar_sanciones_cmf"]);
  assert.deepEqual(inputSchema(tool(join(CATALOG, "cmf_chile"), "ver_mayores_accionistas")).required, ["rut", "tipoentidad", "mercado"]);
  assert.match(tool(join(CATALOG, "cmf_chile"), "ver_mayores_accionistas").description, /^Los 12 mayores accionistas/);
});

test("Conservador: manual login parsed, no automatic login", () => {
  const s = one(join(CATALOG, "conservador"));
  assert.ok(s.manualLogin);
  assert.equal(s.login, undefined);
  assert.equal(s.tools.length, 5);
  assert.ok(s.manualLogin!.rutas_con_captcha.length > 0);
});

test("portal_php demo: login step, action_id and write forms", () => {
  const s = one(join(CATALOG, "portal_php"));
  assert.ok(s.login);
  assert.deepEqual(s.tools.map((t) => [t.name, t.kind, t.effect]), [
    ["form_buscar_get_buscar", "action", "read"], ["view_cliente_id", "action", "read"],
    ["crear_pedido", "form", "write"], ["guardar_cambios", "form", "write"]]);
  assert.equal(s.tools[0].actionId, "127_0_0_1_8770__read_buscar");
  assert.ok(s.tools.every((t) => t.params.every((p) => !isSecretField(p.name))));
});

test("several sites: names get the host as prefix and stay unique", () => {
  const names = loadCatalog(CATALOG).flatMap((s) => s.tools.map((t) => t.name));
  assert.equal(new Set(names).size, names.length);
  assert.ok(names.includes("www_cmfchile_cl__buscar_entidad"));
  assert.ok(names.includes("127_0_0_1_8770__crear_pedido"));
  assert.ok(names.every((n) => n.length <= 64));
});

test("English and Spanish mapping keys give the same tools", () => {
  const steps = [step("POST", "https://sitio.cl/login", [], { user: "", pass: "" }, "auth"), step("GET", "https://sitio.cl/buscar", ["q"])];
  const en = one(tmpCatalog({ site: "sitio", actions: { "intent: buscar cliente": { verb: "read", usage_pct: 40, action_id: "sitio__read_buscar", steps } } }));
  const es = one(tmpCatalog({ site: "sitio", acciones: { "intención: buscar cliente": { verbo: "read", uso_pct: 40, pasos: steps } } }));
  for (const s of [en, es]) {
    assert.ok(s.login);
    assert.equal(s.tools.length, 1);
    assert.equal(s.tools[0].name, "buscar_cliente");
    assert.equal(s.tools[0].title, "buscar cliente");
    assert.equal(s.tools[0].usoPct, 40);
    assert.deepEqual(s.tools[0].params.map((p) => p.name), ["q"]);
  }
  assert.equal(en.tools[0].actionId, "sitio__read_buscar");
  assert.match(en.tools[0].description, /action_id sitio__read_buscar/);
});

test("annotations: tool name, description, params and filter in either language", () => {
  const steps = [step("GET", "https://sitio.cl/lista", ["tipo"])];
  const en = one(tmpCatalog({ site: "sitio", actions: { x: { tool: "Listar Entidades", description: "Lista entidades", steps,
    params: { tipo: { description: "Tipo de entidad", required: true, example: "RVEMI" } }, filter: true } } })).tools[0];
  const es = one(tmpCatalog({ site: "sitio", acciones: { x: { tool: "Listar Entidades", descripcion: "Lista entidades", pasos: steps,
    parametros: { tipo: { descripcion: "Tipo de entidad", requerido: true, ejemplo: "RVEMI" } }, filtro: true } } })).tools[0];
  for (const t of [en, es]) {
    assert.equal(t.name, "listar_entidades");
    assert.equal(t.description, "Lista entidades (site sitio; HTTP steps: GET /lista).");
    assert.deepEqual(t.params.map((p) => [p.name, p.where, p.required]), [["tipo", "query", true], ["filter", "filter", false]]);
    assert.equal(inputSchema(t).properties.tipo.description, "Tipo de entidad (e.g. RVEMI)");
  }
});

test("an invalid login_manual drops the site instead of loading it half configured", () => {
  const sites = loadCatalog(tmpCatalog({ site: "sitio", login_manual: { pagina: 3 }, actions: { x: { steps: [step("GET", "https://sitio.cl/a", ["q"])] } } }));
  assert.equal(sites.length, 0);
});

test("summarize: JSON as is, plain text and CSV filtered by row keeping the header", () => {
  assert.deepEqual(summarize(res("application/json", '{"a":1}')), { status: 200, url: "https://sitio.cl/p", json: { a: 1 } });
  const csv = "RUT,Entidad\n1-9,FALABELLA S.A.\n2-7,CENCOSUD\n3-5,Compañía Falabella";
  assert.equal((summarize(res("text/csv", csv)) as any).text, csv);
  const f = summarize(res("text/csv", csv), "fálabella") as any;
  assert.equal(f.filter, "fálabella");
  assert.equal(f.text, "RUT,Entidad\n1-9,FALABELLA S.A.\n3-5,Compañía Falabella");
});

test("summarize: HTML tables, links and visible form fields", () => {
  const html = `<html><head><title> Entidades </title><script>x()</script></head><body>
    <table><tr><th>RUT</th><th>Nombre</th></tr><tr><td>1-9</td><td>Falabella</td></tr><tr><td>2-7</td><td>Cencosud</td></tr></table>
    <a href="/ficha?rut=1">Ver ficha</a><a href="javascript:void(0)">Imprimir</a>
    <form action="/buscar" method="post"><input name="q"><input type="hidden" name="__VIEWSTATE"><select name="tipo"></select></form></body></html>`;
  const s = summarize(res("text/html", html)) as any;
  assert.equal(s.title, "Entidades");
  assert.deepEqual(s.tables, [[["RUT", "Nombre"], ["1-9", "Falabella"], ["2-7", "Cencosud"]]]);
  assert.deepEqual(s.links, [{ text: "Ver ficha", href: "https://sitio.cl/ficha?rut=1" }]);
  assert.deepEqual(s.forms, [{ action: "/buscar", method: "POST", fields: ["q", "tipo"] }]);
  assert.doesNotMatch(s.text, /x\(\)/);
  assert.deepEqual((summarize(res("text/html", html), "CENCOSUD") as any).tables, [[["RUT", "Nombre"], ["2-7", "Cencosud"]]]);
});

test("execute skips GET steps without parameters and never calls the site for them", async () => {
  const s = one(tmpCatalog({ site: "sitio", actions: { buscar: { steps: [step("GET", "https://sitio.invalid/buscar", ["q"])] } } }));
  const out: any = await execute("u", s, s.tools[0], {});
  assert.deepEqual(out.steps, [{ step: "GET /buscar", skipped: "no parameters given (q)" }]);
});

test("secret field names are recognized", () => {
  for (const k of ["password", "txtClave", "pwd", "contraseña", "client_secret"]) assert.ok(isSecretField(k), k);
  for (const k of ["rut", "q", "usuario"]) assert.ok(!isSecretField(k), k);
});
