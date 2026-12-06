class ValidationError(ValueError):
    pass


def _require(obj, fields, where):
    if not isinstance(obj, dict):
        raise ValidationError(f"{where}: debe ser objeto")
    missing = [f for f in fields if f not in obj]
    if missing:
        raise ValidationError(f"{where}: faltan {', '.join(missing)}")


def validate_analysis(analysis, catalog):
    _require(analysis, ["site_id", "site_type", "roles", "scenarios"], "análisis")
    roles = {r["id"] for r in analysis["roles"]}
    tools = {t["name"] for t in catalog["tools"]}
    if not analysis["scenarios"]:
        raise ValidationError("análisis: no hay escenarios")
    ids = set()
    for i, s in enumerate(analysis["scenarios"]):
        where = f"escenario {i}"
        _require(s, ["id", "role", "importance", "goal", "expected_steps"], where)
        if s["id"] in ids:
            raise ValidationError(f"{where}: id repetido {s['id']}")
        ids.add(s["id"])
        if s["role"] not in roles:
            raise ValidationError(f"{where}: rol desconocido {s['role']}")
        if s["importance"] not in {"alta", "media", "baja"}:
            raise ValidationError(f"{where}: importancia inválida")
        if not s["expected_steps"]:
            raise ValidationError(f"{where}: sin pasos")
        for step in s["expected_steps"]:
            tool = step.get("expected_tool")
            if tool is not None and tool not in tools:
                raise ValidationError(f"{where}: herramienta desconocida {tool}")

