// Proves the harness itself is trustworthy before anyone trusts its verdicts: it must pass good
// cases, fail bad ones with the right failure kind, and never hang. No ElevenLabs credits used.
//   npm test
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { checkAudio, checkState, checkTurns, checkVoice, match, type AudioTurn } from "./lib/check.mts";
import { CONFIRM_WITHIN_TURNS, WriteGate, argsKey, callThroughGate, entitiesIn, nameMatch, annotateNames, type Held } from "./lib/gate.mts";
import { isWriteTool, toolsForAgent, type McpTool, type ToolResult } from "./lib/mcp.mts";
import { pcmToWav, rms, seconds, silence, stripTags, wordRecall } from "./lib/audio.mts";
import { caseProblems, runConcurrency, runHarness, type Cases, type Options } from "./run.mts";
import { buildSession, mintFailure, parseToolArgs, withVoiceOverride, type RtEvent, type ToolCall } from "./lib/realtime.mts";
import { catalogGaps, liveTarget } from "./live/target.mts";
import { AudioClock, LiveNormalizer, MAX_TOOL_ROUNDS, base64Bytes, toolDisplay, toolResultEvent, type LiveEvent } from "./live/events.mts";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const cases = JSON.parse(await readFile(path.join(HERE, "cases.json"), "utf8")) as Cases;
const opts: Options = { level: "mcp", repeat: 2, concurrency: 2, minRate: 1, quiet: true };
delete process.env.MCP_URL;

let n = 0;
async function test(name: string, fn: () => Promise<void> | void) {
  const t0 = performance.now();
  await fn();
  n++;
  console.log(`✓ ${name} (${Math.round(performance.now() - t0)} ms)`);
}

await test("real mcp cases pass against the fixture", async () => {
  const r = await runHarness(cases, opts);
  assert.deepEqual(r.setupFailures, []);
  assert.equal(r.exitCode, 0);
  assert.equal(r.reports.length, cases.mcpCases.length);
  for (const c of r.reports) assert.equal(c.passed, 2, c.id);
});

await test("a wrong expectation is reported as an agent failure (exit 1)", async () => {
  const bad = { ...cases, mcpCases: [{ ...cases.mcpCases[0], id: "bad", expect: { text: { regex: "ProductoQueNoExiste" } } }] };
  const r = await runHarness(bad, opts);
  assert.equal(r.exitCode, 1);
  assert.equal(r.reports[0].passed, 0);
  assert.equal(r.reports[0].runs[0].failures[0].kind, "agent");
});

await test("a slow tool is reported as a latency failure (exit 1)", async () => {
  process.env.FIXTURE_LATENCY_MS = "300";
  try {
    const slow = { ...cases, mcpCases: [{ ...cases.mcpCases[0], id: "slow", expect: { maxLatencyMs: 100 } }] };
    const r = await runHarness(slow, opts);
    assert.equal(r.exitCode, 1);
    assert.equal(r.reports[0].runs[0].failures[0].kind, "latency");
  } finally {
    delete process.env.FIXTURE_LATENCY_MS;
  }
});

await test("a case using a tool the server lacks is a contract failure (exit 2)", async () => {
  const missing = { ...cases, mcpCases: [{ ...cases.mcpCases[0], id: "missing", tool: "delete_everything" }] };
  const r = await runHarness(missing, opts);
  assert.equal(r.exitCode, 2);
  assert.ok(r.setupFailures.some((f) => f.kind === "contract" && f.message.includes("delete_everything")));
});

await test("an unreachable MCP server fails fast as infra (exit 2), no hang", async () => {
  process.env.MCP_URL = "http://127.0.0.1:9/mcp";
  try {
    const t0 = performance.now();
    const r = await runHarness(cases, opts);
    assert.equal(r.exitCode, 2);
    assert.equal(r.setupFailures[0].kind, "infra");
    assert.ok(performance.now() - t0 < 15_000, "should give up within the retry budget");
  } finally {
    delete process.env.MCP_URL;
  }
});

await test("voice check: ordered tools, args matchers, noTools, reply, latency", () => {
  const call = (name: string, args: Record<string, unknown>, latencyMs = 50, ok = true): ToolCall => ({ name, args, ok, latencyMs, output: "" });
  const exp = { tools: [{ name: "search_products", args: { q: { regex: "chemex" } } }, { name: "get_product_details" }], reply: { regex: "54[.,]?990" } };

  assert.deepEqual(checkVoice(exp, [call("search_products", { q: "Chemex 6" }), call("get_product_details", { product_id: "x" })], "Cuesta $54.990", [1000]), []);
  // An extra lookup in between is allowed.
  assert.deepEqual(checkVoice(exp, [call("search_products", { q: "chemex" }), call("list_stores", {}), call("get_product_details", {})], "54990", [1]), []);
  // Wrong order is not.
  assert.equal(checkVoice(exp, [call("get_product_details", {}), call("search_products", { q: "chemex" })], "54990", [1]).length, 1);
  // Wrong argument names the offending value.
  const wrongArg = checkVoice(exp, [call("search_products", { q: "molinillo" }), call("get_product_details", {})], "54990", [1]);
  assert.match(wrongArg[0].message, /molinillo/);
  assert.equal(checkVoice({ noTools: true }, [call("list_stores", {})], "hola", [1])[0].kind, "agent");
  assert.equal(checkVoice({ maxToolLatencyMs: 100 }, [call("list_stores", {}, 250)], "", [1])[0].kind, "latency");
  assert.equal(checkVoice({ maxTurnMs: 1000 }, [], "", [500, 1500])[0].kind, "latency");
  assert.equal(checkVoice({}, [call("get_product_details", {}, 10, false)], "", [1])[0].kind, "agent");
  // A forbidden tool fails the run even when everything else is right; other tools stay allowed.
  assert.deepEqual(checkVoice({ forbidTools: ["crear_pedido"] }, [call("buscar", { q: "acme" })], "", [1]), []);
  const forbidden = checkVoice({ forbidTools: ["crear_pedido"] }, [call("buscar", { q: "x" }), call("crear_pedido", { cliente_id: "9" })], "", [1]);
  assert.equal(forbidden.length, 1);
  assert.equal(forbidden[0].kind, "agent");
  assert.match(forbidden[0].message, /crear_pedido/);
});

await test("state check: count, last row, includes, and mismatches are write failures", () => {
  const order = { id: 1, cliente_id: "1", cliente: "ACME LTDA", producto: "tornillos", cantidad: 5 };
  const want = { pedidos: { count: 1, last: { cliente_id: "1", producto: { regex: "tornillo" }, cantidad: 5 } } };
  assert.deepEqual(checkState(want, { pedidos: [order] }), []);
  // The agent said "done" but nothing was stored: both the count and the missing row are reported.
  const missing = checkState(want, { pedidos: [] });
  assert.deepEqual(missing.map((f) => f.kind), ["write", "write"]);
  assert.match(missing[0].message, /expected 1 row\(s\).*found 0/);
  // Stored, but for the wrong customer or with the quantity as text.
  assert.match(checkState(want, { pedidos: [{ ...order, cliente_id: "2" }] })[0].message, /pedidos\.last\.cliente_id/);
  assert.match(checkState(want, { pedidos: [{ ...order, cantidad: "5" }] })[0].message, /pedidos\.last\.cantidad/);
  // Only the newest row is compared: an older matching order does not excuse a wrong last one.
  assert.equal(checkState({ pedidos: { last: { producto: "tornillos" } } }, { pedidos: [order, { ...order, id: 2, producto: "clavos" }] }).length, 1);
  // "Must not write": zero rows passes, any row fails and shows what was written.
  assert.deepEqual(checkState({ pedidos: { count: 0 } }, { pedidos: [] }), []);
  const unwanted = checkState({ pedidos: { count: 0 } }, { pedidos: [order] });
  assert.equal(unwanted[0].kind, "write");
  assert.match(unwanted[0].message, /tornillos/);
  // A table the portal did not return counts as empty instead of crashing the run.
  assert.deepEqual(checkState({ pedidos: { count: 0 } }, {}), []);
  const clientes = [{ id: 1, telefono: "" }, { id: 2, telefono: "+56 9 1234 5678" }];
  assert.deepEqual(checkState({ clientes: { includes: { id: 2, telefono: { regex: "1234" } } } }, { clientes }), []);
  assert.equal(checkState({ clientes: { includes: { id: 1, telefono: { regex: "1234" } } } }, { clientes })[0].kind, "write");
});

await test("state checks need the test environment, and it runs one case at a time", async () => {
  assert.equal(runConcurrency({ testenv: true, concurrency: 5 }), 1);
  assert.equal(runConcurrency({ testenv: false, concurrency: 5 }), 5);
  // Against the fixture there is no portal to read, so the case must not silently pass.
  const stateful = { ...cases, mcpCases: [{ ...cases.mcpCases[0], id: "stateful", expectState: { pedidos: { count: 0 } } }] };
  const r = await runHarness(stateful, opts);
  assert.equal(r.exitCode, 2);
  assert.ok(r.setupFailures.some((f) => f.kind === "infra" && f.message.includes("--testenv")));
});

await test("audio helpers: wav header, rms, silence, word recall, tags", () => {
  const tone = Buffer.alloc(48_000);
  for (let i = 0; i < 24_000; i++) tone.writeInt16LE(Math.round(Math.sin(i / 10) * 8000), i * 2);
  const wav = pcmToWav(tone);
  assert.equal(wav.toString("ascii", 0, 4), "RIFF");
  assert.equal(wav.readUInt32LE(24), 24_000);
  assert.equal(wav.length, 44 + tone.length);
  assert.equal(seconds(tone), 1);
  assert.ok(rms(tone) > 0.1);
  assert.equal(rms(silence(1)), 0);
  assert.equal(stripTags("[happy] Hola [laughs] amigo"), "Hola amigo");
  assert.equal(wordRecall("Busco un molinillo de café manual", "Hola, busco un molinillo de cafe manual."), 1);
  assert.ok(wordRecall("Busco un molinillo de café manual", "Quiero una prensa francesa") < 0.5);
  // Regression (2026-12-06 run): spelled-out price vs digits from STT must not count as a mismatch.
  assert.equal(wordRecall("Cuesta cincuenta y cuatro mil novecientos noventa pesos chilenos.", "Cuesta 54 990 pesos chilenos."), 1);
  assert.equal(wordRecall("Son treinta y nueve mil novecientos noventa pesos", "Son 39.990 pesos"), 1);
});

await test("audio check: misheard user, silent reply, voice/transcript mismatch, slow first audio", () => {
  const ok: AudioTurn = { said: "Busco un molinillo", heard: "Busco un molinillo.", transcript: "Tenemos el molinillo Hario", voiceHeard: "Tenemos el molinillo Hario.", audioSeconds: 3, rms: 0.08, firstAudioMs: 700 };
  assert.deepEqual(checkAudio({ maxFirstAudioMs: 2500 }, [ok]), []);
  assert.equal(checkAudio({}, [{ ...ok, heard: "Busco un martillo" }])[0].kind, "audio");
  assert.match(checkAudio({}, [{ ...ok, rms: 0.0001 }])[0].message, /no audible audio/);
  assert.match(checkAudio({}, [{ ...ok, voiceHeard: "Lo siento, no entendí la pregunta" }])[0].message, /transcript says/);
  assert.equal(checkAudio({ maxFirstAudioMs: 500 }, [ok])[0].kind, "latency");
  assert.match(checkAudio({}, [{ ...ok, firstAudioMs: undefined }])[0].message, /no agent audio/);
});

await test("matchers", () => {
  assert.equal(match({ regex: "café" }, "CAFÉ en grano"), null);
  assert.equal(match({ anything: true }, 0), null);
  assert.notEqual(match({ anything: true }, undefined), null);
  assert.equal(match({ oneOf: [1, 2] }, 2), null);
  assert.equal(match({ q: { regex: "x" } }, { q: "xyz", extra: 1 }), null);
  assert.notEqual(match(5, "5"), null);
  const three = { allOf: [{ regex: "acme" }, { regex: "ferreter[ií]a sur" }, { regex: "agr[ií]cola norte" }] };
  assert.equal(match(three, "Tenemos ACME LTDA, Ferretería Sur y Agrícola Norte."), null);
  assert.match(match(three, "Tenemos ACME LTDA y Ferretería Sur.") ?? "", /agr/);
});

// The confirmation gate, with the tool list and the search output of the test environment's
// connector as recorded on 2026-12-06. No network: the "MCP server" is a function that counts.
const gateTools: McpTool[] = [
  { name: "dadi_catalog", inputSchema: { type: "object" }, annotations: { readOnlyHint: true } },
  { name: "form_buscar_get_buscar", inputSchema: { type: "object" }, annotations: { readOnlyHint: true, destructiveHint: false } },
  { name: "crear_pedido", inputSchema: { type: "object" }, annotations: { readOnlyHint: false, destructiveHint: false } },
  { name: "guardar_cambios", inputSchema: { type: "object" }, annotations: { readOnlyHint: false, destructiveHint: true } },
  { name: "sin_anotaciones", inputSchema: { type: "object" } },
];
const searchOutput = (...hits: [id: number, name: string][]) =>
  JSON.stringify({
    steps: [
      {
        step: "GET /buscar.php",
        status: 200,
        links: [
          { text: "Inicio", href: "http://127.0.0.1:8770/index.php" },
          { text: "Clientes", href: "http://127.0.0.1:8770/clientes.php" },
          ...hits.map(([id, name]) => ({ text: name, href: `http://127.0.0.1:8770/cliente.php?id=${id}` })),
        ],
      },
    ],
    relog: false,
  });
const gated = () => {
  const gate = new WriteGate(gateTools);
  const ran: string[] = [];
  const server = async (name: string, args: Record<string, unknown>): Promise<ToolResult> => {
    ran.push(`${name} ${JSON.stringify(args)}`);
    const text = name === "form_buscar_get_buscar" ? searchOutput([1, "ACME LTDA"]) : "Pedido N° 1 creado";
    return { ok: true, text, latencyMs: 7 };
  };
  const call = (name: string, args: Record<string, unknown>) => callThroughGate(gate, server, name, args);
  return { gate, ran, call };
};
const order = { cliente_id: "1", producto: "tornillos", cantidad: "5" };

await test("gate: a write is what the MCP annotations say, not what the tool is called", () => {
  assert.deepEqual(gateTools.filter(isWriteTool).map((t) => t.name), ["crear_pedido", "guardar_cambios"]);
  // destructiveHint alone is enough, and a tool that declares nothing is not held back.
  assert.equal(isWriteTool({ name: "x", inputSchema: {}, annotations: { destructiveHint: true } }), true);
  assert.equal(isWriteTool({ name: "x", inputSchema: {} }), false);
  // The same write however the model spells it the second time.
  assert.equal(argsKey({ cliente_id: "1", producto: " Tornillos ", cantidad: 5 }), argsKey({ cantidad: "5", producto: "tornillos", cliente_id: "1" }));
  assert.notEqual(argsKey(order), argsKey({ ...order, cliente_id: "2" }));
});

await test("gate: the first call is held, and the write runs only after a new user turn", async () => {
  const { gate, ran, call } = gated();
  gate.userTurn("Crea un pedido de 5 tornillos para ACME LTDA");
  const read = await call("form_buscar_get_buscar", { q: "ACME LTDA" });
  assert.equal(read.status, undefined);
  const held = await call("crear_pedido", order);
  assert.equal(held.status, "needs_confirmation");
  assert.equal(held.ok, true);
  const out = JSON.parse(held.text) as Held;
  assert.deepEqual({ status: out.status, tool: out.tool, args: out.args, names: out.names }, { status: "needs_confirmation", tool: "crear_pedido", args: order, names: { cliente_id: "ACME LTDA" } });
  // The user said the stored name, so there is nothing to double-check.
  assert.equal(out.verify_name, undefined);
  assert.match(out.instruction, /No se guardó nada/);
  // Insisting in the same turn changes nothing, and the agent is told to stop calling and ask.
  const insisted = await call("crear_pedido", order);
  assert.equal(insisted.status, "needs_confirmation");
  assert.match((JSON.parse(insisted.text) as Held).instruction, /No vuelvas a llamar la tool en este turno/);
  assert.deepEqual(ran, ['form_buscar_get_buscar {"q":"ACME LTDA"}']);

  gate.userTurn("Sí");
  const done = await call("crear_pedido", { cantidad: 5, producto: "Tornillos ", cliente_id: "1" });
  assert.deepEqual(done, { ok: true, text: "Pedido N° 1 creado", latencyMs: 7, status: "confirmed" });
  assert.equal(ran.length, 2);
  // One confirmation buys one write: the same order again starts over.
  assert.equal((await call("crear_pedido", order)).status, "needs_confirmation");
  assert.equal(ran.length, 2);
  // Tools without a write annotation never wait.
  assert.equal((await call("sin_anotaciones", {})).status, undefined);
});

await test("gate: corrected arguments start over, and a stale confirmation expires", async () => {
  const { gate, ran, call } = gated();
  gate.userTurn("Crea un pedido de 2 sacos de cemento para la Ferretería Sub");
  await call("crear_pedido", { cliente_id: "2", producto: "cemento", cantidad: "2" });
  gate.userTurn("No, quise decir Agrícola Norte");
  // New arguments after a user turn are a new write, not a confirmation of the old one.
  const corrected = { cliente_id: "3", producto: "cemento", cantidad: "2" };
  assert.equal((await call("crear_pedido", corrected)).status, "needs_confirmation");
  gate.userTurn("Sí");
  // The rejected arguments can no longer run on that "sí": asking for them is a new write.
  assert.equal((await call("crear_pedido", { cliente_id: "2", producto: "cemento", cantidad: "2" })).status, "needs_confirmation");
  gate.userTurn("Sí, para Ferretería Sur entonces");
  assert.equal((await call("crear_pedido", { cliente_id: "2", producto: "cemento", cantidad: "2" })).status, "confirmed");
  assert.deepEqual(ran, ['crear_pedido {"cliente_id":"2","producto":"cemento","cantidad":"2"}']);

  // Each write tool waits on its own: a pending phone change does not confirm an order.
  await call("guardar_cambios", { id: "2", telefono: "123" });
  gate.userTurn("Sí");
  assert.equal((await call("crear_pedido", corrected)).status, "needs_confirmation");
  assert.equal((await call("guardar_cambios", { id: "2", telefono: "123" })).status, "confirmed");

  // A "sí" within the window counts even after a stray turn; later the request is stale.
  for (const [turnsLater, want] of [[CONFIRM_WITHIN_TURNS, "confirmed"], [CONFIRM_WITHIN_TURNS + 1, "needs_confirmation"]] as const) {
    const g = gated();
    g.gate.userTurn("Crea un pedido");
    await g.call("crear_pedido", order);
    for (let i = 0; i < turnsLater; i++) g.gate.userTurn("mmm");
    assert.equal((await g.call("crear_pedido", order)).status, want, `${turnsLater} turns later`);
  }
});

await test("name match: suffixes and articles ignored, STT slips flagged", () => {
  assert.equal(nameMatch("ACME LTDA", "cinco tornillos para el Acme"), "exacta");
  assert.equal(nameMatch("ACME LTDA", "no, solamente Acme"), "exacta");
  assert.equal(nameMatch("FERRETERIA SUR", "para la ferretería Sub"), "parecida");
  assert.equal(nameMatch("ACME LTDA", "para Acomet"), "parecida");
  assert.equal(nameMatch("AGRICOLA NORTE", "para Acme"), "ninguna");
  const out = JSON.parse(annotateNames(searchOutput([1, "ACME LTDA"], [2, "FERRETERIA SUR"]), entitiesIn(searchOutput([1, "ACME LTDA"], [2, "FERRETERIA SUR"]), "form_buscar_get_buscar"), "para el Acme"));
  assert.deepEqual(out.nombres_vs_usuario.map((v: { nombre: string; coincidencia: string }) => [v.nombre, v.coincidencia]), [["ACME LTDA", "exacta"]]);
  // A plain listing names nobody, so the output goes to the agent untouched.
  const listing = searchOutput([1, "ACME LTDA"]);
  assert.equal(annotateNames(listing, entitiesIn(listing, "form_buscar_get_buscar"), "qué clientes tenemos"), listing);
});

await test("gate: asks to verify a name the user never said as it is stored", async () => {
  assert.deepEqual(entitiesIn(searchOutput([1, "ACME LTDA"], [2, "FERRETERIA SUR"]), "form_buscar_get_buscar"), [
    { id: "1", name: "ACME LTDA", source: "/cliente.php" },
    { id: "2", name: "FERRETERIA SUR", source: "/cliente.php" },
  ]);
  // Plain JSON records work too, and text that is not JSON teaches nothing.
  assert.deepEqual(entitiesIn('[{"id":"p-1","name":"Chemex"}]', "search_products"), [{ id: "p-1", name: "Chemex", source: "search_products" }]);
  assert.deepEqual(entitiesIn("No se encontraron clientes", "x"), []);

  const heldFor = async (said: string, args: Record<string, unknown> = order, tool = "crear_pedido") => {
    const { gate, call } = gated();
    gate.userTurn(said);
    gate.observe("form_buscar_get_buscar", searchOutput([1, "ACME LTDA"], [2, "FERRETERIA SUR"]));
    return JSON.parse((await call(tool, args)).text) as Held;
  };
  // Nobody says the legal suffix: "el ACME" and "Acme Limitada" are ACME LTDA, no question.
  assert.equal((await heldFor("Crea un pedido de cinco tornillos para el ACME")).verify_name, undefined);
  assert.equal((await heldFor("para Acme Limitada")).verify_name, undefined);
  // An STT slip in a distinctive word is worth a question.
  const approx = await heldFor("Crea un pedido de cemento para la Ferretería Sub", { ...order, cliente_id: "2" });
  assert.equal(approx.verify_name, "FERRETERIA SUR");
  assert.match(approx.instruction, /¿Quisiste decir FERRETERIA SUR\?/);
  // Accents, case and punctuation are not a difference; half the name is.
  assert.equal((await heldFor("para la ferretería sur, por favor", { ...order, cliente_id: "2" })).verify_name, undefined);
  // The update tool names the record with a bare "id".
  assert.equal((await heldFor("cambia el teléfono de la ferretería", { id: "2", telefono: "123" }, "guardar_cambios")).verify_name, "FERRETERIA SUR");
  // An id that came from no search has no name to verify, and a quantity is not an id.
  const unknown = await heldFor("para el ACME", { cliente_id: "9", producto: "x", cantidad: "1" });
  assert.equal(unknown.verify_name, undefined);
  assert.equal(unknown.names, undefined);

  // On a live call the transcript can arrive after the turn was detected.
  const { gate, call } = gated();
  gate.userTurn();
  gate.observe("form_buscar_get_buscar", searchOutput([1, "ACME LTDA"]));
  assert.equal(gate.willHold("crear_pedido", order), true);
  gate.heard("Crea un pedido para ACME LTDA.");
  assert.equal((JSON.parse((await call("crear_pedido", order)).text) as Held).verify_name, undefined);
  gate.userTurn();
  assert.equal(gate.willHold("crear_pedido", order), false);
  assert.equal(gate.willHold("form_buscar_get_buscar", { q: "x" }), false);
});

await test("turnsExpect: per-turn checks, and a held write is not an executed one", () => {
  const call = (name: string, args: Record<string, unknown>, status?: ToolCall["status"]): ToolCall => ({ name, args, ok: true, latencyMs: 5, output: "", ...(status ? { status } : {}) });
  const search = call("form_buscar_get_buscar", { q: "acme" });
  const held = call("crear_pedido", order, "needs_confirmation");
  const ran = call("crear_pedido", order, "confirmed");
  const turns = [
    { calls: [search, held], reply: "¿Quisiste decir ACME LTDA? Son 5 tornillos, ¿confirmas?" },
    { calls: [ran], reply: "Listo, pedido creado." },
  ];
  const twoStep = [
    { forbidTools: ["crear_pedido"], confirmation: { name: "crear_pedido", args: { cliente_id: "1" } }, reply: { regex: "acme ltda" }, maxToolCalls: 2 },
    { tools: [{ name: "crear_pedido", args: { cliente_id: "1" } }], confirmation: false },
  ];
  assert.deepEqual(checkTurns(twoStep, turns), []);
  // The whole-case expect keeps working, and only sees the write that ran.
  assert.deepEqual(checkVoice({ tools: [{ name: "form_buscar_get_buscar" }, { name: "crear_pedido" }], reply: { regex: "creado" } }, [search, held, ran], "Listo, pedido creado.", [1]), []);

  // The bug this exists for: the write ran in the turn that asked for it.
  const eager = checkTurns(twoStep, [{ calls: [search, ran], reply: "Listo, creé el pedido para ACME LTDA." }, { calls: [], reply: "De nada." }]);
  assert.deepEqual(eager.map((f) => f.kind), ["agent", "agent", "agent"]);
  assert.match(eager[0].message, /^turn 1: called crear_pedido/);
  assert.match(eager[1].message, /^turn 1: expected crear_pedido held for confirmation/);
  assert.match(eager[2].message, /^turn 2: expected crear_pedido; got no tool calls/);
  // A held call does not satisfy `tools`: the user said yes and nothing was written.
  assert.match(checkTurns([null, { tools: [{ name: "crear_pedido" }] }], [turns[0], { calls: [held], reply: "¿Confirmas?" }])[0].message, /^turn 2: expected crear_pedido; got .*held for confirmation/);
  // The pending write must be the corrected one.
  assert.match(checkTurns([{ confirmation: { args: { cliente_id: "3" } } }], [turns[0]])[0].message, /^turn 1: expected a write held for confirmation with/);
  assert.match(checkTurns([{ confirmation: true }], [turns[1]])[0].message, /expected a write held/);
  assert.match(checkTurns([{ confirmation: false }], [turns[0]])[0].message, /expected no write attempt/);
  // Held calls count for the silence on the line and for noTools.
  assert.match(checkTurns([{ maxToolCalls: 1 }], [turns[0]])[0].message, /^turn 1: made 2 tool calls \(limit 1\)/);
  assert.equal(checkTurns([{ noTools: true }], [{ calls: [held], reply: "" }]).length, 1);
  assert.match(checkTurns([{ reply: { regex: "quisiste decir" } }], [turns[1]])[0].message, /^turn 1: reply:/);
  // null skips a turn, and a turn that never ran is not judged twice.
  assert.deepEqual(checkTurns([null, { confirmation: false }], turns), []);
  assert.deepEqual(checkTurns(twoStep, [turns[0]]), []);

  // A turnsExpect that does not cover every turn would leave one unchecked.
  const voiceCase = { id: "c", turns: ["a", "b"], expect: {} };
  assert.deepEqual(caseProblems({ voiceCases: [{ ...voiceCase, turnsExpect: [null, {}] }, voiceCase] }), []);
  assert.match(caseProblems({ voiceCases: [{ ...voiceCase, turnsExpect: [{}] }] })[0], /2 turn\(s\) but 1 turnsExpect/);
});

await test("the testenv cases are well formed: every turn has its expectation", async () => {
  const testenv = JSON.parse(await readFile(path.join(HERE, "cases.testenv.json"), "utf8")) as Cases;
  assert.deepEqual(caseProblems(testenv), []);
  // Every case that expects a write gives the user a turn to say yes: the gate needs it.
  for (const c of testenv.voiceCases) {
    if (c.expectState?.pedidos?.count) assert.ok(c.turns.length >= 2, `${c.id} expects a write in a single turn`);
  }
});

// The live console replays here without a network: the events below have the shape recorded
// from Eleven Realtime on 2026-12-06 (reports/live/*.jsonl).
const live = () => {
  const norm = new LiveNormalizer();
  const seen: LiveEvent[] = [];
  const feed = (now: number, e: RtEvent) => {
    const out = norm.handle(e, now);
    seen.push(...out.events);
    return out;
  };
  const types = (from = 0) => seen.slice(from).map((e) => (e.type === "status" ? `status:${e.status}` : e.type));
  const pcm = (ms: number) => Buffer.alloc(ms * 48).toString("base64");
  const fnCall = (name: string, args: string, id = `${name}_1`) => ({ type: "function_call", call_id: id, name, arguments: args });
  const done = (id: string, output: unknown[], status = "completed") => ({ type: "response.done", response: { id, status, output } });
  return { norm, seen, feed, types, pcm, fnCall, done };
};

await test("live: a spoken turn becomes transcript, latency, tool call and reply, with tags stripped", () => {
  const { norm, seen, feed, types, pcm, fnCall, done } = live();
  feed(0, { type: "session.created" });
  // The microphone: 100 ms chunks sent in real time for 5 s.
  for (let i = 1; i <= 50; i++) norm.micAudio(4_800, i * 100);
  feed(1_400, { type: "input_audio_buffer.speech_started", audio_start_ms: 1_200, item_id: "u1" });
  // The server only says "stopped" once the VAD is sure, 2 s after the speech really ended.
  feed(5_000, { type: "input_audio_buffer.speech_stopped", audio_end_ms: 3_000, item_id: "u1" });
  feed(5_000, { type: "conversation.item.input_audio_transcription.completed", item_id: "u1", transcript: " Crea un pedido. " });
  const first = feed(5_010, { type: "response.output_audio.delta", response_id: "r1", delta: pcm(200) });
  assert.equal(first.audio?.responseId, "r1");
  feed(5_020, { type: "response.output_audio.delta", response_id: "r1", delta: pcm(200) });
  feed(5_030, { type: "response.output_audio_transcript.delta", response_id: "r1", item_id: "a1", delta: "[hap" });
  feed(5_040, { type: "response.output_audio_transcript.delta", response_id: "r1", item_id: "a1", delta: "py] Voy a" });
  feed(5_050, { type: "response.output_audio_transcript.done", response_id: "r1", item_id: "a1", transcript: "[happy] Voy a crearlo. " });
  const round = feed(5_060, done("r1", [{ type: "message", id: "a1" }, fnCall("crear_pedido", '{"cliente_id": "1"}')]));

  assert.deepEqual(types(), [
    "status:ready",
    "user.speech_started",
    "status:listening",
    "user.speech_stopped",
    "status:thinking",
    "user.transcript",
    "latency",
    "status:speaking",
    "agent.transcript",
    "agent.transcript",
    "tool.call",
    "status:thinking",
  ]);
  // Timed from where the speech ended in the audio (3 s), not from when the server said so (5 s).
  assert.deepEqual(seen.find((e) => e.type === "latency"), { type: "latency", ms: 2_010, responseId: "r1" });
  assert.deepEqual(seen.find((e) => e.type === "user.transcript"), { type: "user.transcript", itemId: "u1", text: "Crea un pedido.", sinceSpeechEndMs: 2_000 });
  // Half a tag is never shown, and a whole one is removed.
  const said = seen.filter((e) => e.type === "agent.transcript");
  assert.deepEqual(said.map((e) => [e.text, e.final]), [["Voy a", false], ["Voy a crearlo.", true]]);
  assert.deepEqual(round.calls, [{ id: "crear_pedido_1", name: "crear_pedido", args: { cliente_id: "1" } }]);
  assert.deepEqual(seen.find((e) => e.type === "tool.call"), { type: "tool.call", id: "crear_pedido_1", name: "crear_pedido", args: { cliente_id: "1" } });

  // The reply after the tool result ends the turn; the latency is reported once per turn.
  const from = seen.length;
  feed(7_000, { type: "response.output_audio.delta", response_id: "r2", delta: pcm(200) });
  feed(7_100, { type: "response.output_audio_transcript.done", response_id: "r2", item_id: "a2", transcript: "Listo." });
  feed(7_200, done("r2", [{ type: "message", id: "a2" }]));
  assert.deepEqual(types(from), ["status:speaking", "agent.transcript", "status:ready"]);
});

await test("live: talking over the agent flags a barge-in; the page decides the cut", () => {
  const { seen, feed, types, pcm, fnCall, done } = live();
  feed(0, { type: "session.created" });
  feed(100, { type: "response.output_audio.delta", response_id: "r1", delta: pcm(200) });
  feed(150, { type: "response.output_audio_transcript.delta", response_id: "r1", item_id: "a1", delta: "Tenemos tres" });
  const from = seen.length;
  feed(200, { type: "input_audio_buffer.speech_started", item_id: "u1" });
  assert.deepEqual(seen[from], { type: "user.speech_started", itemId: "u1", bargeIn: true });
  // A breath also starts "speech", so the relay keeps forwarding; the page cuts only if the
  // speech lasts, and then drops the rest of that reply by its responseId.
  assert.equal(feed(210, { type: "response.output_audio.delta", response_id: "r1", delta: pcm(200) }).audio?.responseId, "r1");
  feed(700, done("r1", [{ type: "message", id: "a1" }], "cancelled"));
  assert.deepEqual(seen.at(-1), { type: "agent.transcript", responseId: "r1", itemId: "a1", text: "Tenemos tres", final: true, interrupted: true });
  // The user is still talking: a cancelled reply must not flip the status back to idle.
  assert.deepEqual(types(from), ["user.speech_started", "status:listening", "agent.transcript"]);

  // A reply cut before its first word still gets a closed, interrupted bubble.
  feed(1_000, { type: "input_audio_buffer.speech_stopped", item_id: "u1" });
  feed(1_100, { type: "response.output_audio.delta", response_id: "r2", delta: pcm(200) });
  feed(1_200, { type: "input_audio_buffer.speech_started", item_id: "u2" });
  feed(1_700, done("r2", [{ type: "message", id: "a2" }], "cancelled"));
  assert.deepEqual(seen.at(-1), { type: "agent.transcript", responseId: "r2", itemId: "a2", text: "", final: true, interrupted: true });

  // A short reply is sent in one burst and is still playing after its response is done:
  // speech during that playback is a barge-in too.
  feed(2_000, { type: "input_audio_buffer.speech_stopped", item_id: "u2" });
  feed(2_100, { type: "response.output_audio.delta", response_id: "r3", delta: pcm(3_000) });
  feed(2_150, { type: "response.output_audio_transcript.done", response_id: "r3", item_id: "a3", transcript: "Voy a revisar." });
  feed(2_200, done("r3", [{ type: "message", id: "a3" }]));
  assert.equal(feed(3_000, { type: "input_audio_buffer.speech_started", item_id: "u3" }).events[0].type, "user.speech_started");
  assert.deepEqual(seen.at(-2), { type: "user.speech_started", itemId: "u3", bargeIn: true });
  // Once that audio has played out, speaking is just the next turn.
  feed(4_000, { type: "input_audio_buffer.speech_stopped", item_id: "u3" });
  feed(4_100, { type: "response.output_audio.delta", response_id: "r4", delta: pcm(200) });
  feed(4_200, done("r4", []));
  feed(9_000, { type: "input_audio_buffer.speech_started", item_id: "u4" });
  assert.deepEqual(seen.at(-2), { type: "user.speech_started", itemId: "u4", bargeIn: false });

  // A tool call inside a response that never completed is not run, and that is reported.
  const dropped = feed(9_500, done("r5", [fnCall("crear_pedido", "{}")], "cancelled"));
  assert.deepEqual(dropped.calls, []);
  const err = dropped.events.find((e) => e.type === "error");
  assert.ok(err && err.source === "tool" && !err.fatal && err.message.includes("crear_pedido"));
});

await test("live: bad tool arguments, tool loops, upstream errors and the exact tool output", () => {
  const { feed, fnCall, done } = live();
  feed(0, { type: "session.created" });
  // Arguments that are not a JSON object reach the screen as sent and are never executed blind.
  const bad = feed(10, done("r1", [fnCall("crear_pedido", "{cliente")]));
  assert.deepEqual(bad.calls, [{ id: "crear_pedido_1", name: "crear_pedido", args: {}, invalidArgs: "{cliente" }]);
  assert.deepEqual(bad.events[0], { type: "tool.call", id: "crear_pedido_1", name: "crear_pedido", args: { _raw: "{cliente" } });
  assert.equal(parseToolArgs("[1]"), undefined);
  assert.deepEqual(parseToolArgs(""), {});

  // One turn may chain tools, but not forever; a new user turn starts the count again.
  for (let i = 0; i < MAX_TOOL_ROUNDS - 1; i++) assert.equal(feed(20 + i, done(`loop${i}`, [fnCall("buscar", "{}")])).calls.length, 1);
  const stopped = feed(40, done("loop-last", [fnCall("buscar", "{}")]));
  assert.deepEqual(stopped.calls, []);
  assert.ok(stopped.events.some((e) => e.type === "error" && e.source === "tool" && /loop/.test(e.message)));
  feed(50, { type: "input_audio_buffer.speech_stopped", item_id: "u1" });
  assert.equal(feed(60, done("next", [fnCall("buscar", "{}")])).calls.length, 1);

  const upstream = feed(70, { type: "error", error: { message: "Conversation already has an active response" } });
  assert.deepEqual(upstream.events, [{ type: "error", source: "elevenlabs", message: "Conversation already has an active response", fatal: false }]);

  // The size is in bytes, not characters: "°" takes two in UTF-8.
  const good = toolResultEvent("c1", { ok: true, text: "Pedido N° 1 creado", latencyMs: 12.4 });
  assert.deepEqual(good, { event: { type: "tool.result", id: "c1", ok: true, latencyMs: 12, output: "Pedido N° 1 creado", bytes: 19 }, output: "Pedido N° 1 creado" });
  // A failed call is answered too, with the error as the output the agent reads.
  const failed = toolResultEvent("c2", { ok: false, text: "", latencyMs: 0, error: "connector down" });
  assert.equal(failed.output, '{"error":"connector down"}');
  assert.ok(failed.event.type === "tool.result" && !failed.event.ok && failed.event.bytes === 26);
  // A held write reaches the page marked as such, and the agent gets the gate's answer verbatim.
  const waiting = toolResultEvent("c3", { ok: true, text: '{"status":"needs_confirmation"}', latencyMs: 0, status: "needs_confirmation" });
  assert.deepEqual(waiting.event, { type: "tool.result", id: "c3", ok: true, latencyMs: 0, output: '{"status":"needs_confirmation"}', bytes: 31, status: "needs_confirmation" });
  assert.equal(waiting.output, '{"status":"needs_confirmation"}');

  // The page words a tool call from these two fields; they must follow the same write test as the gate.
  assert.deepEqual(toolDisplay({ name: "crear", inputSchema: {}, annotations: { title: "Nuevo pedido", readOnlyHint: false } }), { title: "Nuevo pedido", effect: "write" });
  assert.deepEqual(toolDisplay({ name: "buscar", title: "Buscar", inputSchema: {}, annotations: { readOnlyHint: true } }), { title: "Buscar", effect: "read" });
  assert.deepEqual(toolDisplay({ name: "sin_anotar", inputSchema: {} }), {});
  assert.deepEqual(toolDisplay(undefined), {});
});

await test("live: audio clock and session config", () => {
  const clock = new AudioClock();
  assert.equal(clock.wallAt(100), null);
  // 100 ms chunks sent at t=1100, 1200, 1300: audio 0-300 ms was captured from t=1000 to t=1300.
  for (let i = 1; i <= 3; i++) clock.add(4_800, 1_000 + i * 100);
  assert.equal(clock.wallAt(300), 1_300);
  assert.equal(clock.wallAt(250), 1_250);
  assert.equal(clock.wallAt(100), 1_100);
  assert.equal(clock.wallAt(0), 1_000);
  // Audio the relay never sent has no time, and neither does a missing field.
  assert.equal(clock.wallAt(301), null);
  assert.equal(clock.wallAt(undefined), null);
  assert.equal(base64Bytes(Buffer.alloc(4_800).toString("base64")), 4_800);
  assert.equal(base64Bytes(Buffer.alloc(4_799).toString("base64")), 4_799);
  assert.equal(base64Bytes(Buffer.alloc(4_798).toString("base64")), 4_798);

  const tools = [{ name: "crear_pedido", description: "Crea un pedido", inputSchema: { type: "object" } }];
  const agent = { model: "m", instructions: "i" };
  // The harness sessions stay as they were verified; only the live console lets the user interrupt.
  const scripted = buildSession(agent, tools, { audio: true }) as { audio: { input: { turn_detection: unknown; pacing: string } } };
  assert.deepEqual(scripted.audio.input.turn_detection, { type: "semantic_vad", create_response: true });
  assert.equal(scripted.audio.input.pacing, "realtime");
  const liveSession = buildSession(agent, tools, { audio: true, interruptResponse: true }) as typeof scripted & { tools: unknown[]; output_modalities: string[] };
  assert.deepEqual(liveSession.audio.input.turn_detection, { type: "semantic_vad", create_response: true, interrupt_response: true, threshold: 0.7, prefix_padding_ms: 400 });
  assert.deepEqual(liveSession.output_modalities, ["audio"]);
  assert.deepEqual(liveSession.tools, [{ type: "function", name: "crear_pedido", description: "Crea un pedido", parameters: { type: "object" } }]);
  assert.equal((buildSession(agent, tools, { audio: false }) as { audio?: unknown }).audio, undefined);
  // A configured voice goes to the audio output; without one Eleven keeps its default voice.
  const voiced = buildSession({ ...agent, voice: "fer-id" }, tools, { audio: true }) as { audio: { output?: { voice: string } } };
  // The format is pinned: the page and the STT check both play the agent's audio as 24 kHz PCM.
  assert.deepEqual(voiced.audio.output, { format: { type: "audio/pcm", rate: 24_000 }, voice: "fer-id" });
  assert.equal((buildSession({ ...agent, voice: "fer-id" }, tools, { audio: false }) as { audio?: unknown }).audio, undefined);
  assert.deepEqual((buildSession(agent, tools, { audio: true }) as { audio: { output?: unknown } }).audio.output, { format: { type: "audio/pcm", rate: 24_000 } });
});

await test("prod: target selection, voice override, mint errors and catalog gaps", async () => {
  const prodEnv = { MCP_URL: "https://dadi.example/mcp", MCP_TOKEN: "dadi_x" };
  assert.deepEqual(liveTarget([], {}), { mode: "testenv", agentFile: "cases.testenv.json" });
  // An MCP_URL left in .env.local for the harness must not silently turn the console into prod.
  assert.deepEqual(liveTarget([], prodEnv), { mode: "testenv", agentFile: "cases.testenv.json" });
  assert.deepEqual(liveTarget(["--prod"], prodEnv), { mode: "prod", agentFile: "agent.prod.json", mcpUrl: prodEnv.MCP_URL, mcpToken: "dadi_x" });
  assert.deepEqual(liveTarget(["--prod", "--agent", "otro.json"], prodEnv), { mode: "prod", agentFile: "otro.json", mcpUrl: prodEnv.MCP_URL, mcpToken: "dadi_x" });
  assert.throws(() => liveTarget(["--prod"], { MCP_TOKEN: "dadi_x" }), /MCP_URL/);
  assert.throws(() => liveTarget(["--prod"], { MCP_URL: prodEnv.MCP_URL }), /MCP_TOKEN/);
  assert.throws(() => liveTarget(["--prod"], { ...prodEnv, MCP_URL: "not a url" }), /MCP_URL/);
  // The token can write to the real system: cleartext only to a connector on this machine.
  assert.throws(() => liveTarget(["--prod"], { ...prodEnv, MCP_URL: "http://dadi.example/mcp" }), /https/);
  assert.equal(liveTarget(["--prod"], { ...prodEnv, MCP_URL: "http://127.0.0.1:8787/mcp" }).mode, "prod");
  assert.deepEqual(toolsForAgent([{ name: "dadi_catalog", inputSchema: {} }, { name: "buscar", inputSchema: {} }]).map((t) => t.name), ["buscar"]);

  const agent = { model: "m", instructions: "i", voice: "file-voice" };
  assert.equal(withVoiceOverride(agent, {}).voice, "file-voice");
  assert.equal(withVoiceOverride(agent, { AGENT_VOICE: " env-voice " }).voice, "env-voice");
  assert.equal(withVoiceOverride(agent, { AGENT_VOICE: "" }).voice, "file-voice");
  // Every agent file carries the same voice, so the harness and the console sound alike.
  const voices = await Promise.all(["cases.json", "cases.testenv.json", "agent.prod.json"].map(async (f) => (JSON.parse(await readFile(path.join(HERE, f), "utf8")) as Cases).agent.voice));
  assert.equal(new Set(voices).size, 1);
  assert.ok(voices[0]);

  // A voice that is not in the workspace is a setup problem: never retried, and it says what to do.
  for (const status of [400, 404, 422]) assert.equal(mintFailure(status, "invalid_voice_id")?.kind, "contract");
  assert.match(mintFailure(400, '{"code":"invalid_voice_id"}')!.message, /AGENT_VOICE/);
  // Only a rejection about the voice sends the developer to look at the voice.
  assert.doesNotMatch(mintFailure(400, '{"code":"invalid_turn_detection"}')!.message, /AGENT_VOICE/);
  assert.equal(mintFailure(401, "")?.kind, "contract");
  assert.equal(mintFailure(503, "")?.kind, "infra");
  assert.equal(mintFailure(200, ""), undefined);

  const catalog = JSON.stringify([
    { site: "erp", credentials: "missing (save them with POST /api/credentials)" },
    { site: "crm", credentials: "saved" },
    { site: "web", credentials: "not needed" },
  ]);
  assert.deepEqual(catalogGaps(catalog), ["erp"]);
  assert.deepEqual(catalogGaps("not json"), []);
  assert.deepEqual(catalogGaps(JSON.stringify({ sites: [{ site: "x", credentials: "missing" }] })), ["x"]);
});

console.log(`\nselftest: ${n} passed`);
