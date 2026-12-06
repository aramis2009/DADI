#!/usr/bin/env python3
"""DADI generalist mapping: HAR (+ optional action log) + description of the person's job -> business actions.

Principle: the code only holds universal rules (valid for any site and stack, in universal.py).
Everything that depends on the site is decided by the Decisions API (Jev) from the HAR and the task.

  1. Universal rules: drop static assets, trackers and telemetry (har2sdk list), preflights, 304s, polling.
  2. Each remaining request is described compactly (method, URL with generic ids, body with opaque tokens
     trimmed, summarized response, UI action if there is a log).
  3. Jev answers per request: role, whether it is critical, the real verb (create/read/update/delete/auth) and
     which business action of the task it belongs to. Without a key, a universal baseline (for comparison).
  4. Dependency closure: if a critical request uses a value that came from another response (token, id,
     ViewState, hidden input, cookie), that other request is critical too.
  5. Fields: every field of every step is classified with universal rules: parameter (typed by the person),
     page_state (hidden, taken fresh from the page), dependency (comes from an earlier response), session,
     button, constant, timestamp or secret. When the HAR has two passes with different inputs
     (capture.js --repeat=2), the variation between passes decides.
  6. Groups steps into business actions in order, computes usage % and the login, and writes
     mapping.json, integration_definition.json and replay.json (for dadi-run).

Usage:
  python3 mapper.py capture/ --task-file task.md --actions "create dispatch guide,void dispatch guide,..."
  OPENROUTER_API_KEY=... enables Jev. DADI_JEV_MODEL (default typesafe/jev-latest).
Standard library only. Passwords never end up in the artifacts (DADI_PASS, or by field name).
"""
import argparse, base64, json, os, re, sys, urllib.request
from collections import OrderedDict, Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit, parse_qsl

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import universal as U  # noqa: E402

OPAQUE = 60  # values longer than this are treated as opaque tokens

ROLES = OrderedDict([
    ("business_write", "Changes business data: creates, modifies, deletes, submits, attaches, approves or voids something."),
    ("business_read", "Fetches business data the person needs: search, list, detail, download, report."),
    ("auth", "Log in or log out, tokens, session refresh."),
    ("form_page", "Loads a screen or form whose content (tokens, hidden fields, ids) is needed by the next step."),
    ("ui_support", "Interface helper: dependent dropdowns, UI autocomplete, menus, opening modals, translations, visual paging."),
    ("noise", "Telemetry, keepalive, polling, counters, assets, or nothing useful to automate."),
])
VERBS = OrderedDict([
    ("create", "Creates a new record."), ("read", "Only queries or downloads data."),
    ("update", "Modifies an existing record, including a status change."), ("delete", "Deletes or voids a record."),
    ("auth", "Session."), ("none", "Not a business operation."),
])
# Verbs of the action list the person gives (language, not site). Only the baseline without Jev uses them.
ACTION_VERBS = [
    ("auth", r"iniciar sesi|cerrar sesi|log ?in|log ?out|ingresar al sistema|salir del sistema"),
    ("read", r"^(buscar|ver|consultar|listar|exportar|imprimir|descargar|revisar|obtener|validar|search|get|list|view|export|print|download|find)\b"),
    ("create", r"^(crear|agregar|ingresar|registrar|reservar|agendar|emitir|adjuntar|subir|nuevo|nueva|generar|create|add|new|book|upload)\b"),
    ("update", r"^(editar|cambiar|modificar|actualizar|aprobar|asignar|reagendar|confirmar|update|edit|change|approve|assign)\b"),
    ("delete", r"^(eliminar|anular|borrar|cancelar|rechazar|quitar|delete|remove|cancel|void|reject)\b"),
]


def action_verb(name):
    for verb, rx in ACTION_VERBS:
        if re.search(rx, (name or "").strip().lower()):
            return verb
    return None


# ---------------------------------------------------------------- loading
def load(capture_dir):
    """Every .har in the folder (one or more passes) and their action logs."""
    names = sorted(os.listdir(capture_dir))
    hars = [f for f in names if f.endswith(".har")]
    if "network.har" in hars:
        hars.remove("network.har")
        hars.insert(0, "network.har")
    entries, actions = [], []
    for run, hn in enumerate(hars):
        har = json.load(open(os.path.join(capture_dir, hn), encoding="utf-8"))
        es = har["log"]["entries"]
        for n, e in enumerate(es):
            e["_idx"] = n if run == 0 else 100000 * run + n
            e["_run"] = run
        es.sort(key=lambda e: e["startedDateTime"])
        entries += es
        stem = hn[:-4].replace("network", "")
        ap = os.path.join(capture_dir, f"actions{stem}.jsonl")
        if os.path.exists(ap):
            actions += [dict(json.loads(l), _run=run) for l in open(ap, encoding="utf-8") if l.strip()]
    return entries, actions


def iso_ms(s):
    from datetime import datetime
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000)


def body_text(content):
    t = (content or {}).get("text") or ""
    if (content or {}).get("encoding") == "base64":
        try:
            raw = base64.b64decode(t)
            return raw.decode("utf-8", "replace"), raw
        except Exception:
            return "", b""
    return t, t.encode("utf-8", "replace")


def site_of(host):
    h = (host or "").split(":")[0]
    if re.match(r"^[\d.]+$", h) or h == "localhost":
        return host or ""
    return ".".join(h.split(".")[-2:])


def universal_filter(entries, site_host):
    kept, dropped = [], Counter()
    for e in entries:
        req, res = e["request"], e["response"]
        url, method = req["url"], req["method"].upper()
        sp = urlsplit(url)
        mime = (res.get("content") or {}).get("mimeType", "")
        rtxt = (res.get("content") or {}).get("text") or ""
        rj = None
        if rtxt.strip()[:1] in ("{", "[") and len(rtxt) < 200000:
            try:
                rj = json.loads(rtxt)
            except Exception:
                rj = None
        if not url.startswith("http"):
            dropped["no_http"] += 1
        elif method == "OPTIONS":
            dropped["preflight"] += 1
        elif U.is_tracker_host(sp.netloc):
            dropped["tracker"] += 1
        elif U.first_party_telemetry(method, sp.netloc, sp.path, sp.query, res.get("status"), rtxt, rj):
            dropped["telemetry"] += 1
        elif method in ("GET", "HEAD") and (U.STATIC_EXT.search(sp.path) or U.STATIC_MIME.search(mime)):
            dropped["static"] += 1
        elif site_host and site_of(sp.netloc) != site_of(site_host) and site_of(sp.hostname) != site_of(site_host):
            dropped["third_party"] += 1
        elif res.get("status") in (0, -1):
            dropped["failed"] += 1
        elif method == "GET" and res.get("status") in (204, 304):
            dropped["no_content"] += 1
        else:
            kept.append(e)
    return kept, dict(dropped)


def parse_body(req):
    pd = req.get("postData") or {}
    txt, mime = pd.get("text") or "", pd.get("mimeType", "")
    if "json" in mime or txt.strip().startswith(("{", "[")):
        try:
            return "json", json.loads(txt)
        except Exception:
            pass
    if "multipart/form-data" in mime:
        fields = dict(re.findall(r'name="([^"]+)"\r?\n\r?\n([^\r\n]*)', txt))
        files = re.findall(r'filename="([^"]+)"', txt)
        if files:
            fields["<file>"] = ", ".join(files)
        return "multipart", fields
    if "x-www-form-urlencoded" in mime or (txt and "=" in txt and "\n" not in txt and " " not in txt):
        return "form", dict(parse_qsl(txt, keep_blank_values=True))
    if pd.get("params"):
        return "form", {p["name"]: p.get("value", "") for p in pd["params"]}
    return ("raw", txt[:2000]) if txt else (None, None)


def redact(obj, depth=0):
    """Readable body for Jev and the report: trims opaque tokens, caps size."""
    if depth > 4:
        return "…"
    if isinstance(obj, dict):
        return {k: redact(v, depth + 1) for k, v in list(obj.items())[:40]}
    if isinstance(obj, list):
        return [redact(x, depth + 1) for x in obj[:3]]
    if isinstance(obj, str) and len(obj) > OPAQUE:
        return f"<opaque token {len(obj)} chars>"
    return obj


def summarize_response(c):
    if c["res_json"] is not None:
        return json.dumps(redact(c["res_json"]), ensure_ascii=False)[:700]
    t = c["res_text"]
    if "html" in c["res_mime"] or "xml" in c["res_mime"]:
        title = re.search(r"<title>(.*?)</title>", t, re.I | re.S)
        visible = re.sub(r"<[^>]+>", " ", re.sub(r"<input[^>]*type=[\"']?hidden[^>]*>", "", t, flags=re.I))
        visible = re.sub(r"\s+", " ", re.sub(r"<!\[CDATA\[|\]\]>", " ", visible)).strip()
        hidden = re.findall(r"<input[^>]*type=[\"']?hidden[^>]*name=[\"']([^\"']+)", t, re.I)
        return json.dumps({"title": title.group(1).strip() if title else None, "visible_text": visible[:400],
                           "hidden_inputs": hidden[:10]}, ensure_ascii=False)
    extra = {k: c["res_hdr"][k] for k in ("location", "content-disposition") if k in c["res_hdr"]}
    return json.dumps({"mime": c["res_mime"], **extra, "text": re.sub(r"<[^>]+>", " ", t)[:300]}, ensure_ascii=False)


# ---------------------------------------------------------------- correlation with the action log (optional)
def correlate(t_ms, run, actions, window_ms):
    """The current intent (until the next one) wins; otherwise the last click/submit within the window."""
    it, best = None, None
    for a in actions:
        if a.get("_run", 0) != run:
            continue
        if a["t"] > t_ms + 150:
            break
        if a["kind"] == "intent":
            it = a
        elif a["kind"] in ("click", "submit", "navigate", "start") and t_ms - a["t"] <= window_ms:
            best = a
    return it or best


def action_label(a):
    if not a:
        return None
    if a["kind"] == "intent":
        return f"intent: {a['intent']}"
    if a["kind"] in ("navigate", "start"):
        return f"navigation to {urlsplit(a['page']).path}"
    el = a.get("el", {})
    txt = el.get("text") or el.get("field_label") or el.get("name") or el.get("id") or el.get("tag")
    return f"{a['kind']} on {el.get('tag')} \"{txt}\""


# ---------------------------------------------------------------- dependencies (universal)
TOKEN_HEADER = re.compile(r"token|csrf|xsrf|authorization|api-key|apikey", re.I)


def request_values(c):
    sp = urlsplit(c["url"])
    vals = [("path", s) for s in sp.path.split("/") if s and U.is_value_segment(s)]
    vals += [("query." + k, v) for k, v in parse_qsl(sp.query)]
    if isinstance(c["req_body"], (dict, list)):
        vals += [("body." + p, v) for p, v in U.leaf_values(c["req_body"])]
    for h, v in c["req_headers"].items():
        if TOKEN_HEADER.search(h):
            vals.append(("header." + h, re.sub(r"^(Bearer|Token|Basic)\s+", "", v)))
    return vals


def find_dependencies(calls):
    seen = []
    for i, c in enumerate(calls):
        deps = []
        for field, v in request_values(c):
            if len(v) < 4 or v.lower() in ("true", "false", "null", "none") or v in (U.SECRET_MARK, U.USER_MARK):
                continue
            for j, rpath, rv in reversed(seen):
                if rv == v:
                    deps.append({"field": field, "from_call": j, "from_response_path": rpath})
                    break
        c["depends_on"] = deps
        seen += [(i, p, v) for p, v in U.response_values(c["res_text"], c["res_mime"], c["res_headers"])]
    return calls


# ---------------------------------------------------------------- decision: Jev or universal baseline
def words(t):
    return {w for w in re.findall(r"[a-záéíóúñ]{4,}", (t or "").lower())}


def guess_action(text, business_actions):
    best, score = None, 0
    tw = words(text)
    for b in business_actions:
        sc = len(words(b) & tw)
        if sc > score:
            best, score = b, sc
    return best


def baseline(c, business_actions):
    """Universal HTTP rules only. This is the baseline Jev is compared against."""
    m, path = c["method"], urlsplit(c["url"]).path.lower()
    if c["polling"]:
        role, verb = "noise", "none"
    elif re.search(r"login|logout|signin|signout|auth|session|token|ingreso|salir", path) or c["sends_secret"]:
        role, verb = "auth", "auth"
    elif m == "DELETE":
        role, verb = "business_write", "delete"
    elif m in ("PUT", "PATCH"):
        role, verb = "business_write", "update"
    elif m == "POST":
        role, verb = "business_write", "create"
    elif c["res_json"] is not None or "attachment" in c["res_hdr"].get("content-disposition", "") or \
            re.search(r"pdf|excel|spreadsheet|csv|msword|officedocument|octet-stream", c["res_mime"]):
        role, verb = "business_read", "read"
    elif "html" in c["res_mime"] and urlsplit(c["url"]).query:
        role, verb = "business_read", "read"
    elif "html" in c["res_mime"]:
        role, verb = "form_page", "read"
    else:
        role, verb = "noise", "none"
    text = " ".join(filter(None, [c["ui_action"], c["url"], json.dumps(c["req_body"], ensure_ascii=False) if c["req_body"] else ""]))
    act = guess_action(text, business_actions)
    av = action_verb(act)
    if av and role in ("business_write", "business_read") and m == "POST":
        verb = av if av != "auth" else verb   # a POST does not say what it does; the person's action name does
        role = "business_read" if av == "read" else role
    crit = {"business_write": 0.85, "business_read": 0.7, "auth": 0.8, "form_page": 0.3, "ui_support": 0.2, "noise": 0.05}[role]
    return {"role": role, "critical": crit, "verb": verb, "business_action": act, "source": "baseline"}


def jev_state(c, task):
    sp = urlsplit(c["url"])
    return json.dumps({
        "person_task": task[:1500],
        "request": {"method": c["method"], "url": f"{sp.netloc}{U.template_path(sp.path)}", "query": dict(parse_qsl(sp.query)),
                    "relevant_headers": {k: (v if len(v) < OPAQUE else "<opaque>") for k, v in c["req_headers"].items()
                                           if k in ("content-type", "accept") or k.startswith(("x-", "faces"))},
                    "body": redact(c["req_body"])},
        "response": {"status": c["status"], "summary": summarize_response(c)},
        "triggering_ui_action": c["ui_action"],
        "prev_request": c["prev"], "next_request": c["next"],
    }, ensure_ascii=False)


def jev_body(c, task, business_actions, model):
    q = {
        "role": {"type": "choice", "instructions": "What role does this HTTP request play in the person's job?", "criteria": dict(ROLES)},
        "critical": {"type": "noul", "instructions": "Must this request be replayed (or its response used) for an agent to do the person's job over HTTP, without the user interface?"},
        "verb": {"type": "choice", "instructions": "Regardless of the HTTP method, what real operation does this request perform on the data?", "criteria": dict(VERBS)},
    }
    if business_actions:
        crit = {f"a{i}": a for i, a in enumerate(business_actions)}
        crit["none"] = "No business action."
        q["business_action"] = {"type": "choice", "instructions": "Which of the person's business actions does this request belong to?", "criteria": crit}
    return {"model": model, "state": jev_state(c, task), "questions": q, "session_id": "dadi-mapping"}


def jev(c, task, business_actions, model, key):
    body = json.dumps(jev_body(c, task, business_actions, model)).encode()
    req = urllib.request.Request(os.environ.get("DADI_DECISIONS_URL", "https://openrouter.ai/api/alpha/decisions"), data=body,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    resp = json.load(urllib.request.urlopen(req, timeout=90))
    ans = resp.get("answers", {})
    out = baseline(c, business_actions)  # if Jev declines a question, that answer falls back to the baseline
    out["source"] = "jev"
    out["cost"] = (resp.get("usage") or {}).get("cost")
    if ans.get("role", {}).get("type") == "choice":
        out["role"] = ans["role"]["choice"]
    if ans.get("critical", {}).get("type") == "noul":
        out["critical"] = ans["critical"]["noul"]
    if ans.get("verb", {}).get("type") == "choice":
        out["verb"] = ans["verb"]["choice"]
    b = ans.get("business_action", {})
    if b.get("type") == "choice":
        out["business_action"] = None if b["choice"] == "none" else business_actions[int(b["choice"][1:])]
    return out


# ---------------------------------------------------------------- fields: parameter, page_state, etc.
FRAMEWORK = re.compile(r"^(__|javax\.faces|jakarta\.faces|_csrf|csrf|_token|authenticity_token|struts|org\.apache)", re.I)
BUTTON_TYPES = ("submit", "button", "image", "reset")


def is_timestamp(k, v, t_ms):
    if k in ("_", "_t", "ts", "nocache", "cachebuster", "rnd", "rand"):
        return True
    if re.fullmatch(r"\d{13}", v or "") and abs(int(v) - t_ms) < 86400000:
        return True
    if re.fullmatch(r"\d{10}", v or "") and abs(int(v) * 1000 - t_ms) < 86400000:
        return True
    return False


def clean_field(name):
    """ctl00$cph$txtRutCliente -> txtRutCliente ; frmMain:txtRut -> txtRut ; items[0].sku -> sku"""
    base = re.split(r"[$:.]", name)[-1]
    base = re.sub(r"\[\d+\]", "", base)
    base = re.sub(r"_input$", "", base)
    return re.sub(r"[^A-Za-z0-9_]", "_", base) or "field"


def slug(text, maxlen=40):
    import unicodedata
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\(.*?\)", "", t)
    t = re.sub(r"[^a-z0-9]+", "_", t).strip("_")
    return t[:maxlen].strip("_")


def classify_fields(c, ctrls, sig_values, op_call_ids, login_ids):
    """For each field of the step: what it is and where its value comes from on replay. Universal rules."""
    deps = {d["field"]: d for d in c["depends_on"]}
    by_name = {}
    for x in ctrls:
        by_name.setdefault(x["name"], x)
    out = OrderedDict()

    def dep_kind(field):
        d = deps.get(field)
        if not d:
            return None
        if d["from_call"] in login_ids:
            return "session"
        return "dependency" if d["from_call"] in op_call_ids else "external"

    if isinstance(c["req_body"], dict):
        for k, v in c["req_body"].items():
            sv = v if isinstance(v, (str, int, float, bool)) or v is None else json.dumps(v, ensure_ascii=False)
            ctrl = by_name.get(k)
            vals = sig_values.get(("body", k), [])
            varies = len(set(map(str, vals))) > 1
            dk = dep_kind("body." + k)
            info = {"field": k, "location": "body", "sample": sv, "values": list(dict.fromkeys(map(str, vals)))[:5]}
            if v == U.SECRET_MARK:
                info["kind"] = "secret"
            elif v == U.USER_MARK:
                info["kind"] = "user"
            elif ctrl is not None and ctrl["type"] in BUTTON_TYPES:
                info["kind"] = "button"
            elif ctrl is not None and ctrl["type"] == "hidden":
                default = ctrl.get("value") or ""
                if str(sv) == default or (isinstance(sv, str) and len(sv) > OPAQUE):
                    info["kind"] = "page_state"
                elif varies and not dk:
                    info["kind"] = "parameter"
                else:
                    info["kind"] = "constant"   # set by JS on click (e.g. the control that posted back)
            elif ctrl is not None:
                default = ctrl.get("value") or ""
                touched = str(sv) != default   # compared with the page's own value: if the person did not change it, it is not an input
                info.update({"kind": "parameter" if touched else "page_state", "label": ctrl.get("label") or "",
                             "control": ctrl["type"], "default": default})
                if ctrl["type"] == "select":
                    info["options"] = [{"value": o["value"], "text": o["label"]} for o in ctrl.get("options", [])][:100]
                if ctrl["type"] in ("checkbox", "radio"):
                    info["kind"] = "parameter" if varies else "constant"
            elif dk in ("dependency", "session"):
                info["kind"] = dk
                info["source"] = deps["body." + k]["from_response_path"]
            elif isinstance(sv, str) and (len(sv) > OPAQUE or FRAMEWORK.search(k)):
                info["kind"] = "page_state" if dk == "external" or len(sv) > OPAQUE else "constant"
            elif dk == "external":
                info["kind"] = "parameter"
                info["origin"] = "previous_response"
            elif k == "<file>":
                info["kind"] = "file"
            elif varies or not vals or len(vals) == 1:
                info["kind"] = "parameter" if not (isinstance(sv, str) and sv == k) else "constant"
            else:
                info["kind"] = "constant"
            if info["kind"] in ("dependency", "session") and "source" not in info:
                info["source"] = deps["body." + k]["from_response_path"]
            if info["kind"] == "parameter" and "label" not in info:
                info["label"] = ""
            out["body." + k] = info
    elif c["req_body"] is not None:
        out["body"] = {"field": "body", "location": "raw", "kind": "constant", "sample": c["req_body"]}

    for k, v in parse_qsl(urlsplit(c["url"]).query, keep_blank_values=True):
        dk = dep_kind("query." + k)
        vals = sig_values.get(("query", k), [])
        info = {"field": k, "location": "query", "sample": v, "values": list(dict.fromkeys(vals))[:5]}
        if is_timestamp(k, v, c["t"]):
            info["kind"] = "timestamp"
        elif dk in ("dependency", "session"):
            info.update({"kind": dk, "source": deps["query." + k]["from_response_path"]})
        elif len(set(vals)) <= 1 and len(vals) > 1 and not dk:
            info["kind"] = "constant"
        else:
            info["kind"] = "parameter"
            info["label"] = ""
            if dk == "external":
                info["origin"] = "previous_response"
        out["query." + k] = info

    segs = urlsplit(c["url"]).path.split("/")
    for i, s in enumerate(segs):
        if s and U.is_value_segment(s, segs[i - 1] if i else None):
            dk = dep_kind("path")
            prev = re.sub(r"s$", "", segs[i - 1]) if i else "id"
            info = {"field": f"{prev or 'id'}_id", "location": "path", "position": i, "sample": s,
                    "kind": dk if dk in ("dependency", "session") else "parameter", "label": ""}
            if dk in ("dependency", "session"):
                info["source"] = deps["path"]["from_response_path"]
            out[f"path.{i}"] = info

    for h, v in c["req_headers"].items():
        if TOKEN_HEADER.search(h):
            dk = dep_kind("header." + h)
            out["header." + h] = {"field": h, "location": "header", "sample": "<opaque>" if len(v) > 12 else v,
                                  "prefix": (re.match(r"^(Bearer|Token|Basic)\s+", v) or [""])[0],
                                  "kind": dk if dk in ("dependency", "session") else "constant",
                                  **({"source": deps["header." + h]["from_response_path"]} if dk in ("dependency", "session") else {})}
    for f in out.values():   # long opaque values are not stored: the runner takes them fresh
        if isinstance(f.get("sample"), str) and len(f["sample"]) > 200:
            f["sample"] = f"<opaque {len(f['sample'])}>"
        if f.get("kind") != "parameter" or any(len(str(x)) > 200 for x in f.get("values") or []):
            f.pop("values", None)
    return out


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("capture_dir")
    ap.add_argument("--task", default="")
    ap.add_argument("--task-file")
    ap.add_argument("--actions", default="", help="business actions, comma separated")
    ap.add_argument("--site", default="")
    ap.add_argument("--window-ms", type=int, default=3000)
    ap.add_argument("--min-critical", type=float, default=0.5)
    ap.add_argument("--no-jev", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--dump-jev", help="write here (jsonl) the exact body that would be sent to Jev for each request")
    a = ap.parse_args()
    task = open(a.task_file, encoding="utf-8").read() if a.task_file else a.task
    biz = [x.strip() for x in a.actions.split(",") if x.strip()]
    if not biz and task:   # the action list may come at the end of the task description
        m = re.search(r"(?:business actions|acciones de negocio)\**\s*(?:\([^)]*\))?\s*:?\**\s*:?\s*\n?(.+)", task, re.I)
        if m:
            biz = [x.strip(" .*") for x in m.group(1).split(",") if x.strip(" .*")]

    entries, actions = load(a.capture_dir)
    site = a.site or next((urlsplit(x["page"]).netloc for x in actions if x.get("page", "").startswith("http")), None) \
        or urlsplit(entries[0]["request"]["url"]).netloc
    kept, dropped = universal_filter(entries, site)
    secret_vals = [os.environ.get("DADI_PASS", "")]
    user_vals = [os.environ.get("DADI_USER", "")]

    calls = []
    for e in kept:
        req, res = e["request"], e["response"]
        t = iso_ms(e["startedDateTime"])
        kind, b = parse_body(req)
        if isinstance(b, (dict, list)):
            b = U.mask_secrets(b, secret_vals, user_vals)
        rtxt, rraw = body_text(res.get("content"))
        try:
            rj = json.loads(rtxt) if rtxt.strip()[:1] in ("{", "[") else None
        except Exception:
            rj = None
        rh = [(h["name"], h["value"]) for h in res.get("headers", [])]
        sp = urlsplit(req["url"])
        qh = {h["name"].lower(): h["value"] for h in req.get("headers", []) if h["name"].lower() not in ("cookie", "user-agent")}
        calls.append({
            "t": t, "idx": e["_idx"], "run": e["_run"], "method": req["method"].upper(), "url": req["url"], "scheme": sp.scheme,
            "host": sp.netloc, "path": U.template_path(sp.path), "req_headers": qh, "referer": qh.get("referer"),
            "content_type": (req.get("postData") or {}).get("mimeType") or qh.get("content-type"),
            "req_kind": kind, "req_body": b, "status": res.get("status"), "res_headers": rh,
            "res_hdr": {k.lower(): v for k, v in rh}, "res_mime": (res.get("content") or {}).get("mimeType", ""),
            "res_json": rj, "res_text": rtxt, "res_size": len(rraw),
            "sends_secret": U.SECRET_MARK in json.dumps(b, ensure_ascii=False) if b else False,
            "ui_action": action_label(correlate(t, e["_run"], actions, a.window_ms)),
        })
    # polling (universal): the same request repeated at regular intervals, or a repeated GET with only a cache-buster
    groups = {}
    for c in calls:
        sig = json.dumps(redact(c["req_body"]), sort_keys=True, default=str) if c["req_body"] is not None else ""
        groups.setdefault((c["method"], c["host"], sig) if sig and sig != "{}" else (c["method"], c["host"], c["path"]), []).append(c)
    for key_, cs in groups.items():
        if all(re.search(r"<html|<!doctype", c["res_text"][:500], re.I) for c in cs):
            for c in cs:   # a full page opened again is navigation, not polling
                c["polling"] = False
            continue
        ts = [c["t"] for c in cs]
        gaps = [y - x for x, y in zip(ts, ts[1:])]
        regular = len(cs) >= 4 and (max(gaps) - min(gaps)) < 0.6 * (sum(gaps) / len(gaps)) + 500
        polling = regular or (len(cs) >= 4 and len(key_) == 3 and key_[2] not in (c["path"] for c in cs))
        busted = len(cs) >= 2 and all(c["method"] == "GET" and parse_qsl(urlsplit(c["url"]).query) and
                                      all(is_timestamp(k, v, c["t"]) for k, v in parse_qsl(urlsplit(c["url"]).query)) for c in cs)
        for c in cs:
            c["polling"] = polling or busted
    for i, c in enumerate(calls):
        c["prev"] = f"{calls[i-1]['method']} {urlsplit(calls[i-1]['url']).path}" if i else None
        c["next"] = f"{calls[i+1]['method']} {urlsplit(calls[i+1]['url']).path}" if i + 1 < len(calls) else None
    find_dependencies(calls)

    if a.dump_jev:
        with open(a.dump_jev, "w", encoding="utf-8") as f:
            for c in calls:
                f.write(json.dumps({"har_index": c["idx"], "body": jev_body(c, task, biz, "typesafe/jev-latest")}, ensure_ascii=False) + "\n")
    key = os.environ.get("OPENROUTER_API_KEY")
    model = os.environ.get("DADI_JEV_MODEL", "typesafe/jev-latest")

    def decide(c):
        if c["polling"] or not key or a.no_jev:
            return baseline(c, biz)
        try:
            return jev(c, task, biz, model, key)
        except Exception as ex:
            print(f"jev failed on #{c['idx']}, using the baseline: {ex}", file=sys.stderr)
            return baseline(c, biz)
    with ThreadPoolExecutor(a.workers) as pool:
        for c, d in zip(calls, pool.map(decide, calls)):
            c["decision"] = d
            c["critical"] = d["critical"] >= a.min_critical and d["role"] != "noise"

    # dependency closure: whatever feeds a critical request is critical too
    changed = True
    while changed:
        changed = False
        for c in calls:
            if c["critical"]:
                for d in c["depends_on"]:
                    src = calls[d["from_call"]]
                    if not src["critical"]:
                        src["critical"] = changed = True
                        src["critical_reason"] = f"feeds #{c['idx']} {c['method']} {urlsplit(c['url']).path} ({d['field'][:40]})"
                        if not src["decision"]["business_action"]:
                            src["decision"]["business_action"] = c["decision"]["business_action"]

    out = build_mapping(calls, site, dropped, entries, kept, key and not a.no_jev)
    per_req = [{"index": c["idx"], "critical": c["critical"], "role": c["decision"]["role"], "verb": c["decision"]["verb"],
                "business_action": c["decision"]["business_action"], "p_critical": c["decision"]["critical"],
                "decided_by": c["decision"]["source"]} for c in calls]
    od = a.capture_dir
    json.dump(sorted(per_req, key=lambda r: r["index"]), open(os.path.join(od, "decisions_per_request.json"), "w"), indent=1, ensure_ascii=False)
    fp = os.path.join(a.capture_dir, "forms.json")
    if os.path.exists(fp):  # from the explorer: write forms seen but not submitted (safe mode)
        out["unexecuted_forms"] = [f for f in json.load(open(fp, encoding="utf-8")) if not f.get("executed")]
        taken = {x["action_id"] for x in out["actions"].values()}
        for f in out["unexecuted_forms"]:
            aid = base = U.form_action_id(site, f)
            n = 2
            while aid in taken:   # the same form on two pages (e.g. edit customer 1 and 2): keep both, in order
                aid, n = f"{base}_{n}", n + 1
            f["action_id"] = aid
            taken.add(aid)
    json.dump(out, open(os.path.join(od, "mapping.json"), "w"), indent=2, ensure_ascii=False)
    open(os.path.join(od, "report.md"), "w").write(report(out))
    if not a.quiet:
        print(report(out))
    # final output: the team's integration definition v2 (research-code-daniel/docs/03) + replay.json for dadi-run
    import importlib.util
    spec = importlib.util.spec_from_file_location("to_definition", os.path.join(os.path.dirname(os.path.abspath(__file__)), "to_definition.py"))
    td = importlib.util.module_from_spec(spec); spec.loader.exec_module(td)
    try:
        definition, replay = td.build(out)
        json.dump(definition, open(os.path.join(od, "integration_definition.json"), "w", encoding="utf-8"), indent=2, ensure_ascii=False)
        json.dump(replay, open(os.path.join(od, "replay.json"), "w", encoding="utf-8"), indent=2, ensure_ascii=False)
        print(f"integration_definition.json: {len(definition['operations'])} operations "
              f"({sum(o['effect'] == 'write' for o in definition['operations'].values())} write), probe={definition['probe']['operation']}")
    except SystemExit as ex:
        print(ex)


def page_for(calls, i):
    """The HTML page where the form of request i lived: the latest HTML response with the same path as the
    referer or as the request itself; otherwise the latest HTML. Universal."""
    c = calls[i]
    want = [urlsplit(c["referer"]).path] if c.get("referer") else []
    want.append(urlsplit(c["url"]).path)
    last_html = None
    for j in range(i - 1, -1, -1):
        p = calls[j]
        if p["status"] and 200 <= p["status"] < 300 and ("<form" in p["res_text"] or "<input" in p["res_text"]):
            if urlsplit(p["url"]).path in want:
                return j
            last_html = j if last_html is None else last_html
    return last_html


def build_mapping(calls, site, dropped, entries, kept, by_jev):
    # login: the request that sends the password (universal)
    login_ids = {i for i, c in enumerate(calls) if c["sends_secret"]}
    used_ids = set()

    def unique_id(aid):   # two actions on the very same request signature: keep both, in order of appearance
        base, n = aid, 2
        while aid in used_ids:
            aid, n = f"{base}_{n}", n + 1
        used_ids.add(aid)
        return aid
    # step signatures to compare passes (same method, path and fields)
    def sig(c):
        bk = tuple(sorted(c["req_body"].keys())) if isinstance(c["req_body"], dict) else ()
        qk = tuple(sorted(k for k, _ in parse_qsl(urlsplit(c["url"]).query)))
        return (c["method"], c["host"], c["path"], bk, qk)
    sig_values = defaultdict(lambda: defaultdict(list))
    for c in calls:
        s = sig(c)
        if isinstance(c["req_body"], dict):
            for k, v in c["req_body"].items():
                sig_values[s][("body", k)].append(v if isinstance(v, (str, int, float, bool)) or v is None else json.dumps(v))
        for k, v in parse_qsl(urlsplit(c["url"]).query, keep_blank_values=True):
            sig_values[s][("query", k)].append(v)

    # instances: consecutive critical steps with the same action (no login or logout)
    instances = []
    for i, c in enumerate(calls):
        if not c["critical"] or i in login_ids or c["decision"]["role"] == "auth":
            continue
        name = c["decision"]["business_action"] or c["ui_action"] or f"{c['decision']['verb']} {c['path']}"
        if not instances or instances[-1]["action"] != name:
            instances.append({"action": name, "ids": []})
        instances[-1]["ids"].append(i)
    total = len(instances) or 1
    by_action = OrderedDict()
    for inst in instances:
        by_action.setdefault(inst["action"], []).append(inst)

    actions = OrderedDict()
    for name, insts in by_action.items():
        seqs = Counter(tuple(sig(calls[i]) for i in inst["ids"]) for inst in insts)
        best_seq, _ = max(seqs.items(), key=lambda kv: (kv[1], len(kv[0])))
        canon = next(inst for inst in insts if tuple(sig(calls[i]) for i in inst["ids"]) == best_seq)
        ids = canon["ids"]
        # a GET that only follows the previous step's redirect is not a step: the runner does it
        steps_ids = []
        for i in ids:
            c = calls[i]
            if steps_ids and c["method"] == "GET":
                p = calls[steps_ids[-1]]
                loc = p["res_hdr"].get("location")
                if p["status"] in (301, 302, 303, 307, 308) and loc and urlsplit(loc).path == urlsplit(c["url"]).path:
                    continue
            steps_ids.append(i)
        op_ids = set(steps_ids)
        steps_out = []
        for i in steps_ids:
            c = calls[i]
            pj = page_for(calls, i) if c["method"] != "GET" else None
            ctrls = U.parse_controls(calls[pj]["res_text"] + "\n" + U.partial_fragments(calls[pj]["res_text"])) if pj is not None else []
            fields_ = classify_fields(c, ctrls, sig_values[sig(c)], op_ids, login_ids)
            needs_page = c["method"] != "GET" and any(f["kind"] == "page_state" for f in fields_.values()) and \
                (pj is None or pj not in op_ids)
            page_url = None
            if needs_page:
                page_url = calls[pj]["url"] if pj is not None else (c["referer"] or c["url"])
            steps_out.append({
                "har_index": c["idx"], "method": c["method"], "url": f"{c['scheme']}://{c['host']}{c['path']}", "recorded_url": c["url"],
                "query": [k for k, _ in parse_qsl(urlsplit(c["url"]).query)], "path_template": c["path"],
                "content_type": c["content_type"] if c["method"] != "GET" else None, "body_kind": c["req_kind"],
                "headers": {k: v for k, v in c["req_headers"].items()
                            if k in ("x-requested-with", "faces-request", "x-microsoftajax", "accept") or TOKEN_HEADER.search(k)},
                "referer": c["referer"], "page": page_url,
                "verb": c["decision"]["verb"], "role": c["decision"]["role"], "p_critical": round(c["decision"]["critical"], 3),
                "decided_by": c["decision"]["source"], "critical_reason": c.get("critical_reason"),
                "body": redact(c["req_body"]), "ui_trigger": c["ui_action"],
                "status": c["status"], "response": {"mime": c["res_mime"], "bytes": c["res_size"],
                                                     "title": (re.search(r"<title>(.*?)</title>", c["res_text"], re.I | re.S) or [None, None])[1]},
                "fields": fields_,
                "depends_on": [{"field": d["field"], "from_har_index": calls[d["from_call"]]["idx"], "response_path": d["from_response_path"],
                                "in_operation": d["from_call"] in op_ids} for d in c["depends_on"]],
            })
        verbs = [st["verb"] for st in steps_out if st["verb"] in ("create", "update", "delete")]
        verb = verbs[-1] if verbs else (steps_out[-1]["verb"] if steps_out else "read")
        ms = U.main_step(steps_out)
        actions[name] = {"action_id": unique_id(U.action_id(site, verb, ms.get("path_template"), ms.get("fields"))),
                         "usage_pct": round(100 * len(insts) / total, 1), "count": len(insts),
                         "passes": len({calls[i]["run"] for inst in insts for i in inst["ids"]}), "verb": verb, "steps": steps_out}

    login = None
    if login_ids:
        i = min(login_ids)
        c = calls[i]
        pj = page_for(calls, i)
        ctrls = U.parse_controls(calls[pj]["res_text"]) if pj is not None else []
        fields_ = classify_fields(c, ctrls, {}, set(), set())
        for k, f in fields_.items():   # without the env var, the user is the visible field that is not the password
            if f["kind"] == "parameter" and (U.USER_NAME.search(f["field"]) or f.get("control") in ("text", "email")):
                f["kind"] = "user"
        login = {"har_index": c["idx"], "page": calls[pj]["url"] if pj is not None else c["referer"], "method": c["method"], "url": c["url"],
                 "content_type": c["content_type"], "body_kind": c["req_kind"], "fields": fields_,
                 "headers": {k: v for k, v in c["req_headers"].items() if k in ("x-requested-with", "accept", "content-type")}}
        # MCP connector compatibility (connector/src/catalog.ts): the login also goes as an action with role auth
        actions["log in"] = {"action_id": unique_id(U.action_id(site, "auth", c["path"], fields_)),
                             "usage_pct": 0, "count": 1, "passes": 1, "verb": "auth", "steps": [{
            "har_index": c["idx"], "method": c["method"], "url": c["url"], "recorded_url": c["url"], "query": [], "path_template": c["path"],
            "content_type": c["content_type"], "body_kind": c["req_kind"], "headers": {}, "referer": c["referer"], "page": login["page"],
            "verb": "auth", "role": "auth", "p_critical": 1.0, "decided_by": c["decision"]["source"], "critical_reason": None,
            "body": redact(c["req_body"]), "ui_trigger": c["ui_action"], "status": c["status"], "response": {}, "fields": fields_,
            "depends_on": []}]}
    return {"site": site, "origin": f"{calls[0]['scheme']}://{site}" if calls else f"https://{site}",
            "decided_by": "jev" if by_jev else "baseline",
            "stats": {"har_entries": len(entries), "after_universal_rules": len(kept), "dropped": dropped,
                      "critical": sum(c["critical"] for c in calls), "passes": len({c["run"] for c in calls}),
                      "jev_cost": round(sum((c["decision"].get("cost") or 0) for c in calls), 6)},
            "login": login, "actions": actions}


def report(out):
    s = out["stats"]
    lines = [f"# Mapping of {out['site']} (decided by: {out['decided_by']})", "",
             f"{s['har_entries']} requests in the HAR, {s['after_universal_rules']} after universal rules, {s['critical']} critical.",
             f"Dropped by universal rules: {s['dropped']}", ""]
    if out.get("login"):
        lg = out["login"]
        lines.append(f"Login: {lg['method']} `{lg['url']}` (page {lg['page']}); fields: " +
                     ", ".join(f"{f['field'][-30:]}={f['kind']}" for f in lg["fields"].values()))
        lines.append("")
    for name, a in sorted(out["actions"].items(), key=lambda kv: -kv[1]["usage_pct"]):
        lines.append(f"## {name}  (`{a.get('action_id')}`, verb: {a['verb']}, usage {a['usage_pct']}%)")
        for st in a["steps"]:
            why = f" [{st['critical_reason']}]" if st["critical_reason"] else ""
            lines.append(f"- #{st['har_index']} **{st['method']}** `{st['url'][:110]}` {st['role']}/{st['verb']} p={st['p_critical']}{why}")
            params = [f"{(f.get('label') or f['field'])[:30]}" for f in st["fields"].values() if f["kind"] == "parameter"]
            others = Counter(f["kind"] for f in st["fields"].values() if f["kind"] != "parameter")
            lines.append(f"  - parameters: {', '.join(params) or '-'}; other fields: {dict(others) or '-'}" +
                         (f"; opens first {st['page'][:80]}" if st.get("page") else ""))
        lines.append("")
    pend = out.get("unexecuted_forms") or []
    if pend:
        lines.append("## Write forms detected but not submitted (safe mode)")
        for f in pend:
            names = ", ".join(x["name"] for x in f["fields"] if x["name"])[:120]
            lines.append(f"- **{f['method']}** `{f['action']}` on \"{f['page_title']}\" button {f['submits'][:2]} fields: {names}"
                         f" (`{f.get('action_id')}`)")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
