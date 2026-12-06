def tool_table(catalog, results):
    rows = {t["name"]: {"tool": t["name"], "uses": 0, "scenarios": [], "failures": 0, "mismatches": 0,
                        "high_scenarios": set(), "unreached": []} for t in catalog["tools"]}
    for result in results:
        for step in result["trace"]:
            name = step["tool"]
            if name not in rows:
                continue
            row = rows[name]
            row["uses"] += 1
            if result["scenario_id"] not in row["scenarios"]:
                row["scenarios"].append(result["scenario_id"])
            if result["importance"] == "alta":
                row["high_scenarios"].add(result["scenario_id"])
            row["failures"] += 0 if step["ok"] else 1
            row["mismatches"] += 0 if step["matches_expected"] else 1
        for name in result.get("unreached_tools", []):
            if name in rows and result["scenario_id"] not in rows[name]["unreached"]:
                rows[name]["unreached"].append(result["scenario_id"])
    out = []
    for row in rows.values():
        row["high_scenarios"] = sorted(row["high_scenarios"])
        row["recommendation"], row["why"] = classify(row, len(results))
        out.append(row)
    return sorted(out, key=lambda r: (-r["uses"], r["tool"]))


LOW_CONFIDENCE = 0.6
ERROR_RATE = 0.25


def tool_gaps(results, low_confidence=LOW_CONFIDENCE):
    """Pasos donde el catálogo no tiene la herramienta necesaria o la elección fue dudosa."""
    gaps = []
    for result in results:
        for step in result["trace"]:
            conf = step.get("confidence")
            if step["tool"] is None:
                kind = "falta herramienta"
            elif conf is not None and conf < low_confidence:
                kind = "cobertura dudosa"
            else:
                continue
            gaps.append({"kind": kind, "scenario": result["scenario_id"], "role": result["role"],
                         "importance": result["importance"], "intent": step["intent"],
                         "tool": step["tool"], "confidence": conf})
    return gaps


def classify(row, scenario_count):
    if row["uses"] == 0 and row["unreached"]:
        return "revisar", "no se alcanzó porque un paso previo falló"
    if row["uses"] == 0:
        return "sacar", "no se usó"
    rate = (row["failures"] + row["mismatches"]) / row["uses"]
    row["error_rate"] = round(rate, 2)
    if rate > ERROR_RATE:
        return "revisar", f"tasa de errores {rate:.0%} (falló o no coincidió con lo esperado)"
    if row["high_scenarios"] or len(row["scenarios"]) >= 2:
        return "mantener", "aparece en un caso alto o en varios escenarios"
    return "revisar", "uso aislado"


def markdown(results, table, meta, gaps=()):
    lines = [f"# Simulación: {meta['site_id']}", "",
             f"Decisor: {meta['decider']}. Análisis: {meta['analysis_source']}.", ""]
    rounds = meta.get("rounds", [])
    if len(rounds) > 1:
        lines += ["## Rondas", "", "| Ronda | Escenarios nuevos | Dudosas al terminar |", "|---:|---:|---|"]
        lines += [f"| {r['round']} | {r['scenarios']} | {', '.join(r['doubtful_after']) or 'ninguna'} |" for r in rounds]
        lines.append("")
    lines += [
             "## Escenarios", "", "| Escenario | Rol | Importancia | Completado | Herramientas en orden |",
             "|---|---|---|---|---|"]
    for r in results:
        seq = " > ".join(s["tool"] or "(ninguna)" for s in r["trace"])
        lines.append(f"| {r['scenario_id']} | {r['role']} | {r['importance']} | {'sí' if r['completed'] else 'no'} | {seq} |")
    lines += ["", "## Herramientas", "", "| Herramienta | Usos | Escenarios | Falló | Recomendación preliminar |",
              "|---|---:|---|---|---|"]
    for row in table:
        lines.append(f"| {row['tool']} | {row['uses']} | {', '.join(row['scenarios']) or '-'} | {'sí' if row['failures'] else 'no'} | {row['recommendation']}: {row['why']} |")
    lines += ["", "## Herramientas faltantes o dudosas", ""]
    if not gaps:
        lines.append("Ningún paso quedó sin herramienta ni con baja confianza.")
    else:
        lines += [f"Falta herramienta: el decisor indicó que ninguna del catálogo sirve. Cobertura dudosa: confianza menor a {LOW_CONFIDENCE}.", "",
                  "| Tipo | Escenario | Rol | Importancia | Paso | Herramienta elegida | Confianza |", "|---|---|---|---|---|---|---:|"]
        for g in gaps:
            conf = "-" if g["confidence"] is None else f"{g['confidence']:.2f}"
            lines.append(f"| {g['kind']} | {g['scenario']} | {g['role']} | {g['importance']} | {g['intent']} | {g['tool'] or '-'} | {conf} |")
    return "\n".join(lines) + "\n"

