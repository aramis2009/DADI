// Login manual: abre una ventana visible del navegador en la página de login del portal y espera.
// La persona inicia sesión y resuelve el captcha; DADI no rellena, no hace clic y no envía nada.
// Al detectar que el login terminó guarda la sesión (cookies y headers de autenticación) cifrada por usuario y sitio.
import { chromium } from "playwright-core";
import { Cookie, CookieJar } from "tough-cookie";
import { z } from "zod";
import type { Site } from "./catalog.js";
import { setSiteSession, type SiteSession } from "./store.js";

const ruta = z.string().regex(/^\/(?!\/)[^#\\\s]*$/);
const AUTH_HEADERS = ["authorization", "x-csrf-token", "x-xsrf-token", "x-csrftoken"] as const;

// Va en mapping.json como "login_manual".
export const manualLoginSchema = z.object({
  pagina: ruta,
  exito: z.object({
    url: ruta.optional(),
    selector: z.string().min(1).max(300).optional(),
    request: z.object({ metodo: z.enum(["GET", "POST"]).default("GET"), ruta }).optional(),
  }).refine((e) => e.url || e.selector || e.request, "exito necesita url, selector o request"),
  headers: z.array(z.enum(AUTH_HEADERS)).default([]),
  cookies: z.array(z.string().regex(/^[\w.-]+$/)).optional(),
  renovar: z.object({ ruta, campo_token: z.string().regex(/^[\w.]+$/), cookie: z.string().regex(/^[\w.-]+$/).optional() }).optional(),
  rutas_con_captcha: z.array(ruta).default([]),
  espera_min: z.number().int().min(1).max(30).default(10),
});
export type ManualLogin = z.infer<typeof manualLoginSchema>;

export function jwtExpiry(header: string | undefined): number | undefined {
  const token = /^Bearer ([\w-]+\.([\w-]+)\.[\w-]+)$/i.exec(header || "")?.[2];
  if (!token) return;
  try {
    const { exp } = JSON.parse(Buffer.from(token, "base64url").toString());
    if (Number.isSafeInteger(exp) && exp > 0) return exp * 1000;
  } catch { /* token ilegible: sin vencimiento conocido */ }
}

const inSite = (site: Site, url: string) => { try { return new URL(url).origin === site.origin; } catch { return false; } };

export async function captureManualLogin(site: Site, opts: { signal?: AbortSignal; onOpen?: (msg: string) => void } = {}): Promise<SiteSession> {
  const cfg = site.manualLogin!;
  const executablePath = process.env.DADI_CHROME_PATH;
  if (!executablePath) throw new Error("El login manual necesita DADI_CHROME_PATH (ruta a Chrome o Chromium) y una pantalla en la máquina del conector.");
  opts.signal?.throwIfAborted();
  const browser = await chromium.launch({ executablePath, headless: false, timeout: 20_000 });
  const close = () => { void browser.close().catch(() => {}); };
  opts.signal?.addEventListener("abort", close, { once: true });
  try {
    const context = await browser.newContext({ viewport: null });
    const page = await context.newPage();
    const seen: Record<string, string> = {};
    context.on("request", (req) => {
      if (!inSite(site, req.url())) return;
      const h = req.headers();
      for (const n of cfg.headers) if (h[n]) seen[n] = h[n];
    });
    const timeout = cfg.espera_min * 60_000;
    const waits: Promise<unknown>[] = [];
    const { request, url, selector } = cfg.exito;
    if (request) waits.push(page.waitForResponse((r) => {
      if (!inSite(site, r.url()) || r.request().method() !== request.metodo || new URL(r.url()).pathname !== request.ruta || !r.ok()) return false;
      return cfg.headers.every((n) => !!r.request().headers()[n]);
    }, { timeout }));
    for (const w of waits) w.catch(() => {});
    await page.goto(site.origin + cfg.pagina, { waitUntil: "domcontentloaded", timeout: 30_000 });
    await page.bringToFront();
    const msg = `Se abrió una ventana del navegador en ${site.origin}${cfg.pagina}. Inicia sesión y resuelve el captcha; DADI espera hasta ${cfg.espera_min} min y después sigue solo.`;
    console.info(msg);
    opts.onOpen?.(msg);
    if (url) waits.push(page.waitForURL((u) => u.origin === site.origin && u.pathname.startsWith(url), { timeout, waitUntil: "commit" }));
    if (selector) waits.push(page.locator(selector).first().waitFor({ state: "attached", timeout }));
    await Promise.all(waits);
    // Los headers pueden aparecer en la primera request autenticada, justo después de la señal de éxito.
    for (let i = 0; i < 20 && cfg.headers.some((n) => !seen[n]); i++) await page.waitForTimeout(500);
    const missing = cfg.headers.filter((n) => !seen[n]);
    if (missing.length) throw new Error(`El login terminó pero el sitio no envió ${missing.join(", ")}.`);
    const jar = new CookieJar();
    const host = new URL(site.origin).hostname;
    for (const c of await context.cookies(site.origin)) {
      if (cfg.cookies && !cfg.cookies.includes(c.name)) continue;
      const domain = c.domain.replace(/^\./, "");
      if (host !== domain && !host.endsWith("." + domain)) continue;
      jar.setCookieSync(new Cookie({
        key: c.name, value: c.value, path: c.path, secure: c.secure, httpOnly: c.httpOnly,
        domain: c.domain.startsWith(".") ? domain : null, hostOnly: !c.domain.startsWith("."),
        expires: c.expires > 0 ? new Date(c.expires * 1000) : "Infinity",
      }), site.origin + c.path, { ignoreError: true });
    }
    const headers = Object.fromEntries(cfg.headers.map((n) => [n, seen[n]]));
    return { headers, cookies: jar.serializeSync()!, savedAt: Date.now(), expiresAt: jwtExpiry(headers.authorization) };
  } catch (e: any) {
    opts.signal?.throwIfAborted();
    if (e?.name === "TimeoutError") throw new Error(`No se detectó el fin del login en ${site.origin} en ${cfg.espera_min} min. Vuelve a intentar la acción.`);
    throw new Error(`Login manual en ${site.origin} sin terminar: ${e?.message || e}`);
  } finally {
    opts.signal?.removeEventListener("abort", close);
    await browser.close().catch(() => {});
  }
}

// Una sola ventana por usuario y sitio: las tool calls que llegan mientras tanto esperan la misma sesión.
const pending = new Map<string, Promise<SiteSession>>();
export function manualLogin(userId: string, site: Site, opts: { signal?: AbortSignal; onOpen?: (msg: string) => void } = {}) {
  const k = userId + "|" + site.origin;
  let p = pending.get(k);
  if (!p) {
    p = captureManualLogin(site, opts).then((s) => { setSiteSession(userId, site.origin, s); return s; })
      .finally(() => pending.delete(k));
    pending.set(k, p);
  }
  return p;
}
