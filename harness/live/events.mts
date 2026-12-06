// The normalized event stream of the live console: the one contract between the relay
// (server.mts), the page (app.js), the smoke test and the JSONL log. The page never sees raw
// Eleven Realtime events, so a protocol change upstream is absorbed here and nowhere else.
import { stripTags } from "../lib/audio.mts";
import { isWriteTool, type GateStatus, type McpTool, type ToolResult } from "../lib/mcp.mts";
import { functionCallItems, parseToolArgs, toolOutputForAgent, type RtEvent } from "../lib/realtime.mts";

// ready = in a call and idle, waiting for the user; listening = the user is speaking.
export type LiveStatus = "connecting" | "ready" | "listening" | "thinking" | "speaking" | "ended" | "error";
export type Row = Record<string, unknown>;
// Tells the page which Spanish explanation to show; `message` carries the technical detail.
export type ErrorSource = "elevenlabs" | "tool" | "portal" | "relay";
export type ToolEffect = "read" | "write";

export type LiveEvent =
  // First event of every page connection. In "prod" the relay has no portal to read or reset,
  // so the page must not offer a reset nor wait for a `portal.state` to prove a write.
  | { type: "session"; mode: "testenv" | "prod"; tools: number; writes: number }
  // `logFile` comes with "connecting": where this call is being recorded.
  | { type: "status"; status: LiveStatus; detail?: string; logFile?: string }
  // `bargeIn`: the user started talking over the agent, so playback must stop right now.
  | { type: "user.speech_started"; itemId?: string; bargeIn: boolean }
  | { type: "user.speech_stopped"; itemId?: string }
  | { type: "user.transcript"; itemId?: string; text: string; sinceSpeechEndMs: number | null }
  // `text` is always the whole reply so far, never a fragment: a page that joined late or
  // dropped a message still shows the right text.
  | { type: "agent.transcript"; responseId: string; itemId: string; text: string; final: boolean; interrupted?: boolean }
  // `title` and `effect` are added by the relay from the MCP tool definition, so the page can
  // describe any catalog tool in plain language without knowing its name. `effect` is "write"
  // for the tools the confirmation gate holds back, "read" for `readOnlyHint: true`, and absent
  // when the tool declares neither (or is not in the catalog at all).
  | { type: "tool.call"; id: string; name: string; args: Record<string, unknown>; title?: string; effect?: ToolEffect }
  // `output` is byte for byte what the agent received as the function result. `status` comes
  // from the confirmation gate: "needs_confirmation" means the write did NOT run and the agent
  // was told to ask the user; "confirmed" means it ran after the user answered.
  | { type: "tool.result"; id: string; ok: boolean; latencyMs: number; output: string; bytes: number; status?: GateStatus }
  | { type: "portal.state"; pedidos: Row[]; clientes: Row[] }
  // From the moment the user stopped talking to the first byte of agent audio: what a caller
  // waits in silence, the VAD's hesitation included.
  | { type: "latency"; ms: number; responseId: string }
  | { type: "error"; source: ErrorSource; message: string; fatal: boolean };

// What goes over the wire and into the log: `seq` exposes a dropped message, `t` is
// milliseconds since the page connected.
export type WireEvent = LiveEvent & { seq: number; t: number };
// Agent audio travels next to the event stream, not in it: it is never logged.
export type AudioMessage = { type: "audio"; responseId: string; audio: string };
export type ClientMessage = { type: "start" } | { type: "stop" } | { type: "reset" } | { type: "input_audio_buffer.append"; audio: string };

export type PendingCall = { id: string; name: string; args: Record<string, unknown>; invalidArgs?: string };
export type Normalized = { events: LiveEvent[]; calls: PendingCall[]; audio?: AudioMessage };

// A spoken turn that needs more tool rounds than this is a loop, and every round costs credits.
export const MAX_TOOL_ROUNDS = 8;
const PCM_BYTES_PER_MS = 48; // 24 kHz, 16-bit, mono

export const base64Bytes = (b64: string) => Math.floor((b64.length * 3) / 4) - (b64.endsWith("==") ? 2 : b64.endsWith("=") ? 1 : 0);

// Eleven Realtime announces the end of the user's speech only once the VAD is sure, in the same
// burst as the first agent audio, so the arrival time of that event says nothing about the wait.
// What it does carry is `audio_end_ms`, a position in the audio the relay sent. This maps that
// position back to the wall-clock time at which the relay forwarded that instant of audio.
export class AudioClock {
  private marks: { ms: number; at: number }[] = [];
  private totalMs = 0;

  add(bytes: number, now: number) {
    this.totalMs += bytes / PCM_BYTES_PER_MS;
    this.marks.push({ ms: this.totalMs, at: now });
    // About five minutes of 100 ms chunks is far more than any turn needs.
    if (this.marks.length > 3_000) this.marks.splice(0, 1_000);
  }

  wallAt(audioMs: unknown): number | null {
    if (typeof audioMs !== "number" || !this.marks.length || audioMs > this.totalMs) return null;
    for (let i = this.marks.length - 1; i >= 0; i--) {
      if (i > 0 && this.marks[i - 1].ms >= audioMs) continue;
      // A chunk is sent when its last sample was captured, so earlier samples are that much older.
      return this.marks[i].at - (this.marks[i].ms - audioMs);
    }
    return null;
  }
}

// A tag can arrive split across deltas ("[hap" + "py]"); the open half is hidden until it closes
// so the bubble never flashes a tag the agent does not say.
const visible = (raw: string) => stripTags(raw.replace(/\[[^\]]*$/, ""));

// What the page needs to word a tool call for a non-technical reader. Same write test as the
// gate, so a line that says "Guardando…" is exactly a call the gate treats as a write.
export function toolDisplay(tool: McpTool | undefined): { title?: string; effect?: ToolEffect } {
  if (!tool) return {};
  const title = (tool.annotations?.title ?? tool.title)?.trim();
  const effect: ToolEffect | undefined = isWriteTool(tool) ? "write" : tool.annotations?.readOnlyHint === true ? "read" : undefined;
  return { ...(title ? { title } : {}), ...(effect ? { effect } : {}) };
}

export function toolResultEvent(id: string, res: ToolResult): { event: LiveEvent; output: string } {
  const output = toolOutputForAgent(res);
  const status = res.status ? { status: res.status } : {};
  return { event: { type: "tool.result", id, ok: res.ok, latencyMs: Math.round(res.latencyMs), output, bytes: Buffer.byteLength(output, "utf8"), ...status }, output };
}

// Turns raw Eleven Realtime events into normalized ones. It does no I/O and takes the clock as
// an argument, so the selftest can replay a call without a network or a microphone.
export class LiveNormalizer {
  status: LiveStatus = "connecting";
  private speechStoppedAt: number | null = null;
  private stoppedAtByItem = new Map<string, number>();
  private awaitingFirstAudio = false;
  private audibleResponse: string | null = null;
  // When the page will finish playing what it has been sent. Short replies arrive faster than
  // real time, so the agent can still be audible after its response is done.
  private playbackUntil = 0;
  private muted = new Set<string>();
  private rawTranscript = new Map<string, { responseId: string; raw: string; shown: string }>();
  private closedTranscripts = new Set<string>();
  private toolRounds = 0;
  private userSpeaking = false;
  private mic = new AudioClock();

  // Called for every microphone chunk forwarded upstream.
  micAudio(bytes: number, now: number) {
    this.mic.add(bytes, now);
  }

  handle(e: RtEvent, now: number): Normalized {
    const out: Normalized = { events: [], calls: [] };
    const setStatus = (status: LiveStatus) => {
      if (status === this.status) return;
      this.status = status;
      out.events.push({ type: "status", status });
    };
    // A reply the user talked over can still finish upstream (short replies are generated in
    // one burst). While the user holds the floor the screen keeps saying so.
    const setAgentStatus = (status: LiveStatus) => {
      if (!this.userSpeaking) setStatus(status);
    };

    switch (e.type) {
      case "session.created":
        setStatus("ready");
        break;

      case "input_audio_buffer.speech_started": {
        const bargeIn = this.audibleResponse !== null || now < this.playbackUntil;
        // Not muted here: a breath or the tail of the caller's last word also starts "speech", and
        // muting on it cut short replies like "Un momento". The page decides once the speech has
        // lasted long enough to be a real interruption, and drops that reply's audio itself.
        this.playbackUntil = 0;
        this.userSpeaking = true;
        out.events.push({ type: "user.speech_started", itemId: e.item_id, bargeIn });
        setStatus("listening");
        break;
      }

      case "input_audio_buffer.speech_stopped": {
        const stoppedAt = this.mic.wallAt(e.audio_end_ms) ?? now;
        this.speechStoppedAt = stoppedAt;
        this.awaitingFirstAudio = true;
        this.userSpeaking = false;
        this.toolRounds = 0;
        if (e.item_id) this.stoppedAtByItem.set(e.item_id, stoppedAt);
        out.events.push({ type: "user.speech_stopped", itemId: e.item_id });
        setStatus("thinking");
        break;
      }

      case "input_audio_buffer.committed":
        if (e.item_id && !this.stoppedAtByItem.has(e.item_id)) this.stoppedAtByItem.set(e.item_id, this.speechStoppedAt ?? now);
        break;

      case "conversation.item.input_audio_transcription.completed": {
        // The STT runs beside the model, so this often arrives after the agent started answering.
        const stoppedAt = this.stoppedAtByItem.get(e.item_id);
        out.events.push({
          type: "user.transcript",
          itemId: e.item_id,
          text: String(e.transcript ?? "").trim(),
          sinceSpeechEndMs: stoppedAt === undefined ? null : Math.round(now - stoppedAt),
        });
        break;
      }

      case "response.output_audio.delta": {
        if (this.muted.has(e.response_id)) break;
        if (this.awaitingFirstAudio && this.speechStoppedAt !== null) {
          this.awaitingFirstAudio = false;
          out.events.push({ type: "latency", ms: Math.round(now - this.speechStoppedAt), responseId: e.response_id });
        }
        this.audibleResponse = e.response_id;
        this.playbackUntil = Math.max(now, this.playbackUntil) + base64Bytes(e.delta) / PCM_BYTES_PER_MS;
        setAgentStatus("speaking");
        out.audio = { type: "audio", responseId: e.response_id, audio: e.delta };
        break;
      }

      case "response.output_audio_transcript.delta": {
        const entry = this.rawTranscript.get(e.item_id) ?? { responseId: e.response_id, raw: "", shown: "" };
        this.rawTranscript.set(e.item_id, entry);
        entry.raw += e.delta ?? "";
        const text = visible(entry.raw);
        if (text !== entry.shown) {
          entry.shown = text;
          out.events.push({ type: "agent.transcript", responseId: e.response_id, itemId: e.item_id, text, final: false });
        }
        break;
      }

      case "response.output_audio_transcript.done": {
        const entry = this.rawTranscript.get(e.item_id);
        this.rawTranscript.delete(e.item_id);
        this.closedTranscripts.add(e.item_id);
        const cut = this.muted.has(e.response_id);
        out.events.push({ type: "agent.transcript", responseId: e.response_id, itemId: e.item_id, text: stripTags(e.transcript ?? entry?.raw ?? ""), final: true, ...(cut ? { interrupted: true } : {}) });
        break;
      }

      case "response.done": {
        const r = e.response ?? {};
        const unfinished = r.status !== "completed";
        const interrupted = unfinished || this.muted.has(r.id);
        if (this.audibleResponse === r.id) this.audibleResponse = null;
        this.muted.delete(r.id);
        // A reply cut short never gets its transcript ".done", and one cut early has no transcript
        // at all. Its bubble is closed here anyway, so the screen shows that the agent was cut.
        for (const item of r.output ?? []) {
          if (item.type !== "message" || this.closedTranscripts.has(item.id)) continue;
          const entry = this.rawTranscript.get(item.id);
          if (!entry && !interrupted) continue;
          this.rawTranscript.delete(item.id);
          out.events.push({ type: "agent.transcript", responseId: r.id, itemId: item.id, text: entry?.shown ?? "", final: true, ...(interrupted ? { interrupted } : {}) });
        }
        this.closedTranscripts.clear();
        const calls = functionCallItems(r);

        if (unfinished) {
          // The model never finished deciding on these calls, so they are not run. They are
          // reported, because a tool the agent announced and that never ran is worth seeing.
          for (const c of calls) {
            out.events.push({ type: "error", source: "tool", message: `${c.name} was not run: the response was ${r.status} before the call could be executed`, fatal: false });
          }
          if (r.status !== "cancelled") {
            out.events.push({ type: "error", source: "elevenlabs", message: `response ended with status "${r.status}": ${JSON.stringify(r.status_details ?? null).slice(0, 300)}`, fatal: false });
          }
          setAgentStatus("ready");
          break;
        }
        if (!calls.length) {
          setAgentStatus("ready");
          break;
        }
        if (++this.toolRounds > MAX_TOOL_ROUNDS) {
          const next = calls.map((c) => c.name).join(", ");
          out.events.push({ type: "error", source: "tool", message: `the agent kept calling tools for ${MAX_TOOL_ROUNDS} rounds in one turn (possible loop); ${next} was not run`, fatal: false });
          setAgentStatus("ready");
          break;
        }
        for (const c of calls) {
          const args = parseToolArgs(c.arguments);
          const call: PendingCall = { id: c.call_id, name: c.name, args: args ?? {}, ...(args ? {} : { invalidArgs: String(c.arguments) }) };
          out.calls.push(call);
          // The raw string is shown when it is not valid JSON, so the mistake is visible as sent.
          out.events.push({ type: "tool.call", id: call.id, name: call.name, args: args ?? { _raw: call.invalidArgs } });
        }
        setAgentStatus("thinking");
        break;
      }

      case "error":
        out.events.push({ type: "error", source: "elevenlabs", message: String(e.error?.message ?? JSON.stringify(e.error ?? e)).slice(0, 500), fatal: false });
        break;
    }
    return out;
  }
}
