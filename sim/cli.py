import argparse
import csv
import json
from pathlib import Path

from .analyzer import analyze, analyze_followup, build_prompt
from .firecrawl import site_from_url
from .har_catalog import har_to_catalog, merge_page_loads
from .decider import DecisionApiDecider, MockDecider
from .report import markdown, tool_gaps, tool_table
from .runner import SimulatedExecutor, run_scenario


def load(path):
    return json.loads(Path(path).read_text())


def main(argv=None):
    p = argparse.ArgumentParser(description="Piloto offline de simulación de herramientas MCP")
    p.add_argument("command", choices=["prompt", "all", "har-catalog", "site-from-url"])
    p.add_argument("--url")
    p.add_argument("--site-id")
    p.add_argument("--max-pages", type=int, default=15)
    p.add_argument("--har")
    p.add_argument("--merge-pages", action="store_true", help="fusiona cada carga de página con su acción")
    p.add_argument("--site", required=True)
    p.add_argument("--catalog")
    p.add_argument("--analysis")
    p.add_argument("--min-scenarios", type=int)
    p.add_argument("--max-rounds", type=int, default=1, help="rondas con escenarios nuevos mientras queden dudosas (recomendado 3)")
    p.add_argument("--decider", choices=["mock", "openai-decisions"], default="mock")
    p.add_argument("--out", default="out")
    a = p.parse_args(argv)
    if a.command == "site-from-url":
        site = site_from_url(a.url, a.site_id, a.max_pages)
        Path(a.site).write_text(json.dumps(site, ensure_ascii=False, indent=2) + "\n")
        print(f"{len(site['pages'])} páginas en {a.site}")
        return
    if a.command == "har-catalog":
        catalog = har_to_catalog(load(a.har), load(a.site)["site_id"])
        if a.merge_pages:
            catalog, mapping = merge_page_loads(catalog)
            print(f"cargas de página fusionadas: {mapping}")
        Path(a.catalog).write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n")
        print(f"{len(catalog['tools'])} herramientas candidatas en {a.catalog}")
        return
    site, catalog = load(a.site), load(a.catalog)
    if a.command == "prompt":
        print(build_prompt(site, catalog, a.min_scenarios))
        return
    analysis, source = analyze(site, catalog, a.analysis, min_scenarios=a.min_scenarios)
    decider = MockDecider(catalog) if a.decider == "mock" else DecisionApiDecider(catalog)
    executor = SimulatedExecutor(catalog)
    results = [dict(run_scenario(s, decider, executor), round=1) for s in analysis["scenarios"]]
    table = tool_table(catalog, results)
    doubtful = [r["tool"] for r in table if r["recommendation"] == "revisar"]
    rounds = [{"round": 1, "scenarios": len(results), "doubtful_after": doubtful}]
    for n in range(2, a.max_rounds + 1):
        if not doubtful:
            break
        extra, _ = analyze_followup(site, catalog, analysis, doubtful, round_no=n, min_scenarios=a.min_scenarios)
        analysis["scenarios"] += extra["scenarios"]
        results += [dict(run_scenario(s, decider, executor), round=n) for s in extra["scenarios"]]
        table = tool_table(catalog, results)
        doubtful = [r["tool"] for r in table if r["recommendation"] == "revisar"]
        rounds.append({"round": n, "scenarios": len(extra["scenarios"]), "doubtful_after": doubtful})
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    meta = {"site_id": analysis["site_id"], "decider": decider.name, "analysis_source": source["source"], "rounds": rounds}
    (out / "analysis.json").write_text(json.dumps(analysis, ensure_ascii=False, indent=2) + "\n")
    (out / "traces.json").write_text(json.dumps({"meta": meta, "results": results}, ensure_ascii=False, indent=2) + "\n")
    with (out / "tools.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["tool", "uses", "scenarios", "failed", "recommendation", "why", "error_rate"])
        for r in table:
            w.writerow([r["tool"], r["uses"], ";".join(r["scenarios"]), r["failures"] > 0, r["recommendation"], r["why"], r.get("error_rate", "")])
    gaps = tool_gaps(results)
    with (out / "gaps.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["kind", "scenario", "role", "importance", "intent", "tool", "confidence"])
        for g in gaps:
            w.writerow([g[k] for k in ("kind", "scenario", "role", "importance", "intent", "tool", "confidence")])
    (out / "report.md").write_text(markdown(results, table, meta, gaps))
    print(f"{len(results)} escenarios, {sum(r['completed'] for r in results)} completados, {len(gaps)} pasos sin herramienta o dudosos; salida en {out}")


if __name__ == "__main__":
    main()

