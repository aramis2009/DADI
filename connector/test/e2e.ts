// End-to-end test: token -> MCP client (Bearer) -> list tools -> read and write on the legacy portal.
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
const BASE = process.env.BASE || "http://localhost:8787";
const { token } = await (await fetch(BASE + "/api/token", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ email: "dev@ejemplo.cl" }) })).json();
console.log("token:", token.slice(0, 12) + "…");
const noAuth = await fetch(BASE + "/mcp", { method: "POST", headers: { "content-type": "application/json", accept: "application/json, text/event-stream" }, body: "{}" });
console.log("without token ->", noAuth.status, noAuth.headers.get("www-authenticate"));
const client = new Client({ name: "e2e", version: "1" });
await client.connect(new StreamableHTTPClientTransport(new URL(BASE + "/mcp"), { requestInit: { headers: { Authorization: `Bearer ${token}` } } }));
const { tools } = await client.listTools();
console.log("tools:", tools.map((t) => `${t.name}(${Object.keys((t.inputSchema as any).properties || {}).join(",")})`).join("  "));
const show = (r: any) => console.log(String(r.content?.[0]?.text).slice(0, 900), "\n---");
for (const [name, args] of JSON.parse(process.argv[2] || "[]")) { console.log(">>", name, JSON.stringify(args)); show(await client.callTool({ name, arguments: args })); }
await client.close();
// URL with the token in the path
const c2 = new Client({ name: "e2e2", version: "1" });
await c2.connect(new StreamableHTTPClientTransport(new URL(`${BASE}/mcp/t/${token}`)));
console.log("url with token: tools =", (await c2.listTools()).tools.length);
await c2.close();
