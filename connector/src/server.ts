// DADI connector: servidor MCP remoto (Streamable HTTP) + página para sacar el token.
//   PUBLIC_URL=https://dadi.midominio.cl DADI_CATALOG=../runs npm start
import express from "express";
import { existsSync, readFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import { mcpAuthRouter, getOAuthProtectedResourceMetadataUrl } from "@modelcontextprotocol/sdk/server/auth/router.js";
import { requireBearerAuth } from "@modelcontextprotocol/sdk/server/auth/middleware/bearerAuth.js";
import { loadCatalog, inputSchema, Site, ToolDef } from "./catalog.js";
import { execute, manualSessionInfo } from "./executor.js";
import { manualLogin } from "./manual-login.js";
import { issueToken, setSiteCreds, userForToken, User, sitesWithCreds, getSiteCreds } from "./store.js";
import { provider, approve } from "./oauth.js";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const PORT = Number(process.env.PORT || 8787);
const PUBLIC_URL = (process.env.PUBLIC_URL || `http://localhost:${PORT}`).replace(/\/$/, "");
const CATALOG_DIR = process.env.DADI_CATALOG || join(ROOT, "catalog");

let catalog: Site[] = [];
let loadedAt = 0;
function sites(): Site[] {
  if (Date.now() - loadedAt > 15_000) { catalog = loadCatalog(CATALOG_DIR); loadedAt = Date.now(); }
  return catalog;
}
const allTools = () => sites().flatMap((s) => s.tools.map((t) => ({ s, t })));

function mcpServer(user: User) {
  const server = new Server(
    { name: "dadi", title: "DADI: portales legacy como herramientas", version: "0.1.0" },
    {
      capabilities: { tools: {}, logging: {} },
      instructions: "Herramientas generadas por DADI a partir del tráfico real de portales web legacy sin API. " +
        "Las tools de lectura consultan el portal; las de escritura (crear, guardar, anular) escriben en el sistema real: confirma con la persona antes de usarlas. " +
        "Usa dadi_catalogo para ver qué portales y acciones hay.",
    },
  );
  server.setRequestHandler(ListToolsRequestSchema, async () => ({
    tools: [
      { name: "dadi_catalogo", title: "Catálogo DADI", description: "Lista los portales legacy mapeados, sus acciones (con % de uso) y si tienes credenciales guardadas para cada uno.",
        inputSchema: { type: "object", properties: {} }, annotations: { readOnlyHint: true, openWorldHint: false } },
      { name: "dadi_iniciar_sesion", title: "Iniciar sesión a mano en un portal",
        description: "Abre una ventana visible del navegador en la página de login de un portal con login manual. La persona inicia sesión y resuelve el captcha; DADI guarda la sesión cifrada y las tools siguientes la usan. Las tools también lo abren solas cuando la sesión falta o vence.",
        inputSchema: { type: "object", properties: { origen: { type: "string", description: "origen del portal, como aparece en dadi_catalogo" } }, required: ["origen"] },
        annotations: { readOnlyHint: false, openWorldHint: true } },
      ...allTools().map(({ t }) => ({
        name: t.name, title: t.title, description: t.description, inputSchema: inputSchema(t),
        annotations: { title: t.title, readOnlyHint: t.effect === "read", destructiveHint: t.verb === "delete" || t.verb === "update", idempotentHint: t.effect === "read", openWorldHint: true },
      })),
    ],
  }));
  server.setRequestHandler(CallToolRequestSchema, async (req, extra) => {
    const opts = { signal: extra.signal, onOpen: (msg: string) => { void extra.sendNotification({ method: "notifications/message", params: { level: "notice", logger: "dadi", data: msg } }).catch(() => {}); } };
    const name = req.params.name;
    if (name === "dadi_catalogo") {
      const data = sites().map((s) => ({
        sitio: s.site, origen: s.origin, decidido_por: s.decidedBy, pide_login: !!s.login || !!s.manualLogin,
        ...(s.manualLogin ? { login_manual: manualSessionInfo(user.id, s) } : {}),
        credenciales: s.manualLogin ? "no aplica (login manual)" : getSiteCreds(user.id, new URL(s.origin).host) ? "guardadas" : s.login ? "faltan (guárdalas en la página de DADI)" : "no aplica",
        acciones: s.tools.map((t) => ({ tool: t.name, efecto: t.effect, verbo: t.verb, uso_pct: t.usoPct, parametros: t.params.map((p) => p.name) })),
      }));
      return { content: [{ type: "text", text: JSON.stringify(data, null, 1) }], structuredContent: { sitios: data } };
    }
    if (name === "dadi_iniciar_sesion") {
      const site = sites().find((s) => s.origin === String(req.params.arguments?.origen || "") && s.manualLogin);
      if (!site) return { isError: true, content: [{ type: "text", text: "Ese origen no está en el catálogo o no usa login manual." }] };
      try {
        await manualLogin(user.id, site, opts);
        return { content: [{ type: "text", text: JSON.stringify({ sitio: site.origin, ...manualSessionInfo(user.id, site) }) }] };
      } catch (e: any) {
        return { isError: true, content: [{ type: "text", text: e?.message || String(e) }] };
      }
    }
    const hit = allTools().find(({ t }) => t.name === name);
    if (!hit) return { isError: true, content: [{ type: "text", text: `No existe la herramienta ${name}` }] };
    try {
      const out = await execute(user.id, hit.s, hit.t, (req.params.arguments || {}) as Record<string, unknown>, opts);
      const text = JSON.stringify(out);
      return { content: [{ type: "text", text: text.length > 60_000 ? text.slice(0, 60_000) + "\n…(recortado)" : text }] };
    } catch (e: any) {
      return { isError: true, content: [{ type: "text", text: `Error al ejecutar ${name}: ${e?.message || e}` }] };
    }
  });
  return server;
}

const app = express();
app.set("trust proxy", 1);
app.use((req, res, next) => { // CORS para inspectores MCP y la página
  res.setHeader("Access-Control-Allow-Origin", "*");
  res.setHeader("Access-Control-Allow-Headers", "authorization, content-type, mcp-session-id, mcp-protocol-version");
  res.setHeader("Access-Control-Expose-Headers", "mcp-session-id, www-authenticate");
  res.setHeader("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS");
  if (req.method === "OPTIONS") return res.sendStatus(204);
  next();
});
app.use(express.json({ limit: "1mb" }));
app.use(express.urlencoded({ extended: false }));

// OAuth (registro dinámico + PKCE) para Claude.ai y ChatGPT; el token DADI es el access token.
const mcpUrl = new URL(PUBLIC_URL + "/mcp");
app.use(mcpAuthRouter({ provider, issuerUrl: new URL(PUBLIC_URL), resourceServerUrl: mcpUrl, scopesSupported: ["dadi"], resourceName: "DADI" }));
app.post("/oauth/approve", (req, res) => {
  const r = approve(req.body || {});
  if (r.redirect) return res.redirect(302, r.redirect);
  res.status(400).type("html").send(r.html);
});

const bearer = requireBearerAuth({ verifier: provider, resourceMetadataUrl: getOAuthProtectedResourceMetadataUrl(mcpUrl) });

async function handleMcp(user: User, req: express.Request, res: express.Response) {
  const server = mcpServer(user);
  const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
  res.on("close", () => { transport.close(); server.close(); });
  await server.connect(transport);
  await transport.handleRequest(req, res, req.body);
}
const onlyPost: express.RequestHandler = (req, res, next) =>
  req.method === "POST" ? next() : res.status(405).set("Allow", "POST").json({ jsonrpc: "2.0", error: { code: -32000, message: "Método no permitido (servidor sin sesión)" }, id: null });

app.all("/mcp", onlyPost, bearer, (req, res) => {
  const u = userForToken(req.auth!.token)!;
  handleMcp(u, req, res).catch((e) => !res.headersSent && res.status(500).json({ error: String(e) }));
});
// Para clientes que solo aceptan una URL (sin headers ni OAuth): el token va en la ruta.
app.all("/mcp/t/:token", onlyPost, (req, res) => {
  const u = userForToken(String(req.params.token));
  if (!u) return res.status(401).json({ error: "token DADI inválido" });
  handleMcp(u, req, res).catch((e) => !res.headersSent && res.status(500).json({ error: String(e) }));
});

// API de la página
const hits = new Map<string, number[]>();
app.post("/api/token", (req, res) => {
  const ip = req.ip || "?";
  const now = Date.now();
  const h = (hits.get(ip) || []).filter((t) => now - t < 60_000);
  if (h.length >= 10) return res.status(429).json({ error: "Demasiadas solicitudes, espera un minuto." });
  hits.set(ip, [...h, now]);
  const email = String(req.body?.email || "").trim();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return res.status(400).json({ error: "Escribe un correo válido." });
  const { token } = issueToken(email);
  res.json({ token, mcp_url: PUBLIC_URL + "/mcp", mcp_url_con_token: `${PUBLIC_URL}/mcp/t/${token}` });
});
const auth: express.RequestHandler = (req, res, next) => {
  const u = userForToken((req.headers.authorization || "").replace(/^Bearer\s+/i, ""));
  if (!u) return res.status(401).json({ error: "Falta un token DADI válido (Authorization: Bearer dadi_...)" });
  (req as any).user = u; next();
};
app.post("/api/credentials", auth, (req, res) => {
  const { site, user, pass } = req.body || {};
  const known = sites().map((s) => new URL(s.origin).host);
  if (!known.includes(site)) return res.status(400).json({ error: `Sitio desconocido. Sitios mapeados: ${known.join(", ")}` });
  if (!user || !pass) return res.status(400).json({ error: "Faltan user y pass" });
  setSiteCreds((req as any).user.id, site, { user: String(user), pass: String(pass) });
  res.json({ ok: true, site });
});
app.get("/api/me", auth, (req, res) => { const u = (req as any).user as User; res.json({ email: u.email, sitios_con_credenciales: sitesWithCreds(u.id) }); });
app.get("/api/info", (_req, res) => res.json({
  mcp_url: PUBLIC_URL + "/mcp",
  sitios: sites().map((s) => ({ sitio: s.site, origen: s.origin, pide_login: !!s.login, decidido_por: s.decidedBy })),
  tools: allTools().map(({ s, t }) => ({ name: t.name, title: t.title, efecto: t.effect, verbo: t.verb, uso_pct: t.usoPct, sitio: s.site, descripcion: t.description })),
}));
app.get("/health", (_req, res) => res.json({ ok: true, tools: allTools().length }));

const INDEX = join(ROOT, "public", "index.html");
app.use(express.static(join(ROOT, "public"), { index: false }));
app.get("/", (_req, res) => existsSync(INDEX) ? res.type("html").send(readFileSync(INDEX, "utf8")) : res.send("DADI connector"));

const http = app.listen(PORT, () => {
  console.log(`DADI connector en ${PUBLIC_URL}  (MCP: ${PUBLIC_URL}/mcp)  catálogo: ${CATALOG_DIR}`);
  console.log(`  ${allTools().length} tools de ${sites().length} sitio(s)`);
});
// Una tool call puede quedar esperando un login manual (hasta 30 min).
http.requestTimeout = 35 * 60_000;
