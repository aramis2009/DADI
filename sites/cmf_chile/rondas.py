"""Rondas para herramientas dudosas: además de 'revisar', cuenta como dudosa toda herramienta elegida con confianza
baja (< LOW_CONFIDENCE). Opus genera escenarios nuevos y distintos para ellas y se vuelven a simular, máximo 3 rondas.
Usa el piloto de simulación (paquete sim) en PYTHONPATH."""
import json, sys
from pathlib import Path
from sim.analyzer import analyze_followup
from sim.decider import DecisionApiDecider
from sim.report import LOW_CONFIDENCE, tool_gaps, tool_table
from sim.runner import SimulatedExecutor, run_scenario

here = Path(__file__).parent
site, catalog = (json.loads((here / f).read_text()) for f in ("site.json", "catalog.json"))
out = here / "simulacion"
analysis = json.loads((out / "analysis.json").read_text())
results = json.loads((out / "traces.json").read_text())["results"]


def doubtful(res):
    d = {r["tool"]: r["why"] for r in tool_table(catalog, res) if r["recommendation"] == "revisar"}
    for g in tool_gaps(res):
        if g["kind"] == "cobertura dudosa" and g["tool"]:
            d.setdefault(g["tool"], f"elegida con confianza {g['confidence']:.2f} en '{g['intent']}'")
    return d


decider, executor = DecisionApiDecider(catalog), SimulatedExecutor(catalog)
pending, rounds, start = doubtful(results), [], 2
prev = out / "rounds.json"
if prev.exists():  # retoma: las rondas ya corridas cuentan para el máximo de 3
    old = json.loads(prev.read_text())
    rounds, start = old["rounds"], old["rounds"][-1]["round"] + 1
    last = [r for r in old["results"] if r["round"] == start - 1]
    results += old["results"]
    pending = doubtful(last)
for n in range(start, 5):
    if not pending:
        break
    extra, _ = analyze_followup(site, catalog, analysis, sorted(pending), round_no=n, min_scenarios=6)
    rr = [dict(run_scenario(s, decider, executor), round=n) for s in extra["scenarios"]]
    analysis["scenarios"] += extra["scenarios"]
    results += rr
    still = doubtful(rr)  # incluye herramientas que quedaron dudosas por primera vez en esta ronda
    rounds.append({"round": n, "doubtful": pending, "scenarios": len(rr), "resolved": sorted(set(pending) - set(still)), "still_doubtful": still})
    print(f"ronda {n}: {len(rr)} escenarios, dudosas antes {sorted(pending)}, siguen {sorted(still)}")
    pending = still
(out / "analysis.json").write_text(json.dumps(analysis, ensure_ascii=False, indent=2) + "\n")
(out / "rounds.json").write_text(json.dumps({"low_confidence": LOW_CONFIDENCE, "rounds": rounds, "results": [r for r in results if r.get("round", 1) > 1]}, ensure_ascii=False, indent=2) + "\n")
table = tool_table(catalog, results)
gaps = tool_gaps(results)
with (out / "final_tools.csv").open("w") as f:
    f.write("tool,uses,recommendation,why,still_doubtful\n")
    for r in table:
        f.write(f"{r['tool']},{r['uses']},{r['recommendation']},\"{r['why']}\",{r['tool'] in pending}\n")
low = [g for g in gaps if g["kind"] == "cobertura dudosa"]
print(json.dumps({"total_escenarios": len(results), "dudosas_finales": pending, "baja_confianza": [(g['scenario'], g['tool'], g['confidence'], g['intent'][:80]) for g in low]}, ensure_ascii=False, indent=1))
