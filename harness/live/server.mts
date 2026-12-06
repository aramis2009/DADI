// Live call console: talk to the voice agent with a real microphone and watch what the STT
// heard, what the agent said and every tool call with the output the agent received.
//
//   npm run live        test environment + relay on http://localhost:5173 (LIVE_PORT to change)
//   npm run live:prod   same relay against the deployed connector (MCP_URL + MCP_TOKEN)
//
// The relay exists because a browser cannot set the Authorization header on a WebSocket, and
// because the API key and the connector token must never reach the page:
//
//   browser  <-- ws://localhost:<port>/call -->  relay  <-- wss + Bearer -->  Eleven Realtime
//                                                  |
//                                                  +-- MCP tools --> connector --> portal
//
// The two modes differ in what stands behind the connector (live/target.mts picks one):
//   testenv  starts the local portal and connector, and reads the portal's /admin endpoints
//            after every tool result, so the page can prove each write from the stored rows.
//   prod     starts nothing and connects to the real connector. The real legacy system has no
//            /admin endpoints, so nothing is read back or reset: a write is only as proven as
//            the connector's answer, and the confirmation gate is the one safeguard before it.
import { closeSync, mkdirSync, openSync, writeSync } from "node:fs";
import { readFile } from "node:fs/promises";
import http from "node:http";
import type { AddressInfo } from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import WebSocket, { WebSocketServer } from "ws";
import { WriteGate, callThroughGate } from "../lib/gate.mts";
import { CATALOG_TOOL, connectMcp, isWriteTool, toolsForAgent, type ToolResult } from "../lib/mcp.mts";
import { assertVoiceAvailable, buildSession, openRealtimeSocket, withVoiceOverride, type AgentConfig } from "../lib/realtime.mts";
import { readState, resetState } from "../lib/state.mts";
import { HarnessError } from "../lib/util.mts";
import { startTestEnv, type TestEnv } from "../testenv/start.mts";
import { catalogGaps, liveTarget, type LiveTarget } from "./target.mts";
import { LiveNormalizer, base64Bytes, toolDisplay, toolResultEvent, type ClientMessage, type LiveEvent, type PendingCall, type Row, type WireEvent } from "./events.mts";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const HARNESS = path.join(HERE, "..");
const LOG_DIR = path.join(HARNESS, "reports", "live");
const STATIC: Record<string, { file: string; type: string }> = {
  "/": { file: "index.html", type: "text/html; charset=utf-8" },
  "/app.js": { file: "app.js", type: "text/javascript; charset=utf-8" },
};
// The relay spends ElevenLabs credits and writes to the portal on behalf of whoever connects,
// so it only answers the local machine: a page on another site must not be able to open a call.
const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);

// `portalUrl` is only set in testenv: production has no portal this process can read.
export type Live = { url: string; port: number; portalUrl?: string; stop: () => Promise<void> };
// `over` outlives the call: late socket events and tool results of a finished call check it.
// `gate` holds the writes waiting for the user's "sí"; `untranscribed` are the user turns whose
// STT text has not arrived yet.
type Call = { upstream?: WebSocket; logFd: number; over: boolean; normalizer: LiveNormalizer; gate: WriteGate; untranscribed: Set<string> };
// The STT runs beside the model, so a write can be requested before the gate knows what the
// user said. Waiting this long at most keeps its "¿quisiste decir…?" hint accurate. Only a call
// that is going to be held back waits; a confirmed write runs at once.
const TRANSCRIPT_WAIT_MS = 1_500;

const isLoopback = (value: string | undefined, asUrl: boolean) => {
  if (!value) return false;
  try {
    return LOOPBACK.has(new URL(asUrl ? value : `http://${value}`).hostname);
  } catch {
    return false;
  }
};

const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));

async function loadAgent(file: string): Promise<AgentConfig> {
  let agent: AgentConfig | undefined;
  try {
    agent = (JSON.parse(await readFile(path.resolve(HARNESS, file), "utf8")) as { agent?: AgentConfig }).agent;
  } catch (err) {
    throw new HarnessError("contract", `cannot read the agent file ${file}: ${errorText(err)}`);
  }
  if (!agent?.model || !agent.instructions) throw new HarnessError("contract", `${file} has no "agent" with a model and instructions`);
  return withVoiceOverride(agent, process.env);
}

export async function startLive(target: LiveTarget, opts: { port?: number; log?: (msg: string) => void } = {}): Promise<Live> {
  const log = opts.log ?? console.log;
  const apiKey = process.env.ELEVENLABS_API_KEY;
  if (!apiKey) throw new HarnessError("contract", "ELEVENLABS_API_KEY is not set: copy .env.example to .env.local and set it");
  const agent = await loadAgent(target.agentFile);

  let env: TestEnv | undefined;
  let endpoint: { mcpUrl: string; mcpToken: string };
  if (target.mode === "prod") endpoint = target;
  else endpoint = env = await startTestEnv({ log });
  const portalUrl = env?.portalUrl;
  const browsers = new Set<WebSocket>();
  let mcp: Awaited<ReturnType<typeof connectMcp>> | undefined;
  let server: http.Server | undefined;

  const stop = async () => {
    for (const ws of browsers) ws.terminate();
    if (server?.listening) {
      server.closeAllConnections();
      await new Promise((r) => server!.close(r));
    }
    await mcp?.close().catch(() => {});
    await env?.stop();
  };

  try {
    mcp = await connectMcp(endpoint.mcpUrl, endpoint.mcpToken);
    const tools = mcp;
    const agentTools = toolsForAgent(tools.tools);
    const writes = agentTools.filter(isWriteTool).length;

    // Checked before the page can open: each of these would otherwise show up mid-call, as an
    // agent that cannot do anything or a session that dies on its first reply.
    if (!agentTools.length) throw new HarnessError("contract", "the MCP server lists no tools for the agent: the connector's catalog is empty or MCP_URL points at another server");
    log(`live: ${agentTools.length} tools for the agent, ${writes} of them writes (held by the confirmation gate until the user says yes)`);
    if (agentTools.length < tools.tools.length) {
      // Advisory only: the reads of a portal without a login still work, so this never stops the console.
      const catalog = await tools.call(CATALOG_TOOL, {}).catch((err) => ({ ok: false, text: "", error: errorText(err) }));
      const gaps = catalog.ok ? catalogGaps(catalog.text) : [];
      if (!catalog.ok) log(`live: WARNING: ${CATALOG_TOOL} could not be read (${catalog.error}), so saved portal credentials were not checked`);
      else if (gaps.length) log(`live: WARNING: no saved credentials for ${gaps.join(", ")}. Tools of ${gaps.length === 1 ? "that portal" : "those portals"} will fail at login: save them with POST /api/credentials on the connector.`);
    }
    if (agent.voice) await assertVoiceAvailable(apiKey, agent.voice);

    const session = buildSession(agent, agentTools, { audio: true, interruptResponse: true });
    const toolByName = new Map(agentTools.map((t) => [t.name, t]));

    server = http.createServer(async (req, res) => {
      const { pathname } = new URL(req.url ?? "/", "http://localhost");
      // Browsers ask for it on their own; a 404 here would be the only error in the console.
      if (pathname === "/favicon.ico") return void res.writeHead(204).end();
      const entry = STATIC[pathname];
      if (req.method !== "GET" || !entry) {
        res.writeHead(404, { "content-type": "text/plain" }).end("not found");
        return;
      }
      try {
        // Read on every request and never cached: the page is edited while the relay runs.
        const body = await readFile(path.join(HERE, entry.file));
        res.writeHead(200, { "content-type": entry.type, "cache-control": "no-store" }).end(body);
      } catch (err) {
        res.writeHead(500, { "content-type": "text/plain" }).end(errorText(err));
      }
    });

    const wss = new WebSocketServer({ noServer: true });
    server.on("upgrade", (req, socket, head) => {
      const { pathname } = new URL(req.url ?? "/", "http://localhost");
      // Node clients (the smoke test) send no Origin; a browser always does.
      const allowed = pathname === "/call" && isLoopback(req.headers.host, false) && (!req.headers.origin || isLoopback(req.headers.origin, true));
      if (!allowed) {
        socket.end("HTTP/1.1 403 Forbidden\r\n\r\n");
        return;
      }
      wss.handleUpgrade(req, socket, head, (ws) => wss.emit("connection", ws));
    });

    wss.on("connection", (browser: WebSocket) => {
      browsers.add(browser);
      const connectedAt = performance.now();
      let seq = 0;
      let call: Call | undefined;

      const record = (kind: "normalized" | "upstream" | "sent", event: unknown) => {
        if (!call || call.over) return;
        // Synchronous on purpose: Ctrl+C must not lose the last lines of a call.
        writeSync(call.logFd, `${JSON.stringify({ ts: new Date().toISOString(), kind, event })}\n`);
      };
      const emit = (ev: LiveEvent) => {
        const wire: WireEvent = { ...ev, seq: ++seq, t: Math.round(performance.now() - connectedAt) };
        record("normalized", wire);
        if (browser.readyState === WebSocket.OPEN) browser.send(JSON.stringify(wire));
      };
      const sendUpstream = (event: Record<string, unknown>) => {
        if (call?.upstream?.readyState !== WebSocket.OPEN) return;
        record("sent", event);
        call.upstream.send(JSON.stringify(event));
      };

      const pushPortalState = async () => {
        // Production: the real legacy system has no /admin endpoints, so there is nothing to read.
        if (!portalUrl) return;
        try {
          const s = await readState(portalUrl, ["pedidos", "clientes"]);
          emit({ type: "portal.state", pedidos: s.pedidos as Row[], clientes: s.clientes as Row[] });
        } catch (err) {
          emit({ type: "error", source: "portal", message: errorText(err), fatal: false });
        }
      };

      const endCall = (status: "ended" | "error", detail?: string) => {
        if (!call || call.over) return;
        emit({ type: "status", status, detail });
        call.over = true;
        call.upstream?.terminate();
        closeSync(call.logFd);
        call = undefined;
      };

      // Tool rounds run one after another: two overlapping `response.create` would be rejected.
      let toolQueue = Promise.resolve();
      const runTools = async (owner: Call, calls: PendingCall[]) => {
        for (const [i, c] of calls.entries()) {
          if (owner.over) return;
          let res: ToolResult;
          if (c.invalidArgs !== undefined) {
            res = { ok: false, text: "", latencyMs: 0, error: `arguments are not a JSON object: ${c.invalidArgs.slice(0, 200)}` };
          } else {
            try {
              // Reads wait too: their output carries the name verdict against what the user said,
              // and without the transcript the agent is left to judge names itself again.
              {
                const deadline = performance.now() + TRANSCRIPT_WAIT_MS;
                while (owner.untranscribed.size && !owner.over && performance.now() < deadline) await new Promise((r) => setTimeout(r, 50));
              }
              res = await callThroughGate(owner.gate, tools.call, c.name, c.args);
            } catch (err) {
              // The connector being down must not leave the agent waiting in silence.
              res = { ok: false, text: "", latencyMs: 0, error: errorText(err) };
            }
          }
          if (owner.over) return;
          const { event, output } = toolResultEvent(c.id, res);
          emit(event);
          sendUpstream({ type: "conversation.item.create", item: { type: "function_call_output", call_id: c.id, output } });
          // The agent is asked to continue before the portal is read, so the snapshot for the
          // screen never adds to what the user waits.
          if (i === calls.length - 1) sendUpstream({ type: "response.create" });
          await pushPortalState();
        }
      };

      const startCall = async () => {
        if (call) return;
        mkdirSync(LOG_DIR, { recursive: true });
        const logFile = path.join(LOG_DIR, `${new Date().toISOString().replace(/[:.]/g, "-")}.jsonl`);
        const normalizer = new LiveNormalizer();
        const mine: Call = { logFd: openSync(logFile, "a"), over: false, normalizer, gate: new WriteGate(agentTools), untranscribed: new Set() };
        call = mine;
        emit({ type: "status", status: "connecting", logFile: path.relative(HARNESS, logFile) });
        log(`live: call started, log at ${path.relative(process.cwd(), logFile)}`);
        await pushPortalState();

        const onUpstream = (raw: WebSocket.RawData) => {
          if (mine.over) return;
          const e = JSON.parse(raw.toString());
          if (e.type !== "response.output_audio.delta") record("upstream", e);
          const out = normalizer.handle(e, performance.now());
          if (out.audio && browser.readyState === WebSocket.OPEN) browser.send(JSON.stringify(out.audio));
          for (const ev of out.events) {
            // The gate counts user turns from the same events the page shows.
            if (ev.type === "user.speech_stopped") {
              mine.gate.userTurn();
              if (ev.itemId) mine.untranscribed.add(ev.itemId);
            } else if (ev.type === "user.transcript") {
              mine.gate.heard(ev.text);
              if (ev.itemId) mine.untranscribed.delete(ev.itemId);
            }
            // The normalizer knows nothing about the catalog; the title and effect are added here.
            emit(ev.type === "tool.call" ? { ...ev, ...toolDisplay(toolByName.get(ev.name)) } : ev);
          }
          if (out.calls.length) toolQueue = toolQueue.then(() => runTools(mine, out.calls)).catch((err) => emit({ type: "error", source: "relay", message: errorText(err), fatal: false }));
        };

        try {
          const upstream = await openRealtimeSocket(apiKey, session, (ws) => ws.on("message", onUpstream));
          // The user may have hung up while the session was being opened.
          if (mine.over) return upstream.terminate();
          mine.upstream = upstream;
          upstream.on("close", (code, why) => {
            if (mine.over) return;
            emit({ type: "error", source: "elevenlabs", message: `the session was closed by ElevenLabs (${code}${why.length ? ` ${why.toString()}` : ""})`, fatal: true });
            endCall("error");
          });
          upstream.on("error", (err) => {
            if (mine.over) return;
            emit({ type: "error", source: "elevenlabs", message: err.message, fatal: true });
            endCall("error");
          });
        } catch (err) {
          if (mine.over) return;
          emit({ type: "error", source: "elevenlabs", message: errorText(err), fatal: true });
          endCall("error");
        }
      };

      browser.on("message", (raw) => {
        let msg: ClientMessage;
        try {
          msg = JSON.parse(raw.toString());
        } catch {
          return;
        }
        if (msg.type === "input_audio_buffer.append") {
          // Forwarded untouched, and not logged: it is the bulk of the traffic and says nothing.
          if (call?.upstream?.readyState !== WebSocket.OPEN || typeof msg.audio !== "string") return;
          call.upstream.send(JSON.stringify({ type: msg.type, audio: msg.audio }));
          call.normalizer.micAudio(base64Bytes(msg.audio), performance.now());
        } else if (msg.type === "start") {
          void startCall();
        } else if (msg.type === "stop") {
          endCall("ended");
        } else if (msg.type === "reset" && portalUrl) {
          resetState(portalUrl)
            .catch((err) => emit({ type: "error", source: "portal", message: errorText(err), fatal: false }))
            .then(pushPortalState);
        }
      });
      browser.on("close", () => {
        browsers.delete(browser);
        endCall("ended", "page disconnected");
      });
      browser.on("error", () => browser.terminate());

      emit({ type: "session", mode: target.mode, tools: agentTools.length, writes });
      // The portal tables are useful before the first call, and "reset" works without one.
      void pushPortalState();
    });

    const port = opts.port ?? 5173;
    await new Promise<void>((resolve, reject) => {
      server!.once("error", (err: NodeJS.ErrnoException) =>
        reject(err.code === "EADDRINUSE" ? new HarnessError("infra", `port ${port} is already in use: stop what is running there or set LIVE_PORT`) : err),
      );
      // Loopback only, for the same reason as the Origin check above.
      server!.listen(port, "127.0.0.1", resolve);
    });
    const actualPort = (server.address() as AddressInfo).port;
    return { url: `http://localhost:${actualPort}`, port: actualPort, portalUrl, stop };
  } catch (err) {
    await stop();
    throw err;
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  let live: Live | undefined;
  // Registered before the test environment starts so that it runs first on a signal. The test
  // environment has its own handler that kills the portal and the connector and exits.
  const shutdown = (sig: NodeJS.Signals) => {
    const code = sig === "SIGINT" ? 130 : 143;
    if (!live) process.exit(code);
    void live.stop().finally(() => process.exit(code));
  };
  process.once("SIGINT", shutdown);
  process.once("SIGTERM", shutdown);
  let target: LiveTarget;
  try {
    target = liveTarget(process.argv.slice(2), process.env);
    live = await startLive(target, { port: Number(process.env.LIVE_PORT ?? 5173) });
  } catch (err) {
    console.error(`live: ${errorText(err)}`);
    process.exit(1);
  }
  console.log(
    [
      "",
      `Live call console: ${live.url}`,
      "  Open it in Chrome and wear headphones (speakers make the agent hear itself).",
      // Only the host: the URL can carry the token in its path (/mcp/t/<token>).
      ...(target.mode === "prod"
        ? [`  MCP server: ${new URL(target.mcpUrl).host}`, "  Production: writes go to the real system; the agent asks for confirmation before saving."]
        : [`  Test portal: ${live.portalUrl} (demo/demo). This is the local test environment, not the real legacy system.`]),
      `  Logs: ${path.relative(process.cwd(), LOG_DIR)}/<timestamp>.jsonl, one file per call.`,
      "  Ctrl+C to stop.",
    ].join("\n"),
  );
}
