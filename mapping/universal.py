"""DADI universal rules: they hold for any site and any stack, with nothing specific to one portal.

Used by mapper.py (when mapping) and dadi_run.py (when replaying), so both read responses the same way.

The telemetry host list, the first-party telemetry paths and the id inference in URL paths come from
har2sdk (MIT, Copyright (c) 2026 Mersbyte, https://github.com/Mersbyte/har2sdk), ported to Python. See NOTICE.
"""
import json, re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlsplit

# ---------------------------------------------------------------- noise (har2sdk, MIT)
TRACKER_HOSTS = [
    "google-analytics.com", "analytics.google.com", "googletagmanager.com", "doubleclick.net", "googlesyndication.com",
    "googleadservices.com", "adservice.google.com", "stats.g.doubleclick.net", "facebook.net", "connect.facebook.net",
    "segment.io", "segment.com", "mixpanel.com", "amplitude.com", "hotjar.com", "hotjar.io", "sentry.io", "fullstory.com",
    "datadoghq.com", "datadoghq.eu", "browser-intake-datadoghq.com", "nr-data.net", "newrelic.com", "clarity.ms",
    "bat.bing.com", "ads.linkedin.com", "analytics.tiktok.com", "intercom.io", "intercomcdn.com", "launchdarkly.com",
    "posthog.com", "heapanalytics.com", "quantserve.com", "scorecardresearch.com", "cloudflareinsights.com", "rum.hlx.page",
    "m.stripe.network", "pendo.io", "logrocket.io", "lr-ingest.io", "bugsnag.com", "rollbar.com", "onesignal.com",
    "branch.io", "appsflyer.com", "adjust.com", "criteo.com", "taboola.com", "outbrain.com",
    "firebaselogging-pa.googleapis.com", "firebaselogging.googleapis.com", "firebaseinstallations.googleapis.com",
    "recaptcha.net", "mc.yandex.ru", "mc.yandex.com", "r.stripe.com", "m.stripe.com", "cookielaw.org", "onetrust.com",
    "tr.snapchat.com", "sc-static.net", "ct.pinterest.com", "analytics.twitter.com", "ads-twitter.com",
    "track.hubspot.com", "hs-analytics.net", "hs-banner.com", "optimizely.com", "braze.com", "braze.eu",
    "statsigapi.net", "plausible.io", "stats.wp.com", "mxpnl.com", "sentry-cdn.com", "smartlook.com", "mouseflow.com",
    "adsrvr.org", "doubleverify.com", "cookiebot.com", "usercentrics.eu", "trustarc.com",
    # not in har2sdk: common on Latin American portals
    "fonts.googleapis.com", "fonts.gstatic.com", "matomo.cloud", "piwik.pro", "yandex.ru", "zopim.com", "tawk.to",
]


def is_tracker_host(host):
    h = (host or "").lower().split(":")[0]
    return any(h == t or h.endswith("." + t) for t in TRACKER_HOSTS)


def fire_and_forget(method, status, res_text, res_json):
    """A POST/PUT whose response carries no data (204, empty or a bare {ok}): that is what beacons look like."""
    if method in ("GET", "HEAD", "DELETE"):
        return False
    if status in (202, 204) or not (res_text or "").strip():
        return True
    if res_json is not None:
        return isinstance(res_json, dict) and len(res_json) <= 2
    return False


def first_party_telemetry(method, host, path, query, status, res_text, res_json):
    """Telemetry served from the site's own origin (known paths from har2sdk)."""
    qk = [k for k, _ in parse_qsl(query or "")]
    hn = (host or "").split(":")[0]
    if re.search(r"^/(g|j|r)/collect$|^/collect$", path) and ("tid" in qk or "v" in qk or method == "POST"):
        return True
    if re.search(r"^/_vercel/(insights|speed-insights)(/|$)|^/cdn-cgi/(rum|challenge-platform|beacon|trace)(/|$)", path):
        return True
    if re.search(r"^/api/\d+/(envelope|store)/?$", path) and method == "POST":
        return True
    if re.search(r"(^|/)(rum|beacon|telemetry)(/|$)", path) and fire_and_forget(method, status, res_text, res_json):
        return True
    if hn == "play.google.com" and path == "/log":
        return True
    if re.search(r"(^|\.)(google|gstatic)\.com$", hn) and path.startswith("/recaptcha/"):
        return True
    return False


STATIC_EXT = re.compile(r"\.(js|mjs|cjs|css|map|png|jpe?g|gif|svg|webp|avif|ico|bmp|woff2?|ttf|otf|eot|mp4|webm|mp3|wav|ogg|m4a|wasm)$", re.I)
STATIC_MIME = re.compile(r"^(image|font|audio|video)/|javascript|ecmascript|text/css", re.I)

# ---------------------------------------------------------------- ids in URL paths (har2sdk, MIT)
_UUID = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$", re.I)
_INT = re.compile(r"^-?\d+$")
_HEXID = re.compile(r"^[0-9a-f]{12,}$", re.I)
_ULID = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ][\d:.]+Z?)?$")
_PREFIXED = re.compile(r"^[A-Za-z]{1,6}[_-][A-Za-z0-9]{6,}$")
_VERSION = re.compile(r"^v\d+(\.\d+)*$", re.I)
_EMAIL = re.compile(r"^[^\s@/]+@[^\s@/]+\.[A-Za-z]{2,}$")
_PHONE = re.compile(r"^\+\d{7,15}$")
_API_WORD = re.compile(r"^(api|apis|rest|version|versions|v)$", re.I)
_RUT = re.compile(r"^\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]$")  # not in har2sdk: Chilean RUT/RUN


def looks_like_words(seg):
    runs = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", seg)
    wordy = sum(len(r) for r in runs if len(r) >= 3 and re.search(r"[aeiouy]", r, re.I))
    total = len(re.sub(r"[^A-Za-z0-9]", "", seg)) or 1
    return wordy / total >= 0.7


def is_value_segment(seg, prev=None):
    """Is this path segment a value (an id) rather than the name of a resource?"""
    if not seg or _VERSION.match(seg):
        return False
    if re.search(r"\s", seg.strip()) or len(seg) > 80:
        return True
    if _DATE.match(seg) or _EMAIL.match(seg) or _PHONE.match(seg) or _RUT.match(seg) or _UUID.match(seg) or _ULID.match(seg):
        return True
    if re.match(r"^\d$", seg) and prev and _API_WORD.match(prev):
        return False
    if _INT.match(seg):
        return True
    if _HEXID.match(seg) and re.search(r"\d", seg):
        return True
    if _PREFIXED.match(seg) and re.search(r"\d", seg) and not looks_like_words(seg):
        return True
    if len(seg) >= 16 and re.match(r"^[A-Za-z0-9_\-.~]+$", seg) and re.search(r"\d", seg) and re.search(r"[A-Za-z]", seg) \
            and not looks_like_words(seg):
        return True
    if re.match(r"^[a-z0-9]+(-[a-z0-9]+)+-\d{3,}$", seg, re.I):
        return True
    return False


def template_path(path):
    segs, out, prev = path.split("/"), [], None
    for s in segs:
        out.append("{id}" if s and is_value_segment(s, prev) else s)
        prev = s or prev
    return "/".join(out) or "/"


# ---------------------------------------------------------------- secrets
SECRET_NAME = re.compile(r"pass|clave|contrase|pwd|secret|\bpin\b", re.I)
USER_NAME = re.compile(r"user|usuario|login|email|correo|mail|\brut\b|\brun\b|dni|cuenta|account|nombre_?usuario|username", re.I)
SECRET_MARK, USER_MARK = "<secret>", "<user>"


def mask_secrets(obj, secret_values=(), user_values=()):
    """Replaces passwords (by field name or by known value) so they never end up in any artifact."""
    sv = {v for v in secret_values if v}
    uv = {v for v in user_values if v}
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                out[k] = mask_secrets(v, sv, uv)
            elif SECRET_NAME.search(str(k)) and v not in (None, ""):
                out[k] = SECRET_MARK
            elif isinstance(v, str) and v in sv:
                out[k] = SECRET_MARK
            elif isinstance(v, str) and v in uv:
                out[k] = USER_MARK
            else:
                out[k] = v
        return out
    if isinstance(obj, list):
        return [mask_secrets(x, sv, uv) for x in obj]
    return obj


# ---------------------------------------------------------------- HTML forms
class _FormParser(HTMLParser):
    """Reads form controls with their type, value, options and visible label (label for, placeholder,
    aria-label, or the text right before the control, as in the table layouts of old portals)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.controls, self.labels, self.forms = [], {}, []
        self._text, self._label_for, self._label_txt = "", None, ""
        self._select, self._option, self._textarea = None, None, None
        self._form = None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if tag == "form":
            self._form = {"action": a.get("action", ""), "method": (a.get("method") or "GET").upper(), "id": a.get("id") or a.get("name") or ""}
            self.forms.append(self._form)
        elif tag == "label":
            self._label_for, self._label_txt = a.get("for"), ""
        elif tag in ("input", "button") and a.get("name"):
            t = (a.get("type") or ("submit" if tag == "button" else "text")).lower()
            self.controls.append({"tag": tag, "type": t, "name": a["name"], "id": a.get("id", ""), "value": a.get("value", ""),
                                  "checked": "checked" in a, "hint": a.get("placeholder") or a.get("aria-label") or a.get("title") or "",
                                  "prev_text": self._text[-80:], "form": self._form["id"] if self._form else None,
                                  "onclick": a.get("onclick", "")})
            self._text = ""
        elif tag == "select" and a.get("name"):
            self._select = {"tag": "select", "type": "select", "name": a["name"], "id": a.get("id", ""), "value": None, "options": [],
                            "hint": a.get("aria-label") or a.get("title") or "", "prev_text": self._text[-80:],
                            "form": self._form["id"] if self._form else None, "onchange": a.get("onchange", "")}
            self.controls.append(self._select)
            self._text = ""
        elif tag == "option" and self._select is not None:
            self._option = {"value": a.get("value"), "label": "", "selected": "selected" in a}
            self._select["options"].append(self._option)
        elif tag == "textarea" and a.get("name"):
            self._textarea = {"tag": "textarea", "type": "textarea", "name": a["name"], "id": a.get("id", ""), "value": "",
                              "hint": a.get("placeholder") or "", "prev_text": self._text[-80:],
                              "form": self._form["id"] if self._form else None}
            self.controls.append(self._textarea)
            self._text = ""
        elif tag in ("tr", "td", "th", "table", "div", "p", "br", "li", "fieldset", "h1", "h2", "h3", "h4", "h5", "h6", "form", "ul"):
            self._text += "\n"

    def handle_endtag(self, tag):
        if tag == "label":
            if self._label_for:
                self.labels[self._label_for] = self._label_txt.strip()
            self._label_for = None
        elif tag == "select" and self._select is not None:
            opts = self._select["options"]
            for o in opts:
                if o["value"] is None:
                    o["value"] = o["label"].strip()
                o["label"] = re.sub(r"\s+", " ", o["label"]).strip()
            sel = next((o for o in opts if o["selected"]), opts[0] if opts else None)
            self._select["value"] = sel["value"] if sel else ""
            self._select = None
        elif tag == "option":
            self._option = None
        elif tag == "textarea":
            self._textarea = None
        elif tag == "form":
            self._form = None

    def handle_data(self, data):
        if self._option is not None:
            self._option["label"] += data
        elif self._textarea is not None:
            self._textarea["value"] += data
        else:
            self._text = (self._text + data)[-200:]
            if self._label_for is not None:
                self._label_txt += data


def parse_controls(html):
    """Form controls of an HTML page, with their visible label already resolved."""
    p = _FormParser()
    try:
        p.feed(html or "")
        p.close()
    except Exception:
        pass
    for c in p.controls:
        lbl = p.labels.get(c.get("id") or "\0") or c.get("hint") or ""
        if not lbl and c["type"] not in ("hidden", "submit", "button", "image", "reset"):
            lines = [x.strip(" :*\t") for x in (c.get("prev_text") or "").split("\n") if x.strip(" :*\t")]
            lbl = lines[-1][-40:] if lines else ""
        c["label"] = re.sub(r"\s+", " ", lbl).strip(" :*")
    return p.controls


def form_state(html):
    """What the browser would submit by default: input values (hidden and visible), the selected option
    of each select, checked checkboxes and textareas. {name: value}"""
    st = {}
    for c in parse_controls(html):
        t = c["type"]
        if t in ("submit", "button", "image", "reset", "file"):
            continue
        if t in ("checkbox", "radio"):
            if c.get("checked"):
                st[c["name"]] = c["value"] or "on"
            continue
        st[c["name"]] = c.get("value") or ""   # if repeated (partial responses appended), the last one wins
    return st


# ---------------------------------------------------------------- fresh values in any response
def _esc(s):
    return re.escape(s)


def fresh_value(field, text):
    """Finds the current value of a field in a response: full HTML, partial XML response (JSF), pipe-delimited
    delta (UpdatePanel) or JSON. If it appears several times, the last (newest) one wins.
    Universal: it knows formats, not frameworks."""
    if not text or not field:
        return None
    f = _esc(field)
    best = None   # (position, value)
    for m in re.finditer(r"<input\b[^>]*\bname=[\"']" + f + r"[\"'][^>]*>", text, re.I):
        v = re.search(r"\bvalue=[\"']([^\"']*)[\"']", m.group(0), re.I)
        best = (m.start(), _unescape(v.group(1)) if v else "")
    for m in re.finditer(r"<update\s+id=[\"'][^\"']*" + f + r"[^\"']*[\"']>\s*<!\[CDATA\[(.*?)\]\]>", text, re.S):
        if "<" not in m.group(1) and (best is None or m.start() > best[0]):
            best = (m.start(), m.group(1))
    for m in re.finditer(r"\|" + f + r"\|([^|]*)\|", text):
        if best is None or m.start() > best[0]:
            best = (m.start(), m.group(1))
    if best is None:
        m = re.search(r"[\"']" + f + r"[\"']\s*:\s*[\"']([^\"']*)[\"']", text)
        if m:
            best = (m.start(), m.group(1))
    return best[1] if best else None


def _unescape(s):
    import html as _h
    return _h.unescape(s)


def partial_fragments(text):
    """HTML fragments inside partial responses (CDATA of <update>, deltas), to read their forms."""
    frags = re.findall(r"<!\[CDATA\[(.*?)\]\]>", text or "", re.S)
    return "\n".join(frags)


# ---------------------------------------------------------------- context left by each response
def leaf_values(obj, prefix=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from leaf_values(v, f"{prefix}.{k}" if prefix else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:30]):
            yield from leaf_values(v, f"{prefix}[{i}]")
    elif obj is not None:
        yield prefix, str(obj)


def response_values(text, mime, headers):
    """(path, value) pairs a response makes available to later requests.
    Path names are shared by mapper.py (to find dependencies) and dadi_run.py (to resolve them)."""
    out = []
    t = text or ""
    js = None
    if t.strip()[:1] in ("{", "["):
        try:
            js = json.loads(t)
        except Exception:
            js = None
    if js is not None:
        out += [(p, v) for p, v in leaf_values(js)]
    if t.lstrip().startswith("<") or "html" in (mime or "") or "xml" in (mime or ""):
        for m in re.finditer(r"<input\b[^>]*>", t, re.I):
            n = re.search(r"\bname=[\"']([^\"']+)", m.group(0))
            v = re.search(r"\bvalue=[\"']([^\"']*)", m.group(0))
            if n and v and v.group(1):
                out.append(("html.input." + n.group(1), _unescape(v.group(1))))
        for m in re.finditer(r"<update\s+id=[\"']([^\"']+)[\"']>\s*<!\[CDATA\[(.*?)\]\]>", t, re.S):
            if len(m.group(2)) <= 4000 and "<" not in m.group(2):
                out.append(("xml.update." + m.group(1), m.group(2)))
        for m in re.finditer(r"[?&]([A-Za-z_][\w.-]*)=([^&\"'<>\s#]{1,80})", t):
            out.append(("html.link." + m.group(1), _unescape(m.group(2))))
    for m in re.finditer(r"\|hiddenField\|([^|]+)\|([^|]*)\|", t):
        out.append(("delta." + m.group(1), m.group(2)))
    for name, value in headers or []:
        hn = name.lower()
        if hn == "set-cookie":
            out.append(("set-cookie", value.split(";")[0].split("=", 1)[-1]))
        elif hn == "location":
            sp = urlsplit(value)
            out += [("location." + k, v) for k, v in parse_qsl(sp.query)]
            out += [("location.path", s) for s in sp.path.split("/") if s and is_value_segment(s)]
    return out


def is_login_page(text):
    """A page with a password field is the login page (universal)."""
    return bool(re.search(r"<input\b[^>]*type=[\"']?password", text or "", re.I))


# ---------------------------------------------------------------- readable summary of a response
def html_tables(html, max_rows=50):
    """HTML tables as lists of records {header: value}."""
    tables = []
    for tm in re.finditer(r"<table\b.*?</table>", html or "", re.S | re.I):
        if re.search(r"<(input|select|textarea)\b", tm.group(0), re.I):
            continue   # a form layout table is not data
        rows = []
        for rm in re.finditer(r"<tr\b.*?</tr>", tm.group(0), re.S | re.I):
            cells = [re.sub(r"\s+", " ", _unescape(re.sub(r"<[^>]+>", " ", c))).strip()
                     for c in re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", rm.group(0), re.S | re.I)]
            if cells and any(cells):
                rows.append(cells)
        if len(rows) >= 2 and len(rows[0]) >= 2:
            head = [h or f"col{i+1}" for i, h in enumerate(rows[0])]
            recs = [dict(zip(head, r)) for r in rows[1:max_rows + 1] if len(r) == len(head)]
            if recs:
                tables.append(recs)
        elif rows:
            tables.append([{"col1": r[0], **{f"col{i+1}": x for i, x in enumerate(r[1:], 1)}} for r in rows[:max_rows]])
    return tables


MSG_HINT = re.compile(r"(msg|mensaje|message|alert|aviso|error|exito|success|info|notice|warning|lbl[A-Z]?\w*(Mensaje|Msg|Error|Resultado))", re.I)


def html_messages(html):
    """Messages to the user: elements whose id or class says message, alert or error."""
    out = []
    for m in re.finditer(r"<(span|div|p|li|label|td)\b([^>]*)>(.*?)</\1>", html or "", re.S | re.I):
        attrs = m.group(2)
        ident = " ".join(re.findall(r"\b(?:id|class|role)=[\"']([^\"']+)", attrs))
        if ident and MSG_HINT.search(ident):
            txt = re.sub(r"\s+", " ", _unescape(re.sub(r"<[^>]+>", " ", m.group(3)))).strip()
            if txt and txt not in out and len(txt) < 300:
                out.append(txt)
    return out[:10]


def summarize(status, url, mime, text, headers=None, raw=b""):
    """What the agent sees: JSON as is; HTML as title, messages, tables, fields and text; files as metadata."""
    hdr = {k.lower(): v for k, v in (headers or [])}
    disp = hdr.get("content-disposition", "")
    if "attachment" in disp or re.search(r"pdf|excel|spreadsheet|msword|officedocument|octet-stream|zip", mime or ""):
        import base64
        fn = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disp)
        out = {"status": status, "url": url, "file": fn.group(1) if fn else None, "mime": mime, "bytes": len(raw or b"")}
        if raw and len(raw) <= 300_000:
            out["base64"] = base64.b64encode(raw).decode()
        if re.search(r"csv|text/", mime or "") and text:
            out["text"] = text[:4000]
        return out
    t = text or ""
    if t.strip()[:1] in ("{", "["):
        try:
            return {"status": status, "url": url, "json": json.loads(t)}
        except Exception:
            pass
    if t.lstrip().startswith("<?xml") and "partial-response" in t:
        t = partial_fragments(t)
    if "<" in t:
        title = re.search(r"<title>(.*?)</title>", t, re.I | re.S)
        body = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", t, flags=re.S | re.I)
        visible = re.sub(r"\s+", " ", _unescape(re.sub(r"<[^>]+>", " ", body))).strip()
        fields = {c["label"] or c["name"]: c.get("value") for c in parse_controls(t)
                  if c["type"] not in ("hidden", "submit", "button", "image", "reset", "password") and (c.get("value") or c["type"] == "select")}
        links = []
        for m in re.finditer(r"<a\b[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", t, re.S | re.I):
            txt = re.sub(r"\s+", " ", _unescape(re.sub(r"<[^>]+>", " ", m.group(2)))).strip()
            if txt and not m.group(1).startswith(("javascript:", "mailto:")):
                links.append({"text": txt[:60], "href": _unescape(m.group(1))})
        return {"status": status, "url": url, "title": re.sub(r"\s+", " ", title.group(1)).strip() if title else None,
                "messages": html_messages(t), "tables": html_tables(t), "fields": fields, "links": links[:25], "text": visible[:2500]}
    return {"status": status, "url": url, "text": t[:3000]}


# ---------------------------------------------------------------- action_id
# A stable, deterministic id for each mapped action, so the API catalog and the MCP catalog can be built from it.
# Format: <site>__<verb>_<resource>, snake_case ASCII, at most 64 characters (the MCP tool-name limit).
#   site     = the site's registrable name without the TLD (bcentral.cl -> bcentral, www.sii.gob.cl -> sii,
#              intranet.transportes-ejemplo.cl -> transportes_ejemplo); IPs and localhost keep the port (127_0_0_1_8771)
#   verb     = read | create | update | delete | auth | write  (write: a form seen but never submitted)
#   resource = path of the step that carries the action's effect (no value segments, no extension, no api/rest/v1)
#              + what was triggered on that URL, since several actions often share it: the button, or the
#                __EVENTTARGET / javax.faces.source control (WebForms, JSF), or a dispatch parameter such as ?accion=emitir
# If it does not fit in 64 characters, the leading path segments are dropped and a 4-hex hash of the full id is
# appended, so it stays unique and deterministic.
# It depends only on the requests, never on the action's human name or on Jev, so re-mapping the same site gives
# the same ids. The words in <resource> come from the site's own URLs and controls (so, in the site's language).
ID_VERBS = ("read", "create", "update", "delete", "auth", "write")
ID_EXT = re.compile(r"\.(aspx?|ashx|asmx|axd|php\d?|jspx?|xhtml|jsf|faces|do|action|cgi|pl|cfm|html?)$", re.I)
ID_SKIP_SEG = re.compile(r"^(api|rest|services?|v\d+(\.\d+)?)$", re.I)
EVENT_FIELD = re.compile(r"^(__EVENTTARGET|javax\.faces\.source)$")
DISPATCH_PARAM = re.compile(r"^(action|accion|acao|op|operation|operacion|cmd|command|do|task|mode|modo|event|evento|method|metodo)$", re.I)
CONTROL_PREFIX = re.compile(r"^(?i:btn|cmd|lnk|link|button|imgbtn|ibtn|bt)(?=[A-Z0-9_])|^(?:btn|lnk)")
SECOND_LEVEL = {"com", "gob", "gov", "org", "net", "edu", "co", "ac", "mil", "nic"}


def _snake(text):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_")


def site_key(site):
    host, _, port = (site or "").lower().partition(":")
    if re.match(r"^[\d.]+$|^localhost$|^\[", host) or "." not in host:
        return _snake(f"{host}_{port}" if port else host) or "site"
    labels = host.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in SECOND_LEVEL:
        name = labels[-3]
    else:
        name = labels[-2]
    return _snake(name) or "site"


def control_key(name):
    """ctl00$cph$btnGuardar -> guardar ; frmAgenda:btnReservar -> reservar ; ctl00$cph$lnkAnular -> anular"""
    base = re.split(r"[$:.]", str(name or ""))[-1]
    base = re.sub(r"_input$", "", base)
    stripped = CONTROL_PREFIX.sub("", base)
    return _snake(stripped if len(stripped) >= 3 else base)


def action_id(site, verb, path_template, fields=None, maxlen=64):
    import hashlib
    verb = verb if verb in ID_VERBS else "read"
    segs = [ID_EXT.sub("", s) for s in (path_template or "/").split("/") if s and not s.startswith("{")]
    path = [t for t in (_snake(s) for s in segs if not ID_SKIP_SEG.match(s)) if t]
    trigger, dispatch = None, []
    fields = fields or {}
    for f in fields.values():
        if f.get("kind") == "button":
            trigger = control_key(f.get("field"))
            break
    if not trigger:
        for f in fields.values():
            if EVENT_FIELD.match(str(f.get("field") or "")) and isinstance(f.get("sample"), str) and f["sample"].strip():
                trigger = control_key(f["sample"])
                break
    for f in fields.values():
        s = f.get("sample")
        if DISPATCH_PARAM.match(str(f.get("field") or "")) and f.get("kind") in ("constant", "page_state") \
                and isinstance(s, str) and re.match(r"^[A-Za-z][\w\-]{1,23}$", s):
            dispatch.append(_snake(s))
    extra = [t for t in [trigger] + dispatch if t]
    head = f"{site_key(site)}__{verb}_"
    full = head + ("_".join(path + extra) or "root")
    if len(full) <= maxlen:
        return full
    h = hashlib.sha1(full.encode()).hexdigest()[:4]
    while len(path) > 1 and len(head + "_".join(path + extra + [h])) > maxlen:
        path = path[1:]
    aid = head + "_".join(path + extra + [h])
    if len(aid) > maxlen:
        aid = aid[:maxlen - 5].rstrip("_") + "_" + h
    return aid


def form_action_id(site, form):
    """action_id of a write form the explorer saw and did not submit (forms.json record)."""
    button = next(({"b": {"field": x["name"], "kind": "button"}} for x in form.get("fields") or []
                   if x.get("name") and x.get("type") in ("submit", "image")), {})
    return action_id(site, "write", urlsplit(form.get("action") or "/").path, button)


def main_step(steps):
    """The step that carries the action's effect: the last write step, else the last business read, else the last."""
    for want in (("create", "update", "delete"), ("read",)):
        for st in reversed(steps):
            if st.get("verb") in want and st.get("role") not in ("noise", "ui_support", "auth"):
                return st
    return steps[-1] if steps else {}
