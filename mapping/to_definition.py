#!/usr/bin/env python3
"""mapping.json (mapper.py output) -> the team's integration definition v2 (docs/03-integration-definition.md)
+ replay.json (what dadi-run executes).

Each critical business action becomes an `operation`. `effect` comes from the verb Jev decided
(create/update/delete -> write; read -> read). The login is not an operation: the runner does it with the credential.

inputSchema: only the fields the person typed (kind "parameter" in the mapper), named after their visible label.
Fixed dropdowns become an enum with the text the person sees (dadi-run maps it to the option value).
In writes, fields that were always filled are required. Everything else (ViewState, tokens, ids that come from
earlier responses, buttons) is resolved by dadi-run on its own.

Why transport "cli" and not "http": the host's http transport sends JSON in the body, sends no query string on GET,
handles no session cookies or urlencoded/ViewState forms, and requires https. A legacy site needs all of that.
The credential arrives as DADI_<SITE>_SECRET in the form "user:password".

Usage: python3 to_definition.py <capture_dir>   (reads mapping.json, writes integration_definition.json and replay.json)
"""
import json, os, re, sys, unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import universal as U  # noqa: E402
from datetime import date
from urllib.parse import urlsplit

WRITE_VERBS = {"create", "update", "delete"}
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><title>Legacy</title>'
       '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9h10M7 13h6"/></svg>')


def slug(text, maxlen=60):
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"^(intent|intenci[oó]n|intencion):\s*", "", t)
    t = re.sub(r"\(.*?\)", "", t)
    t = re.sub(r"[^a-z0-9]+", "_", t).strip("_")
    return (t or "op")[:maxlen].strip("_")


def clean_field(name):
    """ctl00$cph$txtRutCliente -> txtRutCliente ; frmMain:txtRut -> txtRut ; items[0].sku -> sku"""
    base = re.split(r"[$:.]", name)[-1]
    base = re.sub(r"\[\d+\]", "", base)
    base = re.sub(r"_input$", "", base)
    return re.sub(r"[^A-Za-z0-9_]", "_", base) or "field"


def prop_name(f):
    if f.get("label") and len(slug(f["label"], 40)) >= 2:
        return slug(f["label"], 40)
    if f["location"] == "path":
        return slug(f["field"], 40)
    return clean_field(f["field"])


def json_type(v):
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    return "string"


def enum_for(f, samples, drop_empty=False):
    opts = [o for o in f.get("options") or [] if o.get("value") is not None and not (drop_empty and o.get("value") == "")]
    if not opts or len(opts) > 100:
        return None
    values = {o["value"] for o in opts}
    if any(str(s) not in values for s in samples if s not in (None, "")):
        return None   # dependent dropdown: its options change with another field, so no enum
    labels = [o["text"] or o["value"] for o in opts]
    if len(set(labels)) == len(labels) and all(labels):
        return labels
    return [o["value"] for o in opts]


def build(mapping):
    site = mapping["site"]
    host = site.split(":")[0]
    sid = slug(site.replace(".", "-").replace(":", "-"), 100).replace("_", "-")[:128]
    origin_https = f"https://{site}"
    real_origin = mapping.get("origin") or origin_https
    ops, replay, caps = {}, {}, []
    for name, act in mapping["actions"].items():
        steps = [s for s in act["steps"] if s["role"] != "auth"]
        if not steps or all(s["role"] in ("noise", "ui_support") for s in steps):
            continue
        effect = "write" if act["verb"] in WRITE_VERBS or any(s["verb"] in WRITE_VERBS for s in steps) else "read"
        opname = act.get("action_id") or slug(name)   # the operation id IS the action_id (older mapping.json: the name)
        while opname in ops:
            opname += "_2"
        # 1) group parameter fields: the same field in several steps, or two fields that carry the same value in
        #    every pass (e.g. the RUT sent to the JSON service and to the form), are a single input
        groups = []
        for i, st in enumerate(steps):
            for key, f in st["fields"].items():
                if f["kind"] != "parameter":
                    continue
                vals = [str(x) for x in (f.get("values") or [f.get("sample")])]
                g = next((g for g in groups if (f["location"], f["field"]) in g["raw"]), None)
                if g is None:
                    g = next((g for g in groups if g["vals"] == vals and (len(vals) >= 2 or len(vals[0]) >= 6)
                              and vals[0] not in ("", "None")), None)
                if g is None:
                    g = {"raw": set(), "vals": vals, "fields": [], "targets": []}
                    groups.append(g)
                g["raw"].add((f["location"], f["field"]))
                g["fields"].append((st, f))
                g["targets"].append([i, key])
        # 2) name (the visible label wins), type, enum and whether it is required
        props, inputs = {}, {}
        for g in groups:
            st0, f0 = next(((st, f) for st, f in g["fields"] if f.get("label")), g["fields"][0])
            prop = prop_name(f0)
            while prop in props:
                prop += "_2"
            samples = [x for x in (f0.get("values") or [f0.get("sample")])]
            sch = {"type": json_type(f0.get("sample")) if f0["location"] == "body" and st0.get("body_kind") == "json" else "string"}
            sel = next((f for _, f in g["fields"] if f.get("options")), None)
            if sel:
                en = enum_for(sel, sel.get("values") or [sel.get("sample")], drop_empty=effect == "write")
                if en:
                    sch["enum"] = en
            props[prop] = sch
            always = all(x not in (None, "", "None") for x in samples)
            key_like = any(f["location"] == "path" or f.get("origin") == "previous_response" for _, f in g["fields"])
            inputs[prop] = {"field": f0["field"], "location": f0["location"], "label": f0.get("label") or "", "targets": g["targets"],
                            "sample": f0.get("sample"), "values": f0.get("values"), "options": (sel or {}).get("options"),
                            "control": (sel or f0).get("control"),
                            "required": (always and effect == "write") or (key_like and always)}
        required = sorted(p for p, v in inputs.items() if v["required"])
        cap = re.sub(r"[^a-z0-9_.]", "_", f"{slug(name.split()[-1] if name.split() else 'portal', 40)}.{effect}")
        caps.append(cap)
        schema = {"type": "object", "properties": props, "additionalProperties": False}
        if required:
            schema["required"] = required
        ops[opname] = {
            "args": ["run", "--site", sid, "--op", opname],
            "stdin": "json",
            "effect": effect,
            "capability": cap,
            "inputSchema": schema,
            "outputSchema": {"type": "object", "properties": {}, "additionalProperties": True},
        }
        replay[opname] = {"action_id": opname, "action": name, "effect": effect, "verb": act["verb"], "usage_pct": act.get("usage_pct"), "inputs": inputs,
                          "steps": [{**{k: s.get(k) for k in ("har_index", "method", "path_template", "content_type", "body_kind",
                                                              "headers", "page", "fields", "status", "response")},
                                     "url": s.get("recorded_url") or s["url"]} for s in steps]}
    # write forms the explorer saw but did not submit (safe mode): they are write operations too
    for f in mapping.get("unexecuted_forms") or []:
        label = (f.get("submits") or [f.get("id") or "submit"])[0]
        opname = f.get("action_id") or U.form_action_id(site, f)
        if opname in ops:
            continue
        props, inputs = {}, {}
        for fld in f["fields"]:
            if fld["name"] and fld["type"] not in ("submit", "button", "image", "reset", "password", "file"):
                p = (slug(fld["label"], 40) if fld.get("label") else "") or clean_field(fld["name"])
                while p in props:   # two fields with the same label
                    p += "_2"
                props[p] = {"type": "string"}
                inputs[p] = {"field": fld["name"], "location": "form", "label": fld.get("label") or "", "targets": [], "sample": None}
        cap = re.sub(r"[^a-z0-9_.]", "_", f"{slug(label, 40)}.write")
        caps.append(cap)
        ops[opname] = {"args": ["run", "--site", sid, "--op", opname], "stdin": "json", "effect": "write", "capability": cap,
                       "inputSchema": {"type": "object", "properties": props, "additionalProperties": False},
                       "outputSchema": {"type": "object", "properties": {}, "additionalProperties": True}}
        replay[opname] = {"action_id": opname, "action": f"{label} ({f.get('page_title')})", "effect": "write", "verb": "write", "unverified": True,
                          "form": {"page": f["page"], "method": f["method"], "action": f["action"], "button": label},
                          "inputs": inputs, "steps": []}
    if not ops:
        raise SystemExit("The mapping has no business actions to turn into operations.")
    reads = [k for k, v in ops.items() if v["effect"] == "read" and not v["inputSchema"].get("required")]
    if not reads:  # the probe must be a read with no required inputs: a minimal one that only checks the session
        probe_id = f"{U.site_key(site)}__read_session"
        ops[probe_id] = {"args": ["run", "--site", sid, "--op", probe_id], "stdin": "json", "effect": "read",
                                   "capability": "session.read",
                                   "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                                   "outputSchema": {"type": "object", "properties": {}, "additionalProperties": True}}
        replay[probe_id] = {"action_id": probe_id, "action": "check session", "effect": "read", "verb": "read", "inputs": {}, "steps": []}
        caps.append("session.read")
        reads = [probe_id]
    def downloads(k):   # the probe should not download files
        op_steps = replay[k].get("steps") or []
        mime = ((op_steps[-1].get("response") or {}).get("mime") or "") if op_steps else ""
        return bool(re.search(r"pdf|excel|spreadsheet|csv|octet-stream|zip|msword", mime))
    probe_op = min(reads, key=lambda k: (downloads(k), len(ops[k]["inputSchema"]["properties"]), -(replay[k].get("usage_pct") or 0)))
    env = "DADI_" + re.sub(r"[^A-Z0-9]", "_", host.split(".")[0].upper())[:40] + "_SECRET"
    if not re.match(r"^[A-Z]", env[5:]):
        env = "DADI_PORTAL_SECRET"
    definition = {
        "version": 2,
        "id": sid,
        "revision": date.today().isoformat(),
        "name": f"{site} (legacy, mapped by DADI)",
        "category": "Legacy",
        "svg": SVG,
        "source": {"docsUrl": origin_https, "sourceUrl": origin_https,
                   "version": f"Mapped by DADI from network requests, {date.today().isoformat()}, decided by {mapping.get('decided_by')}"},
        "origins": [origin_https],
        "auth": {"type": "bearer", "vaultRef": f"{sid[:100]}.login"},
        "transport": {"kind": "cli", "command": "dadi-run", "credentialEnv": env},
        "setup": {"label": f"User and password for {site} (format user:password)"[:100], "guideUrl": origin_https,
                  "permissions": [f"{v['effect']}: {k}" for k, v in list(ops.items())[:50]]},
        "probe": {"operation": probe_op, "input": {}, "cost": "Free: logs in to the portal and runs one read-only query"},
        "capabilities": sorted(set(caps)),
        "operations": ops,
    }
    return definition, {"version": 2, "site": site, "origin": real_origin, "id": sid, "credentialEnv": env,
                        "decided_by": mapping.get("decided_by"), "login": mapping.get("login"), "operations": replay}


def main():
    d = sys.argv[1]
    mapping = json.load(open(os.path.join(d, "mapping.json"), encoding="utf-8"))
    definition, replay = build(mapping)
    json.dump(definition, open(os.path.join(d, "integration_definition.json"), "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    json.dump(replay, open(os.path.join(d, "replay.json"), "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    print(f"integration_definition.json: {len(definition['operations'])} operations "
          f"({sum(o['effect'] == 'write' for o in definition['operations'].values())} write), probe={definition['probe']['operation']}")


if __name__ == "__main__":
    main()
