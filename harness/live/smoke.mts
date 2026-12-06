// Plays the role of the browser against the real relay, the real ElevenLabs API and the test
// environment, because the page itself needs a microphone nobody has in CI or in a terminal.
//
//   npm run live:smoke                  asks for an order, hears the confirmation question, says
//                                       "sí", and checks the order was written exactly once
//   npm run live:smoke -- --barge-in    also talks over the agent and checks playback is cut
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import WebSocket from "ws";
import { seconds, silence, tts } from "../lib/audio.mts";
import type { AudioMessage, WireEvent } from "./events.mts";
import { startLive } from "./server.mts";
import { liveTarget } from "./target.mts";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const HARNESS = path.join(HERE, "..");
const CHUNK_BYTES = 4_800; // 100 ms of 24 kHz PCM16, what the page sends
const CHUNK_MS = 100;
const SAY = "Crea un pedido de 3 tornillos para ACME";
const SAY_YES = "Sí";
// The agent may ask "¿quisiste decir ACME LTDA?" before it tries the write, and only then get
// the confirmation question from the gate. That is one extra "sí", not a failure; more is.
const MAX_YES = 2;
const SAY_LONG = "¿Qué clientes tenemos?";
const SAY_OVER = "Espera, espera un momento por favor";

const apiKey = process.env.ELEVENLABS_API_KEY;
if (!apiKey) {
  console.error("live:smoke needs ELEVENLABS_API_KEY in .env.local");
  process.exit(2);
}
const bargeIn = process.argv.includes("--barge-in");
const cases = JSON.parse(await readFile(path.join(HARNESS, "cases.testenv.json"), "utf8")) as { audio?: { userVoiceId?: string } };
const voice = cases.audio?.userVoiceId ?? "JBFqnCBsd6RMkjVDRZzb";
const speech = (text: string) => tts(apiKey, text, voice, path.join(HARNESS, ".cache", "tts"));

// Port 0: the smoke test must not fight a console the user left open on 5173.
const live = await startLive(liveTarget([], {}), { port: process.env.LIVE_SMOKE_PORT ? Number(process.env.LIVE_SMOKE_PORT) : 0, log: () => {} });
const events: WireEvent[] = [];
const receivedAt = new Map<number, number>();
const audio = new Map<string, { bytes: number; firstAt: number; lastAt: number }>();
// Which reply was coming out of the speakers when each event arrived.
const audibleAt = new Map<number, string | undefined>();
let lastAudioResponse: string | undefined;
let wake: (() => void) | null = null;
const ws = new WebSocket(`${live.url.replace("http", "ws")}/call`);
ws.on("message", (raw) => {
  const m = JSON.parse(raw.toString()) as WireEvent | AudioMessage;
  const now = performance.now();
  if (m.type === "audio") {
    const a = audio.get(m.responseId) ?? { bytes: 0, firstAt: now, lastAt: now };
    a.bytes += Buffer.from(m.audio, "base64").length;
    a.lastAt = now;
    audio.set(m.responseId, a);
    lastAudioResponse = m.responseId;
  } else {
    events.push(m);
    receivedAt.set(m.seq, now);
    audibleAt.set(m.seq, lastAudioResponse);
  }
  wake?.();
});

type Of<T extends WireEvent["type"]> = Extract<WireEvent, { type: T }>;
const all = <T extends WireEvent["type"]>(type: T, from = 0) => events.slice(from).filter((e): e is Of<T> => e.type === type);

async function until<T>(what: string, read: () => T | undefined | false, ms: number): Promise<T> {
  const deadline = Date.now() + ms;
  for (;;) {
    const v = read();
    if (v) return v;
    const fatal = events.find((e) => e.type === "error" && e.fatal);
    if (fatal) throw new Error(`waiting for ${what}: ${JSON.stringify(fatal)}`);
    const left = deadline - Date.now();
    if (left <= 0) throw new Error(`waiting for ${what}: timed out after ${ms} ms. Events seen: ${events.map((e) => e.type).join(", ")}`);
    await new Promise<void>((resolve) => {
      const t = setTimeout(resolve, Math.min(left, 250));
      wake = () => {
        clearTimeout(t);
        resolve();
      };
    });
  }
}

// The "microphone": it never stops, it only goes quiet. Speech is queued and sent at real-time
// pace, because sending it at once would hide the VAD wait a real caller goes through.
let queue = Buffer.alloc(0);
let micOn = true;
let speechEndedAt = 0;
const say = (pcm: Buffer) => {
  queue = Buffer.concat([queue, pcm]);
};
const mic = (async () => {
  const start = performance.now();
  for (let n = 0; micOn; n++) {
    const chunk = queue.length ? queue.subarray(0, CHUNK_BYTES) : silence(CHUNK_MS / 1000);
    if (queue.length) {
      queue = queue.subarray(chunk.length);
      speechEndedAt = performance.now();
    }
    if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "input_audio_buffer.append", audio: chunk.toString("base64") }));
    const wait = start + (n + 1) * CHUNK_MS - performance.now();
    if (wait > 0) await new Promise((r) => setTimeout(r, wait));
  }
})();

const lines: string[] = [];
const ok = (label: string, detail: string) => lines.push(`✓ ${label.padEnd(17)} ${detail}`);
const short = (s: string, n = 90) => (s.length > n ? `${s.slice(0, n)}…` : s);
let failure: unknown;

try {
  await new Promise<void>((resolve, reject) => {
    ws.once("open", () => resolve());
    ws.once("error", reject);
  });
  ws.send(JSON.stringify({ type: "reset" }));
  // seq 1 is the session event and seq 2 the snapshot sent on connect: neither is the reset.
  await until("the reset portal state", () => all("portal.state").find((e) => e.pedidos.length === 0 && e.seq > 2), 5_000);
  // Synthesized before the call opens, so a slow TTS is not billed as an idle Realtime session.
  await Promise.all([speech(SAY), speech(SAY_YES)]);
  ws.send(JSON.stringify({ type: "start" }));
  const connecting = await until("status connecting", () => all("status").find((e) => e.status === "connecting"), 5_000);
  await until("status ready", () => all("status").find((e) => e.status === "ready"), 30_000);
  const turnStart = events.length;

  // One user turn, start to end: the sentence goes out at microphone pace, and the turn is over
  // when the agent has nothing left to do and its last audio has played out. Speaking earlier
  // would be a barge-in, which a caller who waits for the question does not do.
  const turn = async (text: string) => {
    const from = events.length;
    const speechPcm = await speech(text);
    say(speechPcm);
    const stopped = await until(`the VAD to end the turn "${text}"`, () => all("user.speech_stopped", from)[0], 20_000 + seconds(speechPcm) * 1000);
    await until(`the agent to answer "${text}"`, () => all("status", events.indexOf(stopped)).find((e) => e.status === "ready"), 90_000);
    const spoken = all("agent.transcript", from).filter((e) => e.final);
    // Replies arrive faster than real time and play one after another, like on the page.
    let playedOut = 0;
    for (const id of new Set(spoken.map((e) => e.responseId))) {
      const a = audio.get(id);
      if (a) playedOut = Math.max(playedOut, a.firstAt) + a.bytes / 48;
    }
    await new Promise((r) => setTimeout(r, Math.max(0, playedOut - performance.now()) + 400));
    return { from, said: spoken.map((e) => e.text).join(" "), speechEndedAt };
  };
  const writes = (from: number) => {
    const ids = new Set(all("tool.call", from).filter((e) => e.name === "crear_pedido").map((e) => e.id));
    const results = all("tool.result", from).filter((e) => ids.has(e.id));
    return { held: results.filter((e) => e.status === "needs_confirmation"), ran: results.filter((e) => e.status !== "needs_confirmation") };
  };

  const asked = await turn(SAY);
  const heard = all("user.transcript", turnStart)[0];
  assert.ok(heard, "no user.transcript");
  assert.match(heard.text, /pedido/i, `STT heard something else: "${heard.text}"`);
  ok("user.transcript", `"${heard.text}" (STT done ${heard.sinceSpeechEndMs} ms after speech end)`);
  assert.equal(writes(turnStart).ran.length, 0, `the write ran in the turn that asked for it, with no confirmation: ${writes(turnStart).ran[0]?.output}`);
  ok("turn 1", `no write; the agent said "${short(asked.said)}"`);

  let yes = 0;
  let last = asked;
  while (!writes(turnStart).ran.length && yes < MAX_YES) {
    yes++;
    last = await turn(SAY_YES);
    const heardYes = all("user.transcript", last.from)[0];
    ok(`"${SAY_YES}" ${yes}`, `STT heard "${heardYes?.text ?? "(no transcript)"}"; the agent said "${short(last.said)}"`);
  }

  const { held, ran } = writes(turnStart);
  assert.ok(held.length, "the gate never answered needs_confirmation: the write was not held");
  assert.equal(ran.length, 1, `expected exactly one executed crear_pedido after ${yes} "${SAY_YES}", got ${ran.length}`);
  const res = ran[0];
  assert.ok(events.indexOf(held[0]) < events.indexOf(res), "the write ran before the confirmation was asked");
  const heldState = all("portal.state", events.indexOf(held[0]))[0];
  assert.equal(heldState?.pedidos.length, 0, "the portal already had an order while the write was waiting for confirmation");
  assert.equal(JSON.parse(held[0].output).status, "needs_confirmation");
  ok("needs_confirmation", `held, portal still empty: ${short(held[0].output, 150)}`);

  const call = all("tool.call", turnStart).find((e) => e.id === res.id);
  assert.ok(call, "no tool.call for the executed write");
  assert.equal(call.args.cliente_id, "1");
  ok("tool.call", `${call.name} ${JSON.stringify(call.args)} after ${yes} "${SAY_YES}"`);

  assert.equal(res.ok, true, `tool.result not ok: ${res.output}`);
  assert.equal(res.status, "confirmed");
  assert.equal(res.bytes, Buffer.byteLength(res.output));
  ok("tool.result", `${res.status}, ${res.latencyMs} ms, ${res.bytes} bytes: ${short(JSON.stringify(res.output))}`);

  const state = all("portal.state", events.indexOf(res)).at(-1);
  assert.ok(state, "no portal.state after the tool result");
  assert.equal(state.pedidos.length, 1, `expected 1 pedido, portal has ${state.pedidos.length}`);
  ok("portal.state", `1 pedido ${JSON.stringify(state.pedidos[0])}, ${state.clientes.length} clientes`);

  assert.ok(last.said.length > 0, "the agent's final transcript is empty");
  assert.doesNotMatch(last.said, /\[/, "expressive tags were not stripped");
  ok("agent.transcript", `"${short(last.said)}"`);

  const latency = all("latency", turnStart)[0];
  assert.ok(latency, "no latency event");
  assert.ok(latency.ms > 0 && latency.ms < 30_000, `implausible latency ${latency.ms}`);
  // The relay times from where the VAD placed the end of speech. This script knows when the
  // sentence really ended, so printing both shows how far the relay's number can be trusted.
  const firstAudio = audio.get(latency.responseId);
  const felt = firstAudio ? `, ${Math.round(firstAudio.firstAt - asked.speechEndedAt)} ms from the real end of the audio` : "";
  ok("latency", `${latency.ms} ms from the end of speech (where the VAD placed it) to the first agent audio${felt}`);

  const audioBytes = [...audio.values()].reduce((n, a) => n + a.bytes, 0);
  assert.ok(audioBytes > 4_800, `almost no agent audio: ${audioBytes} bytes`);
  ok("agent audio", `${audioBytes} bytes (${(audioBytes / 48_000).toFixed(1)} s)`);

  const statuses = all("status").map((e) => e.status);
  for (const s of ["connecting", "ready", "listening", "thinking", "speaking"] as const) assert.ok(statuses.includes(s), `status "${s}" never seen: ${statuses.join(" → ")}`);
  ok("status", statuses.join(" → "));

  if (bargeIn) {
    const from = events.length;
    const over = await speech(SAY_OVER);
    say(await speech(SAY_LONG));
    // Listing three customers is a long enough reply to be talked over.
    await until("the agent to start speaking", () => all("status", from).find((e) => e.status === "speaking"), 45_000);
    await new Promise((r) => setTimeout(r, 400));
    say(over);
    const cut = await until("user.speech_started with bargeIn", () => all("user.speech_started", from).find((e) => e.bargeIn), 15_000);
    const cutId = audibleAt.get(cut.seq);
    assert.ok(cutId, "nothing was playing when the barge-in arrived");
    const heardOver = await until("the transcript of the interruption", () => all("user.transcript", events.indexOf(cut))[0], 30_000);
    const answer = await until("the agent to answer the interruption", () => all("agent.transcript", events.indexOf(heardOver)).find((e) => e.final && e.responseId !== cutId), 60_000);
    // The page stops playback on the barge-in event; audio of the cut reply arriving after it
    // would start the agent talking again over the user.
    assert.ok(audio.get(cutId)!.lastAt <= receivedAt.get(cut.seq)!, "audio of the interrupted reply kept arriving after the barge-in");
    const cutText = all("agent.transcript", from).find((e) => e.final && e.responseId === cutId);
    assert.ok(cutText?.interrupted, "the reply that was talked over is not marked as interrupted");
    ok("barge-in", `cut "${short(cutText.text || "(nothing said yet)", 40)}"; heard "${heardOver.text}"; the agent then said "${short(answer.text, 40)}"`);
  }

  ws.send(JSON.stringify({ type: "stop" }));
  await until("status ended", () => all("status").find((e) => e.status === "ended"), 5_000);
  ok("stop", "status ended");
  lines.push(`log: ${connecting.logFile}`);
} catch (err) {
  failure = err;
} finally {
  micOn = false;
  await mic;
  ws.terminate();
  await live.stop();
}

console.log(lines.join("\n"));
if (failure) {
  console.error(`✗ ${failure instanceof Error ? failure.message : String(failure)}`);
  console.error("live:smoke FAIL");
  process.exit(1);
}
console.log("live:smoke PASS");
