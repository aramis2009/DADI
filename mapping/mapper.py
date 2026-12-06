#!/usr/bin/env python3
"""DADI generalist mapping: HAR (+ optional action log) + description of the person's job -> business actions.

Principle: the code only holds universal rules (valid for any site and stack, in universal.py).
Everything that depends on the site is decided by a Decisions API (OpenAI gpt-6-luna, or Jev) from the HAR and the task.

  1. Universal rules: drop static assets, trackers and telemetry (har2sdk list), preflights, 304s, polling.
  2. Each remaining request is described compactly (method, URL with generic ids, body with opaque tokens
     trimmed, summarized response, UI action if there is a log).
  3. The decider answers per request: role, whether it is critical, the real verb (create/read/update/delete/auth) and
     which business action of the task it belongs to. Without a key, a universal baseline (for comparison).
  4. Dependency closure: if a critical request uses a value that came from another response (token, id,
     ViewState or a hidden input), that other request is critical too.
  5. Fields: every field of every step is classified with universal rules: parameter (typed by the person),
     page_state (hidden, taken fresh from the page), dependency (comes from an earlier response), session,
     button, constant, timestamp or secret. When the HAR has two passes with different inputs
     (capture.js --repeat=2), the variation between passes decides.
  6. Groups steps into business actions in order, computes usage % and the login, and writes
     mapping.json, integration_definition.json and replay.json (for dadi-run).

Usage:
  python3 mapper.py capture/ --task-file task.md --actions "create dispatch guide,void dispatch guide,..."
  --decider auto|openai|jev|rules (deciders.py). OPENAI_API_KEY enables OpenAI, OPENROUTER_API_KEY enables Jev; both can
  live in mapping/.env. Without a key the universal baseline decides.
Standard library only. Passwords never end up in the artifacts (DADI_PASS, or by field name).
"""
import argparse, base64, json, os, re, sys, urllib.request
from collections import OrderedDict, Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit, parse_qsl

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import universal as U  # noqa: E402
import deciders as D  # noqa: E402
import envfile  # noqa: E402
import registry as R  # noqa: E402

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
# Verbs of the action list the person gives (language, not site). Only the baseline (no decider) uses them.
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
            actions += [dict(json.loads(line), _run=run, _line_index=i)
                        for i, line in enumerate(open(ap, encoding="utf-8")) if line.strip()]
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
            reason = "no_http"
        elif method == "OPTIONS":
            reason = "preflight"
        elif U.is_tracker_host(sp.netloc):
            reason = "tracker"
        elif U.first_party_telemetry(method, sp.netloc, sp.path, sp.query, res.get("status"), rtxt, rj) or \
                U.timing_beacon({**dict(parse_qsl(sp.query, keep_blank_values=True)), **beacon_body(req)}):
            reason = "telemetry"
        elif U.antibot(sp.path):
            reason = "antibot"
        elif U.language_switch(method, sp.path, sp.query, res.get("status")):
            reason = "language_switch"
        elif method in ("GET", "HEAD") and (U.STATIC_EXT.search(sp.path) or U.STATIC_MIME.search(mime) or U.static_document(sp.path, sp.query)):
            reason = "static"
        elif site_host and site_of(sp.netloc) != site_of(site_host) and site_of(sp.hostname) != site_of(site_host):
            reason = "third_party"
        elif res.get("status") in (0, -1):
            reason = "failed"
        elif method == "GET" and res.get("status") in (204, 304):
            reason = "no_content"
        else:
            kept.append(e)
            continue
        e["_filter_reason"] = reason
        dropped[reason] += 1
    return kept, dict(dropped)


def beacon_body(req):
    kind, body = parse_body(req)
    return body if kind == "form" and isinstance(body, dict) else {}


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
    """Readable body for the decider and the report: trims opaque tokens, caps size."""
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
        visible = re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", t, flags=re.I | re.S))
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
        return "intent: " + re.sub(r"\s+", " ", str(a["intent"])).strip()
    if a["kind"] in ("navigate", "start"):
        return f"navigation to {urlsplit(a['page']).path}"
    el = a.get("el", {})
    txt = el.get("text") or el.get("field_label") or el.get("name") or el.get("id") or el.get("tag")
    if isinstance(txt, str):
        txt = re.sub(r"\s+", " ", txt).strip()
    return f"{a['kind']} on {el.get('tag')} \"{txt}\""


def request_trigger(entry, recorded, actions, referer, t, window):
    initiator = entry.get("_initiator") or {}
    if initiator.get("type") in ("parser", "preload", "preflight"):
        return None
    req = entry["request"]
    url, method = req["url"], req["method"].upper()
    def normalized(value, base=url, path_only=False):
        if not isinstance(value, str) or not value:
            return None
        try:
            parsed = urlsplit(urljoin(base, value))._replace(fragment="")
            if parsed.scheme not in ("http", "https"):
                return None
            return parsed._replace(query="") if path_only else parsed
        except ValueError:
            return None
    destination = normalized(url)
    if not destination:
        return None

    def event_target(event):
        el = event.get("el") or {}
        page = event.get("page") or url
        if event["kind"] in ("navigate", "start"):
            return normalized(event.get("page")), destination
        href = el.get("href") or event.get("href")
        if href:
            return normalized(href, page), destination
        form = el.get("form")
        if form and el.get("type") in ("submit", "image"):
            return normalized(form, page, method == "GET"), normalized(url, path_only=method == "GET")
        return None, destination

    def target_matches(event):
        target, request = event_target(event)
        return target is not None and target == request

    def has_no_target(event):
        return event_target(event)[0] is None

    recent = [a for a in actions if a["_run"] == entry["_run"] and
              (not entry.get("_dadiPass") or a.get("pass") in (None, entry["_dadiPass"])) and
              -150 <= t - a["t"] <= window]
    controls = ("click", "submit", "change", "key")
    chosen, source = None, None
    if recorded in recent and (target_matches(recorded) or recorded["kind"] in controls and has_no_target(recorded)):
        chosen, source = recorded, "target" if target_matches(recorded) else "recorded"
        if recorded["kind"] == "submit":
            click = next((a for a in reversed(recent[:recent.index(recorded)]) if
                          a["kind"] == "click" and 0 <= recorded["t"] - a["t"] <= 150 and
                          a.get("page") == recorded.get("page") and target_matches(a)), None)
            if click:
                chosen, source = click, "submit_control"
    else:
        source_page = normalized(referer or initiator.get("url"))
        chosen = next((a for a in reversed(recent) if a["kind"] in (*controls, "navigate", "start") and
                       target_matches(a)), None)
        if chosen:
            source = "target"
        elif source_page is not None:
            chosen = next((a for a in reversed(recent) if a["kind"] in ("click", "submit", "key") and has_no_target(a) and
                           normalized(a.get("page")) == source_page), None)
            if chosen:
                source = "referer" if referer else "initiator"
    if not chosen:
        return None
    el = chosen.get("el") or {}
    label = el.get("field_label") or (el.get("text") if el.get("tag") != "form" else None)
    control = {key: el[key] for key in ("selector", "tag", "type", "id", "name") if isinstance(el.get(key), str) and el[key]}
    if isinstance(label, str) and label:
        control["label"] = label
    return {"run": entry["_run"], "action_index": chosen["i"] if type(chosen.get("i")) is int else chosen["_line_index"],
            "kind": chosen["kind"],
            "source": source, **({"control": control} if control else {})}


def observed_filter(event, url, method, resource_type, t, window):
    if not event or event["kind"] != "intent" or event.get("effect") != "read" or not -150 <= t - event["t"] <= window:
        return False
    target = urlsplit(url)
    if event.get("navigation_action"):
        source = urlsplit(event.get("page", ""))
        return (method == "GET" and resource_type == "document" and bool(target.query)
                and (source.scheme, source.netloc) == (target.scheme, target.netloc)
                and urlsplit(event["navigation_action"])._replace(fragment="") == target._replace(fragment=""))
    if event.get("form_action"):
        action = urlsplit(event["form_action"])
        return (event.get("form_method") == method and (action.scheme, action.netloc, action.path) ==
                (target.scheme, target.netloc, target.path) and (method == "GET" or action.query == target.query))
    legacy = re.fullmatch(r'form ".*" (GET|POST) (/.*)', event.get("intent", ""))
    return bool(legacy and legacy[1] == method and legacy[2] == target.path and resource_type == "document")


# ---------------------------------------------------------------- dependencies (universal)
TOKEN_HEADER = re.compile(r"token|csrf|xsrf|authorization|api-key|apikey", re.I)


def request_values(c):
    sp = urlsplit(c["url"])
    vals = [(f"path.{i}", s) for i, (s, t) in enumerate(zip(sp.path.split("/"), c["path"].split("/"))) if t == "{id}"]
    vals += [("query." + k, v) for k, v in parse_qsl(sp.query)]
    if isinstance(c["req_body"], (dict, list)):
        vals += [("body." + p, v) for p, v in U.leaf_values(c["req_body"])]
    for h, v in c["req_headers"].items():
        if TOKEN_HEADER.search(h):
            vals.append(("header." + h, re.sub(r"^(Bearer|Token|Basic)\s+", "", v)))
    return vals


def target_links(c):
    links = [m[2] for m in re.finditer(r"""\bhref\s*=\s*(["'])(.*?)\1""", c["res_text"], re.I)]
    if c["res_hdr"].get("location"):
        links.append(c["res_hdr"]["location"])
    out = set()
    for link in links:
        try:
            out.add(urlsplit(urljoin(c["url"], U._unescape(link)))._replace(fragment="").geturl())
        except ValueError:
            continue
    return out


def consumes(field, rpath, value, source, consumer):
    if rpath.startswith(("html.link.", "location.")):
        return field.startswith(("query.", "path.")) and urlsplit(consumer["url"])._replace(fragment="").geturl() in source["target_links"] \
            and (not rpath.startswith("location.") or 300 <= (source["status"] or 0) < 400) \
            and (not rpath.startswith("html.link.") or not consumer["referer"] or consumer["referer"] == source["url"]) \
            and (field.startswith("path.") or field[6:] == rpath.removeprefix("html.link.").removeprefix("location."))
    if rpath == "set-cookie":
        return False
    field_name = re.sub(r"^(body|query|header)\.", "", field).lower()
    if rpath.startswith(("html.input.", "xml.update.", "delta.")):
        name = re.sub(r"^(html\.input|xml\.update|delta)\.", "", rpath).lower()
        return field.startswith(("body.", "query.")) and field_name == name and (
            TOKEN_HEADER.search(name) or name.startswith(("__", "javax.faces.", "jakarta.faces.")) or (
                (source["url"] == consumer["referer"] or urlsplit(source["url"]).path == urlsplit(consumer["url"]).path) and
                any(control["name"].lower() == name and control["type"] == "hidden" for control in U.parse_controls(source["res_text"]))))
    name = re.split(r"[.\[\]]", rpath.rstrip("]"))[-1].lower()
    identifier = re.search(r"(?:^|[_-])(?:id|key|rut|uuid|guid)$|(?:Id|ID)$|token|csrf|xsrf", rpath)
    return bool(identifier or TOKEN_HEADER.search(name)) and (
        field_name == name or field.startswith("path.") or (field.startswith("header.") and TOKEN_HEADER.search(name))) \
        and (value.isascii() and value.isdigit() or len(value) >= 8)


def find_dependencies(calls):
    seen = defaultdict(list)
    for i, c in enumerate(calls):
        deps = []
        c["target_links"] = target_links(c)
        scope = (c["run"], c.get("capture_pass"))
        for field, v in request_values(c):
            if len(v) < 4 or v.lower() in ("true", "false", "null", "none") or v in (U.SECRET_MARK, U.USER_MARK):
                continue
            for j, rpath in reversed(seen[(*scope, v)]):
                if consumes(field, rpath, v, calls[j], c):
                    deps.append({"field": field, "from_call": j, "from_response_path": rpath})
                    break
        c["depends_on"] = deps
        for p, v in U.response_values(c["res_text"], c["res_mime"], c["res_headers"]):
            seen[(*scope, v)].append((i, p))
    return calls


# ---------------------------------------------------------------- decision: Decisions API (deciders.py) or universal baseline
def words(t):
    return {w for w in re.findall(r"[a-záéíóúñ]{4,}", (t or "").lower())}


def title_of(html):
    m = re.search(r"<title\b[^>]*>(.*?)</title>", html, re.I | re.S)
    return U._unescape(m[1]).strip()[:200] if m else ""


def task_terms(text):
    return {w[:5] for w in words(U._unescape(text))} - {
        "https", "porta", "pagin", "page", "para", "from", "with", "busca", "consu", "searc", "list",
        "mostr", "resul", "cargo", "datos", "using", "sobre", "duran",
    }

def acronyms(text):
    return {w.lower() for w in re.findall(r"(?<!\w)[A-Z]{2,3}(?!\w)", U._unescape(text))}

def result_rows(html):
    tables = []
    results = defaultdict(list)
    pos = 0
    for m in re.finditer(r"</?table\b[^>]*>", html, re.I):
        if tables:
            tables[-1].append(html[pos:m.start()])
        pos = m.end()
        if m[0].lower().startswith("<table"):
            tables.append([])
        elif tables:
            headings, rows = False, defaultdict(list)
            for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", "".join(tables.pop()), re.I | re.S):
                if re.search(r"<(?:input|select|textarea|button)\b", row, re.I):
                    continue
                cells = re.findall(r"<(td|th)\b[^>]*>(.*?)</\1>", row, re.I | re.S)
                values = [U._unescape(re.sub(r"<[^>]+>", "", s)).strip() for _, s in cells]
                if len(cells) < 2 or not all(values):
                    continue
                if any(tag.lower() == "th" for tag, _ in cells):
                    headings = True
                else:
                    rows[len(cells)].append(values)
            for width, values in rows.items():
                if len(values) >= (1 if headings else 3):
                    results[width].extend(values)
    return results


def has_result_rows(html):
    return bool(result_rows(html))


def html_evidence(c, task, actions=()):
    submitted = c.get("ui_filter", False)
    if (c["method"] != "GET" and not submitted) or "html" not in c["res_mime"].lower() or not 200 <= (c["status"] or 0) < 300:
        return {}
    html = re.sub(r"<(script|style|nav|footer|header)\b[^>]*>.*?</\1>", " ", c["res_text"], flags=re.I | re.S)
    title = title_of(c["res_text"])
    tables = U.html_tables(html, max_rows=2)
    has_form = bool(re.search(r"<form\b", html, re.I))
    lists = []
    files = re.compile(r"\.(?:pdf|docx?|xlsx?|odt|ods|csv|rtf)$", re.I)
    for m in re.finditer(r"<(ul|ol)\b[^>]*>(.*?)</\1>", html, re.I | re.S):
        items = re.findall(r"<li\b[^>]*>(.*?)</li>", m[2], re.I | re.S)
        linked = defaultdict(set)
        documents = set()
        hrefs = re.findall(r"""\bhref\s*=\s*["']([^"']+)["']""", m[2], re.I)
        for href in hrefs:
            path, _, query = U._unescape(href).split("#")[0].partition("?")
            if files.search(path):
                documents.add(path)
            if query:
                linked[(path, tuple(k for k, _ in parse_qsl(query)))].add(query)
        descriptive = sum(bool(re.sub(r"<[^>]+>", "", re.sub(r"<a\b[^>]*>.*?</a>", "", item, flags=re.I | re.S)).strip()) for item in items)
        prose = descriptive >= 2 and (m[1].lower() == "ol" or submitted)
        if len(items) >= 2 and (prose or len(documents) >= 2 or any(len(values) >= 2 for values in linked.values())):
            lists.append(m[0])
    sp = urlsplit(c["url"])
    subjects = [acronyms(action) for action in actions]
    focus = set().union(*subjects) if subjects and all(subjects) else set()
    terms = focus or task_terms(" ".join([task, *actions]))
    def matching(text):
        plain = re.sub(r"<[^>]+>", " ", text)
        return sorted(terms & (acronyms(plain) if focus else task_terms(plain)))
    headings = [h for h in re.findall(r"<h[1-6]\b[^>]*>(.*?)</h[1-6]>", html, re.I | re.S)
                if U._unescape(re.sub(r"<[^>]+>", "", h)).strip().lower() != title.lower()]
    context = " ".join((*headings, sp.path, " ".join(k for k, _ in parse_qsl(sp.query))))
    matched = matching(" ".join((context, *(" ".join(t[0]) for t in tables), *(x[:1000] for x in lists[:3]))))
    targeted = c.get("targeted_ui", False)
    document = c.get("resource_type") == "document"
    files_linked = set(re.findall(
        r"""\bhref\s*=\s*["']([^"']+\.(?:pdf|docx?|xlsx?|odt|ods|csv|rtf)(?:[?#][^"']*)?)["']""", html, re.I))
    document_index = bool(tables and len(files_linked) >= 2)
    semantic_values = bool(re.search(r"<(?:output|data|dd)\b[^>]*>\s*[^<\s]", html, re.I))
    structured = bool(tables or lists or semantic_values)
    filter_result = bool(submitted and (has_result_rows(html) or lists or len(files_linked) >= 2))
    if c["method"] != "GET" and not filter_result:
        return {}
    payload = re.sub(r"<(head|h[1-6])\b[^>]*>.*?</\1>", " ", html, flags=re.I | re.S)
    visible = U._unescape(re.sub(r"<[^>]+>", " ", payload))
    content = re.sub(r"<(select|button)\b[^>]*>.*?</\1>", " ", payload, flags=re.I | re.S)
    fields = {U._unescape(re.sub(r"<[^>]+>", "", value)).strip()
              for value in re.findall(r"<(?:span|tr)\b[^>]*>([^<>]+)</(?:span|tr)>", content, re.I)}
    query_values = {v for _, v in parse_qsl(sp.query)}
    rendered_fields = bool(query_values and len(fields - query_values - {""}) >= 2)
    supported = matched or (semantic_values and matching(visible)) or echoes_query(visible, query_values)
    result = bool(filter_result or document_index or rendered_fields or (structured and (
        supported and (c.get("resource_type") not in ("fetch", "xhr") or matching(context)) or
        not task.strip() and not actions and document and title)))
    return {"title": title, "tables": len(tables), "lists": len(lists), "has_form": has_form,
            "task_terms": matched, "targeted_ui": targeted, "document_index": document_index, "task_result": result,
            **({"filter_result": True} if filter_result else {})}


def mark_linked_records(calls):
    selected = defaultdict(list)
    visited = defaultdict(set)

    def text(value):
        return " ".join(U._unescape(re.sub(r"<[^>]+>", " ", value)).lower().split())

    for i, c in enumerate(calls):
        url = capture_url(c["url"])
        scope = (c["run"], c.get("capture_pass"))
        html = c["res_text"]
        evidence = c["html_evidence"]
        if evidence and (sources := selected.get((*scope, url))):
            content = re.sub(r"<(head|script|style|nav|footer|header)\b[^>]*>.*?</\1>", " ", html, flags=re.I | re.S)
            headings = re.findall(r"<(h[1-6]|span)\b[^>]*>(.*?)</\1>", content, re.I | re.S)
            titles = {text(value) for _, value in headings}
            matching_sources = [src for src, labels in sources if labels & titles]
            if matching_sources:
                evidence["task_result"] = True
                c["record_links_from"] = [calls[src]["idx"] for src in matching_sources]
                for src in matching_sources:
                    visited[src].add(url)
        if not successful(c) or "html" not in c["res_mime"]:
            continue
        links = defaultdict(lambda: defaultdict(set))
        for _, href, value in re.findall(r"""<a\b[^>]*\bhref\s*=\s*(["'])(.*?)\1[^>]*>(.*?)</a>""", html, re.I | re.S):
            target = capture_url(U._unescape(href), c["url"])
            if target and url and target[:3] == url[:3] and target[-1] and (label := text(value)):
                links[target[:-1]][target].add(label)
        for targets in links.values():
            if len(targets) > 1:
                for target, labels in targets.items():
                    selected[(*scope, target)].append((i, labels))
    for i, targets in visited.items():
        if len(targets) >= 2:
            calls[i]["linked_records_followed"] = len(targets)


def guess_action(text, business_actions):
    best, score = None, 0
    tw = words(text)
    for b in business_actions:
        sc = len(words(b) & tw)
        if sc > score:
            best, score = b, sc
    return best


# POSTs that do not write, by universal naming (any stack, any language of the code): only the baseline uses them.
SUGGEST = re.compile(r"suggest|autocomplet|typeahead|complete_?query|sugerenc", re.I)
QUERY_POST = re.compile(r"(^|[/_.-])(search|query|lookup|find|filter|buscar|busqueda|búsqueda|consulta|calcul\w*|simula\w*|cotiza\w*|quote|preview|estimate)([/_.-]|$)", re.I)
QUERY_KEY = re.compile(r"(^|[_:.\]])(q|query|term|keywords?|searchText|search)$", re.I)
RESOURCE_PHASE = re.compile(r"(^|&)p_p_lifecycle=2(&|$)")   # Liferay resource phase: serves data, never an action


READ_FORM = re.compile(r"search|buscar|busca|query|filtr|consult|find|lookup|calcul|convert|simula|estimat|indicador", re.I)
FEEDBACK = re.compile(r"\b(?:feedback|satisfaction|satisfacci[oó]n|opini[oó]n|site\s+survey|encuesta\s+(?:del?\s+)?(?:sitio|web))\b", re.I)


def incidental_form(f, task):
    purpose = " ".join(str(x or "") for x in (f.get("id"), f.get("title"), *(f.get("submits") or [])))
    return bool(FEEDBACK.search(re.sub(r"[_-]+", " ", purpose)) and
                not re.search(r"\b(?:feedback|survey|encuesta|satisfaction|satisfacci[oó]n)\b", task, re.I))


def form_effect(f, editable):
    """The effect of a form the explorer did not submit: read only by its words, and never when it destroys or its button or
    name says it saves (in safe mode those are exactly the forms the explorer skipped as risky)."""
    text = " ".join([f.get("id") or "", f.get("action") or "", *(f.get("submits") or []), *(x["name"] for x in editable)])
    label = " ".join([f.get("id") or "", *(f.get("submits") or [])])
    looks_read = READ_FORM.search(text) or RESOURCE_PHASE.search(urlsplit(f.get("action") or "").query)
    return "read" if looks_read and not U.DESTRUCTIVE.search(text) and not U.WRITE_LABEL.search(label) else "write"


def query_path(path):
    """A query by its path, unless the path itself says it saves, creates or destroys (/cotizacion/guardar, /busqueda/eliminar)."""
    return bool(QUERY_POST.search(path)) and not U.DESTRUCTIVE.search(path) and not U.WRITE_LABEL.search(re.sub(r"[/_.-]+", " ", path))


def body_keys(c):
    return list(c["req_body"].keys()) if isinstance(c["req_body"], dict) else []


def partial_interaction(c):
    """Recognize UI mechanics from structured postback events, not the page URL."""
    body = c["req_body"]
    if c["method"] != "POST" or not isinstance(body, dict):
        return None
    for prefix in ("javax.faces.", "jakarta.faces."):
        source = body.get(prefix + "source")
        if body.get(prefix + "partial.ajax") != "true" or not isinstance(source, str) or not source:
            continue
        event = body.get(prefix + "behavior.event")
        if source + "_query" in body and body.get(prefix + "partial.render") == source:
            return "autocomplete"
        if source + "_pagination" in body and body.get(prefix + "partial.render") == source:
            return "pagination"
        if event == "rowSelect" and source + "_instantSelection" in body:
            return "row_selection"
        if event in ("change", "valueChange") and re.fullmatch(
                r"\s*<select\b[^>]*>.*?</select>\s*[^<>]*", U.partial_fragments(c["res_text"]), re.I | re.S):
            return "dependent_select"
        if re.match(r"poll(?:[A-Z_]|$)", source.rsplit(":", 1)[-1]):
            return "timer"
    target = body.get("__EVENTTARGET")
    if body.get("__ASYNCPOST") == "true" and isinstance(target, str):
        if re.match(r"tmr(?:[A-Z_]|$)", target.rsplit("$", 1)[-1]):
            return "timer"
        panel = re.search(r"\|updatePanel\|[^|]+\|([^|]*)\|", c["res_text"])
        if target in body and panel and re.fullmatch(r"\s*<select\b[^>]*>.*?</select>\s*", panel[1], re.I | re.S):
            return "dependent_select"
    return None


DIALOG = re.compile(r"""^\s*<[\w-]+\s+[^>]*\b(?:class=["'][^"']*\b(?:ui-dialog|modal)\b|role=["'](?:alertdialog|dialog)["'])""", re.I)


def opens_dialog(c):
    """Distinguish a dialog-only partial response from a command that returned a result."""
    body, text = c["req_body"], c["res_text"]
    if c["method"] != "POST" or not 200 <= (c["status"] or 0) < 300 or not isinstance(body, dict):
        return False
    if any(body.get(prefix + "partial.ajax") == "true" for prefix in ("javax.faces.", "jakarta.faces.")):
        if not re.search(r"<partial-response\b", text) or re.search(r"<(?:redirect|error|insert|delete|attributes)\b", text):
            return False
        updates = re.findall(r"""<update\b[^>]*\bid=["']([^"']+)["'][^>]*>(.*?)</update>""", text, re.S)
        content = [(key, value) for key, value in updates if not re.search(r"(?:javax|jakarta)\.faces\.ViewState", key)]
        return len(content) == 1 and (bool(DIALOG.search(U.partial_fragments(content[0][1]))) or
                                      bool(re.match(r"(?:dlg|dialog)(?:[A-Z_]|$)", content[0][0].rsplit(":", 1)[-1])))
    if body.get("__ASYNCPOST") == "true":
        panels = re.findall(r"\|updatePanel\|[^|]+\|([^|]*)", text)
        return len(panels) == 1 and bool(DIALOG.search(panels[0]))
    return False


def image_postback(c):
    """A postback to the same page from an image button (it sends the click coordinates name.x / name.y) that answers that
    page again with data and no message: paging, a year or a filter picked on the page, not a write. Universal."""
    keys = body_keys(c)
    if not any(k.endswith(".x") and k[:-2] + ".y" in keys for k in keys):
        return False
    if not c["referer"] or urlsplit(c["referer"]).path != urlsplit(c["url"]).path:
        return False
    if c["status"] != 200 or "html" not in c["res_mime"]:
        return False
    return len(U.html_tables(c["res_text"])) > 0 and not U.user_messages(U.html_messages(c["res_text"]))


def command_effect(c):
    """Read the invoked command rather than unrelated fields submitted with it."""
    body = c["req_body"]
    if c["method"] != "POST" or not isinstance(body, dict):
        return None
    argument = body.get("__EVENTARGUMENT")
    grid_command = re.fullmatch(r"(Edit|Update|Delete)\$\d+", argument, re.I) if isinstance(argument, str) else None
    if grid_command and body.get("__EVENTTARGET"):
        return {"edit": "prepare", "update": "update", "delete": "delete"}[grid_command[1].lower()]
    source = next((body.get(key) for key in ("__EVENTTARGET", "javax.faces.source", "jakarta.faces.source")
                   if isinstance(body.get(key), str) and body[key]), "")
    control = U.CONTROL_PREFIX.sub("", re.split(r"[$:]", source)[-1])
    if not control:
        control = urlsplit(c["url"]).path.rsplit("/", 1)[-1].split(".", 1)[0]
    tokens = U._snake(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", control)).split("_")
    verb = next((t for t in tokens if t not in ("confirm", "confirmar", "yes", "si")), "")
    if re.fullmatch(r"delete|remove|void|cancel\w*|anula\w*|elimin\w*|borrar", verb):
        return "delete"
    if re.fullmatch(r"update|change|edit|reschedule|actualiza\w*|modifica\w*|cambiar|reagend\w*", verb):
        return "update"
    if verb in ("save", "guardar") and 200 <= (c.get("status") or 0) < 300:
        fragments = U.partial_fragments(c["res_text"])
        if re.search(r">[^<>]*\b(?:updated|actualizad[oa]s?|modificad[oa]s?)\s*[.!]?\s*<", fragments, re.I):
            return "update"
    if re.fullmatch(r"search|find|query|lookup|filter|buscar|consultar|download|print|export\w*|descargar|imprimir", verb):
        return "read"
    if verb in ("create", "add", "crear", "agregar", "register", "registrar", "upload", "subir"):
        return "create"
    return None


def read_redirect(c):
    return (c["method"] in ("GET", "HEAD") and c.get("status") in (301, 302, 303, 307, 308)
            and bool(c.get("res_hdr", {}).get("location", "").strip()))


def file_response(c):
    disposition = c["res_hdr"].get("content-disposition", "").partition(";")[0].strip().lower()
    media_type = (c["res_hdr"].get("content-type") or c["res_mime"]).partition(";")[0].strip().lower()
    return (disposition == "attachment" or media_type in (
        "application/pdf", "application/octet-stream", "application/zip", "application/gzip",
        "application/msword", "application/vnd.ms-excel", "text/csv") or
        media_type.startswith(("application/vnd.openxmlformats-officedocument.", "application/vnd.oasis.opendocument.")))


def capture_url(value, base=""):
    if not value:
        return None
    try:
        parsed = urlsplit(urljoin(base, value))
        if parsed.scheme in ("http", "https") and parsed.hostname:
            port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
            return (parsed.scheme, parsed.hostname, port, parsed.path or "/", parsed.query)
    except ValueError:
        pass
    return None


def successful(c):
    return 200 <= (c["status"] or 0) < 300


def redirected_method(c):
    return ("GET" if c["status"] == 303 and c["method"] != "HEAD" or
            c["status"] in (301, 302) and c["method"] == "POST" else c["method"])


def redirect_chain(calls, start):
    chain = []
    i = start
    while calls[i]["status"] in (301, 302, 303, 307, 308):
        source = calls[i]
        origin = capture_url(source["url"])
        target = capture_url(source["res_hdr"].get("location"), source["url"])
        if not origin or not target or target[:3] != origin[:3]:
            return []
        method = redirected_method(source)
        scope = source["run"], source.get("capture_pass")

        def same_scope(c):
            return (c["run"], c.get("capture_pass")) == scope

        def producer(c):
            return (c["status"] in (301, 302, 303, 307, 308) and redirected_method(c) == method and
                    capture_url(c["res_hdr"].get("location"), c["url"]) == target)

        def destination(c, url):
            return c["method"] == method and url == target

        candidates = []
        boundary = len(calls)
        for j in range(i + 1, len(calls)):
            candidate = calls[j]
            if not same_scope(candidate):
                continue
            url = capture_url(candidate["url"])
            if producer(candidate):
                boundary = min(boundary, j)
            if destination(candidate, url):
                candidates.append(j)
            elif candidate["method"] == source["method"] and url == origin:
                break
        referred = [j for j in candidates if capture_url(calls[j].get("referer")) == origin]
        matches = referred or [j for j in candidates if j < boundary]
        if len(matches) != 1:
            return []
        if not referred:
            for earlier in reversed(calls[:i]):
                if not same_scope(earlier):
                    continue
                if destination(earlier, capture_url(earlier["url"])):
                    break
                if producer(earlier):
                    return []
        i = matches[0]
        chain.append(i)
    return chain if successful(calls[i]) else []


def mark_download_redirects(calls):
    for i, source in enumerate(calls):
        if not read_redirect(source) or not parse_qsl(urlsplit(source["url"]).query):
            continue
        chain = redirect_chain(calls, i)
        if not chain:
            continue
        dest = calls[chain[-1]]
        if ("download_redirect_from" not in dest and file_response(dest) and not any(
                d["from_call"] in (i, *chain) and d["from_response_path"].startswith("location.")
                for d in dest["depends_on"])):
            source["download_redirect_to"] = chain[-1]
            dest["download_redirect_from"] = i


def mark_record_lineage(calls):
    redirect_results = set()
    artifacts = defaultdict(list)
    for i, c in enumerate(calls):
        if c["method"] not in ("GET", "HEAD") and not c["sends_secret"] and c["status"] in (301, 302, 303, 307, 308):
            chain = redirect_chain(calls, i)
            if chain:
                redirect_results.add(chain[-1])
        if c["method"] == "GET" and successful(c) and file_response(c) and (page := capture_url(c["referer"])):
            artifacts[c["run"], c.get("capture_pass"), page].append((i, c["url"]))

    records = {}
    for i, c in enumerate(calls):
        if not successful(c) or "html" not in c["res_mime"]:
            continue
        scope = (c["run"], c.get("capture_pass"))
        url = capture_url(c["url"])
        evidence = c["html_evidence"]
        text = re.sub(r"<(head|script|style|nav|footer|header)\b[^>]*>.*?</\1>", " ", c["res_text"], flags=re.I | re.S)
        query = set(parse_qsl(urlsplit(c["url"]).query))
        redirected = i in redirect_results
        referrer = capture_url(c["referer"])
        if c["method"] == "GET" and evidence and query and (redirected or url in records.get((*scope, referrer), ())):
            fields = {U._unescape(re.sub(r"<[^>]+>", " ", value)).strip()
                      for value in re.findall(r"<span\b[^>]*\bid\s*=[^>]*>(.*?)</span>", text, re.I | re.S)}
            links = {capture_url(link) for link in c["target_links"]}
            visible = U._unescape(re.sub(r"<[^>]+>", " ", text))
            if (any(v in fields for _, v in query) or redirected and any(
                    j > i and capture_url(link) in links and echoes_query(
                        visible, (v for _, v in query.intersection(parse_qsl(urlsplit(link).query))))
                    for j, link in artifacts[(*scope, url)])):
                evidence["task_result"] = True
        if url:
            cells = " ".join(re.findall(r"<td\b[^>]*>(.*?)</td>", text, re.I | re.S))
            records[(*scope, url)] = {target for link in target_links(dict(c, res_text=cells, res_hdr={}))
                                      if (target := capture_url(link)) and target[:3] == url[:3]}


def echoes_query(text, values):
    return any(v and re.search(r"(?<!\w)" + re.escape(v) + r"(?!\w)", text) for v in values)


def form_state_only(c, consumed):
    evidence = c["html_evidence"]
    if not evidence.get("has_form") or evidence["task_result"] or c.get("selection_default"):
        return False
    controls = U.parse_controls(c["res_text"])
    return (any(x["type"] == "hidden" and x["name"] in consumed for x in controls)
            and any(x["type"] not in ("hidden", *BUTTON_TYPES) for x in controls))


def mark_login_bootstrap(calls):
    consumed = {d["from_call"] for c in calls for d in c["depends_on"]}
    landings = set()
    for i, c in enumerate(calls):
        if c["sends_secret"]:
            chain = redirect_chain(calls, i)
            if chain:
                landings.add(chain[-1])
    landing = {}
    for i, c in enumerate(calls):
        scope = (c["run"], c.get("capture_pass"))
        if c["sends_secret"]:
            landing.pop(scope, None)
        elif c.get("resource_type") == "document" or (not c.get("resource_type") and
                c["method"] == "GET" and "html" in c["res_mime"]):
            landing.pop(scope, None)
            if i in landings and successful(c) and "html" in c["res_mime"]:
                landing[scope] = capture_url(c["url"])
        elif scope in landing and c["method"] == "GET" and successful(c) and c["res_json"] is not None:
            xhr = c.get("resource_type") in ("xhr", "fetch") or c["req_headers"].get("x-requested-with", "").lower() == "xmlhttprequest"
            referrer = capture_url(c.get("referer"))
            source = (c.get("trigger") or {}).get("source")
            url = capture_url(c["url"])
            if (xhr and url and url[:3] == landing[scope][:3] and referrer in (None, landing[scope])
                    and source not in ("target", "submit_control") and not c.get("ui_effect")
                    and i not in consumed and not c["depends_on"]):
                c["login_bootstrap"] = True


def mark_selection_queries(calls):
    pages = {}
    for c in calls:
        if not (successful(c) and "html" in c["res_mime"]):
            continue
        if c["method"] == "GET":
            pages[c["run"], c["url"]] = c
            continue
        trigger = c["trigger"] or {}
        control = trigger.get("control", {})
        name = control.get("name")
        body = c["req_body"]
        page = pages.get((c["run"], c["referer"]))
        if (c["method"] != "POST" or trigger.get("source") != "submit_control"
                or not isinstance(body, dict) or not name or name not in body or not page):
            continue
        before = {x["name"]: x["value"] for x in U.parse_controls(page["res_text"]) if x["type"] == "select"}
        after = {x["name"]: x["value"] for x in U.parse_controls(c["res_text"]) if x["type"] == "select"}
        selections = [(k, v) for k, v in body.items() if k != name]
        if not (selections and all(isinstance(v, str) and k in before and after.get(k) == v for k, v in selections)
                and any(before[k] != v for k, v in selections)):
            continue
        old_rows, new_rows = result_rows(page["res_text"]), result_rows(c["res_text"])
        if any(width in old_rows and old_rows[width] != rows for width, rows in new_rows.items()):
            c["selection_query"] = True
            default_trigger = page.get("trigger") or {}
            page["selection_default"] = (default_trigger.get("source") == "target" and
                                         default_trigger.get("kind") in ("click", "navigate"))
            page["selection_preparation"] = not (page["selection_default"] or page.get("ui_filter"))


def baseline(c, business_actions):
    """Universal HTTP rules only. This is the baseline the deciders are compared against."""
    m, path = c["method"], urlsplit(c["url"]).path.lower()
    effect = c.get("command_effect")
    if c["polling"]:
        role, verb = "noise", "none"
    elif re.search(r"login|logout|signin|signout|auth|session|token|ingreso|salir", path) or c["sends_secret"]:
        role, verb = "auth", "auth"
    elif "download_redirect_to" in c:
        role, verb = "business_read", "read"
    elif c.get("login_bootstrap"):
        role, verb = "ui_support", "none"
    elif read_redirect(c) or c.get("form_state_only") or c.get("selection_preparation"):
        role, verb = "form_page", "read"
    elif m == "DELETE":
        role, verb = "business_write", "delete"
    elif m in ("PUT", "PATCH"):
        role, verb = "business_write", "update"
    elif c.get("partial_interaction") or (m == "POST" and (SUGGEST.search(path) or any(SUGGEST.search(k) for k in body_keys(c)))):
        role, verb = "ui_support", "none"   # suggestions / autocomplete while typing
    elif c.get("opens_dialog") or effect == "prepare":
        role, verb = "form_page", "none"
    elif effect:
        role, verb = ("business_read" if effect == "read" else "business_write"), effect
    elif m == "POST" and (query_path(path) or RESOURCE_PHASE.search(urlsplit(c["url"]).query or "")
                          or any(QUERY_KEY.search(k) for k in body_keys(c))):
        role, verb = "business_read", "read"   # a POST that only queries: search, filter, calculate, resource phase
    elif m == "POST" and (c.get("ui_effect") == "read" or c.get("selection_query") or image_postback(c)):
        role, verb = "business_read", "read"   # filters/navigation, not writes
    elif m == "POST":
        role, verb = "business_write", "create"
    elif c["res_json"] is not None or (successful(c) and file_response(c)):
        role, verb = "business_read", "read"
    elif c.get("html_evidence", {}).get("task_result") or c.get("selection_default"):
        role, verb = "business_read", "read"
    elif "html" in c["res_mime"]:
        role, verb = "form_page", "read"
    else:
        role, verb = "noise", "none"
    text = " ".join(filter(None, [c["ui_action"], c["url"], json.dumps(c["req_body"], ensure_ascii=False) if c["req_body"] else ""]))
    act = guess_action(text, business_actions)
    av = action_verb(act)
    if av and av != "auth" and not effect and role == "business_write" and m == "POST":
        verb = av
        role = "business_read" if av == "read" else "business_write"
    crit = {"business_write": 0.85, "business_read": 0.7, "auth": 0.8, "form_page": 0.3, "ui_support": 0.2, "noise": 0.05}[role]
    return {"role": role, "critical": crit, "verb": verb, "business_action": act, "source": "baseline"}


def result_blocks(html):
    html = re.sub(r"<!--.*?-->|<(head|script|style|template|nav|header|footer|aside|select|textarea|button)\b[^>]*>.*?</\1>", " ", html, flags=re.I | re.S)
    main = re.findall(r"<main\b[^>]*>(.*?)</main\s*>", html, re.I | re.S)
    html = " ".join(main) if main else html
    return [("p" if re.match(r"<p\b", block, re.I) else "", plain)
            for block in re.split(r"(?=<(?:p|h[1-6]|tr|li|div|section|article|br)\b)", html, flags=re.I)
            if (plain := " ".join(U._unescape(re.sub(r"<[^>]*>", " ", block)).split()))]


def table_shapes(html, clip):
    shapes = []
    for table in re.findall(r"<table\b[^>]*>(.*?)</table\s*>", html, re.I | re.S):
        headers, rows = [], 0
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr\s*>", table, re.I | re.S):
            if re.search(r"<(?:input|select|textarea|button)\b", row, re.I):
                continue
            cells = re.findall(r"<(td|th)\b[^>]*>(.*?)</\1>", row, re.I | re.S)
            if cells and all(tag.lower() == "th" for tag, _ in cells) and not headers:
                headers = [clip(" ".join(U._unescape(re.sub(r"<[^>]*>", " ", value)).split()), 80)
                           for _, value in cells[:12]]
            elif any(tag.lower() == "td" for tag, _ in cells):
                rows += 1
        if any(headers):
            shapes.append({"columns": headers, "data_rows": rows})
            if len(shapes) == 3:
                break
    return shapes


def response_context(calls, credentials=()):
    def clip(value, limit):
        for credential in credentials:
            if credential:
                value = value.replace(credential, "[redacted]")
        return re.sub(r"\S{61,}", "[opaque]", value)[:limit]

    incoming = defaultdict(list)
    for i, c in enumerate(calls):
        if c["status"] not in (301, 302, 303, 307, 308):
            continue
        chain = redirect_chain(calls, i)
        if chain:
            incoming[chain[0]].append({"method": c["method"], "status": c["status"], "direction": "from"})
            dest = calls[chain[0]]
            incoming[i].append({"method": dest["method"], "status": dest["status"], "direction": "to"})

    pages = {}
    for i, c in enumerate(calls):
        context = {"content_type": clip(c["res_hdr"].get("content-type") or c["res_mime"], 120)}
        if i in incoming:
            context["redirect_lineage"] = incoming[i][:5]
        c["response_context"] = context
        c["decider_query"] = redact(U.mask_secrets(dict(parse_qsl(urlsplit(c["url"]).query)), credentials))
        if not successful(c) or "html" not in context["content_type"].lower() or c["sends_secret"]:
            continue
        url, referrer = capture_url(c["url"]), capture_url(c["referer"])
        if not url:
            continue
        trigger = c.get("trigger") or {}
        submitted = c["method"] != "GET" or trigger.get("kind") == "submit" or trigger.get("source") == "submit_control"
        scoped_lookup = bool(c.get("form_state_only") and url[-1])
        prep = (pages.get((c["run"], referrer)) if referrer and referrer[:3] == url[:3] and
                (submitted or scoped_lookup or referrer[:-1] == url[:-1]) else None)
        prep = prep or pages.get((c["run"], url)) or pages.get((c["run"], url[:-1]))
        blocks = result_blocks(c["res_text"])
        rows = Counter(tuple(row) for group in result_rows(c["res_text"]).values() for row in group)
        fields = {x["name"]: x["value"] for x in U.parse_controls(c["res_text"])
                  if x["type"] not in (*BUTTON_TYPES, "hidden", "password", "file")}
        content = [value for kind, value in sorted(blocks, key=lambda block: block[0] != "p")]
        changed = []
        if prep:
            old_blocks, old_rows, old_fields = prep
            old_text = {value for _, value in old_blocks}
            changed = [value for value in content if value not in old_text]
            if scoped_lookup and any(kind == "p" and value not in old_text for kind, value in blocks):
                context["changed_prose"] = True
            context["result_diff"] = {"rows_added": sum((rows - old_rows).values()),
                                      "rows_removed": sum((old_rows - rows).values()),
                                      "fields_changed": [clip(k, 80) for k in sorted(fields.keys() | old_fields.keys())
                                                         if fields.get(k) != old_fields.get(k)][:12]}
        context["result_excerpt"] = clip("\n".join(dict.fromkeys(changed or content)), 800)
        context["excerpt_basis"] = "changed_blocks" if changed else "visible_content"
        if shapes := table_shapes(c["res_text"], clip):
            context["tables"] = shapes
        if c["method"] == "GET":
            pages[c["run"], url] = pages[c["run"], url[:-1]] = (blocks, rows, fields)
        if trigger:
            c["decider_trigger"] = {k: trigger[k] for k in ("kind", "source", "action_index")}
            c["decider_trigger"]["control"] = {k: clip(v, 120) for k, v in trigger.get("control", {}).items()
                                              if k in ("tag", "type", "name", "label")}


def uncertain_result(c, role):
    evidence = c.get("html_evidence", {})
    if selection_effect_uncertain(c):
        return True
    return bool(c.get("response_context", {}).get("result_excerpt") and not (
        c.get("selection_query") or c.get("selection_default") or c.get("record_links_from") or
        c.get("linked_records_followed") or evidence.get("filter_result") or
        evidence.get("document_index") or (c.get("form_state_only") and not changed_prose(c)) or c.get("command_effect")
    ) and (role == "form_page" or c["method"] == "GET" and role == "business_read" and evidence.get("has_form")))


def request_state(c, decider=None, role=None):
    """The evidence every decider gets about one request (the task is added by the decider)."""
    sp = urlsplit(c["url"])
    state = {
        "request": {"method": c["method"], "url": f"{sp.netloc}{c['path']}", "query": redact(dict(parse_qsl(sp.query))),
                    "relevant_headers": {k: (v if len(v) < OPAQUE else "<opaque>") for k, v in c["req_headers"].items()
                                           if k in ("content-type", "accept") or k.startswith(("x-", "faces"))},
                    "body": redact(c["req_body"])},
        "response": {"status": c["status"]},
        "triggering_ui_action": c["ui_action"],
        "capture": {"resource_type": c.get("resource_type"), "pass": c.get("capture_pass"), "targeted_ui": c.get("targeted_ui", False)},
        "html_evidence": c.get("html_evidence", {}),
        **({"selection_preparation": True} if c.get("selection_preparation") else {}),
        **({"partial_interaction": c["partial_interaction"]} if c.get("partial_interaction") else {}),
        **({"command_effect": c["command_effect"]} if c.get("command_effect") else {}),
        **({"opens_dialog": True} if c.get("opens_dialog") else {}),
        "consumed_fields": [d["field"] for d in c["depends_on"]],
        **({"explorer_verdict": "the explorer submitted this form as read-only (search, filter or calculator) while writes were not allowed"}
           if c.get("ui_effect") else {}),
        "prev_request": c["prev"], "next_request": c["next"],
    }
    context = c.get("response_context") if decider == "openai" else None
    if not context or "html" not in context["content_type"].lower():
        state["response"]["summary"] = summarize_response(c)
    if context:
        state["response"].update(context)
        state["request"]["query"] = c["decider_query"]
        state["request"]["relevant_headers"] = {k: v for k, v in state["request"]["relevant_headers"].items()
                                                if k in ("accept", "content-type")}
        if c.get("decider_trigger"):
            state["trigger"] = c["decider_trigger"]
            state.pop("triggering_ui_action")
        if uncertain_result(c, role):
            state["result_assessment"] = "uncertain"
    return state


def fallback(c, business_actions, reason):
    out = baseline(c, business_actions)
    out["field_sources"] = {name: {"source": "baseline", "reason": reason} for name in D.field_names(business_actions)}
    return out


def changed_prose(c):
    return c.get("response_context", {}).get("changed_prose", False)


def selection_effect_uncertain(c):
    return bool(c.get("selection_query") and not c.get("ui_filter"))


def decision_skip(c, decider=None):
    return ("polling" if c["polling"] else "read_redirect" if read_redirect(c) else
            "form_state_only" if c.get("form_state_only") and not (decider == "openai" and changed_prose(c)) else
            "unsuccessful_html" if c["method"] in ("GET", "HEAD") and "html" in c["res_mime"] and not successful(c) else None)


def decide_with(decider, c, task, business_actions, site, cache_dir=None):
    """The decider answers; any question it declines (or answers out of range) keeps the baseline answer."""
    reason = decision_skip(c, decider)
    out = fallback(c, business_actions, reason or "rules_requested")
    if decider == "rules" or reason:
        return out
    state = request_state(c, decider, out["role"])
    ans = D.ask(decider, state, task, business_actions, ROLES, VERBS, site, cache_dir)
    return merge_decision(decider, c, out, state.get("result_assessment") == "uncertain", ans)


def merge_decision(decider, c, out, uncertain, ans):
    evidence = c["html_evidence"]
    settled_read = not uncertain and (evidence.get("task_result") or decider == "openai" and (
        c.get("selection_query") or c.get("selection_default") or c.get("record_links_from") or c.get("linked_records_followed")))
    ungrounded_navigation = (evidence and not evidence["task_result"] and not urlsplit(c["url"]).query and
                             out["role"] == "form_page" and
                             (evidence["has_form"] or (c["resource_type"] and not evidence["targeted_ui"])))
    for name, meta in ans["fields"].items():
        guarded = (settled_read and name in ("role", "verb", "critical") and
                   out["role"] == "business_read" and
                   (ans.get(name, out[name]) != out[name] if name != "critical" else ans.get(name, out[name]) < 0.5))
        guarded = guarded or (ungrounded_navigation and (
            (not uncertain and name == "critical" and ans.get(name, 0) >= 0.5) or
            (name == "role" and (ans.get(name) == "business_write" or not uncertain and ans.get(name) == "business_read")) or
            (name == "verb" and ans.get(name) in ("create", "update", "delete"))))
        if guarded:
            reason = ("selection_result" if settled_read and not evidence.get("task_result") else
                      "task_result" if settled_read else "navigation_without_result")
            out["field_sources"][name] = {**meta, "source": "baseline", "reason": reason}
        elif name in ans:
            out[name] = ans[name]
            out["field_sources"][name] = {**meta, "source": decider}
        else:
            out["field_sources"][name] = {**meta, "source": "baseline"}
    out.update({k: ans[k] for k in ("cost", "usage", "cache_hit", "decision_evidence") if k in ans})
    sources = {m["source"] for m in out["field_sources"].values()}
    out["source"] = "mixed" if len(sources) > 1 else next(iter(sources))
    return out


def rendered_command(c):
    body, text = c["req_body"], c["res_text"]
    if (not c.get("command_effect") or not successful(c) or not isinstance(body, dict) or
            not re.search(r"<partial-response\b", text) or re.search(r"<(?:error|redirect)\b", text)):
        return False
    targets = {target for prefix in ("javax.faces.", "jakarta.faces.")
               if body.get(prefix + "partial.ajax") == "true"
               for target in str(body.get(prefix + "partial.render") or "").split()}
    return any(key in targets and re.search(r"<[a-z][\w:-]*\b", fragment, re.I)
               for _, key, fragment in re.findall(
                   r"""<update\b[^>]*\bid=(['"])([^"']+)\1[^>]*>\s*<!\[CDATA\[(.*?)\]\]>\s*</update>""",
                   text, re.S))


def form_input_value(value):
    return re.sub(r"[ .-]", "", value) if re.fullmatch(r"[0-9]+(?:[ .-][0-9]+)+", value) else value


def shares_form_input(calls, i, referrer):
    c = calls[i]
    inherited = {form_input_value(v) for v in referrer[3].split("/")}
    inherited.update(form_input_value(v) for _, v in parse_qsl(referrer[-1]))
    inputs = {form_input_value(v) for k, v in request_values(c)
              if k.startswith(("query.", "path.")) and v not in (U.USER_MARK, U.SECRET_MARK)}
    inputs = {v for v in inputs - inherited if len(v) >= 4 and v.lower() not in ("true", "false", "null", "none")}
    if not inputs:
        return False
    for j in range(i + 1, len(calls)):
        candidate = calls[j]
        if candidate["run"] != c["run"]:
            break
        if candidate.get("capture_pass") != c.get("capture_pass"):
            continue
        if (candidate["method"] == "POST" and candidate.get("req_kind") in ("form", "multipart") and
                successful(candidate) and capture_url(candidate.get("referer")) == referrer and
                any(form_input_value(v) in inputs for _, v in U.leaf_values(candidate["req_body"]))):
            return True
        if candidate.get("resource_type") == "document" or (candidate["method"] == "GET" and successful(candidate) and
                "html" in candidate["res_mime"].lower() and candidate.get("resource_type") not in ("xhr", "fetch") and
                candidate["req_headers"].get("x-requested-with", "").lower() != "xmlhttprequest"):
            break
    return False


def observed_result(calls, pos, role, verb, rendered, command_providers):
    c = calls[pos]
    if not successful(c) or role not in ("business_read", "business_write"):
        return None
    if rendered and c["command_effect"] == verb:
        return "observed_command"
    if role != "business_read":
        return None
    html = c["html_evidence"]
    if (c.get("record_links_from") or c.get("linked_records_followed") or
            (c.get("selection_query") and not selection_effect_uncertain(c)) or
            c.get("selection_default") or html.get("filter_result") or html.get("document_index")):
        return "observed_result"
    url, referrer = capture_url(c["url"]), capture_url(c.get("referer"))
    if c["method"] != "GET" or not url or not parse_qsl(url[-1]):
        return None
    if c["idx"] in command_providers and html.get("task_result"):
        return "observed_result"
    mime = c["res_mime"].partition(";")[0].strip().lower()
    headers = c["req_headers"]
    prefetch = any(re.search(r"\bprefetch\b", headers.get(header, ""), re.I) for header in ("sec-purpose", "purpose"))
    async_fetch = c.get("resource_type") in ("fetch", "xhr") or headers.get("x-requested-with", "").lower() == "xmlhttprequest"
    targeted = c.get("ui_filter") or (c.get("trigger") or {}).get("source") in ("target", "submit_control")
    if referrer and referrer[:3] == url[:3] and (file_response(c) or
            mime == "application/json" and isinstance(c["res_json"], (dict, list)) and c["res_json"] and
            not prefetch and (not async_fetch or targeted or shares_form_input(calls, pos, referrer))):
        return "observed_result"
    return None


def trace_decisions(calls, task, actions, site, cache_dir=None, dump=None, execute=True):
    decisions = []
    failures = 0
    answered = False
    rendered = {c["idx"] for c in calls if rendered_command(c)}
    command_providers = {calls[d["from_call"]]["idx"] for c in calls if c["idx"] in rendered
                         for d in c["depends_on"] if d["from_response_path"].startswith("html.input.")}
    for start in range(0, len(calls), D.TRACE_WINDOW):
        window = calls[start:start + D.TRACE_WINDOW]
        trace, targets, states = [], [], {}
        for c in window:
            index = c["idx"]
            reason = decision_skip(c, "openai")
            out = fallback(c, actions, reason or "rules_requested")
            decisions.append(out)
            role = out["role"]
            pos = start + len(trace)
            observed = observed_result(calls, pos, role, out["verb"], index in rendered, command_providers)
            fields = [f for f in D.field_names(actions) if not reason and (not observed or f == "business_action")]
            summary = {"index": index, "run": c["run"], "method": c["method"], "route": c["path"][:160], "status": c["status"]}
            if c.get("record_links_from"):
                summary["record_links_from"] = c["record_links_from"][-8:]
            if c.get("linked_records_followed"):
                summary["linked_records_followed"] = c["linked_records_followed"]
            if c["depends_on"]:
                summary["depends_on"] = sorted({calls[d["from_call"]]["idx"] for d in c["depends_on"]})[:8]
            if fields or observed:
                state = request_state(c, "openai", role)
                if observed:
                    state.pop("result_assessment", None)
                prep = page_for(calls, pos) if c["method"] != "GET" or state["request"]["query"] else None
                if prep is not None and calls[prep]["run"] == c["run"]:
                    submitted = set(state["request"]["query"]) | (set(state["request"]["body"]) if isinstance(state["request"]["body"], dict) else set())
                    state["submitted_controls"] = [{"field": f["name"][:80], "type": f["type"]}
                        for f in U.parse_controls(calls[prep]["res_text"]) if f["name"] in submitted][:12]
                summary["evidence"] = state
            if fields:
                targets.append((index, fields))
                states[index] = (c, out, state)
            if observed:
                for field in ("role", "verb", "critical"):
                    out["field_sources"][field]["reason"] = observed
            trace.append(summary)
        if not targets:
            continue
        body = D.openai_trace_body(trace, targets, task, actions, ROLES, VERBS, site)
        if dump:
            dump.write(json.dumps({"har_indices": [index for index, _ in targets], "body": body}, ensure_ascii=False) + "\n")
        if execute and failures >= 5 and not answered:
            for _, out, _ in states.values():
                for meta in out["field_sources"].values():
                    if meta["reason"] == "rules_requested":
                        meta["reason"] = "circuit_open"
        elif execute:
            try:
                answers = D.ask_openai_trace(body, actions, ROLES, VERBS, cache_dir)
            except Exception as ex:
                failures += 1
                print(f"openai trace failed at #{window[0]['idx']}, using the baseline: {ex}", file=sys.stderr)
                for _, out, _ in states.values():
                    for meta in out["field_sources"].values():
                        if meta["reason"] == "rules_requested":
                            meta["reason"] = "transport_error"
                continue
            answered |= any(not answer.get("cache_hit") for answer in answers.values())
            for index, answer in answers.items():
                c, out, state = states[index]
                merge_decision("openai", c, out, state.get("result_assessment") == "uncertain", answer)
    return decisions, failures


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
                elif varies and not dk and not FRAMEWORK.search(k):
                    info["kind"] = "parameter"
                else:
                    info["kind"] = "constant"   # set by JS on click (e.g. the control that posted back: __EVENTTARGET)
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
        elif k in by_name and by_name[k]["type"] not in ("hidden",) + tuple(BUTTON_TYPES):
            # a GET form: a control the person sees (select, text, date...) is an input even if the capture used one value
            ctrl = by_name[k]
            info.update({"kind": "parameter", "label": ctrl.get("label") or "", "control": ctrl["type"], "default": ctrl.get("value") or ""})
            if ctrl["type"] == "select":
                info["options"] = [{"value": o["value"], "text": o["label"]} for o in ctrl.get("options", [])][:100]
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
        sibling = c.get("route_sibling")
        if sibling and sibling["position"] == i:
            out[f"path.{i}"] = {"field": "route_value", "location": "path", "kind": "parameter", "label": "",
                                 **sibling}
        elif c["path"].split("/")[i] == "{id}":
            dk = dep_kind(f"path.{i}")
            prev = re.sub(r"s$", "", segs[i - 1]) if i else "id"
            info = {"field": f"{prev or 'id'}_id", "location": "path", "position": i, "sample": s,
                    "kind": dk if dk in ("dependency", "session") else "parameter", "label": ""}
            if dk in ("dependency", "session"):
                info["source"] = deps[f"path.{i}"]["from_response_path"]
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
    ap.add_argument("--decider", default=None, choices=("auto",) + D.DECIDERS,
                    help="who answers role/critical/verb/action per request: openai (OPENAI_API_KEY), jev (OPENROUTER_API_KEY), "
                         "rules (no API). auto (default): openai, else jev, else rules")
    ap.add_argument("--no-jev", action="store_true", help="same as --decider rules (kept for older scripts)")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--no-decision-cache", action="store_true", help="disable the local Decisions API answer cache")
    ap.add_argument("--decision-cache-dir", default=os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"),
                                                                "dadi", "decisions"))
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--dump-decisions", "--dump-jev", dest="dump",
                    help="write here (jsonl) the exact body that would be sent to the decider for each request")
    ap.add_argument("--registry", help="action id registry (default mapping/action_registry.json or DADI_REGISTRY)")
    envfile.load()
    a = ap.parse_args()
    decider = "rules" if a.no_jev else D.pick(a.decider)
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
    capture_actions = {(a["_run"], a["i"]): a for a in actions if "i" in a}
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
        pass_ = e.get("_dadiPass")
        recorded = capture_actions.get((e["_run"], e.get("_dadiAction")))
        if recorded and pass_ and recorded.get("pass") not in (None, pass_):
            recorded = None
        ev = recorded or correlate(t, e["_run"], actions, a.window_ms)
        target = ev and (ev.get("el", {}).get("href") or ev.get("href") or (ev.get("page") if ev["kind"] == "navigate" else None))
        targeted = bool(ev and ev["kind"] in ("click", "submit", "navigate") and
                        ((target and urlsplit(urljoin(ev.get("page") or req["url"], target))._replace(fragment="") ==
                          sp._replace(fragment="")) or
                         (not target and recorded and e.get("_resourceType") == "document" and ev["kind"] in ("click", "submit") and
                          ev.get("page") == qh.get("referer") and -150 <= t - ev["t"] <= a.window_ms)))
        calls.append({
            "t": t, "idx": e["_idx"], "run": e["_run"], "method": req["method"].upper(), "url": req["url"], "scheme": sp.scheme,
            "host": sp.netloc, "request_path": sp.path, "req_headers": qh, "referer": qh.get("referer"),
            "content_type": (req.get("postData") or {}).get("mimeType") or qh.get("content-type"),
            "req_kind": kind, "req_body": b, "status": res.get("status"), "res_headers": rh,
            "res_hdr": {k.lower(): v for k, v in rh}, "res_mime": (res.get("content") or {}).get("mimeType", ""),
            "res_json": rj, "res_text": rtxt, "res_size": len(rraw),
            "sends_secret": U.SECRET_MARK in json.dumps(b, ensure_ascii=False) if b else False,
            "ui_action": action_label(ev), "ui_event": [e["_run"], ev["t"], ev["kind"]] if ev else None,
            "trigger": request_trigger(e, recorded, actions, qh.get("referer"), t, a.window_ms),
            "capture_pass": pass_, "resource_type": e.get("_resourceType"), "targeted_ui": targeted,
            # "read" when the explorer submitted the triggering form because it judged it read-only (search, filter, calculator)
            "ui_effect": "read" if ev and ev["kind"] == "intent" and ev.get("effect") == "read" else None,
            "ui_filter": observed_filter(ev, req["url"], req["method"].upper(), e.get("_resourceType"), t, a.window_ms),
        })
    for c in calls:
        c["path"] = U.template_path(c["request_path"])
        c["html_evidence"] = html_evidence(c, task, biz)
        c["partial_interaction"] = partial_interaction(c)
        c["command_effect"] = command_effect(c)
        c["opens_dialog"] = opens_dialog(c)
    # polling (universal): the same request repeated at regular intervals, or a repeated GET with only a cache-buster
    groups = {}
    for c in calls:
        sig = json.dumps(redact(c["req_body"]), sort_keys=True, default=str) if c["req_body"] is not None else ""
        groups.setdefault((c["method"], c["host"], c["path"], sig), []).append(c)
    for key_, cs in groups.items():
        if all(re.search(r"<html|<!doctype", c["res_text"][:500], re.I) for c in cs):
            for c in cs:   # a full page opened again is navigation, not polling
                c["polling"] = False
            continue
        ts = [c["t"] for c in cs]
        gaps = [y - x for x, y in zip(ts, ts[1:])]
        regular = len(cs) >= 4 and (max(gaps) - min(gaps)) < 0.6 * (sum(gaps) / len(gaps)) + 500
        polling = regular
        busted = len(cs) >= 2 and all(c["method"] == "GET" and parse_qsl(urlsplit(c["url"]).query) and
                                      all(is_timestamp(k, v, c["t"]) for k, v in parse_qsl(urlsplit(c["url"]).query)) for c in cs)
        for c in cs:
            c["polling"] = polling or busted
    for i, c in enumerate(calls):
        c["prev"] = f"{calls[i-1]['method']} {calls[i-1]['path']}" if i and calls[i-1]["run"] == c["run"] else None
        c["next"] = f"{calls[i+1]['method']} {calls[i+1]['path']}" if i + 1 < len(calls) and calls[i+1]["run"] == c["run"] else None
    find_dependencies(calls)
    mark_linked_records(calls)
    mark_record_lineage(calls)
    mark_download_redirects(calls)
    mark_login_bootstrap(calls)
    mark_selection_queries(calls)

    state_providers = defaultdict(set)
    for c in calls:
        for d in c["depends_on"]:
            if d["from_response_path"].startswith("html.input."):
                state_providers[d["from_call"]].add(d["from_response_path"].removeprefix("html.input."))
    for i, fields in state_providers.items():
        calls[i]["form_state_only"] = form_state_only(calls[i], fields)

    if decider == "openai" or (a.dump and decider != "jev"):
        response_context(calls, (*secret_vals, *user_vals))
    if a.dump:
        with open(a.dump, "w", encoding="utf-8") as f:
            if decider != "jev":
                trace_decisions(calls, task, biz, site, dump=f, execute=False)
            else:
                for c in calls:
                    body = D.body_for("jev", request_state(c), task, biz, ROLES, VERBS, site)
                    f.write(json.dumps({"har_index": c["idx"], "body": body}, ensure_ascii=False) + "\n")
    print(f"decider: {decider}" + (f" ({D.model_for(decider)})" if decider != "rules" else
                                   " (no OPENAI_API_KEY / OPENROUTER_API_KEY: universal HTTP rules only)"), file=sys.stderr)
    failures, answered = [], []

    def decide(c):
        if decider == "rules" or c["polling"]:
            return fallback(c, biz, "polling" if c["polling"] else "rules_requested")
        if len(failures) >= 5 and not answered:   # the API is unreachable or the key is wrong: stop calling it
            return fallback(c, biz, "circuit_open")
        try:
            d = decide_with(decider, c, task, biz, site, None if a.no_decision_cache else a.decision_cache_dir)
            if not d.get("cache_hit"):
                answered.append(1)
            return d
        except Exception as ex:
            failures.append(str(ex))
            if len(failures) <= 3:
                print(f"{decider} failed on #{c['idx']}, using the baseline: {ex}", file=sys.stderr)
            return fallback(c, biz, "transport_error")
    if decider == "openai":
        decisions, batch_failures = trace_decisions(calls, task, biz, site, None if a.no_decision_cache else a.decision_cache_dir)
        if batch_failures:
            print(f"openai: {batch_failures} trace batches fell back to the baseline", file=sys.stderr)
    else:
        with ThreadPoolExecutor(a.workers) as pool:
            decisions = list(pool.map(decide, calls))
    for c, d in zip(calls, decisions):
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
                        src["critical_reason"] = f"feeds #{c['idx']} {c['method']} {c['path']} ({d['field'][:40]})"
                        if not src["decision"]["business_action"]:
                            src["decision"]["business_action"] = c["decision"]["business_action"]
                            if c["decision"]["business_action"]:
                                src["decision"]["field_sources"]["business_action"] = {"source": "dependency", "reason": "inherited_action"}

    if failures:
        print(f"{decider}: {len(failures)} of {len(calls)} requests fell back to the baseline", file=sys.stderr)
    out = build_mapping(calls, site, dropped, entries, kept, decider)
    per_req = [{"index": c["idx"], "critical": c["critical"], "role": c["decision"]["role"], "verb": c["decision"]["verb"],
                "business_action": c["decision"]["business_action"], "p_critical": c["decision"]["critical"],
                "decided_by": c["decision"]["source"], "path_template": c["path"],
                "reason": c.get("critical_reason") or ("polling" if c["polling"] else
                          "above_threshold" if c["critical"] else "noise" if c["decision"]["role"] == "noise" else "below_threshold"),
                "field_sources": c["decision"].get("field_sources", {}), "cache_hit": c["decision"].get("cache_hit", False),
                **({"decision_evidence": c["decision"]["decision_evidence"]} if c["decision"].get("decision_evidence") else {}),
                **({"trigger": c["trigger"]} if c["trigger"] else {})}
               for c in calls]
    per_req.extend({"index": e["_idx"], "critical": False, "role": "filtered", "verb": "none",
                    "decided_by": "filter", "reason": e["_filter_reason"]} for e in entries if "_filter_reason" in e)
    od = a.capture_dir
    json.dump(sorted(per_req, key=lambda r: r["index"]), open(os.path.join(od, "decisions_per_request.json"), "w"), indent=1, ensure_ascii=False)
    fp = os.path.join(a.capture_dir, "forms.json")
    if os.path.exists(fp):  # from the explorer: write forms seen but not submitted (safe mode)
        out["unexecuted_forms"] = []
        for f in json.load(open(fp, encoding="utf-8")):
            editable = [x for x in f.get("fields") or [] if x.get("name") and x.get("type") not in ("submit", "button", "image", "reset", "hidden")]
            if f.get("executed") or not editable or incidental_form(f, task):   # nothing a person types or picks (action="#", hidden-only): not an action
                continue
            f["effect"] = form_effect(f, editable)
            out["unexecuted_forms"].append(f)
        taken = {x["signature"] for x in out["actions"].values()}
        for f in out["unexecuted_forms"]:
            sg = base = U.form_signature(site, f, f["effect"])
            n = 2
            while sg in taken:   # the same form on two pages (e.g. edit customer 1 and 2): keep both, in order
                sg, n = f"{base}_{n}", n + 1
            f["signature"] = sg
            taken.add(sg)
    # stable business action ids (act_N) and revisions, kept across runs in the registry (registry.py)
    import handoff as H
    reg = R.load(a.registry)
    items, owners = [], []
    for name, act in out["actions"].items():
        if act["verb"] == "auth" or not H.operation_steps(act):
            act["action_id"] = act["revision"] = None   # login: the connection, not a business action
            continue
        # a route kept apart from its label's main sequence is found again by its request signature, not by the shared name
        named = (act["named_by"] == "business_action" or bool(re.match(r"^(intent|intenci[oó]n):", name, re.I))) and not act.get("variant_of")
        items.append({"name": name, "verb": act["verb"], "named": named, "signature": act["signature"],
                      "fingerprint": R.fingerprint(R.action_shape(act["verb"], H.operation_steps(act)))})
        owners.append(act)
    for f in out.get("unexecuted_forms") or []:
        label = (f.get("submits") or [f.get("id") or "submit"])[0]
        items.append({"name": f"{label} ({f.get('page_title')})", "verb": f["effect"], "named": False, "signature": f["signature"],
                      "fingerprint": R.fingerprint(R.form_shape(f))})
        owners.append(f)
    for o, r in zip(owners, R.assign(reg, site, items, run=os.path.basename(os.path.abspath(od)))):
        o["action_id"], o["revision"], o["registry_change"] = r["action_id"], r["revision"], r["change"]
    reg_path = R.save(reg)
    out["registry"] = os.path.relpath(reg_path, os.path.dirname(os.path.abspath(__file__)))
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
        h = H.write(od)
        print(f"handoff.json: {len(h['actions'])} actions ({sum(x['status'] == 'partial' for x in h['actions'])} partial), "
              f"registry {out['registry']}")
        if not a.quiet:
            print(H.summary(h))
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


def response_evidence(c, fields_, include_trace_shape=False):
    """What the recorded response shows, for the outcome evidence of the handoff (values are templated there)."""
    txt, mime = c["res_text"] or "", c["res_mime"] or ""
    out = {"status": c["status"], "mime": mime, "bytes": c["res_size"],
           "title": ((re.search(r"<title>(.*?)</title>", txt, re.I | re.S) or [None, None])[1] or "").strip() or None}
    loc = c["res_hdr"].get("location")
    if loc:
        out["location"] = loc
    disp = c["res_hdr"].get("content-disposition", "")
    fn = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disp)
    if fn:
        out["file"] = fn.group(1)
    if "html" in mime or "xml" in mime:
        out["messages"] = [m[:160] for m in U.html_messages(txt)][:3]
        out["tables"] = [list(t[0].keys())[:12] for t in U.html_tables(txt) if t][:3]
        if include_trace_shape:
            columns = [shape["columns"] for shape in c.get("response_context", {}).get("tables", [])
                       if not shape["data_rows"]]
            if columns and all(all(re.fullmatch(r"col\d+", k) for k in table) for table in out["tables"]):
                out["tables"] = columns
    if c["res_json"] is not None:
        j = c["res_json"]
        j = j.get("d", j) if isinstance(j, dict) and set(j) == {"d"} else j   # ASP.NET page methods wrap in {"d": ...}
        out["json_keys"] = list(j.keys())[:20] if isinstance(j, dict) else (list(j[0].keys())[:20] if isinstance(j, list) and j and isinstance(j[0], dict) else [])
    # caller values the response shows back (e.g. the requested id): evidence that it answered that request
    out["echoes"] = [k for k, f in fields_.items() if f["kind"] == "parameter" and isinstance(f.get("sample"), str)
                     and len(f["sample"]) >= 3 and f["sample"] in txt]
    return {k: v for k, v in out.items() if v not in (None, [], "")}


def session_info(entries, site):
    """Cookie names the site sets (names only, never values), and whether an anti-bot service is in front."""
    names, waf = set(), set()
    for e in entries:
        if site_of(urlsplit(e["request"]["url"]).netloc) != site_of(site):
            continue
        for h in e["response"].get("headers", []):
            if h["name"].lower() == "set-cookie":
                n = h["value"].split("=", 1)[0].strip()
                if n:
                    names.add(n)
                    if U.WAF_COOKIE.search(n + "="):
                        waf.add(n)
        if U.antibot(urlsplit(e["request"]["url"]).path):
            waf.add(urlsplit(e["request"]["url"]).path.strip("/").split("/")[0])
    return {"cookies": sorted(names - waf), "anti_bot": sorted(waf)}


def infer_sibling_routes(calls):
    consumed = {d["from_call"] for c in calls for d in c["depends_on"]}
    groups = defaultdict(dict)
    for i, c in enumerate(calls):
        action = c["decision"]["business_action"]
        url = urlsplit(c["url"])
        if (not action or not c["critical"] or c["decision"]["role"] != "business_read" or
                c["decision"]["verb"] != "read" or c["method"] != "GET" or c["status"] != 200 or
                c["path"] != url.path or url.query or not re.fullmatch(r"/[A-Za-z0-9._~/-]+", url.path) or
                c["depends_on"] or i in consumed):
            continue
        mime = c["res_mime"].split(";")[0].strip().lower()
        body = c["res_json"]
        if isinstance(body, dict) and body and all(type(v) in (str, int, float, bool) for v in body.values()):
            schema = sorted((k, "number" if type(v) in (int, float) else type(v).__name__) for k, v in body.items())
            body = {k: int(v) if isinstance(v, float) and v.is_integer() else v for k, v in body.items()}
        elif "html" in mime and c["html_evidence"].get("task_result"):
            body = [table for table in U.html_tables(c["res_text"], max_rows=200) if len(table[0]) > 1]
            if not body or U.antibot_challenge(c["res_text"]):
                continue
            schema = [sorted(table[0]) for table in body]
        else:
            continue
        segments = url.path.split("/")
        for pos, segment in enumerate(segments):
            file = re.fullmatch(r"([a-zA-Z][a-zA-Z_-]*?)(\d{1,12}|\d{4}-\d{2}-\d{2})(\.[a-zA-Z][a-zA-Z0-9]{0,9})", segment)
            if file:
                prefix, value, suffix = file.groups()
            elif re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}", segment) and not re.fullmatch(r"v\d+", segment, re.I):
                prefix, value, suffix = "", segment, ""
            else:
                continue
            kind = "integer" if value.isdigit() else "date" if file else "slug"
            shape = "/".join([*segments[:pos], prefix + "{route_value}" + suffix, *segments[pos + 1:]])
            key = (c["run"], c.get("capture_pass"), url.scheme, url.netloc, action, mime, json.dumps(schema), pos, kind, shape)
            groups[key].setdefault(value, []).append((i, json.dumps(body, sort_keys=True)))
    matches, schemas = defaultdict(list), defaultdict(set)
    for (_, _, scheme, host, action, mime, schema, pos, kind, shape), variants in groups.items():
        fingerprints = [set(digest for _, digest in entries) for entries in variants.values()]
        if len(variants) < 2 or any(len(ds) != 1 for ds in fingerprints) or len(set.union(*fingerprints)) != len(variants):
            continue
        contract = (scheme, host, action, shape)
        schemas[contract].add((mime, schema, kind))
        prefix, suffix = shape.split("/")[pos].split("{route_value}")
        for sample, entries in variants.items():
            for i, _ in entries:
                matches[i].append((contract, {"position": pos, "path_prefix": prefix, "path_suffix": suffix,
                    "sample": sample, "values": sorted(variants)}))
    ambiguous = {contract for options in matches.values() if len(options) > 1 for contract, _ in options}
    for i, [(contract, field), *other] in matches.items():
        if contract not in ambiguous and len(schemas[contract]) == 1:
            calls[i]["path"], calls[i]["route_sibling"] = contract[-1], field


def build_mapping(calls, site, dropped, entries, kept, decider):
    infer_sibling_routes(calls)
    # login: the request that sends the password (universal)
    login_ids = {i for i, c in enumerate(calls) if c["sends_secret"]}
    used_sigs = set()

    def unique_sig(sg):   # two actions on the very same request: keep both, in order of appearance
        base, n = sg, 2
        while sg in used_sigs:
            sg, n = f"{base}_{n}", n + 1
        used_sigs.add(sg)
        return sg
    # step signatures to compare passes (same method, path and fields)
    def sig(c):
        bk = tuple(sorted(c["req_body"].keys())) if isinstance(c["req_body"], dict) else ()
        qk = tuple(sorted(k for k, _ in parse_qsl(urlsplit(c["url"]).query)))
        return (c["method"], c["host"], c["path"], bk, qk, c["req_kind"])
    sig_values = defaultdict(lambda: defaultdict(list))
    for c in calls:
        s = sig(c)
        if isinstance(c["req_body"], dict):
            for k, v in c["req_body"].items():
                sig_values[s][("body", k)].append(v if isinstance(v, (str, int, float, bool)) or v is None else json.dumps(v))
        for k, v in parse_qsl(urlsplit(c["url"]).query, keep_blank_values=True):
            sig_values[s][("query", k)].append(v)

    # instances: consecutive critical steps with the same action (no login or logout)
    def preparation(c):
        return c["decision"]["role"] == "form_page" and c.get("html_evidence", {}).get("has_form", False)

    instances = []
    for i, c in enumerate(calls):
        if not c["critical"] or i in login_ids or c["decision"]["role"] == "auth":
            continue
        redirect_from = c.get("download_redirect_from")
        if redirect_from is not None and calls[redirect_from]["critical"]:
            continue
        named_by = "business_action" if c["decision"]["business_action"] else ("ui" if c["ui_action"] else "request")
        name = c["decision"]["business_action"] or c["ui_action"] or f"{c['decision']['verb']} {c['path']}"
        first = calls[instances[-1]["ids"][0]] if instances else None
        # the same action again from a new UI event that repeats its first request (e.g. opening one detail page after
        # another) is a new occurrence of the action, not one more step of it
        different_event = first is not None and c["ui_event"] is not None and c["ui_event"] != first["ui_event"]
        previous_ids = instances[-1]["ids"] if instances else []
        previous = calls[previous_ids[-1]] if previous_ids else None
        repeat = different_event and (sig(c) == sig(first) or (
            c["decision"]["role"] == first["decision"]["role"] == "business_write" and
            sig(c)[:-1] == sig(first)[:-1] and not any(d["from_call"] in previous_ids for d in c["depends_on"])))
        separate = (previous is not None and preparation(previous) != preparation(c) and
                    not any(d["from_call"] in previous_ids for d in c["depends_on"]))
        independent_selection = previous and ((previous.get("selection_default") and c.get("selection_query")) or
                                              (previous.get("selection_query") and c.get("selection_default")))
        if not instances or instances[-1]["action"] != name or repeat or separate or independent_selection or c.get("route_sibling") or (previous and previous.get("route_sibling")):
            instances.append({"action": name, "ids": [], "named_by": named_by})
        instances[-1]["ids"].append(i)
    total = len(instances) or 1
    by_action = OrderedDict()
    for inst in instances:
        by_action.setdefault(inst["action"], []).append(inst)

    # The most frequent sequence represents the action. Keep variants that cover another route
    # or a different write request shape at the same route.
    def route(i):
        c = calls[i]
        return sig(c) if c["decision"]["role"] == "business_write" else (c["method"], c["host"], c["path"])
    variants = []
    for name, insts in by_action.items():
        seqs = Counter(tuple(sig(calls[i]) for i in inst["ids"]) for inst in insts)
        groups = []
        for seq, _ in sorted(seqs.items(), key=lambda kv: (-kv[1], -len(kv[0]))):
            members = [inst for inst in insts if tuple(sig(calls[i]) for i in inst["ids"]) == seq]
            routes = [route(i) for i in members[0]["ids"]]
            home = next((g for g in groups if set(routes) <= g["routes"]), None)
            if home:
                home["insts"].extend(members)
            else:
                groups.append({"insts": members, "ids": members[0]["ids"], "routes": set(routes), "order": routes})
        for k, g in enumerate(groups):
            label = name
            if k:
                new_path = next(r[2] for r in g["order"] if r not in groups[0]["routes"])
                label = base = f"{name} ({new_path.rstrip('/').rsplit('/', 1)[-1] or new_path})"
                n = 2
                while label in by_action or any(v[0] == label for v in variants):
                    label, n = f"{base} {n}", n + 1
            variants.append((label, g["insts"], g["ids"], name if k else None))

    actions = OrderedDict()
    for name, insts, ids, variant_of in variants:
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
            # the page that held the form; for a GET only when it carries a query (a GET form), for its controls
            pj = page_for(calls, i) if c["method"] != "GET" or urlsplit(c["url"]).query else None
            if pj is not None and c["method"] == "GET" and not (c["referer"] and urlsplit(calls[pj]["url"]).path == urlsplit(c["referer"]).path):
                pj = None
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
                **({"trigger": c["trigger"]} if c.get("trigger") else {}),
                "status": c["status"], "response": response_evidence(calls[c.get("download_redirect_to", i)], fields_, decider == "openai"),
                "fields": fields_,
                "depends_on": [{"field": d["field"], "from_har_index": calls[d["from_call"]]["idx"], "response_path": d["from_response_path"],
                                "in_operation": d["from_call"] in op_ids} for d in c["depends_on"]],
            })
        verbs = [st["verb"] for st in steps_out if st["verb"] in ("create", "update", "delete")]
        verb = verbs[-1] if verbs else (steps_out[-1]["verb"] if steps_out else "read")
        ms = U.main_step(steps_out)
        actions[name] = {"signature": unique_sig(U.request_signature(site, verb, ms.get("path_template"), ms.get("fields"))),
                         "named_by": insts[0]["named_by"],
                         "usage_pct": round(100 * len(insts) / total, 1), "count": len(insts),
                         "passes": len({calls[i]["run"] for inst in insts for i in inst["ids"]}), "verb": verb, "steps": steps_out}
        if variant_of:
            actions[name]["variant_of"] = variant_of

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
        actions["log in"] = {"signature": unique_sig(U.request_signature(site, "auth", c["path"], fields_)), "named_by": "rule",
                             "usage_pct": 0, "count": 1, "passes": 1, "verb": "auth", "steps": [{
            "har_index": c["idx"], "method": c["method"], "url": c["url"], "recorded_url": c["url"], "query": [], "path_template": c["path"],
            "content_type": c["content_type"], "body_kind": c["req_kind"], "headers": {}, "referer": c["referer"], "page": login["page"],
            "verb": "auth", "role": "auth", "p_critical": 1.0, "decided_by": c["decision"]["source"], "critical_reason": None,
            "body": redact(c["req_body"]), "ui_trigger": c["ui_action"], "status": c["status"], "response": {}, "fields": fields_,
            **({"trigger": c["trigger"]} if c.get("trigger") else {}),
            "depends_on": []}]}
    return {"site": site, "origin": f"{calls[0]['scheme']}://{site}" if calls else f"https://{site}",
            "decided_by": decider if decider != "rules" else "baseline",
            "stats": {"har_entries": len(entries), "after_universal_rules": len(kept), "dropped": dropped,
                      "critical": sum(c["critical"] for c in calls), "passes": len({c["run"] for c in calls}),
                      "decider_cost_usd": round(sum((c["decision"].get("cost") or 0) for c in calls), 6),
                      "decider_fallbacks": sum(c["decision"]["source"] == "baseline" for c in calls if decider != "rules")},
            "login": login, "session": session_info(entries, site), "actions": actions}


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
        tag = f"`{a['action_id']}` r{a['revision']}" if a.get("action_id") else "connection"
        lines.append(f"## {name}  ({tag}, verb: {a['verb']}, usage {a['usage_pct']}%)")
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
        lines.append("## Forms detected but not submitted (safe mode)")
        for f in pend:
            names = ", ".join(x["name"] for x in f["fields"] if x["name"])[:120]
            lines.append(f"- **{f['method']}** `{f['action']}` on \"{f['page_title']}\" button {f['submits'][:2]} fields: {names}"
                         f" (`{f.get('action_id')}` r{f.get('revision')}, {f.get('effect')})")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
