#!/usr/bin/env python3
"""dadi-run: runs over HTTP the operations the Mapping left in replay.json, the way the browser would.

  dadi-run run --site <id> --op <operation>       (input JSON on stdin; JSON output on stdout)
  dadi-run list [--site <id>]                     (operations and inputs of each installed site)
  dadi-run verify --site <id> [--allow-writes]    (replays each operation with the recorded values and looks for the change)
  dadi-run install <run_dir>                      (puts replay.json where dadi-run finds it)

What it resolves on its own, with universal rules (nothing specific to one site):
- Login with the credential (DADI_<SITE>_SECRET = "user:password", or DADI_USER/DADI_PASS), session cookies,
  and it logs in again if the session expires (a page with a password field is the login page).
- Page state: before a form POST it opens the page and takes the hidden fields fresh (__VIEWSTATE,
  __EVENTVALIDATION, javax.faces.ViewState, csrf, whatever they are); in partial responses (JSF XML, deltas)
  it takes the new value of the same field.
- Dependencies: ids, tokens and links that come from earlier responses; anti-cache timestamps.
- Dropdowns: accepts the text the person sees ("Metropolitana") and maps it to the option value of the current page.
- If the HTTP replay fails (4xx/5xx, a session that does not stick), it repeats the operation in a real browser
  (browser_replay.js with Playwright), filling the same fields by name. DADI_FORCE_BROWSER=1 forces it.

Compatible with Harness's cli transport: minimal environment, temporary HOME, JSON output and exit 0.
Standard library only.
"""
import argparse, hashlib, http.client, json, os, re, shutil, ssl, subprocess, sys, time, unicodedata
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit, parse_qsl, quote

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
import universal as U  # noqa: E402

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36 DADI-run/1"
TIMEOUT = float(os.environ.get("DADI_HTTP_TIMEOUT", "30"))
SESSION_TTL = 20 * 60


class Failure(Exception):
    pass


def norm(s):
    return unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower().strip()


# ---------------------------------------------------------------- sitios
def sites_dirs():
    out = []
    if os.environ.get("DADI_SITES"):
        out.append(os.environ["DADI_SITES"])
    out.append(os.path.join(HERE, "sites"))
    return out


# replay.json files installed before the mapping moved to English keep the Spanish keys: rename them on load.
_OLD_KEYS = {"operaciones": "operations", "pasos": "steps", "formulario": "form", "campos": "fields", "campo": "field",
             "tipo": "kind", "donde": "location", "muestra": "sample", "valores": "values", "opciones": "options",
             "pagina": "page", "titulo": "title", "posicion": "position", "accion": "action", "sin_verificar": "unverified",
             "desde": "source", "requerido": "required", "verbo": "verb", "uso_pct": "usage_pct", "evidencia": "evidence",
             "prefijo": "prefix", "boton": "button", "respuesta": "response"}
_OLD_KINDS = {"usuario": "user", "secreto": "secret", "boton": "button", "constante": "constant", "parametro": "parameter",
              "dependencia": "dependency", "sesion": "session", "estado_pagina": "page_state"}


def _renamed(d):
    return {_OLD_KEYS.get(k, k): v for k, v in d.items()} if isinstance(d, dict) else d


def _upgrade_fields(fields):
    out = {}
    for key, f in (fields or {}).items():
        f = _renamed(f)
        if isinstance(f, dict) and f.get("kind") in _OLD_KINDS:
            f["kind"] = _OLD_KINDS[f["kind"]]
        out[key] = f
    return out


def upgrade_replay(replay):
    replay = _renamed(replay)
    ops = {}
    for name, op in (replay.get("operations") or {}).items():
        op = _renamed(op)
        op["inputs"] = {k: _renamed(v) for k, v in (op.get("inputs") or {}).items()}
        steps = []
        for st in op.get("steps") or []:
            st = _renamed(st)
            if "fields" in st:
                st["fields"] = _upgrade_fields(st["fields"])
            if isinstance(st.get("response"), dict):
                st["response"] = _renamed(st["response"])
            steps.append(st)
        if "steps" in op:
            op["steps"] = steps
        if isinstance(op.get("form"), dict):
            op["form"] = _renamed(op["form"])
            if "fields" in op["form"]:
                op["form"]["fields"] = _upgrade_fields(op["form"]["fields"])
        ops[name] = op
    replay["operations"] = ops
    if isinstance(replay.get("login"), dict):
        replay["login"] = _renamed(replay["login"])
        if "fields" in replay["login"]:
            replay["login"]["fields"] = _upgrade_fields(replay["login"]["fields"])
    return replay


def find_replay(site, path=None):
    if path:
        return upgrade_replay(json.load(open(path, encoding="utf-8"))), os.path.dirname(os.path.abspath(path))
    for d in sites_dirs():
        p = os.path.join(d, site, "replay.json")
        if os.path.exists(p):
            return upgrade_replay(json.load(open(p, encoding="utf-8"))), os.path.dirname(p)
    raise Failure(f"replay.json for site {site} not found. Run `dadi-run install <run_dir>` or pass --replay.")


def credentials(replay):
    raw = os.environ.get(replay.get("credentialEnv") or "", "")
    if not raw and os.environ.get("DADI_USER"):
        return os.environ["DADI_USER"], os.environ.get("DADI_PASS", "")
    if not raw:
        cands = [v for k, v in os.environ.items() if re.match(r"^DADI_[A-Z0-9_]+_SECRET$", k)]
        raw = cands[0] if len(cands) == 1 else ""
    if ":" in raw:
        u, p = raw.split(":", 1)
        return u, p
    return (raw or None), None


# ---------------------------------------------------------------- HTTP with a session
class Sesion:
    def __init__(self, replay, state_dir=None, user=None):
        self.replay = replay
        self.origin = replay.get("origin") or f"https://{replay['site']}"
        self.cookies, self.ctx, self.pages = {}, {}, {}
        self.last_html, self.last = None, None
        self.logged = False
        self.trace = []
        key = hashlib.sha256(f"{replay.get('id')}|{user}".encode()).hexdigest()[:16]
        self.state_path = os.path.join(state_dir, f"{key}.json") if state_dir else None
        if self.state_path and os.path.exists(self.state_path):
            try:
                st = json.load(open(self.state_path))
                if time.time() - st.get("t", 0) < SESSION_TTL:
                    self.cookies, self.ctx, self.logged = st.get("cookies", {}), st.get("ctx", {}), st.get("logged", False)
            except Exception:
                pass

    def save(self):
        if not self.state_path:
            return
        os.makedirs(os.path.dirname(self.state_path), mode=0o700, exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump({"t": time.time(), "cookies": self.cookies, "ctx": {k: v for k, v in self.ctx.items() if len(v) < 4000},
                       "logged": self.logged}, f)
        os.replace(tmp, self.state_path)

    def forget(self):
        self.cookies, self.ctx, self.logged = {}, {}, False
        if self.state_path and os.path.exists(self.state_path):
            os.remove(self.state_path)

    def _conn(self, u):
        host = u.hostname
        port = u.port or (443 if u.scheme == "https" else 80)
        local = host in ("localhost",) or re.match(r"^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", host or "")
        proxy = None if local else (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")) if u.scheme == "https" else None
        if u.scheme == "https":
            ctx = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or None)
            if proxy:
                pu = urlsplit(proxy)
                c = http.client.HTTPSConnection(pu.hostname, pu.port or 80, timeout=TIMEOUT, context=ctx)
                c.set_tunnel(host, port)
                return c
            return http.client.HTTPSConnection(host, port, timeout=TIMEOUT, context=ctx)
        return http.client.HTTPConnection(host, port, timeout=TIMEOUT)

    def request(self, method, url, body=None, ctype=None, headers=None, referer=None):
        """One request with the session cookies; follows redirects like the browser. Returns the final response."""
        cur, m, b = url, method, body
        for hop in range(8):
            u = urlsplit(cur)
            if f"{u.scheme}://{u.netloc}" != self.origin and u.netloc != urlsplit(self.origin).netloc:
                raise Failure(f"Blocked: {u.netloc} is not the mapped site ({self.origin})")
            h = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                 "Accept-Language": "es-CL,es;q=0.9"}
            h.update(headers or {})
            if self.cookies:
                h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            if referer:
                h["Referer"] = referer
            data = None
            if b is not None:
                data = b if isinstance(b, bytes) else b.encode("utf-8")
                h["Content-Type"] = ctype or "application/x-www-form-urlencoded"
            t0 = time.time()
            c = self._conn(u)
            try:
                c.request(m, urlunsplit(("", "", u.path or "/", u.query, "")), body=data, headers=h)
                r = c.getresponse()
                raw = r.read()
            except (OSError, http.client.HTTPException) as ex:
                raise Failure(f"Could not connect to {u.netloc}: {ex}")
            finally:
                c.close()
            hdrs = r.getheaders()
            for k, v in hdrs:
                if k.lower() == "set-cookie":
                    kv = v.split(";")[0]
                    n, _, val = kv.partition("=")
                    if re.search(r"expires=[^;]*19[78]\d|max-age=0", v, re.I) or val == "":
                        self.cookies.pop(n.strip(), None)
                    else:
                        self.cookies[n.strip()] = val.strip()
            self.trace.append({"step": f"{m} {u.path}{'?' + u.query if u.query else ''}"[:160], "status": r.status, "ms": int(1000 * (time.time() - t0))})
            loc = dict((k.lower(), v) for k, v in hdrs).get("location")
            if r.status in (301, 302, 303, 307, 308) and loc:
                for p, v in U.response_values("", "", [("Location", loc)]):
                    self.ctx[p] = v
                referer = cur
                cur = urljoin(cur, loc)
                if r.status not in (307, 308):
                    m, b = "GET", None
                continue
            res = self._response(r.status, cur, hdrs, raw)
            self.learn(res)
            return res
        raise Failure("Too many redirects")

    def _response(self, status, url, hdrs, raw):
        hd = {k.lower(): v for k, v in hdrs}
        mime = hd.get("content-type", "")
        cs = re.search(r"charset=([\w-]+)", mime, re.I)
        cs = cs.group(1) if cs else (re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", raw[:3000], re.I) or [None, b"utf-8"])[1].decode()
        try:
            text = raw.decode(cs, "replace")
        except LookupError:
            text = raw.decode("utf-8", "replace")
        return {"status": status, "url": url, "mime": mime, "headers": hdrs, "text": text, "raw": raw, "charset": cs}

    def learn(self, res):
        self.last = res
        for p, v in U.response_values(res["text"], res["mime"], res["headers"]):
            self.ctx[p] = v
        t = res["text"]
        if "<input" in t or "<form" in t or "<select" in t:
            path = urlsplit(res["url"]).path
            if t.lstrip().startswith("<?xml") or "<partial-response" in t[:300]:
                self.pages[path] = self.pages.get(path, "") + "\n" + t   # partial response: appended to the page
            else:
                self.pages[path] = t
                self.last_html = t


# ---------------------------------------------------------------- running one operation
class Runner:
    def __init__(self, replay, user, pwd, state_dir=None):
        self.replay, self.user, self.pwd = replay, user, pwd
        self.s = Sesion(replay, state_dir, user)
        self.committed = False   # a write step (not GET/HEAD) already got a non-error answer

    # --- login
    def login(self, force=False):
        lg = self.replay.get("login")
        if not lg or (self.s.logged and not force):
            return
        if not self.user or self.pwd is None:
            raise Failure(f"The site requires login and the credential is missing ({self.replay.get('credentialEnv')} as user:password).")
        if force:
            self.s.cookies, self.s.ctx = {}, {}
        page = self.s.request("GET", lg.get("page") or lg["url"])
        if not U.is_login_page(page["text"]) and self.s.cookies and lg.get("body_kind") != "json":
            self.s.logged = True   # there was a session already
            return
        body = {}
        for key, f in lg["fields"].items():
            if f["location"] != "body":
                continue
            t, name = f["kind"], f["field"]
            if t == "secret":
                body[name] = self.pwd
            elif t == "user":
                body[name] = self.user
            elif t == "page_state":
                v = U.fresh_value(name, page["text"])
                body[name] = v if v is not None else ("" if str(f.get("sample", "")).startswith("<opaque") else f.get("sample", ""))
            else:
                body[name] = f.get("sample", "")
        if not any(f["kind"] == "user" for f in lg["fields"].values()):   # no marker: the first visible field
            for key, f in lg["fields"].items():
                if f["kind"] == "parameter":
                    body[f["field"]] = self.user
                    break
        if lg.get("body_kind") == "json":
            data, ctype = json.dumps(body), "application/json"
        else:
            data, ctype = urlencode(body, encoding=page.get("charset") or "utf-8"), "application/x-www-form-urlencoded"
        hdr = {k: v for k, v in (lg.get("headers") or {}).items() if k in ("x-requested-with", "accept")}
        res = self.s.request(lg["method"], lg["url"], data, ctype, hdr, referer=page["url"])
        if res["status"] >= 400 or U.is_login_page(res["text"]):
            raise Failure("The portal rejected the login: check user and password.")
        self.s.logged = True

    # --- values
    def _subst(self, inputs_by_sample, value):
        return inputs_by_sample.get(str(value)) if value not in (None, "") and len(str(value)) >= 3 else None

    def _page_text(self, step_url, page_url=None):
        for p in (urlsplit(step_url).path, urlsplit(page_url).path if page_url else None):
            if p and p in self.s.pages:
                return self.s.pages[p]
        return self.s.last_html or (self.s.last or {}).get("text", "")

    def _select_value(self, field, value, page_text):
        """Visible text of an option -> its value, using the options the page has right now."""
        for c in U.parse_controls(page_text):
            if c["name"] == field and c["type"] == "select":
                for o in c.get("options", []):
                    if norm(o["label"]) == norm(value) or str(o["value"]) == str(value):
                        return o["value"]
                for o in c.get("options", []):
                    if norm(value) and norm(value) in norm(o["label"]):
                        return o["value"]
        return value

    def value_for(self, i, key, f, ctx_in):
        tgt, given, by_sample, page_text = ctx_in
        name, t = f["field"], f["kind"]
        if (i, key) in tgt:
            prop = tgt[(i, key)]
            if prop in given:
                v = given[prop]
                return self._select_value(name, v, page_text) if f.get("control") == "select" or f.get("options") else v
            if f["location"] == "body":
                st = U.form_state(page_text)
                return st.get(name, "")
            return None   # optional query/path not given: not sent
        if t == "secret":
            return self.pwd
        if t == "user":
            return self.user
        if t == "timestamp":
            return str(int(time.time() * 1000))
        sub = self._subst(by_sample, f.get("sample"))
        if sub is not None and t in ("dependency", "constant", "page_state", "session"):
            return sub
        if t in ("button", "constant"):
            return f.get("sample")
        if t == "page_state":
            v = U.fresh_value(name, page_text)
            if v is None or f.get("control") in ("select", "textarea", "checkbox", "radio"):
                st = U.form_state(page_text + "\n" + U.partial_fragments(page_text))
                if name in st:
                    v = st[name]
                elif f.get("control") in ("checkbox", "radio"):
                    return None   # unchecked: the browser does not send it
            if v is None:
                v = U.fresh_value(name, (self.s.last or {}).get("text", ""))
            if v is not None:
                return v
            m = f.get("sample")
            return "" if isinstance(m, str) and m.startswith("<opaque") else m
        if t in ("dependency", "session"):
            d = f.get("source")
            if d and d in self.s.ctx:
                return self.s.ctx[d]
            v = U.fresh_value(name, page_text)
            return v if v is not None else f.get("sample")
        return f.get("sample")

    def run(self, opname, given):
        ops = self.replay["operations"]
        opname = resolve_op(self.replay, opname)
        op = ops[opname]
        given = {k: v for k, v in (given or {}).items() if v is not None}
        unknown = [k for k in given if k not in op["inputs"]]
        if unknown:
            raise Failure(f"Unknown inputs for {opname}: {unknown}. Accepted: {list(op['inputs'])}")
        if op.get("form"):
            return self.run_form(op, given)
        tgt = {(t[0], t[1]): prop for prop, inp in op["inputs"].items() for t in inp["targets"]}
        by_sample = {}
        for prop, inp in op["inputs"].items():
            if prop in given:
                for s in (inp.get("values") or []) + [inp.get("sample")]:
                    if s not in (None, "") and len(str(s)) >= 3:
                        by_sample[str(s)] = str(given[prop])
        self.login()
        results = []
        for i, st in enumerate(op["steps"]):
            res = self.tracked_step(i, st, tgt, given, by_sample)
            if res is not None and U.is_login_page(res["text"]) and self.replay.get("login"):
                self.login(force=True)   # the session expired: log in again and repeat the step
                res = self.tracked_step(i, st, tgt, given, by_sample)
            if res is None:
                continue
            if res["status"] >= 400:
                raise Failure(f"Step {i + 1} ({st['method']} {urlsplit(st['url']).path}) answered {res['status']}: "
                            f"{(U.summarize(res['status'], res['url'], res['mime'], res['text']).get('title') or '')[:200]}")
            if U.is_login_page(res["text"]) and self.replay.get("login"):
                raise Failure("The session does not stick after logging in again.")
            results.append(res)
        if not results:
            return {"status": 200, "url": self.s.origin, "mime": "", "text": "", "headers": [], "raw": b""}
        return results[-1]

    def tracked_step(self, i, st, tgt, given, by_sample):
        """step(), noting whether the site accepted a write: its first answer, before any redirect, was not an error.
        The final status can still fail (e.g. the confirmation page after the redirect) once the write is saved."""
        n = len(self.s.trace)
        try:
            return self.step(i, st, tgt, given, by_sample)
        finally:
            if any(t["step"].split(" ")[0] not in ("GET", "HEAD") and t["status"] < 400 for t in self.s.trace[n:]):
                self.committed = True

    def step(self, i, st, tgt, given, by_sample):
        page_url = st.get("page")
        if page_url:   # open the form page to get its fresh state
            u = urlsplit(page_url)
            q = [(k, by_sample.get(v, v)) for k, v in parse_qsl(u.query, keep_blank_values=True)]
            page_url = urlunsplit((u.scheme, u.netloc, u.path, urlencode(q), ""))
            self.s.request("GET", page_url)
        page_text = self._page_text(st["url"], page_url)
        cx = (tgt, given, by_sample, page_text)
        u = urlsplit(st["url"])
        # ruta
        segs = u.path.split("/")
        for key, f in st["fields"].items():
            if f["location"] == "path":
                v = self.value_for(i, key, f, cx)
                if v is None:
                    return None
                segs[f["position"]] = quote(str(v), safe="")
        # query
        q = []
        for k, v0 in parse_qsl(u.query, keep_blank_values=True):
            f = st["fields"].get("query." + k)
            v = self.value_for(i, "query." + k, f, cx) if f else v0
            if v is not None:
                q.append((k, v))
        url = urlunsplit((u.scheme, u.netloc, "/".join(segs), urlencode(q), ""))
        # headers
        hdr = {}
        for k, v in (st.get("headers") or {}).items():
            f = st["fields"].get("header." + k)
            if f and f["kind"] in ("session", "dependency"):
                val = self.s.ctx.get(f.get("source") or "", None)
                if val is not None:
                    v = (f.get("prefix") or "") + val
            if k != "accept" or v:
                hdr[k] = v
        # body
        body, ctype = None, None
        if st["method"] not in ("GET", "HEAD"):
            kind = st.get("body_kind")
            fields = {}
            for key, f in st["fields"].items():
                if f["location"] == "body":
                    v = self.value_for(i, key, f, cx)
                    if v is not None:
                        fields[f["field"]] = v
            if kind == "json":
                body, ctype = json.dumps(fields, ensure_ascii=False), st.get("content_type") or "application/json"
            elif kind == "raw":
                body, ctype = str(st["fields"].get("body", {}).get("sample") or ""), st.get("content_type")
            elif kind in ("form", "multipart") or fields:
                cs = re.search(r"charset=([\w-]+)", st.get("content_type") or "")
                body = urlencode({k: ("" if v is None else str(v)) for k, v in fields.items()},
                                 encoding=(cs.group(1) if cs else "utf-8"), errors="replace")
                ctype = "application/x-www-form-urlencoded" + (f"; charset={cs.group(1)}" if cs else "")
        return self.s.request(st["method"], url, body, ctype, hdr, referer=page_url or self.s.last and self.s.last["url"])

    def run_form(self, op, given):
        """Write form seen by the explorer and never submitted: open the page, fill it in and submit."""
        fm = op["form"]
        self.login()
        page = self.s.request("GET", fm["page"])
        st = U.form_state(page["text"])
        for prop, inp in op["inputs"].items():
            if prop in given:
                st[inp["field"]] = self._select_value(inp["field"], given[prop], page["text"])
        btn = next((c for c in U.parse_controls(page["text"]) if c["type"] in ("submit", "image") and
                    (c.get("value") == fm.get("button") or c["name"] == fm.get("button"))), None)
        if btn and btn["name"]:
            st[btn["name"]] = btn.get("value") or ""
        action = urljoin(page["url"], fm["action"])
        if fm["method"].upper() == "GET":
            return self.s.request("GET", action.split("?")[0] + "?" + urlencode(st), referer=page["url"])
        return self.s.request("POST", action, urlencode(st), "application/x-www-form-urlencoded", referer=page["url"])


# ---------------------------------------------------------------- navegador (fallback)
def browser_plan(replay, op, given, user, pwd):
    tgt = {(t[0], t[1]): prop for prop, inp in op["inputs"].items() for t in inp["targets"]}
    by_sample = {}
    for prop, inp in op["inputs"].items():
        if prop in given:
            for s in (inp.get("values") or []) + [inp.get("sample")]:
                if s not in (None, "") and len(str(s)) >= 3:
                    by_sample[str(s)] = str(given[prop])
    plan = {"origin": replay.get("origin"), "steps": []}
    lg = replay.get("login")
    if lg:
        plan["login"] = {"page": lg.get("page") or lg["url"], "user": user, "pass": pwd,
                         "user_field": next((f["field"] for f in lg["fields"].values() if f["kind"] == "user"), None),
                         "pass_field": next((f["field"] for f in lg["fields"].values() if f["kind"] == "secret"), None)}
    def sub_url(url):
        u = urlsplit(url)
        q = [(k, by_sample.get(v, v)) for k, v in parse_qsl(u.query, keep_blank_values=True)]
        segs = [by_sample.get(s, s) for s in u.path.split("/")]
        return urlunsplit((u.scheme, u.netloc, "/".join(segs), urlencode(q), ""))
    for i, st in enumerate(op["steps"]):
        if st.get("page"):
            plan["steps"].append({"open": sub_url(st["page"])})
        if st["method"] == "GET":
            plan["steps"].append({"open": sub_url(st["url"])})
            continue
        if st.get("body_kind") == "json":
            body = {}
            for key, f in st["fields"].items():
                if f["location"] == "body":
                    p = tgt.get((i, key))
                    body[f["field"]] = given.get(p, f.get("sample")) if p else by_sample.get(str(f.get("sample")), f.get("sample"))
            plan["steps"].append({"fetch": {"method": st["method"], "url": sub_url(st["url"]), "json": body}})
            continue
        fill, click, event = {}, None, None
        for key, f in st["fields"].items():
            if f["location"] != "body":
                continue
            p = tgt.get((i, key))
            if p and p in given:
                fill[f["field"]] = given[p]
            elif f["kind"] == "button":
                click = f["field"]
            elif f["kind"] == "constant" and isinstance(f.get("sample"), str) and re.match(r"^[\w$:.\-]{3,}$", f["sample"]) \
                    and f["field"].startswith("__"):
                event = f["sample"]   # the control that posted back (set by the page's JS)
        plan["steps"].append({"fill": fill, "click": click, "event": event})
    return plan


def run_browser(replay, op, given, user, pwd):
    js = os.path.join(HERE, "browser_replay.js")
    node = shutil.which("node")
    if not node or not os.path.exists(js):
        raise Failure("No fallback browser (node or browser_replay.js is missing).")
    env = dict(os.environ)
    gl = subprocess.run([node, "-e", "process.stdout.write(require('child_process').execSync('npm root -g').toString())"],
                        capture_output=True, text=True, timeout=20) if not env.get("NODE_PATH") else None
    if gl is not None and gl.returncode == 0:
        env["NODE_PATH"] = os.path.join(HERE, "node_modules") + os.pathsep + gl.stdout.strip()
    p = subprocess.run([node, js], input=json.dumps(browser_plan(replay, op, given, user, pwd)), capture_output=True, text=True,
                       timeout=180, env=env)
    if p.returncode != 0:
        raise Failure(f"The fallback browser failed too: {(p.stderr or p.stdout).strip()[-400:]}")
    out = json.loads(p.stdout)
    if out.get("file"):
        import base64
        import mimetypes
        a = out["file"]
        mime = mimetypes.guess_type(a.get("name") or "")[0] or "application/octet-stream"
        return {"status": 200, "url": out.get("url"), "mime": mime, "text": "", "trace": out.get("trace", []),
                "headers": [("Content-Disposition", f"attachment; filename={a.get('name')}")], "raw": base64.b64decode(a.get("base64") or "")}
    return {"status": out.get("status") or 200, "url": out.get("url"), "mime": "text/html", "headers": [], "text": out.get("html", ""),
            "raw": b"", "trace": out.get("trace", [])}


# ---------------------------------------------------------------- commands
def resolve_op(replay, opname):
    """--op takes the action_id; for people, also the action's name ("void guide") or the id without the site."""
    ops = replay["operations"]
    if opname in ops:
        return opname
    norm = U._snake(opname)
    for k, o in ops.items():
        if k.split("__", 1)[-1] == norm or U._snake(o.get("action") or "") == norm:
            return k
    raise Failure(f"Operation {opname} does not exist. Available: {', '.join(ops)}")


def output_of(res, opname, via, trace, t0, op):
    summ = U.summarize(res["status"], res["url"], res["mime"], res["text"], res["headers"], res.get("raw", b""))
    errors = [m for m in summ.get("messages", []) if re.search(r"error|inv[aá]lid|debe |must |obligatori|required|incorrect|no corresponde|seleccione|select a|requerido|no existe|not found|does not exist", m, re.I)]
    # in the fallback browser, a field or button that is not on the page means the operation did not happen
    errors += [f"{t.get('step')}: {t['error']}" for t in trace if isinstance(t, dict) and t.get("error")]
    return {"ok": not errors, "action_id": opname, "action": op.get("action"), "via": via,
            **({"errors": errors} if errors else {}), "result": summ, "steps": trace, "ms": int(1000 * (time.time() - t0))}


def cmd_run(a):
    replay, sdir = find_replay(a.site, a.replay)
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    given = json.loads(raw) if raw.strip() else {}
    user, pwd = credentials(replay)
    out = run_op(replay, a.op, given, user, pwd, state_dir(sdir))
    print(json.dumps(out, ensure_ascii=False))
    return 0


def state_dir(sdir):
    return os.environ.get("DADI_STATE_DIR") or os.path.join(sdir, ".sessions")


def run_op(replay, opname, given, user, pwd, sdir, force_browser=None):
    t0 = time.time()
    opname = resolve_op(replay, opname)
    op = replay["operations"][opname]
    force_browser = os.environ.get("DADI_FORCE_BROWSER") == "1" if force_browser is None else force_browser
    unknown = [k for k, v in (given or {}).items() if v is not None and k not in op["inputs"]]
    if unknown:   # never fall back to the browser: it would ignore these inputs and submit the recorded values
        raise Failure(f"Unknown inputs for {opname}: {unknown}. Accepted: {list(op['inputs'])}")
    r = Runner(replay, user, pwd, sdir)
    if not force_browser:
        try:
            res = r.run(opname, given)
            r.s.save()
            return output_of(res, opname, "http", r.s.trace, t0, op)
        except Failure as ex:
            r.s.forget()
            err = str(ex)
            if not op.get("steps"):
                raise
            if r.committed:   # a write step already went through: replaying in the browser would send it twice
                raise Failure(f"{err} (a write step was already sent; not repeating the operation in the browser)") from ex
    else:
        err = "forced by DADI_FORCE_BROWSER"
    res = run_browser(replay, op, given, user, pwd)
    out = output_of(res, opname, "browser", res.get("trace", []), t0, op)
    out["browser_reason"] = err
    return out


def cmd_list(a):
    found = {}
    for d in sites_dirs():
        if os.path.isdir(d):
            for s in sorted(os.listdir(d)):
                p = os.path.join(d, s, "replay.json")
                if os.path.exists(p) and (not a.site or a.site == s):
                    found[s] = upgrade_replay(json.load(open(p, encoding="utf-8")))
    out = {s: {"origin": r.get("origin"), "credential": r.get("credentialEnv"),
               "operations": {k: {"name": o.get("action"), "effect": o.get("effect"), "inputs": list(o["inputs"]),
                                  "usage_pct": o.get("usage_pct")}
                               for k, o in r["operations"].items()}} for s, r in found.items()}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_install(a):
    rp = os.path.join(a.run_dir, "replay.json")
    replay = json.load(open(rp, encoding="utf-8"))
    dest = os.path.join(os.environ.get("DADI_SITES") or os.path.join(HERE, "sites"), replay["id"])
    os.makedirs(dest, exist_ok=True)
    shutil.copy(rp, os.path.join(dest, "replay.json"))
    idp = os.path.join(a.run_dir, "integration_definition.json")
    if os.path.exists(idp):
        shutil.copy(idp, os.path.join(dest, "integration_definition.json"))
    print(json.dumps({"installed": replay["id"], "at": dest, "credential": replay.get("credentialEnv"),
                      "operations": list(replay["operations"])}, ensure_ascii=False))
    return 0


def sample_input(op):
    out = {}
    for prop, inp in op["inputs"].items():
        v = inp.get("sample")
        if v in (None, "") or str(v).startswith("<"):
            continue
        for o in inp.get("options") or []:
            if str(o.get("value")) == str(v) and o.get("text"):
                v = o["text"]
        out[prop] = v
    return out


def text_of(out):
    r = out.get("result") or {}
    return json.dumps({k: r.get(k) for k in ("json", "tables", "text", "messages", "file")}, ensure_ascii=False)


def cmd_verify(a):
    replay, sdir = find_replay(a.site, a.replay)
    user, pwd = credentials(replay)
    ops = replay["operations"]
    names = [x for x in (a.ops.split(",") if a.ops else ops)]
    order = {"read": 0, "create": 1, "update": 2, "write": 2, "delete": 3}
    names.sort(key=lambda k: order.get(ops[k].get("verb") if ops[k].get("effect") == "write" else "read", 2))
    snap_ops = [k for k in ops if ops[k].get("effect") == "read" and ops[k].get("steps") and
                not any(i.get("required") for i in ops[k]["inputs"].values())]

    def snapshot():
        txt = ""
        for k in snap_ops:
            try:
                txt += text_of(run_op(replay, k, {}, user, pwd, state_dir(sdir), force_browser=a.browser))
            except Failure:
                pass
        return txt

    results = {}
    created = {}   # ids the create operations just produced (query of the result URL, top-level JSON keys)
    for k in names:
        op = ops[k]
        inp = sample_input(op)
        for p, i in op["inputs"].items():   # update/delete what was just created, not the recorded record
            if i.get("field") in created:
                inp[p] = created[i["field"]]
        if op.get("effect") == "write" and not a.allow_writes:
            results[k] = {"status": "skipped", "reason": "write: use --allow-writes only on test sites"}
            continue
        if op.get("unverified") and not a.allow_writes:
            results[k] = {"status": "skipped", "reason": "form seen by the explorer and never submitted"}
            continue
        try:
            before = snapshot() if op.get("effect") == "write" else ""
            out = run_op(replay, k, inp, user, pwd, state_dir(sdir), force_browser=a.browser)
            r = out["result"]
            last = (op.get("steps") or [{}])[-1].get("response") or {}
            if op.get("effect") == "read":
                same = (last.get("title") and r.get("title") and norm(last["title"]) == norm(r["title"])) or \
                       (last.get("mime") and (r.get("mime") or "").split(";")[0] == last["mime"].split(";")[0]) or "json" in r
                ok = out["ok"] and (r.get("status") or 200) < 400 and bool(same)
                results[k] = {"status": "verified" if ok else "failed", "via": out["via"], "ms": out["ms"], "input": inp,
                              "evidence": (r.get("title") or r.get("file") or (str(r.get("json"))[:80] if "json" in r else ""))}
            else:
                after = snapshot()
                new_lines = [ln for ln in re.split(r"[\[\]{},]", after) if ln.strip() and ln not in before]
                vals = [str(v) for v in inp.values() if len(str(v)) >= 3]
                hit = [v for v in vals if any(norm(v) in norm(n) for n in new_lines)]
                msg = r.get("messages") or []
                ok = out["ok"] and (bool(hit) or bool(msg))
                results[k] = {"status": "verified" if ok else ("ran_without_evidence" if out["ok"] else "failed"),
                              "via": out["via"], "ms": out["ms"], "input": inp,
                              "evidence": (f"{hit[:2]} appear in {', '.join(snap_ops)}" if hit else "") + (f"; message: {msg[0]}" if msg else ""),
                              **({"errors": out.get("errors")} if out.get("errors") else {})}
            if op.get("verb") == "create" and out["ok"]:
                created.update(dict(parse_qsl(urlsplit(r.get("url") or "").query)))
                if isinstance(r.get("json"), dict):
                    created.update({jk: str(jv) for jk, jv in r["json"].items() if isinstance(jv, (str, int))})
        except Failure as ex:
            results[k] = {"status": "failed", "error": str(ex)[:300], "input": inp}
    summary = {"site": replay["id"], "verified": sum(r["status"] == "verified" for r in results.values()),
               "total": len(results), "operations": results}
    json.dump(summary, open(os.path.join(sdir, "verification.json"), "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if all(r["status"] in ("verified", "skipped") for r in results.values()) else 3


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dadi-run")
    sp = ap.add_subparsers(dest="cmd", required=True)
    r = sp.add_parser("run"); r.add_argument("--site", required=True); r.add_argument("--op", required=True); r.add_argument("--replay")
    li = sp.add_parser("list"); li.add_argument("--site")
    v = sp.add_parser("verify"); v.add_argument("--site", required=True); v.add_argument("--replay"); v.add_argument("--ops")
    v.add_argument("--allow-writes", action="store_true"); v.add_argument("--browser", action="store_true")
    ins = sp.add_parser("install"); ins.add_argument("run_dir")
    a = ap.parse_args(argv)
    try:
        return {"run": cmd_run, "list": cmd_list, "verify": cmd_verify, "install": cmd_install}[a.cmd](a)
    except Failure as ex:
        print(json.dumps({"ok": False, "error": str(ex)}, ensure_ascii=False))
        print(f"dadi-run: {ex}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
