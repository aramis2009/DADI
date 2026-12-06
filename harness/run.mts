// Voice-agent harness: checks the MCP server directly, then drives Eleven Realtime with the
// same tools and checks what the agent does with them.
//
//   npm run harness                          all levels, each case once
//   npm run harness -- --level mcp           only the MCP server, no ElevenLabs credits
//   npm run harness -- --repeat 20           demo rehearsal: every run of every case must pass
//   npm run harness -- --case chemex         only cases whose id contains "chemex"
//   npm run harness -- --level voice --audio full speech path: TTS user voice -> VAD -> STT ->
//                                            agent -> spoken reply, verified with an independent STT
//   npm run harness:testenv                  the testenv cases against the local test environment
//                                            (stateful portal + the real connector), checking writes
//
// The MCP server is, in this order: the test environment (--testenv), MCP_URL (+ optional
// MCP_TOKEN), or the fixture server.
// Exit code: 0 all passed, 1 agent/latency/audio/write failures, 2 infra/contract failures.
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { checkAudio, checkState, checkTurns, checkVoice, match, type AudioTurn, type Matcher, type State, type StateExpect, type TurnExpect, type VoiceExpect } from "./lib/check.mts";
import { WriteGate, callThroughGate } from "./lib/gate.mts";
import { connectMcp, contractProblems, toolsForAgent, type McpConnection } from "./lib/mcp.mts";
import { RealtimeSession, toToolCall, withVoiceOverride, type AgentConfig, type ToolCall } from "./lib/realtime.mts";
import { pcmToWav, rms, seconds, stt, tts } from "./lib/audio.mts";
import { readState, resetState } from "./lib/state.mts";
import { percentile, pool, toFailure, type Failure } from "./lib/util.mts";
import { startFixture } from "./fixture-mcp.mts";
import { startTestEnv, type TestEnv } from "./testenv/start.mts";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const STAMP = new Date().toISOString().replace(/[:.]/g, "-");

type McpCase = {
  id: string;
  tool: string;
  args: Record<string, unknown>;
  expect: { text?: Matcher; isError?: boolean; maxLatencyMs?: number };
  expectState?: StateExpect;
};
// `expect` judges the whole conversation; `turnsExpect` has one entry per user turn (null to
// skip one), for cases where the order matters: ask first, write only after the "sí".
type VoiceCase = { id: string; turns: string[]; expect?: VoiceExpect; turnsExpect?: (TurnExpect | null)[]; expectState?: StateExpect };
export type Cases = { agent: AgentConfig; audio?: { userVoiceId?: string }; mcpCases: McpCase[]; voiceCases: VoiceCase[] };

type Run = {
  failures: Failure[];
  toolLatencies: number[];
  turnMs: number[];
  firstAudioMs?: number[];
  calls?: ToolCall[];
  reply?: string;
  // The same calls and replies, split by user turn.
  turns?: { user: string; reply: string; calls: ToolCall[] }[];
  audioTurns?: (Omit<AudioTurn, "rms"> & { wav?: string })[];
  state?: State;
};
export type CaseReport = { id: string; level: "mcp" | "voice"; runs: Run[]; passed: number };
export type Options = {
  level: "mcp" | "voice" | "all";
  repeat: number;
  concurrency: number;
  only?: string;
  minRate: number;
  quiet?: boolean;
  audio?: boolean;
  turnDetection?: "vad" | "manual";
  testenv?: boolean;
};

// Every run against the test environment resets and then reads the one shared portal, so two
// runs in parallel would wipe or count each other's orders.
export const runConcurrency = (opts: Pick<Options, "testenv" | "concurrency">) => (opts.testenv ? 1 : opts.concurrency);

// A stock ElevenLabs voice (George); any voice ID from the account works via cases.json.
const DEFAULT_USER_VOICE = "JBFqnCBsd6RMkjVDRZzb";
export type HarnessResult = { reports: CaseReport[]; setupFailures: Failure[]; skipped: string[]; exitCode: number };

// Mistakes in the case file itself. Without this a `turnsExpect` one entry short would leave
// the last turn unchecked and the case would pass.
export function caseProblems(cases: Pick<Cases, "voiceCases">): string[] {
  return cases.voiceCases.flatMap((c) =>
    c.turnsExpect && c.turnsExpect.length !== c.turns.length
      ? [`case "${c.id}" has ${c.turns.length} turn(s) but ${c.turnsExpect.length} turnsExpect entries: write one per turn, null to skip a turn`]
      : [],
  );
}

const expectedTools = (e: TurnExpect | null | undefined) => [
  ...(e?.tools ?? []).map((t) => t.name),
  ...(e?.forbidTools ?? []),
  ...(e?.confirmation && typeof e.confirmation === "object" && e.confirmation.name ? [e.confirmation.name] : []),
];

async function runMcpCase(mcp: McpConnection, c: McpCase): Promise<Run> {
  try {
    const res = await mcp.call(c.tool, c.args);
    const failures: Failure[] = [];
    const wantError = c.expect.isError ?? false;
    if (res.ok === wantError) failures.push({ kind: "agent", message: wantError ? "expected isError, tool succeeded" : `tool returned an error: ${res.error?.slice(0, 200)}` });
    if (c.expect.text !== undefined) {
      const err = match(c.expect.text, res.text, "result");
      if (err) failures.push({ kind: "agent", message: err.slice(0, 300) });
    }
    if (c.expect.maxLatencyMs !== undefined && res.latencyMs > c.expect.maxLatencyMs) {
      failures.push({ kind: "latency", message: `took ${Math.round(res.latencyMs)} ms (limit ${c.expect.maxLatencyMs} ms)` });
    }
    return { failures, toolLatencies: [res.latencyMs], turnMs: [] };
  } catch (err) {
    return { failures: [toFailure(err)], toolLatencies: [], turnMs: [] };
  }
}

async function runVoiceCase(apiKey: string, cases: Cases, mcp: McpConnection, c: VoiceCase, runIdx: number, opts: Options): Promise<Run> {
  let session: RealtimeSession | undefined;
  const calls: ToolCall[] = [];
  const turnMs: number[] = [];
  const firstAudioMs: number[] = [];
  const audioTurns: AudioTurn[] = [];
  const wavs: string[] = [];
  const turns: NonNullable<Run["turns"]> = [];
  let reply = "";
  // One gate per run, like one per call in the live console: a pending confirmation must not
  // leak into another conversation.
  const gate = new WriteGate(mcp.tools);
  // Calls are recorded here, as they happen, and not taken from the finished turn: a turn that
  // aborts (tool loop, timeout) must still show in the report which tools the agent had called.
  const exec = async (name: string, args: Record<string, unknown>) => {
    const res = await callThroughGate(gate, mcp.call, name, args);
    const call = toToolCall(name, args, res);
    calls.push(call);
    turns.at(-1)?.calls.push(call);
    return res;
  };
  try {
    // A fresh session per run: a run must never see another run's conversation.
    session = await RealtimeSession.open(apiKey, cases.agent, toolsForAgent(mcp.tools), { audio: !!opts.audio, turnDetection: opts.turnDetection });
    for (const [i, text] of c.turns.entries()) {
      turns.push({ user: text, reply: "", calls: [] });
      // In audio mode this is what the user meant to say, not what the STT heard. The gate only
      // uses it for the "¿quisiste decir…?" hint, and a mishearing is reported by checkAudio.
      gate.userTurn(text);
      if (!opts.audio) {
        const t = await session.userTurn(text, exec);
        turnMs.push(t.turnMs);
        reply = turns[i].reply = t.reply;
        continue;
      }
      const userPcm = await tts(apiKey, text, cases.audio?.userVoiceId ?? DEFAULT_USER_VOICE, path.join(HERE, ".cache", "tts"));
      const t = await session.userAudioTurn(userPcm, exec);
      turnMs.push(t.turnMs);
      reply = turns[i].reply = t.reply;
      const audio = t.replyAudio ?? Buffer.alloc(0);
      const level = rms(audio);
      // Independent STT on the agent's real audio: proves the voice says what the transcript claims.
      const voiceHeard = seconds(audio) >= 0.3 && level >= 0.005 ? await stt(apiKey, audio) : "";
      if (t.firstAudioMs !== undefined) firstAudioMs.push(t.firstAudioMs);
      audioTurns.push({ said: text, heard: t.heard ?? "", transcript: t.reply, voiceHeard, audioSeconds: seconds(audio), rms: level, firstAudioMs: t.firstAudioMs });
      // Saved so a human can listen to exactly what failed (or passed) on stage conditions.
      const dir = path.join(HERE, "reports", "audio", STAMP);
      await mkdir(dir, { recursive: true });
      const wav = path.join(dir, `${c.id}-r${runIdx + 1}-t${i + 1}.wav`);
      await writeFile(wav, pcmToWav(audio));
      wavs.push(path.relative(process.cwd(), wav));
    }
    const expect = c.expect ?? {};
    const failures = [...checkVoice(expect, calls, reply, opts.audio ? [] : turnMs), ...checkTurns(c.turnsExpect ?? [], turns), ...(opts.audio ? checkAudio(expect, audioTurns) : [])];
    return { failures, toolLatencies: toolLatencies(calls), turnMs, firstAudioMs, calls, reply, turns, audioTurns: withWavs(audioTurns, wavs) };
  } catch (err) {
    return { failures: [toFailure(err)], toolLatencies: toolLatencies(calls), turnMs, firstAudioMs, calls, reply, turns, audioTurns: withWavs(audioTurns, wavs) };
  } finally {
    session?.close();
  }
}

// A call the gate held back never reached the server; its 0 ms would flatter the percentiles.
const toolLatencies = (calls: ToolCall[]) => calls.filter((x) => x.status !== "needs_confirmation").map((x) => x.latencyMs);

// rms is only needed for the check, not for the report.
const withWavs = (turns: AudioTurn[], wavs: string[]) =>
  turns.map((t, i) => ({ said: t.said, heard: t.heard, transcript: t.transcript, voiceHeard: t.voiceHeard, audioSeconds: t.audioSeconds, firstAudioMs: t.firstAudioMs, wav: wavs[i] }));

// One run against the test environment: a clean portal before, and afterwards the portal's own
// records decide whether the write happened, not the agent's words or the tool's response.
async function withState(portalUrl: string | undefined, expectState: StateExpect | undefined, run: () => Promise<Run>): Promise<Run> {
  if (!portalUrl) return run();
  try {
    await resetState(portalUrl);
  } catch (err) {
    return { failures: [toFailure(err)], toolLatencies: [], turnMs: [] };
  }
  const r = await run();
  // After an infra failure the run did not finish, so the state would only add a misleading
  // "expected 1 row, found 0" on top of the real cause.
  if (!expectState || r.failures.some((f) => f.kind === "infra")) return r;
  try {
    r.state = await readState(portalUrl, Object.keys(expectState));
    r.failures.push(...checkState(expectState, r.state));
  } catch (err) {
    r.failures.push(toFailure(err));
  }
  return r;
}

export async function runHarness(cases: Cases, opts: Options): Promise<HarnessResult> {
  const log = opts.quiet ? () => {} : console.log;
  const setupFailures: Failure[] = [];
  const skipped: string[] = [];
  const reports: CaseReport[] = [];
  const sel = <T extends { id: string }>(xs: T[]) => xs.filter((x) => !opts.only || x.id.includes(opts.only));
  const mcpCases = opts.level === "voice" ? [] : sel(cases.mcpCases);
  let voiceCases = opts.level === "mcp" ? [] : sel(cases.voiceCases);

  const apiKey = process.env.ELEVENLABS_API_KEY;
  if (voiceCases.length && !apiKey) {
    const msg = "ELEVENLABS_API_KEY is not set";
    if (opts.level === "voice") setupFailures.push({ kind: "infra", message: msg });
    else skipped.push(`voice cases skipped: ${msg}`);
    voiceCases = [];
  }

  for (const p of caseProblems({ voiceCases })) setupFailures.push({ kind: "contract", message: p });

  // Only the test environment has a portal the harness can reset and read back.
  if (!opts.testenv) {
    for (const c of [...mcpCases, ...voiceCases]) {
      if (c.expectState) setupFailures.push({ kind: "infra", message: `case "${c.id}" declares expectState, which needs the test environment: run with --testenv` });
    }
  }

  const concurrency = runConcurrency(opts);
  let fixture: Awaited<ReturnType<typeof startFixture>> | undefined;
  let testenv: TestEnv | undefined;
  let mcp: McpConnection | undefined;
  try {
    let mcpUrl = process.env.MCP_URL;
    let mcpToken = process.env.MCP_TOKEN;
    if (opts.testenv) {
      testenv = await startTestEnv({ log });
      ({ mcpUrl, mcpToken } = testenv);
      log(`Test environment: connector at ${mcpUrl}, portal at ${testenv.portalUrl} (reset before every run, one run at a time)`);
    } else if (!mcpUrl) {
      fixture = await startFixture();
      mcpUrl = fixture.url;
      log(`MCP_URL not set: using the fixture MCP server (fake data) at ${mcpUrl}`);
    }
    const portalUrl = testenv?.portalUrl;

    mcp = await connectMcp(mcpUrl, mcpToken);
    log(`MCP server: ${mcp.tools.map((t) => t.name).join(", ")}`);
    const required = [
      ...mcpCases.map((c) => c.tool),
      // A forbidden tool the server does not have would make the case pass for the wrong reason.
      ...voiceCases.flatMap((c) => [c.expect, ...(c.turnsExpect ?? [])].flatMap(expectedTools)),
      ...(cases.agent.tools ?? []),
    ];
    for (const p of contractProblems(mcp.tools, [...new Set(required)])) setupFailures.push({ kind: "contract", message: p });

    for (const c of mcpCases) {
      const runs = await pool(Array.from({ length: opts.repeat }), concurrency, () => withState(portalUrl, c.expectState, () => runMcpCase(mcp!, c)));
      reports.push({ id: c.id, level: "mcp", runs, passed: runs.filter((r) => !r.failures.length).length });
    }
    for (const c of voiceCases) {
      log(`voice${opts.audio ? " (audio)" : ""} ${c.id} x${opts.repeat}…`);
      const runs = await pool(
        Array.from({ length: opts.repeat }, (_, i) => i),
        concurrency,
        (i) => withState(portalUrl, c.expectState, () => runVoiceCase(apiKey!, cases, mcp!, c, i, opts)),
      );
      reports.push({ id: c.id, level: "voice", runs, passed: runs.filter((r) => !r.failures.length).length });
    }
  } catch (err) {
    setupFailures.push(toFailure(err));
  } finally {
    await mcp?.close().catch(() => {});
    await fixture?.close();
    await testenv?.stop();
  }

  const all = [...setupFailures, ...reports.flatMap((r) => r.runs.flatMap((x) => x.failures))];
  const failedCases = reports.filter((r) => r.passed / r.runs.length < opts.minRate);
  const exitCode = all.some((f) => f.kind === "infra" || f.kind === "contract") ? 2 : failedCases.length ? 1 : 0;
  return { reports, setupFailures, skipped, exitCode };
}

const ms = (v: number | null) => (v === null ? "   -  " : v >= 1000 ? `${(v / 1000).toFixed(1)}s`.padStart(6) : `${Math.round(v)}ms`.padStart(6));

export function printReport(result: HarnessResult, opts: Options) {
  console.log("");
  for (const s of result.skipped) console.log(`- ${s}`);
  for (const f of result.setupFailures) console.log(`✗ [${f.kind}] ${f.message}`);
  for (const r of result.reports) {
    const ok = r.passed / r.runs.length >= opts.minRate;
    const tools = r.runs.flatMap((x) => x.toolLatencies);
    const turns = r.runs.flatMap((x) => x.turnMs);
    const firstAudio = r.runs.flatMap((x) => x.firstAudioMs ?? []);
    console.log(
      `${ok ? "✓" : "✗"} ${r.level.padEnd(5)} ${r.id.padEnd(30)} ${`${r.passed}/${r.runs.length}`.padStart(5)}` +
        `   tool p50 ${ms(percentile(tools, 50))} p95 ${ms(percentile(tools, 95))}` +
        (r.level === "voice" && opts.audio
          ? `   1st audio p50 ${ms(percentile(firstAudio, 50))} p95 ${ms(percentile(firstAudio, 95))}`
          : r.level === "voice"
            ? `   turn p50 ${ms(percentile(turns, 50))} p95 ${ms(percentile(turns, 95))}`
            : ""),
    );
    // Group identical failures so 20 repeats of one bug read as one line with a count.
    const buckets = new Map<string, number>();
    for (const f of r.runs.flatMap((x) => x.failures)) buckets.set(`[${f.kind}] ${f.message}`, (buckets.get(`[${f.kind}] ${f.message}`) ?? 0) + 1);
    for (const [msg, n] of buckets) console.log(`      ${n}x ${msg}`);
  }
  const passed = result.reports.filter((r) => r.passed / r.runs.length >= opts.minRate).length;
  const verdict = result.exitCode === 0 ? "PASS" : result.exitCode === 2 ? "FAIL (infra/contract: fix the environment first)" : "FAIL (agent/latency/audio/write)";
  console.log(`\n${passed}/${result.reports.length} cases passed · ${verdict}`);
}

function parseArgs(argv: string[]): Options & { cases: string } {
  const get = (flag: string) => {
    const i = argv.indexOf(flag);
    return i === -1 ? undefined : argv[i + 1];
  };
  const level = (get("--level") ?? "all") as Options["level"];
  if (!["mcp", "voice", "all"].includes(level)) throw new Error(`--level must be mcp, voice or all`);
  const testenv = argv.includes("--testenv");
  return {
    level,
    repeat: Math.max(1, Number(get("--repeat") ?? 1)),
    concurrency: runConcurrency({ testenv, concurrency: Math.max(1, Number(get("--concurrency") ?? 3)) }),
    only: get("--case"),
    // Default 1.0: a demo case that passes 19/20 still fails on stage one time in twenty.
    minRate: Number(get("--min-rate") ?? 1),
    audio: argv.includes("--audio"),
    turnDetection: argv.includes("--manual-turns") ? "manual" : "vad",
    testenv,
    // The coffee cases only make sense against the fixture, so --testenv picks its own file.
    cases: get("--cases") ?? path.join(HERE, testenv ? "cases.testenv.json" : "cases.json"),
  };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const opts = parseArgs(process.argv.slice(2));
  const loaded = JSON.parse(await readFile(opts.cases, "utf8")) as Cases;
  const cases = { ...loaded, agent: withVoiceOverride(loaded.agent, process.env) };
  const result = await runHarness(cases, opts);
  printReport(result, opts);
  const dir = path.join(HERE, "reports");
  await mkdir(dir, { recursive: true });
  const file = path.join(dir, `${STAMP}.json`);
  await writeFile(file, JSON.stringify({ options: opts, ...result }, null, 2));
  console.log(`Report: ${path.relative(process.cwd(), file)}`);
  process.exit(result.exitCode);
}
