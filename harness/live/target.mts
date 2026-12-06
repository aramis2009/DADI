// What `npm run live` talks to: the local test environment or the production connector. Kept
// free of I/O so the selftest can cover every combination without a network or a process.
import { HarnessError } from "../lib/util.mts";

export type LiveTarget =
  | { mode: "testenv"; agentFile: string }
  | { mode: "prod"; agentFile: string; mcpUrl: string; mcpToken: string };

export function liveTarget(argv: string[], env: Record<string, string | undefined>): LiveTarget {
  const at = argv.indexOf("--agent");
  const agent = at === -1 ? undefined : argv[at + 1];
  if (at !== -1 && (!agent || agent.startsWith("--"))) throw new HarnessError("contract", "--agent needs a file name, relative to harness/");

  // Production is opt-in by flag, never by environment: MCP_URL is usually already in
  // .env.local for the harness, and a console that writes to the real system must be asked for.
  if (!argv.includes("--prod")) return { mode: "testenv", agentFile: agent ?? "cases.testenv.json" };

  const mcpUrl = env.MCP_URL?.trim();
  const mcpToken = env.MCP_TOKEN?.trim();
  if (!mcpUrl) throw new HarnessError("contract", "--prod needs MCP_URL in .env.local: the URL of the deployed connector, ending in /mcp");
  let url: URL | undefined;
  try {
    url = new URL(mcpUrl);
  } catch {
    /* reported below, together with a URL of another scheme */
  }
  // The token can write to the real system, so it never travels in cleartext; plain http is only
  // accepted for a connector on this machine.
  const local = url?.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  if (url?.protocol !== "https:" && !local) throw new HarnessError("contract", `MCP_URL must be an https URL (http only for localhost): "${mcpUrl}"`);
  if (!mcpToken) throw new HarnessError("contract", "--prod needs MCP_TOKEN in .env.local: get one on the connector page (POST /api/token with your email); it starts with dadi_");
  return { mode: "prod", agentFile: agent ?? "agent.prod.json", mcpUrl, mcpToken };
}

// Sites of the connector's `dadi_catalog` output whose portal credentials were never saved.
// Every tool of such a site fails at login, which on a call sounds like an agent that cannot do
// anything. The connector answers with an array as text and with `{ sites }` as structured content.
export function catalogGaps(text: string): string[] {
  let root: unknown;
  try {
    root = JSON.parse(text);
  } catch {
    return [];
  }
  const sites: unknown = Array.isArray(root) ? root : (root as { sites?: unknown } | null)?.sites;
  if (!Array.isArray(sites)) return [];
  return sites.flatMap((s: { site?: unknown; credentials?: unknown } | null) =>
    typeof s?.site === "string" && typeof s.credentials === "string" && s.credentials.startsWith("missing") ? [s.site] : [],
  );
}
