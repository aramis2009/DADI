class SimulatedExecutor:
    """Ejecuta herramientas en memoria. Solo usa resultados declarados en el catálogo."""

    def __init__(self, catalog):
        self.tools = {t["name"]: t for t in catalog["tools"]}

    def run(self, tool_name):
        tool = self.tools.get(tool_name)
        if tool is None:
            return False, "herramienta inexistente"
        sim = tool.get("simulation", {})
        if sim.get("fails"):
            return False, sim.get("error", "falla simulada")
        return True, "ok"


def run_scenario(scenario, decider, executor):
    trace, history = [], []
    for index, step in enumerate(scenario["expected_steps"], 1):
        choice = decider.choose(scenario, step, history)
        tool = choice["tool"]
        expected = step.get("expected_tool")
        if tool is None:
            ok, detail = expected is None, choice["reason"]
        else:
            ok, detail = executor.run(tool)
        record = {"order": index, "intent": step["intent"], "tool": tool,
                  "expected_tool": expected, "matches_expected": expected is None or tool == expected,
                  "ok": ok, "detail": detail, "confidence": choice.get("confidence")}
        trace.append(record)
        history.append(record)
        if not ok:
            break
    unreached = [s.get("expected_tool") for s in scenario["expected_steps"][len(trace):]]
    completed = len(trace) == len(scenario["expected_steps"]) and all(r["ok"] and r["matches_expected"] for r in trace)
    return {"scenario_id": scenario["id"], "role": scenario["role"], "importance": scenario["importance"],
            "goal": scenario["goal"], "completed": completed, "trace": trace,
            "unreached_tools": [t for t in unreached if t]}

