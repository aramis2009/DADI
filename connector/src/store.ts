// Almacén simple en disco (JSON) para usuarios, tokens y credenciales de sitios.
// Los tokens se guardan solo como SHA-256: el token en claro se muestra una sola vez.
// Las credenciales de los sitios legacy se guardan cifradas con AES-256-GCM.
import { createCipheriv, createDecipheriv, createHash, randomBytes, timingSafeEqual } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, writeFileSync, renameSync } from "node:fs";
import { join } from "node:path";
import type { SerializedCookieJar } from "tough-cookie";

export type User = { id: string; email: string; tokenHash: string; createdAt: string; lastUsedAt?: string };
type SiteCred = { iv: string; tag: string; data: string };
export type SiteSession = {
  cookies: SerializedCookieJar;
  headers: Record<string, string>;
  savedAt: number;
  expiresAt?: number;
};
type DB = { users: User[]; creds: Record<string, Record<string, SiteCred>>; sessions?: Record<string, Record<string, SiteCred>> };

const DATA_DIR = process.env.DADI_DATA_DIR || join(process.cwd(), "data");
mkdirSync(DATA_DIR, { recursive: true });
const DB_FILE = join(DATA_DIR, "db.json");

function loadKey(): Buffer {
  if (process.env.DADI_SECRET) return createHash("sha256").update(process.env.DADI_SECRET).digest();
  const f = join(DATA_DIR, "secret.key");
  if (!existsSync(f)) writeFileSync(f, randomBytes(32).toString("hex"), { mode: 0o600 });
  return Buffer.from(readFileSync(f, "utf8").trim(), "hex");
}
const KEY = loadKey();

let db: DB = existsSync(DB_FILE) ? JSON.parse(readFileSync(DB_FILE, "utf8")) : { users: [], creds: {} };
function save() {
  const tmp = DB_FILE + ".tmp";
  writeFileSync(tmp, JSON.stringify(db, null, 1), { mode: 0o600 });
  renameSync(tmp, DB_FILE);
}

export const sha256 = (s: string) => createHash("sha256").update(s).digest("hex");

export function issueToken(email: string): { token: string; user: User } {
  const token = "dadi_" + randomBytes(24).toString("base64url");
  const norm = email.trim().toLowerCase();
  let user = db.users.find((u) => u.email === norm);
  if (user) {
    user.tokenHash = sha256(token); // rotar: el token anterior deja de funcionar
  } else {
    user = { id: "usr_" + randomBytes(8).toString("hex"), email: norm, tokenHash: sha256(token), createdAt: new Date().toISOString() };
    db.users.push(user);
  }
  save();
  return { token, user };
}

export function userForToken(token: string | undefined): User | undefined {
  if (!token || !token.startsWith("dadi_")) return undefined;
  const h = Buffer.from(sha256(token), "hex");
  const u = db.users.find((x) => {
    const b = Buffer.from(x.tokenHash, "hex");
    return b.length === h.length && timingSafeEqual(b, h);
  });
  if (u) u.lastUsedAt = new Date().toISOString();
  return u;
}

export function setSiteCreds(userId: string, site: string, creds: { user: string; pass: string }) {
  const iv = randomBytes(12);
  const c = createCipheriv("aes-256-gcm", KEY, iv);
  const data = Buffer.concat([c.update(JSON.stringify(creds), "utf8"), c.final()]);
  (db.creds[userId] ||= {})[site] = { iv: iv.toString("hex"), tag: c.getAuthTag().toString("hex"), data: data.toString("hex") };
  save();
}

export function getSiteCreds(userId: string, site: string): { user: string; pass: string } | undefined {
  const e = db.creds[userId]?.[site];
  if (e) {
    const d = createDecipheriv("aes-256-gcm", KEY, Buffer.from(e.iv, "hex"));
    d.setAuthTag(Buffer.from(e.tag, "hex"));
    return JSON.parse(Buffer.concat([d.update(Buffer.from(e.data, "hex")), d.final()]).toString("utf8"));
  }
  // Respaldo para la demo: DADI_SITE_CREDS='{"127.0.0.1:8770":{"user":"demo","pass":"demo"}}'
  try {
    const env = JSON.parse(process.env.DADI_SITE_CREDS || "{}");
    return env[site];
  } catch {
    return undefined;
  }
}

export const sitesWithCreds = (userId: string) => Object.keys(db.creds[userId] || {});

export function setSiteSession(userId: string, origin: string, value: SiteSession | undefined) {
  const sessions = ((db.sessions ??= {})[userId] ??= {});
  if (!value) {
    if (sessions[origin]) { delete sessions[origin]; save(); }
    return;
  }
  const iv = randomBytes(12);
  const c = createCipheriv("aes-256-gcm", KEY, iv);
  c.setAAD(Buffer.from(JSON.stringify([userId, origin])));
  const data = Buffer.concat([c.update(JSON.stringify(value), "utf8"), c.final()]);
  sessions[origin] = { iv: iv.toString("hex"), tag: c.getAuthTag().toString("hex"), data: data.toString("hex") };
  save();
}

export function getSiteSession(userId: string, origin: string): SiteSession | undefined {
  const e = db.sessions?.[userId]?.[origin];
  if (!e) return;
  try {
    const d = createDecipheriv("aes-256-gcm", KEY, Buffer.from(e.iv, "hex"));
    d.setAAD(Buffer.from(JSON.stringify([userId, origin])));
    d.setAuthTag(Buffer.from(e.tag, "hex"));
    return JSON.parse(Buffer.concat([d.update(Buffer.from(e.data, "hex")), d.final()]).toString("utf8"));
  } catch {
    throw new Error("No se pudo abrir la sesión cifrada. Revisa que DADI_SECRET no haya cambiado.");
  }
}
