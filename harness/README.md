# DADI harness: tests for the voice agent

A voice agent that drives a legacy portal through MCP tools can fail in ways a unit test never sees: it picks the wrong tool, invents an argument, says "done" without writing anything, or takes too long to answer. This harness plays a user turn against **Eleven Realtime**, runs every tool call the agent makes against an MCP server, and checks four things:

- which tools were called, in what order and with what arguments;
- what the agent replied, turn by turn;
- that nothing was written before the user said yes;
- how long it took;
- what the legacy system **actually stored** afterwards, read from the portal itself.

```
cases.json  →  Eleven Realtime (agent)  →  tool calls  →  MCP server  →  legacy portal
                                                                              ↓
                              verdict  ←  checks  ←  portal state (/admin/*.json)
```

## Quick start

Needs Node 24 or newer (it runs the `.mts` files directly) and `python3` for the test environment.

```bash
cd harness
npm install
npm test                               # selftest of the harness itself: no network, no credits
npm run harness -- --level mcp         # MCP level against the built-in fixture: no credits
cp .env.example .env.local             # then set ELEVENLABS_API_KEY
npm run harness:testenv                # MCP + voice cases against the local test environment
```

Useful flags, after `--`:

| Flag | What it does |
|---|---|
| `--level mcp\|voice\|all` | `mcp` calls the tools directly and spends no credits. Default `all`. |
| `--repeat 20` | Runs every case N times. A case passes only if every run passes (`--min-rate 0.9` relaxes it). |
| `--case pedido` | Only the cases whose id contains the text. |
| `--audio` | Full speech path instead of text (see below). |
| `--testenv` | Uses the local test environment and resets it before every run. |
| `--cases file.json` | Another case file. Default `cases.json`, or `cases.testenv.json` with `--testenv`. |

Each execution writes a JSON report to `reports/`, with every tool call, reply and portal state. A voice run lists them twice: for the whole conversation (`calls`, `reply`) and split by user turn (`turns[]`, each with `user`, `reply` and `calls`).

## Which MCP server it talks to

| How you run it | MCP server | Case file |
|---|---|---|
| `npm run harness` | Built-in fixture with fake coffee-shop data (`fixture-mcp.mts`) | `cases.json` |
| `MCP_URL=... MCP_TOKEN=... npm run harness` | Any Streamable HTTP MCP server | yours, with `--cases` |
| `npm run harness:testenv` | The team's connector in front of the test portal | `cases.testenv.json` |

## The test environment

The real legacy system must not receive test orders, and the toy portal in `connector/demo` stores nothing, so a write could never be verified. `testenv/` solves both without touching `connector/`:

- `testenv/portal.py` is a copy of that toy portal **with state**. Same pages, port (8770) and login (demo/demo), so the connector's catalog works against it unchanged. It stores orders and phone updates, its search really filters, and it validates what it receives.
- `testenv/start.mts` starts the portal and the connector (`../connector`, port 8787), gets a token and writes `MCP_URL`, `MCP_TOKEN` and `PORTAL_URL` to `.env.testenv`.

The portal has three test-only endpoints. They are not in the catalog, so the agent cannot reach them:

| Endpoint | Use |
|---|---|
| `GET /admin/pedidos.json` | The stored orders. |
| `GET /admin/clientes.json` | The customers, with their phone. |
| `POST /admin/reset` | Back to the initial data: three customers, no orders. |

`npm run harness:testenv` starts all of this by itself and stops it at the end. To keep it running and look around (or to point another MCP client at it), use `npm run testenv` in another terminal; the runner reuses it.

With `--testenv` runs go one at a time, whatever `--concurrency` says: they share one portal, and each run resets it first.

## Confirmation gate for writes

On a call the STT mishears names and the model acts on its first guess: in real calls it created an order in the same turn it was asked, for a customer it had matched by approximation. A prompt rule did not stop it, so the rule is enforced by code, in `lib/gate.mts`, which the runner and the live console both use.

A tool is a **write** when its MCP annotations say `readOnlyHint: false` or `destructiveHint: true` (here `crear_pedido` and `guardar_cambios`). The gate knows no tool names, and a tool with no annotations is not held back.

1. The first time the agent calls a write, the tool **does not run**. The agent receives this instead of a result:

   ```json
   {
     "status": "needs_confirmation",
     "tool": "crear_pedido",
     "args": { "cliente_id": "1", "producto": "tornillos", "cantidad": "5" },
     "names": { "cliente_id": "ACME LTDA" },
     "verify_name": "ACME LTDA",
     "instruction": "No se guardó nada todavía. El usuario no dijo exactamente \"ACME LTDA\": pregúntale \"¿Quisiste decir ACME LTDA?\" y, en la misma respuesta, léele los datos y pregúntale si confirma. Solo si dice que sí, vuelve a llamar la tool con los mismos argumentos. Si corrige algo, busca de nuevo y llama la tool con los datos corregidos."
   }
   ```

2. The write runs only when the agent calls the same tool with the same arguments **after the user has spoken again**. Arguments are compared ignoring key order, case, surrounding spaces and `5` against `"5"`.
3. Different arguments (the user corrected something) start over with a new confirmation, and replace the pending one: a later "sí" cannot run the rejected arguments.
4. The "sí" must come within two user turns, so that a cough the VAD took for a turn does not force the read-back again. After that the request is stale and the call is held again. One confirmation buys one write.

The state lives per conversation: one gate per run in the harness, one per call in the console.

`names` and `verify_name` come from the results of the read tools. The gate remembers which id goes with which name, from links whose URL carries an id (`cliente.php?id=1` → `ACME LTDA`) and from JSON records with `id` and `name`. `names` gives the agent the full name to read back. `verify_name` appears when the user never said that name as it is stored (accents, case and punctuation aside), in any turn so far: "el ACME" or "Ferretería Sub" get the question "¿Quisiste decir …?", "ACME LTDA" does not. It is a hint and it errs on the side of asking: a user who says "ACME Limitada" out loud is asked too.

The gate proves that a read-back and a user turn happened before every write. Whether the user's answer was a yes is still the model's judgment, which is what the cases with "No, cancela" check.

Tool calls sent with `--level mcp` go straight to the server, without the gate: they test the tool, not the agent.

## Live call console

The cases above replay scripted turns. The console is for the other question: what happens when a person talks to the agent. You speak into your own microphone and watch the call the way a customer would see it, with the technical detail one click away.

```bash
npm run live          # test environment + console on http://localhost:5173 (LIVE_PORT=5180 to change)
npm run live:prod     # the same console against the deployed connector: writes go to the real system
npm run live:smoke    # no microphone: asks for an order with a synthesized voice, says "sí" to the confirmation, checks one write
```

Open the URL in **Chrome** and wear **headphones**: through speakers the agent hears its own voice, takes it for you talking, and interrupts itself. `npm run live` runs against the local test environment, not the real legacy system; `npm run live:prod` is described in [Against production](#against-production). Both need `ELEVENLABS_API_KEY` in `.env.local`, and every call spends credits.

```
browser  ⇄  ws://localhost:5173/call  ⇄  relay (live/server.mts)  ⇄  wss + Bearer  ⇄  Eleven Realtime
 mic, speakers                              │
                                            └─ MCP tools → connector → test portal → /admin/*.json
```

The relay exists because a browser cannot set the `Authorization` header on a WebSocket, and so that the API key never reaches the page. It runs the tools itself and only answers the local machine.

Before it listens, the relay checks what a call would otherwise trip over, in both modes: the MCP server must list at least one tool for the agent (it prints how many, and how many are writes), the portals in the connector's `dadi_catalog` should have saved credentials (a warning if not), and the agent's voice must be available to the API key. `dadi_catalog` itself is a tool for developers and is never offered to the voice agent.

### What the page shows

The page is an Apple-style call screen in dark mode (FaceTime/Siri): two panels of dark material over black, system fonts, iOS system colours. The approved mockup is `reports/ui/apple.html`. It has no build step and loads nothing from the network (`live/index.html` and `live/app.js`). At about 900 px and below the timeline goes under the call; it works down to a 390 px phone.

**Left panel, the call.**

- **Orb, name and status line.** The orb breathes when idle, swells and brightens with the agent's audio while it plays, and stirs with your microphone while you talk. Under «Agente de pedidos», the state and the call timer: `Conectando…`, `Escuchando · 0:12`, `Pensando · 0:15`, `Hablando · 0:52`, `Llamada terminada · 1:04`.
- **Conversation**, bubbles only: yours in blue hold what the STT heard, the agent's in grey stream the reply. Under the first reply of a turn, `Respondió en 1,2 s`: the time from the end of your speech to the first agent audio. A reply you talked over dims and is marked "interrumpido".
- **Call bar.** The round button starts the call (green) and hangs up (red). Next to it, the microphone level alone and the headphones advice.
- **Two icon buttons, top right.** "Detalles técnicos" opens a drawer (to the side, or from the bottom on a narrow window; Esc closes it) with the path of the current call's log file, the portal tables (pedidos and clientes, changed rows flash green) and the normalized events as they arrive. "Reiniciar portal" puts the test portal back to its initial data; between calls it also clears the last conversation and its timeline.

**Right panel, «Acciones»: one timeline step per tool call.** The title is the catalog title when it is written for people (`Crear pedido`); otherwise it is worded from the tool's effect and arguments (`Buscar «ACME»`, `Consultar el sistema`), never from its name, because the tools come from the connector's catalog. The node shows where the call stands:

| Node | Meaning | Detail line |
|---|---|---|
| Blue spinner | running | Buscando en el sistema… / Consultando el sistema… / Guardando en el sistema… |
| Blue check | done | Encontró 1 resultado: ACME LTDA (only when the output has an obvious list: `results`, `items`, `rows`, `data`, a top-level array, or the gate's `nombres_vs_usuario`), else Listo |
| Orange ring, pulsing | a write the gate held back | Esperando tu confirmación, no se guardó nada todavía |
| Green check | the write ran after your answer | Confirmado por ti (the held step turns into a blue check: Esperó tu confirmación antes de guardar) |
| Red cross | the call failed, or a write reported success and the portal did not change | No pudo completarlo / Avisó que guardó, pero el portal no cambió |
| Grey ring | never confirmed, replaced, or cut by the hang-up | No se confirmó, así que no se guardó nada |

- **Technical detail of a call.** Click any step: tool name, catalog title and effect, the arguments as JSON, the requests the connector made against the portal (when the output lists them), and the exact output string the agent received (pretty-printed if it is JSON, "Ver texto exacto" for the literal string), with its size in bytes and the latency.
- **Proof card**, at the bottom. After a write, a green card **Está en el sistema** shows the row that is new or changed in the portal (`Pedido 1 · 5 tornillos, ACME LTDA`). It is built from the difference between the `portal.state` before and after the call, not from what the tool answered. If a write reports success and the portal did not change, the card is red: **No está en el sistema**. Production has no such read-back: see [Against production](#against-production).

**Errors** (microphone permission, the relay being down, ElevenLabs, a tool that was not run) appear in a red-edged notice at the top.

Without headphones, the page keeps the agent from hearing itself: while the agent is audible the microphone sends silence unless you are clearly louder than the echo, background noise below the room level is sent as silence, and the agent is only cut off when your speech lasts 500 ms.

### Log and events

Every call is recorded to `reports/live/<timestamp>.jsonl`, one JSON object per line: the normalized events (`kind: "normalized"`), the raw Eleven Realtime events except the audio (`kind: "upstream"`), and what the relay sent back upstream, such as tool outputs (`kind: "sent"`). To see what each tool returned in a call:

```bash
jq -c 'select(.kind == "normalized" and .event.type == "tool.result") | .event' reports/live/<timestamp>.jsonl
```

The page and the log share one event stream, defined in `live/events.mts`. Every event also carries `seq` and `t` (milliseconds since the page connected).

| Event | Fields | Meaning |
|---|---|---|
| `session` | `mode`, `tools`, `writes` | First event of every page connection. `mode` is `testenv` or `prod`; `tools` is how many tools the agent was given and `writes` how many of them the confirmation gate holds back. The page does not act on it yet. |
| `status` | `status`, `detail?`, `logFile?` | `connecting`, `ready` (in a call, waiting for you), `listening` (you are speaking), `thinking`, `speaking`, `ended`, `error`. |
| `user.speech_started` | `itemId`, `bargeIn` | The VAD heard you. `bargeIn: true` means you talked over the agent: playback stops at once. |
| `user.speech_stopped` | `itemId` | The VAD decided your turn was over. |
| `user.transcript` | `itemId`, `text`, `sinceSpeechEndMs` | What the STT heard, and how long after you stopped talking it was ready. |
| `agent.transcript` | `responseId`, `itemId`, `text`, `final`, `interrupted?` | The agent's words, with expressive tags like `[happy]` removed. `text` is always the whole reply so far. |
| `tool.call` | `id`, `name`, `args`, `title?`, `effect?` | A tool the agent decided to call. `title` is the tool's human name in the catalog (MCP `annotations.title`, else `title`). `effect` is `write` for the tools the confirmation gate holds back (`readOnlyHint: false` or `destructiveHint: true`), `read` for `readOnlyHint: true`, and absent when the tool declares neither. The relay adds both from the MCP tool list. |
| `tool.result` | `id`, `ok`, `latencyMs`, `output`, `bytes`, `status?` | `output` is byte for byte the string the agent received; `bytes` is its size in UTF-8. `status` is set by the confirmation gate: `needs_confirmation` means the write **did not run** and `output` is the gate's answer; `confirmed` means it ran after the user answered. Reads have no `status`. |
| `portal.state` | `pedidos`, `clientes` | The portal's own records, read from `/admin/*.json` after every tool result, on connect and on reset. Never sent in `prod`. |
| `latency` | `ms`, `responseId` | From the moment you stopped talking to the first agent audio: the silence a caller sits through, the VAD's wait included. |
| `error` | `source`, `message`, `fatal` | `source` is `elevenlabs`, `tool`, `portal` or `relay`. Only a `fatal` error ends the call. |

Agent audio travels beside this stream as `{ "type": "audio", "responseId", "audio" }` (base64 PCM16, 24 kHz, mono) and is never logged. The page sends `start`, `stop`, `reset` (portal back to its initial data; ignored in `prod`) and the microphone as `input_audio_buffer.append`.

To list the writes of a call and what happened to each:

```bash
jq -c 'select(.kind == "normalized" and .event.type == "tool.result" and .event.status) | .event | {t, status, output}' reports/live/<timestamp>.jsonl
```

Two things that are easy to misread on the screen:

- The agent often announces what it will do ("Voy a crear el pedido…") and calls the tool in the same response. That sentence arrives in one burst and keeps playing while the tools already run.
- A tool call inside a response that was cancelled by your interruption is not run, and the console says so. One inside a response that had already completed is run, even if you started talking a moment before.

### Against production

`npm run live:prod` (the same as `npm run live -- --prod`) points the console at the deployed connector instead of the test environment. **Every write you confirm on the call is stored in the real legacy system.**

```bash
# .env.local
ELEVENLABS_API_KEY=...
MCP_URL=https://<connector host>/mcp
MCP_TOKEN=dadi_...
AGENT_VOICE=...        # optional, see "ElevenLabs API key"
```

The token and the portal credentials come from the connector, once per person:

```bash
# 1. Your token. It is shown once; asking again with the same email invalidates the previous one.
curl -s https://<connector host>/api/token -H 'content-type: application/json' -d '{"email":"you@example.com"}'
# 2. Your login for each mapped portal that needs one. "site" is the host of the portal's origin (GET /api/info lists the origins).
curl -s https://<connector host>/api/credentials -H 'authorization: Bearer dadi_...' -H 'content-type: application/json' \
  -d '{"site":"portal.example.com","user":"...","pass":"..."}'
```

What `--prod` does:

- Connects to `MCP_URL` with `Authorization: Bearer $MCP_TOKEN` and gives the agent every tool of the connector's catalog except `dadi_catalog`.
- Uses the agent in `agent.prod.json`: the rules of the test environment's agent (search before asserting, the confirmation flow, the name verdicts) without anything specific to the test portal, because the production tool names are not known here. `--agent other.json` uses another file, in both modes.
- Keeps the confirmation gate exactly as in the test environment: the first call to a write tool is answered with `needs_confirmation` and nothing is stored until you say yes. Which tools are writes comes from the connector's MCP annotations.
- Runs the startup checks above and stops on the first hard failure: `MCP_URL` or `MCP_TOKEN` missing, no tools, voice not available. Portals without saved credentials are a warning: their tools will fail at login, the rest still work.
- Prints the host of the MCP server at startup, never the token.

What it does not do:

- It does not start the test environment, and `MCP_URL` alone never selects production: without `--prod` the console is always the test environment, even if `.env.local` has `MCP_URL` set for the harness.
- It never reads or resets the portal. The real system has no `/admin` endpoints, so there is no `portal.state`: the portal tables in the drawer stay empty and "Reiniciar portal" is ignored by the relay.
- It cannot prove a write. A confirmed write shows as a done step with the connector's answer, but no proof card, because there is no portal snapshot to build it from. A step without an error only means the MCP call did not fail: a legacy portal can answer a failed save with a normal page (a validation message, an expired session), so look at the record in the portal to be sure. A write that fails still shows as a red step.
- It does not open the relay to the network: it still only answers `localhost`, so the console cannot be shared by URL. The API key and the connector token stay in the relay process.

`npm run live:smoke` and the harness cases are not affected: they keep running against the test environment or the fixture.

## Text and audio

- **Text** (default): the user turn goes in as text and the reply comes back as text. Fast and cheap; use it to check tool choice, arguments and writes.
- **Audio** (`--audio`): the user turn is synthesized (TTS), streamed like a microphone, cut by the server's VAD and transcribed (STT); the agent answers with voice. A second, independent STT listens to that voice to confirm it says what the transcript claims. The reply audio is saved in `reports/audio/`. Add `--manual-turns` to bypass VAD when you suspect it.

## Adding a case

Cases live in a JSON file with the agent under test and two lists:

```jsonc
{
  "agent": { "model": "eleven_realtime_v1_max", "instructions": "…", "toolChoice": "auto" },
  "mcpCases": [
    {
      "id": "mcp-crear-pedido",
      "tool": "crear_pedido",                                  // called directly, no agent
      "args": { "cliente_id": "1", "producto": "tornillos", "cantidad": "5" },
      "expect": { "text": { "regex": "creado" }, "isError": false, "maxLatencyMs": 800 },
      "expectState": { "pedidos": { "count": 1 } }
    }
  ],
  "voiceCases": [
    {
      "id": "crear-pedido",
      "turns": ["Crea un pedido de 5 tornillos para ACME", "Sí"],   // one string per user turn
      "turnsExpect": [                                              // one entry per turn, null to skip one
        { "confirmation": { "name": "crear_pedido", "args": { "cliente_id": "1" } }, "forbidTools": ["crear_pedido"] },
        { "tools": [{ "name": "crear_pedido", "args": { "cliente_id": "1", "cantidad": { "regex": "^5$" } } }] }
      ],
      "expect": {                                                   // the whole conversation
        "tools": [{ "name": "crear_pedido" }],
        "forbidTools": ["guardar_cambios"],
        "reply": { "regex": "pedido" },
        "maxTurnMs": 12000
      },
      "expectState": {
        "pedidos": { "count": 1, "last": { "cliente_id": "1", "producto": { "regex": "tornillo" }, "cantidad": 5 } }
      }
    }
  ]
}
```

A voice case can be judged at two levels, and both can be used together:

- `expect` looks at the whole conversation: all the calls of all the turns, and the last reply.
- `turnsExpect` has one entry per user turn, for cases where the order is the point: ask first, write only after the "sí". An entry sees only the calls and the reply of its turn; `null` skips a turn. A list that is shorter or longer than `turns` is a `contract` failure, so that no turn goes unchecked by accident.

Fields, all optional. The first six work in `expect` and in every `turnsExpect` entry:

| Field | Meaning |
|---|---|
| `tools` | Calls that must **run**, in this order. Extra calls in between are allowed. A write the gate held back does not count. |
| `forbidTools` | Tools that must not **run**, e.g. a write before the user confirmed it. A held call does not break it: nothing was written. |
| `confirmation` | `true`: the gate held a write back in this turn. `false`: the agent did not even try a write. `{ "name": …, "args": … }`: the held write is this one, e.g. after a correction it must be for the new customer. |
| `maxToolCalls` | Upper limit of calls, held ones included: each one is silence on the line. |
| `noTools` | The agent must not call any tool, held or not. |
| `reply` | Matcher for the reply: of that turn in `turnsExpect`, the last one in `expect`. |
| `maxToolLatencyMs`, `maxTurnMs` | `expect` only. Limits per tool call and per turn (text mode). |
| `maxFirstAudioMs`, `minHeardRecall`, `minVoiceRecall` | `expect` only. Audio mode: time to the first agent audio, and how much of the words must survive each STT. |

A failure of a per-turn check starts with the turn: `turn 1: called crear_pedido({…}), which this case forbids`. In the report, a held call has `"status": "needs_confirmation"` and the one that ran after the yes has `"status": "confirmed"`.

`expectState` needs `--testenv`. Each key is a table of the portal (`pedidos`, `clientes`):

| Field | Meaning |
|---|---|
| `count` | Number of rows. `{ "count": 0 }` means "must not write". |
| `last` | Matcher for the newest row. |
| `includes` | Matcher that some row must satisfy; for updates, where the count does not change. |

**Matchers** are used in `args`, `reply`, `text`, `last` and `includes`:

| Matcher | Passes when |
|---|---|
| `"1"`, `5`, `true` (a literal) | The value is exactly equal, type included: `5` is not `"5"`. |
| `{ "regex": "tornillo" }` | The value matches, ignoring case. |
| `{ "anything": true }` | The value is present. |
| `{ "oneOf": ["a", "b"] }` | The value is exactly one of the list. |
| `{ "allOf": [m1, m2] }` | Every matcher in the list passes. |
| `{ "campo": matcher }` (an object) | Every listed key matches; extra keys are ignored. |

## Failures and exit codes

Every failure has a kind, which says where to look:

| Kind | Meaning | Fix |
|---|---|---|
| `infra` | Our plumbing: MCP server down, ElevenLabs unreachable, test environment did not start. | The environment. |
| `contract` | The MCP server does not offer what the cases use (missing tool, no description), the API key lacks a permission, or a case is malformed (`turnsExpect` does not have one entry per turn). | The server, the cases or the key. |
| `agent` | Wrong tool, wrong arguments, wrong reply, a forbidden call, a write that ran without a confirmation, or too many calls. | Tool descriptions or the prompt. |
| `latency` | Right answer, too slow for a conversation. | The slow tool or the model. |
| `audio` | The speech path broke: STT misheard, VAD missed the turn, or the voice does not say what the transcript says. | Voice settings. |
| `write` | The portal does not hold what the case expects: a missing, wrong or unwanted write. | The tool or the agent; the report shows the stored rows. |

| Exit code | Meaning |
|---|---|
| `0` | Every case passed. |
| `1` | Some case failed with `agent`, `latency`, `audio` or `write`. |
| `2` | There was an `infra` or `contract` failure: fix that first, the other results are not reliable. |

## ElevenLabs API key

`ELEVENLABS_API_KEY` goes in `.env.local`, which is gitignored. The key needs these permissions:

- **ElevenAgents**: write. Opens the Realtime sessions, for the cases and for `npm run live`.
- **Text to speech**: only for `--audio` and `npm run live:smoke`, the user's voice.
- **Speech to text**: only for `--audio`, the independent check of the agent's voice.

`--level mcp` and `npm test` need no key.

The three agent files (`cases.json`, `cases.testenv.json`, `agent.prod.json`) carry the same `agent.voice`, a Voice Library voice. A library voice only works after it is added to the workspace the API key belongs to; if it is not there, the console stops at startup and an `--audio` run fails with a `contract` error that says so. Either add the voice, or set `AGENT_VOICE=<voice_id>` in `.env.local` to use one the workspace has, for the harness and the console alike.
