// Minimal OAuth 2.1 (dynamic registration + PKCE, what Claude and ChatGPT need for remote connectors).
// On the authorization screen the dev pastes their DADI token (or asks for one with their email); that token becomes the access token.
// The screen text stays in Spanish: it is user-facing UI.
import { randomBytes } from "node:crypto";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { Response } from "express";
import type { OAuthServerProvider, AuthorizationParams } from "@modelcontextprotocol/sdk/server/auth/provider.js";
import type { OAuthRegisteredClientsStore } from "@modelcontextprotocol/sdk/server/auth/clients.js";
import type { OAuthClientInformationFull, OAuthTokens } from "@modelcontextprotocol/sdk/shared/auth.js";
import type { AuthInfo } from "@modelcontextprotocol/sdk/server/auth/types.js";
import { issueToken, userForToken } from "./store.js";

const FILE = join(process.env.DADI_DATA_DIR || join(process.cwd(), "data"), "oauth-clients.json");
const clients: Record<string, OAuthClientInformationFull> = existsSync(FILE) ? JSON.parse(readFileSync(FILE, "utf8")) : {};
const pending = new Map<string, { clientId: string; params: AuthorizationParams; exp: number }>();
const codes = new Map<string, { clientId: string; token: string; challenge: string; redirectUri: string; exp: number }>();

const esc = (s: string) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]!));

export const clientsStore: OAuthRegisteredClientsStore = {
  async getClient(id) { return clients[id]; },
  async registerClient(c) {
    const full = { ...c, client_id: "dadi_client_" + randomBytes(8).toString("hex"), client_id_issued_at: Math.floor(Date.now() / 1000) } as OAuthClientInformationFull;
    clients[full.client_id] = full;
    writeFileSync(FILE, JSON.stringify(clients));
    return full;
  },
};

let STYLE = "";
function style() {
  // Same stylesheet as the main page (Juice design), so the authorization screen looks the same.
  if (!STYLE) {
    try { STYLE = /<style>[\s\S]*?<\/style>/.exec(readFileSync(join(process.cwd(), "public", "index.html"), "utf8"))?.[0] || ""; } catch { STYLE = ""; }
  }
  return STYLE;
}

export function authorizePage(reqId: string, clientName: string, error = "") {
  return `<!DOCTYPE html><html lang="es"><head><meta charset="UTF-8" /><meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Autorizar · DADI</title>${style()}</head><body>
<header class="header"><a href="/" class="wordmark">DADI</a></header>
<div class="column-wrap"><main class="main">
<section class="intro"><h1 class="page-title">Conectar ${esc(clientName)} <span>con DADI</span></h1>
<p class="page-lead">Pega tu token de acceso para que ${esc(clientName)} pueda usar las herramientas de tus portales legacy.</p></section>
<div class="stack"><section class="card">
<form method="post" action="/oauth/approve"><input type="hidden" name="req" value="${esc(reqId)}">
<label class="step-label" for="t">Token de acceso</label>
<div class="input-group"><input id="t" name="token" placeholder="dadi_..." autocomplete="off" /><button type="submit" class="btn-black">Autorizar</button></div>
</form>
${error ? `<div class="chip">${esc(error)}</div>` : `<div class="chip">¿No tienes token? Sácalo en <a href="/" target="_blank">la página de DADI</a> y vuelve aquí.</div>`}
</section></div></main></div></body></html>`;
}

export const provider: OAuthServerProvider = {
  get clientsStore() { return clientsStore; },
  async authorize(client, params, res: Response) {
    const id = randomBytes(16).toString("hex");
    pending.set(id, { clientId: client.client_id, params, exp: Date.now() + 10 * 60_000 });
    res.type("html").send(authorizePage(id, client.client_name || "tu cliente MCP"));
  },
  async challengeForAuthorizationCode(_c, code) {
    const e = codes.get(code);
    if (!e) throw new Error("invalid code");
    return e.challenge;
  },
  async exchangeAuthorizationCode(client, code): Promise<OAuthTokens> {
    const e = codes.get(code);
    codes.delete(code);
    if (!e || e.clientId !== client.client_id || e.exp < Date.now()) throw new Error("invalid or expired code");
    return { access_token: e.token, token_type: "bearer", scope: "dadi" };
  },
  async exchangeRefreshToken(): Promise<OAuthTokens> { throw new Error("refresh not supported: DADI tokens do not expire"); },
  async verifyAccessToken(token): Promise<AuthInfo> {
    const u = userForToken(token);
    if (!u) throw new (await import("@modelcontextprotocol/sdk/server/auth/errors.js")).InvalidTokenError("invalid DADI token");
    return { token, clientId: "dadi", scopes: ["dadi"], expiresAt: Math.floor(Date.now() / 1000) + 365 * 86400, extra: { userId: u.id, email: u.email } };
  },
};

// POST /oauth/approve: checks the token (or issues one) and redirects the client with the code.
export function approve(body: { req?: string; token?: string; email?: string }): { redirect?: string; html?: string } {
  const p = pending.get(body.req || "");
  if (!p || p.exp < Date.now()) return { html: authorizePage("", "tu cliente MCP", "La solicitud venció. Vuelve a conectar desde Claude o ChatGPT.") };
  let token = (body.token || "").trim();
  if (!token && body.email && /.+@.+\..+/.test(body.email)) token = issueToken(body.email).token;
  if (!userForToken(token)) return { html: authorizePage(body.req!, clients[p.clientId]?.client_name || "tu cliente MCP", "Token inválido. Revisa que lo copiaste completo.") };
  pending.delete(body.req!);
  const code = randomBytes(24).toString("base64url");
  codes.set(code, { clientId: p.clientId, token, challenge: p.params.codeChallenge, redirectUri: p.params.redirectUri, exp: Date.now() + 5 * 60_000 });
  const u = new URL(p.params.redirectUri);
  u.searchParams.set("code", code);
  if (p.params.state) u.searchParams.set("state", p.params.state);
  return { redirect: u.toString() };
}
