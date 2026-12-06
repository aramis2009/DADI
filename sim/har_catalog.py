"""Convierte un HAR en un catálogo de herramientas candidatas. Solo guarda métodos, rutas y nombres de
campos; nunca valores, cookies ni cabeceras."""
import json
import re
from urllib.parse import parse_qsl, urlsplit

STATIC = re.compile(r"\.(css|js|gif|png|jpe?g|ico|svg|woff2?|axd)$", re.I)
ASPNET = {"__VIEWSTATE", "__EVENTVALIDATION", "__VIEWSTATEGENERATOR", "__EVENTTARGET", "__EVENTARGUMENT",
          "__LASTFOCUS", "__ASYNCPOST", "__PREVIOUSPAGE"}
PREFIX = re.compile(r"^(btn|ddl|txt|lnk|gv|chk|tmr|up|hf|lbl)(?=[A-Z])")


def _humanize(control):
    words = re.sub(r"([a-z])([A-Z])", r"\1 \2", PREFIX.sub("", control)).lower()
    return words


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _fields(post):
    mime = post.get("mimeType", "")
    text = post.get("text", "")
    if "multipart" in mime or text.startswith("------"):
        return "multipart", sorted({n.split("$")[-1] for n in re.findall(r'(?<!file)name="([^"]+)"', text)} - ASPNET), {}
    if "json" in mime:
        try:
            return "json", sorted(json.loads(text or "{}").keys()), {}
        except ValueError:
            return "json", [], {}
    form = dict(parse_qsl(text, keep_blank_values=True))
    controls = {k: form.get(k, "") for k in ("__EVENTTARGET", "__EVENTARGUMENT")}
    names = [k.split("$")[-1] for k in form if k not in ASPNET and not k.endswith("ScriptManager1")]
    return "form", names, controls


def har_to_catalog(har, site_id, include_static=False):
    tools = {}
    for index, entry in enumerate(har["log"]["entries"]):
        req = entry["request"]
        url = urlsplit(req["url"])
        if STATIC.search(url.path) and not include_static:
            continue
        page = url.path.rstrip("/").split("/")[-1] or url.netloc
        kind, fields, controls = ("query", sorted({k for k, _ in parse_qsl(url.query)}), {})
        if req["method"] != "GET":
            kind, fields, controls = _fields(req.get("postData") or {})
        target = controls.get("__EVENTTARGET", "")
        argument = controls.get("__EVENTARGUMENT", "")
        control = target.split("$")[-1] if target else ""
        action = argument.split("$")[0] if argument else ""
        if "login" in page.lower() and req["method"] == "POST":
            fields = ["(campos de acceso omitidos)"]
        ajax = any(h["name"].lower() == "x-microsoftajax" for h in req.get("headers", []))
        key = (url.netloc, req["method"], url.path, control, action)
        if key not in tools:
            name = _slug(" ".join(x for x in (req["method"], re.sub(r"\.\w+$", "", page), control, action) if x))
            parts = [f"{req['method']} {url.netloc}{url.path}"]
            if control:
                parts.append(f"control '{_humanize(control)}'" + (f" acción '{action}'" if action else ""))
            if ajax:
                parts.append("postback parcial UpdatePanel")
            if fields:
                parts.append(f"campos {kind}: " + ", ".join(fields))
            parts.append(f"respuesta {entry['response']['status']} {entry['response'].get('content', {}).get('mimeType', '')}".strip())
            tools[key] = {"name": name, "description": "; ".join(parts), "requests": [], "simulation": {"fails": False},
                          "method": req["method"], "path": url.netloc + url.path, "ajax": ajax,
                          "page_load": req["method"] == "GET" and not fields and "html" in entry["response"].get("content", {}).get("mimeType", "")}
        tools[key]["requests"].append(index)
    names = set()
    for tool in tools.values():
        base, n = tool["name"], 2
        while tool["name"] in names:
            tool["name"] = f"{base}_{n}"
            n += 1
        names.add(tool["name"])
        tool["observed_calls"] = len(tool.pop("requests"))
    return {"site_id": site_id, "origin": "catálogo derivado de un HAR; sin valores, cookies ni cabeceras",
            "tools": list(tools.values())}


def merge_page_loads(catalog):
    """Fusiona cada carga GET de una página sin parámetros con las acciones (postbacks completos) de esa página.
    Devuelve un catálogo nuevo y el mapa {herramienta_fusionada: [acciones]}; el original no se modifica."""
    tools = [dict(t) for t in catalog["tools"]]
    mapping = {}
    for page in [t for t in tools if t.get("page_load")]:
        actions = [t for t in tools if t is not page and t.get("method") == "POST" and not t.get("ajax")
                   and t.get("path") == page["path"]]
        if not actions:
            continue
        mapping[page["name"]] = [a["name"] for a in actions]
        for action in actions:
            action["description"] = f"Abre {page['path']} y ejecuta la acción. " + action["description"]
            action.setdefault("merged_from", []).append(page["name"])
    merged = [t for t in tools if t["name"] not in mapping]
    return dict(catalog, origin=catalog.get("origin", "") + "; cargas de página fusionadas con su acción", tools=merged), mapping


def remap_analysis(analysis, mapping):
    """Ajusta los pasos esperados de un análisis a un catálogo fusionado."""
    out = json.loads(json.dumps(analysis))
    for scenario in out["scenarios"]:
        steps = scenario["expected_steps"]
        new = []
        for i, step in enumerate(steps):
            targets = mapping.get(step.get("expected_tool"))
            if targets:
                nxt = steps[i + 1].get("expected_tool") if i + 1 < len(steps) else None
                if nxt in targets:
                    continue
                step = dict(step, expected_tool=targets[0])
            new.append(step)
        scenario["expected_steps"] = new or steps[:1]
    return out
