import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { HarnessError, retryInfra, withTimeout } from "./util.mts";

// The MCP hints the harness acts on. They are hints, not guarantees, which is why a missing
// annotation is read as "not a write": gating every unannotated tool would make a server that
// declares nothing unusable by voice.
// `title` is the human name the connector's catalog gives a tool; the live console shows it.
export type ToolAnnotations = { title?: string; readOnlyHint?: boolean; destructiveHint?: boolean };
export type McpTool = { name: string; title?: string; description?: string; inputSchema: Record<string, unknown>; annotations?: ToolAnnotations };
// `status` is set by the confirmation gate (gate.mts), never by the MCP server:
// "needs_confirmation" means the call was answered without running the tool.
export type GateStatus = "needs_confirmation" | "confirmed";
export type ToolResult = { ok: boolean; text: string; latencyMs: number; error?: string; status?: GateStatus };

// The connector's meta tool for developers. A caller never needs it, and offered to the agent it
// is one more thing to call instead of answering. Shared so the harness tests the exact tool set
// the live console gives the agent.
export const CATALOG_TOOL = "dadi_catalog";
export const toolsForAgent = (tools: McpTool[]) => tools.filter((t) => t.name !== CATALOG_TOOL);
export const isWriteTool = (t: McpTool) => t.annotations?.readOnlyHint === false || t.annotations?.destructiveHint === true;
export type McpConnection = {
  tools: McpTool[];
  call: (name: string, args: Record<string, unknown>) => Promise<ToolResult>;
  close: () => Promise<void>;
};

export async function connectMcp(url: string, token?: string, toolTimeoutMs = 15_000): Promise<McpConnection> {
  // The real MCP server logs clientInfo.name into agent_queries.client_name, so this name is
  // what lets the dashboard filter harness traffic out of the owner's analytics.
  const client = new Client({ name: "dadi-harness", version: "0.1.0" });
  await retryInfra(async () => {
    const transport = new StreamableHTTPClientTransport(
      new URL(url),
      token ? { requestInit: { headers: { Authorization: `Bearer ${token}` } } } : undefined,
    );
    await withTimeout(client.connect(transport), 10_000, `MCP connect ${url}`);
  }, `MCP connect ${url}`);

  const { tools } = await withTimeout(client.listTools(), 10_000, "MCP tools/list");

  async function call(name: string, args: Record<string, unknown>): Promise<ToolResult> {
    const t0 = performance.now();
    try {
      const res = await client.callTool({ name, arguments: args }, undefined, { timeout: toolTimeoutMs });
      const content = (res.content ?? []) as { type: string; text?: string }[];
      const text = res.structuredContent
        ? JSON.stringify(res.structuredContent)
        : content.filter((c) => c.type === "text").map((c) => c.text ?? "").join("\n");
      const latencyMs = performance.now() - t0;
      return res.isError ? { ok: false, text, latencyMs, error: text || "tool returned isError" } : { ok: true, text, latencyMs };
    } catch (err) {
      // A thrown call is transport-level (server down, timeout), not a tool answering "no results".
      throw new HarnessError("infra", `MCP call ${name}: ${err instanceof Error ? err.message : String(err)}`);
    }
  }

  return { tools: tools as McpTool[], call, close: () => client.close() };
}

// Catches tool definitions that are legal MCP but confuse a voice model: no description means
// the model guesses when to call it, and a non-object schema cannot be declared as a function.
export function contractProblems(tools: McpTool[], required: string[]): string[] {
  const problems: string[] = [];
  const byName = new Map(tools.map((t) => [t.name, t]));
  for (const name of required) if (!byName.has(name)) problems.push(`tool "${name}" is used by a case but the MCP server does not expose it`);
  for (const t of tools) {
    if (!t.description?.trim()) problems.push(`tool "${t.name}" has no description`);
    if (t.inputSchema?.type !== "object") problems.push(`tool "${t.name}" inputSchema is not an object schema`);
  }
  return problems;
}
