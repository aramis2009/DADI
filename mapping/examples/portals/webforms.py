#!/usr/bin/env python3
"""Live legacy portal in the ASP.NET WebForms style (SGT, dispatch guides), to test the mapping and dadi-run.

What is really hard, as on a real IIS:
- Every POST goes to the same .aspx; what changes is the button or __EVENTTARGET.
- __VIEWSTATE is signed (MAC) and bound to the page: an old one, one from another page or a made-up one -> 500
  "Validation of viewstate MAC failed".
- __EVENTVALIDATION: only accepts the dropdown values and buttons the page rendered. The comuna has to come
  from the region postback; the confirm-void button only exists after the panel was opened.
- Session with ASP.NET_SessionId + .ASPXAUTH, a JSON .asmx service, an .ashx handler returning a PDF, CSV export,
  notification polling and Google Analytics (noise).
The UI is in Spanish, like a real Chilean portal.

python3 webforms.py [port]   ->  http://127.0.0.1:8771/SGT/Login.aspx   (user operador / password sgt2026)
"""
import base64, hashlib, hmac, html, json, secrets, sys, threading, time, zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8771
KEY = secrets.token_bytes(32)
USERS = {"operador": "sgt2026"}
AUTH = {}      # .ASPXAUTH -> user
LOCK = threading.Lock()
CUSTOMERS = {"76.111.222-3": ("ACME LTDA", "Ferretería"), "77.333.444-5": ("FERRETERIA SUR SPA", "Retail"),
            "78.555.666-7": ("AGRICOLA NORTE LTDA", "Agrícola"), "96.789.012-4": ("DISTRIBUIDORA ANDES S.A.", "Distribución")}
REGIONS = {"": ("-- Seleccione --", []), "05": ("Valparaíso", ["Valparaíso", "Viña del Mar", "Quilpué"]),
            "08": ("Biobío", ["Concepción", "Talcahuano", "Los Ángeles"]),
            "13": ("Metropolitana", ["Santiago", "Providencia", "Maipú", "Puente Alto"])}
STATUSES = ["Emitida", "En tránsito", "Entregada"]
GUIDES = {}
for i, (rut, reg, com, est) in enumerate([("76.111.222-3", "13", "Maipú", "Emitida"), ("77.333.444-5", "05", "Quilpué", "En tránsito"),
                                          ("78.555.666-7", "08", "Talcahuano", "Entregada")]):
    f = 10450 + i
    GUIDES[f] = {"folio": f, "rut": rut, "customer": CUSTOMERS[rut][0], "region": reg, "comuna": com, "packages": 3 + i,
                "weight": 120.5 + 10 * i, "description": "Materiales de construcción", "status": est, "reason": "", "date": "2026-12-05"}
P = "ctl00$cph$"   # control name prefix (naming container)


def sign(obj):
    raw = zlib.compress(json.dumps(obj, separators=(",", ":")).encode())
    mac = hmac.new(KEY, raw, hashlib.sha256).digest()[:20]
    return base64.b64encode(raw + mac).decode()


def unsign(tok):
    try:
        b = base64.b64decode(tok)
        raw, mac = b[:-20], b[-20:]
        if not hmac.compare_digest(mac, hmac.new(KEY, raw, hashlib.sha256).digest()[:20]):
            return None
        return json.loads(zlib.decompress(raw))
    except Exception:
        return None


class Invalid(Exception):
    pass


def e(s):
    return html.escape(str(s), quote=True)


def layout(title, page, action, state, allowed, body, user=None, msg=""):
    vs = sign({"p": page, "n": secrets.token_hex(6), "d": state})
    ev = sign({"p": page, "a": allowed})
    menu = ""
    if user:
        menu = (f'<div id="menu"><span>Usuario: {e(user)}</span> | <a href="/SGT/Inicio.aspx">Inicio</a> | '
                f'<a href="/SGT/Guias/BuscarGuias.aspx">Buscar guías</a> | <a href="/SGT/Guias/NuevaGuia.aspx">Nueva guía</a> | '
                f'<a href="/SGT/Logout.aspx">Cerrar sesión</a></div>'
                '<script>setInterval(function(){fetch("/SGT/Handlers/Notificaciones.ashx?_=" + Date.now())}, 2500);</script>')
    m = f'<span id="ctl00_cph_lblMensaje" class="mensaje">{e(msg)}</span>' if msg else ""
    return f"""<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN">
<html><head><title>SGT - {e(title)}</title>
<link href="/SGT/App_Themes/Clasico/estilos.css" rel="stylesheet" type="text/css" />
<script async src="https://www.googletagmanager.com/gtag/js?id=G-SGT2016"></script>
</head><body>
<form name="aspnetForm" method="post" action="{e(action)}" id="aspnetForm">
<div><input type="hidden" name="__EVENTTARGET" id="__EVENTTARGET" value="" />
<input type="hidden" name="__EVENTARGUMENT" id="__EVENTARGUMENT" value="" />
<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="{vs}" /></div>
<script type="text/javascript">
var theForm = document.forms['aspnetForm'];
function __doPostBack(eventTarget, eventArgument) {{
  if (!theForm.onsubmit || (theForm.onsubmit() != false)) {{
    theForm.__EVENTTARGET.value = eventTarget; theForm.__EVENTARGUMENT.value = eventArgument; theForm.submit(); }} }}
</script>
<script src="/SGT/WebResource.axd?d=pynGkmcFUV13He1Qd6_TZA2&amp;t=637810282300000000" type="text/javascript"></script>
<div><input type="hidden" name="__VIEWSTATEGENERATOR" id="__VIEWSTATEGENERATOR" value="{hashlib.md5(page.encode()).hexdigest()[:8].upper()}" />
<input type="hidden" name="__EVENTVALIDATION" id="__EVENTVALIDATION" value="{ev}" /></div>
<h1>Sistema de Gestión de Transporte</h1>{menu}{m}
{body}
</form></body></html>"""


def select(name, options, selected, autopostback=False):
    oc = f""" onchange="javascript:setTimeout('__doPostBack(\\'{P}{name}\\',\\'\\')', 0)" """ if autopostback else " "
    opts = "".join(f'<option{" selected=\"selected\"" if v == selected else ""} value="{e(v)}">{e(l)}</option>' for v, l in options)
    return f'<select name="{P}{name}" id="ctl00_cph_{name}"{oc}>{opts}</select>'


def text(name, value="", extra=""):
    return f'<input name="{P}{name}" type="text" value="{e(value)}" id="ctl00_cph_{name}" {extra}/>'


def button(name, label):
    return f'<input type="submit" name="{P}{name}" value="{e(label)}" id="ctl00_cph_{name}" />'


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, body=b"", ct="text/html; charset=utf-8", headers=()):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ct)
        self.send_header("Server", "Microsoft-IIS/8.5")
        self.send_header("X-AspNet-Version", "4.0.30319")
        self.send_header("X-Powered-By", "ASP.NET")
        self.send_header("Cache-Control", "private")
        if "ASP.NET_SessionId=" not in (self.headers.get("Cookie") or ""):
            self.send_header("Set-Cookie", f"ASP.NET_SessionId={secrets.token_hex(12)}; path=/; HttpOnly")
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def cookie(self, name):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return None

    def user(self):
        return AUTH.get(self.cookie(".ASPXAUTH") or "")

    def redirect(self, loc, headers=()):
        self.send(302, f'<html><head><title>Object moved</title></head><body><h2>Object moved to <a href="{e(loc)}">here</a>.</h2></body></html>',
                  headers=[("Location", loc), *headers])

    def error500(self, msg):
        self.send(500, f"<html><head><title>{e(msg)}</title></head><body><h1>Server Error in '/SGT' Application.</h1>"
                       f"<h2><i>{e(msg)}</i></h2></body></html>")

    # ------------------------------------------------------------------ GET
    def do_GET(self):
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path
        if p.endswith(".css"):
            return self.send(200, "body{font:11px Verdana}", "text/css")
        if p.endswith("WebResource.axd"):
            return self.send(200, "function WebForm_DoPostBackWithOptions(o){}", "application/x-javascript")
        if p == "/" or p == "/SGT/" or p == "/SGT":
            return self.redirect("/SGT/Login.aspx")
        if p == "/SGT/Login.aspx":
            return self.page_login()
        if p == "/SGT/Handlers/Notificaciones.ashx":
            return self.send(200, json.dumps({"pendientes": 0, "ts": int(time.time())}), "application/json; charset=utf-8")
        user = self.user()
        if not user:
            return self.redirect("/SGT/Login.aspx?ReturnUrl=" + urlencode({"": u.path})[1:])
        if p == "/SGT/Logout.aspx":
            AUTH.pop(self.cookie(".ASPXAUTH") or "", None)
            return self.redirect("/SGT/Login.aspx", [("Set-Cookie", ".ASPXAUTH=; expires=Thu, 01-Jan-1970 00:00:00 GMT; path=/")])
        if p == "/SGT/Inicio.aspx":
            return self.send(200, layout("Inicio", "Inicio", "./Inicio.aspx", {}, {}, f"<p>Bienvenido(a). Guías emitidas: {len(GUIDES)}</p>", user))
        if p == "/SGT/Guias/BuscarGuias.aspx":
            return self.page_search(user, {})
        if p == "/SGT/Guias/NuevaGuia.aspx":
            return self.page_new(user, {"region": ""}, {})
        if p == "/SGT/Guias/DetalleGuia.aspx":
            return self.page_detail(user, int(q.get("folio", "0") or 0), {"panel": 0}, q.get("msg", ""))
        if p == "/SGT/Reportes/GuiaPDF.ashx":
            g = GUIDES.get(int(q.get("folio", "0") or 0))
            if not g:
                return self.send(404, "Guía no existe", "text/plain")
            pdf = (f"%PDF-1.4\n% Guia de despacho {g['folio']}\n1 0 obj<<>>endobj\n% {g['customer']} {g['comuna']} {g['status']}\n%%EOF").encode()
            return self.send(200, pdf, "application/pdf", [("Content-Disposition", f"attachment; filename=Guia_{g['folio']}.pdf")])
        return self.send(404, "<h1>404 - No se encuentra el archivo o directorio.</h1>")

    # ------------------------------------------------------------------ POST
    def do_POST(self):
        u = urlsplit(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "replace")
        if u.path == "/SGT/Servicios/Clientes.asmx/BuscarPorRut":
            if not self.user():
                return self.send(401, json.dumps({"Message": "Authentication failed."}), "application/json; charset=utf-8")
            try:
                rut = json.loads(raw or "{}").get("rut", "")
            except Exception:
                return self.send(500, json.dumps({"Message": "Invalid JSON primitive."}), "application/json; charset=utf-8")
            c = CUSTOMERS.get(rut.strip())
            d = {"__type": "SGT.Cliente", "Rut": rut, "Nombre": c[0], "Giro": c[1]} if c else None
            return self.send(200, json.dumps({"d": d}), "application/json; charset=utf-8")
        f = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
        page = {"/SGT/Login.aspx": "Login", "/SGT/Guias/BuscarGuias.aspx": "BuscarGuias", "/SGT/Guias/NuevaGuia.aspx": "NuevaGuia",
                "/SGT/Guias/DetalleGuia.aspx": "DetalleGuia"}.get(u.path)
        if not page:
            return self.send(404, "<h1>404</h1>")
        vs = unsign(f.get("__VIEWSTATE", ""))
        if not vs or vs.get("p") != page:
            return self.error500("Validation of viewstate MAC failed. If this application is hosted by a Web Farm or cluster, "
                                 "ensure that <machineKey> configuration specifies the same validationKey and validation algorithm.")
        ev = unsign(f.get("__EVENTVALIDATION", ""))
        if not ev or ev.get("p") != page:
            return self.error500("The state information is invalid for this page and might be corrupted.")
        allowed = ev["a"]
        try:
            target = f.get("__EVENTTARGET", "")
            if target and target not in allowed.get("__targets", []):
                raise Invalid
            for k, vals in allowed.items():
                if k.startswith("__"):
                    continue
                if k in f and f[k] not in vals:
                    raise Invalid
            clicked = [k for k in allowed.get("__buttons", []) if k in f]
            for k in f:
                if k.startswith(P) and k.replace(P, "") .startswith("btn") and k not in allowed.get("__buttons", []):
                    raise Invalid
        except Invalid:
            return self.error500("Invalid postback or callback argument.  Event validation is enabled using "
                                 "<pages enableEventValidation=\"true\"/> in configuration.")
        st = vs["d"]
        if page == "Login":
            return self.post_login(f)
        user = self.user()
        if not user:
            return self.redirect("/SGT/Login.aspx?ReturnUrl=" + u.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if page == "BuscarGuias":
            return self.post_search(user, f, clicked)
        if page == "NuevaGuia":
            return self.post_new(user, f, st, target, clicked)
        if page == "DetalleGuia":
            return self.post_detail(user, f, st, target, clicked, int(q.get("folio", "0") or 0))

    # ------------------------------------------------------------------ pages
    def page_login(self, msg=""):
        body = f"""<table class="login"><tr><td>Usuario:</td><td>{text('txtUsuario')}</td></tr>
<tr><td>Contraseña:</td><td><input name="{P}txtClave" type="password" id="ctl00_cph_txtClave" /></td></tr>
<tr><td colspan="2">{button('btnIngresar', 'Ingresar')}</td></tr></table>"""
        self.send(200, layout("Ingreso", "Login", "./Login.aspx", {}, {"__buttons": [P + "btnIngresar"]}, body, msg=msg))

    def post_login(self, f):
        u, c = f.get(P + "txtUsuario", ""), f.get(P + "txtClave", "")
        if USERS.get(u) != c or not c:
            return self.page_login("Usuario o contraseña incorrectos.")
        tok = secrets.token_hex(48).upper()
        AUTH[tok] = u
        self.redirect("/SGT/Inicio.aspx", [("Set-Cookie", f".ASPXAUTH={tok}; path=/; HttpOnly")])

    def guides_table(self, guides):
        rows = "".join(f'<tr><td><a href="DetalleGuia.aspx?folio={g["folio"]}">{g["folio"]}</a></td><td>{e(g["date"])}</td><td>{e(g["customer"])}</td>'
                       f'<td>{e(g["rut"])}</td><td>{e(g["comuna"])}</td><td>{g["packages"]}</td><td>{e(g["status"])}</td></tr>' for g in guides)
        return ('<table id="ctl00_cph_gvGuias" class="grilla" cellspacing="0" border="1"><tr><th>Folio</th><th>Fecha</th><th>Cliente</th>'
                f'<th>RUT</th><th>Comuna</th><th>Bultos</th><th>Estado</th></tr>{rows}</table>' if guides else
                '<span id="ctl00_cph_lblSinResultados" class="mensaje">No se encontraron guías.</span>')

    def page_search(self, user, f, results=None, msg=""):
        est = [("", "Todos")] + [(x, x) for x in STATUSES + ["Anulada"]]
        body = f"""<h2>Búsqueda de guías de despacho</h2><table>
<tr><td>Folio:</td><td>{text('txtFolio', f.get(P + 'txtFolio', ''))}</td>
<td>RUT cliente:</td><td>{text('txtRutCliente', f.get(P + 'txtRutCliente', ''))}</td>
<td>Estado:</td><td>{select('ddlEstado', est, f.get(P + 'ddlEstado', ''))}</td></tr></table>
{button('btnBuscar', 'Buscar')} {button('btnExportar', 'Exportar a Excel')}
<div id="results">{self.guides_table(results if results is not None else sorted(GUIDES.values(), key=lambda g: -g["folio"])[:10])}</div>"""
        allowed = {"__buttons": [P + "btnBuscar", P + "btnExportar"], P + "ddlEstado": [v for v, _ in est]}
        self.send(200, layout("Buscar guías", "BuscarGuias", "./BuscarGuias.aspx", {}, allowed, body, user, msg))

    def filter_guides(self, f):
        folio, rut, est = f.get(P + "txtFolio", "").strip(), f.get(P + "txtRutCliente", "").strip(), f.get(P + "ddlEstado", "")
        return [g for g in sorted(GUIDES.values(), key=lambda g: -g["folio"])
                if (not folio or str(g["folio"]) == folio) and (not rut or g["rut"] == rut) and (not est or g["status"] == est)]

    def post_search(self, user, f, clicked):
        res = self.filter_guides(f)
        if P + "btnExportar" in clicked:
            csv = "Folio;Fecha;Cliente;RUT;Comuna;Bultos;Peso;Estado\r\n" + "".join(
                f'{g["folio"]};{g["date"]};{g["customer"]};{g["rut"]};{g["comuna"]};{g["packages"]};{g["weight"]};{g["status"]}\r\n' for g in res)
            return self.send(200, ("﻿" + csv).encode("utf-8"), "application/vnd.ms-excel",
                             [("Content-Disposition", "attachment; filename=Guias.xls")])
        return self.page_search(user, f, res)

    def page_new(self, user, st, f, msg=""):
        reg = st.get("region", "")
        comunas = REGIONS.get(reg, ("", []))[1]
        body = f"""<h2>Nueva guía de despacho</h2><table>
<tr><td>RUT cliente:</td><td>{text('txtRutCliente', f.get(P + 'txtRutCliente', ''), 'onblur="buscarCliente(this.value)" ')}
<span id="ctl00_cph_lblCliente">{e(st.get('customer', ''))}</span></td></tr>
<tr><td>Región destino:</td><td>{select('ddlRegion', [(k, v[0]) for k, v in REGIONS.items()], reg, autopostback=True)}</td></tr>
<tr><td>Comuna destino:</td><td>{select('ddlComuna', [('', '-- Seleccione --')] + [(c, c) for c in comunas], f.get(P + 'ddlComuna', ''))}</td></tr>
<tr><td>Bultos:</td><td>{text('txtBultos', f.get(P + 'txtBultos', ''))}</td></tr>
<tr><td>Peso (kg):</td><td>{text('txtPeso', f.get(P + 'txtPeso', ''))}</td></tr>
<tr><td>Descripción de la carga:</td><td><textarea name="{P}txtDescripcion" rows="2" cols="40" id="ctl00_cph_txtDescripcion">{e(f.get(P + 'txtDescripcion', ''))}</textarea></td></tr>
</table>{button('btnGuardar', 'Guardar guía')}
<script>function buscarCliente(rut){{ if(!rut) return; fetch('/SGT/Servicios/Clientes.asmx/BuscarPorRut', {{method:'POST',
 headers:{{'Content-Type':'application/json; charset=utf-8'}}, body: JSON.stringify({{rut: rut}})}}).then(r=>r.json()).then(j=>{{
 document.getElementById('ctl00_cph_lblCliente').textContent = j.d ? j.d.Nombre : 'Cliente no encontrado'; }}); }}</script>"""
        allowed = {"__buttons": [P + "btnGuardar"], "__targets": [P + "ddlRegion"], P + "ddlRegion": list(REGIONS),
                   P + "ddlComuna": [""] + comunas}
        self.send(200, layout("Nueva guía", "NuevaGuia", "./NuevaGuia.aspx", {"region": reg, "customer": st.get("customer", "")},
                              allowed, body, user, msg))

    def post_new(self, user, f, st, target, clicked):
        if target == P + "ddlRegion":   # dropdown postback: only re-renders the comunas
            return self.page_new(user, {"region": f.get(P + "ddlRegion", ""), "customer": st.get("customer", "")}, f)
        if P + "btnGuardar" in clicked:
            rut = f.get(P + "txtRutCliente", "").strip()
            reg, com = f.get(P + "ddlRegion", ""), f.get(P + "ddlComuna", "")
            errs = []
            if rut not in CUSTOMERS:
                errs.append("El RUT no corresponde a un cliente vigente.")
            if reg != st.get("region") or com not in REGIONS.get(reg, ("", []))[1]:
                errs.append("Seleccione región y comuna de destino.")
            try:
                packages, weight = int(f.get(P + "txtBultos", "")), float(f.get(P + "txtPeso", "").replace(",", "."))
            except ValueError:
                errs.append("Bultos y peso deben ser numéricos.")
            if errs:
                return self.page_new(user, st, f, " ".join(errs))
            with LOCK:
                folio = max(GUIDES) + 1
                GUIDES[folio] = {"folio": folio, "rut": rut, "customer": CUSTOMERS[rut][0], "region": reg, "comuna": com, "packages": packages,
                                "weight": weight, "description": f.get(P + "txtDescripcion", ""), "status": "Emitida", "reason": "",
                                "date": time.strftime("%Y-%m-%d")}
            return self.redirect(f"/SGT/Guias/DetalleGuia.aspx?folio={folio}&msg=creada")
        return self.page_new(user, st, f)

    def page_detail(self, user, folio, st, msg=""):
        g = GUIDES.get(folio)
        if not g:
            return self.send(200, layout("Detalle", "DetalleGuia", f"./DetalleGuia.aspx?folio={folio}", {}, {},
                                         '<span id="ctl00_cph_lblMensaje" class="error">La guía no existe.</span>', user))
        msg = {"creada": f"Guía N° {folio} creada correctamente."}.get(msg, msg)
        panel = st.get("panel") and g["status"] != "Anulada"
        void_panel = (f"""<div id="ctl00_cph_pnlAnular" class="modal"><p>Anular guía N° {folio}</p><table><tr><td>Motivo de anulación:</td>
<td>{text('txtMotivo')}</td></tr></table>{button('btnConfirmarAnulacion', 'Confirmar anulación')}</div>""" if panel else "")
        actions = "" if g["status"] == "Anulada" else f"""<table><tr><td>Nuevo estado:</td><td>{select('ddlNuevoEstado', [(x, x) for x in STATUSES], g['status'])}</td>
<td>{button('btnCambiarEstado', 'Cambiar estado')}</td></tr></table>
<a id="ctl00_cph_lnkAnular" href="javascript:__doPostBack('{P}lnkAnular','')">Anular guía</a> |
<a id="ctl00_cph_lnkImprimir" href="/SGT/Reportes/GuiaPDF.ashx?folio={folio}" target="_blank">Imprimir guía</a>{void_panel}"""
        body = f"""<h2>Guía de despacho N° {folio}</h2><table id="ctl00_cph_dvGuia" class="detalle" border="1">
<tr><th>Campo</th><th>Valor</th></tr><tr><td>Folio</td><td>{folio}</td></tr><tr><td>Fecha</td><td>{e(g['date'])}</td></tr>
<tr><td>Cliente</td><td>{e(g['customer'])}</td></tr><tr><td>RUT</td><td>{e(g['rut'])}</td></tr>
<tr><td>Destino</td><td>{e(g['comuna'])}, {e(REGIONS[g['region']][0])}</td></tr><tr><td>Bultos</td><td>{g['packages']}</td></tr>
<tr><td>Peso</td><td>{g['weight']}</td></tr><tr><td>Descripción</td><td>{e(g['description'])}</td></tr>
<tr><td>Estado</td><td>{e(g['status'])}</td></tr><tr><td>Motivo anulación</td><td>{e(g['reason'])}</td></tr></table>{actions}"""
        allowed = {} if g["status"] == "Anulada" else {"__buttons": [P + "btnCambiarEstado"] + ([P + "btnConfirmarAnulacion"] if panel else []),
                                                         "__targets": [P + "lnkAnular"], P + "ddlNuevoEstado": STATUSES}
        self.send(200, layout(f"Guía {folio}", "DetalleGuia", f"./DetalleGuia.aspx?folio={folio}", {"panel": 1 if panel else 0, "folio": folio},
                              allowed, body, user, msg))

    def post_detail(self, user, f, st, target, clicked, folio):
        g = GUIDES.get(folio)
        if not g or st.get("folio") != folio:
            return self.error500("Validation of viewstate MAC failed.")
        if target == P + "lnkAnular":
            return self.page_detail(user, folio, {"panel": 1})
        if P + "btnConfirmarAnulacion" in clicked:
            reason = f.get(P + "txtMotivo", "").strip()
            if not reason:
                return self.page_detail(user, folio, {"panel": 1}, "Debe indicar el motivo de anulación.")
            g["status"], g["reason"] = "Anulada", reason
            return self.page_detail(user, folio, {"panel": 0}, f"Guía N° {folio} anulada.")
        if P + "btnCambiarEstado" in clicked:
            g["status"] = f.get(P + "ddlNuevoEstado", g["status"])
            return self.page_detail(user, folio, {"panel": 0}, f"Estado actualizado a {g['status']}.")
        return self.page_detail(user, folio, {"panel": 0})


if __name__ == "__main__":
    print(f"SGT (WebForms) at http://127.0.0.1:{PORT}/SGT/Login.aspx  user operador / password sgt2026", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
