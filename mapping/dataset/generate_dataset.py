#!/usr/bin/env python3
"""Generates a synthetic but realistic HAR of a data-entry operator's workday
on a legacy ASP.NET WebForms portal of a freight transport company.

Outputs (in the given directory):
  operator_workday.har      -> the raw capture, as the browser would export it (no labels)
  labels.json               -> ground truth per request (critical yes/no, role, business action)
The person's task (what the team knows beforehand) is in task_operator.md.
Deterministic (fixed seed). The portal UI is in Spanish, as a real Chilean portal would be.
"""
import base64, json, os, random, sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

random.seed(2026)
OUT = sys.argv[1] if len(sys.argv) > 1 else "."
HOST = "https://intranet.transportes-ejemplo.cl"
APP = HOST + "/SGT"  # "Sistema de Gestión de Transporte"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
t = datetime(2026, 12, 7, 8, 2, 11, 120000, tzinfo=timezone(timedelta(hours=-3)))
SESSION = "ASP.NET_SessionId=" + "".join(random.choices("abcdefghijklmnopqrstuvwxyz012345", k=24))
AUTH = None
entries, labels = [], []


def vs(n=1800):
    return base64.b64encode(random.randbytes(n)).decode()


def ev():
    return base64.b64encode(random.randbytes(120)).decode()


def gen():
    return "%08X" % random.getrandbits(32)


def cookies():
    c = [SESSION]
    if AUTH:
        c.append(AUTH)
    c.append("_ga=GA1.1.1832746512.1764941000")
    return "; ".join(c)


def hdrs(extra=None, referer=None, xhr=False):
    h = [("Host", HOST.split("//")[1]), ("User-Agent", UA), ("Accept-Language", "es-CL,es;q=0.9"), ("Cookie", cookies())]
    if referer:
        h.append(("Referer", referer))
    if xhr:
        h.append(("X-Requested-With", "XMLHttpRequest"))
    for k, v in (extra or {}).items():
        h.append((k, v))
    return [{"name": k, "value": v} for k, v in h]


def add(method, url, status=200, mime="text/html; charset=utf-8", req_body=None, req_mime=None, res_text="",
        res_headers=None, req_extra=None, referer=None, xhr=False, gap=(0.02, 0.15), size=None,
        label=None):
    global t
    t += timedelta(seconds=random.uniform(*gap))
    wait = random.randint(15, 60) if mime.startswith(("image", "text/css", "application/javascript", "application/x-javascript")) else random.randint(80, 900)
    e = {
        "startedDateTime": t.isoformat(timespec="milliseconds"),
        "time": wait + 3,
        "request": {"method": method, "url": url, "httpVersion": "HTTP/1.1",
                    "headers": hdrs(req_extra, referer, xhr), "queryString": [], "cookies": [],
                    "headersSize": -1, "bodySize": len(req_body or "")},
        "response": {"status": status, "statusText": {200: "OK", 302: "Found", 304: "Not Modified", 204: "No Content"}.get(status, ""),
                     "httpVersion": "HTTP/1.1",
                     "headers": [{"name": "Content-Type", "value": mime}, {"name": "Server", "value": "Microsoft-IIS/8.5"},
                                 {"name": "X-AspNet-Version", "value": "4.0.30319"}, {"name": "X-Powered-By", "value": "ASP.NET"}]
                     + [{"name": k, "value": v} for k, v in (res_headers or [])],
                     "cookies": [], "content": {"size": size or len(res_text), "mimeType": mime, "text": res_text},
                     "redirectURL": dict(res_headers or []).get("Location", ""), "headersSize": -1, "bodySize": size or len(res_text)},
        "cache": {}, "timings": {"send": 1, "wait": wait, "receive": 2},
    }
    if req_body is not None:
        e["request"]["postData"] = {"mimeType": req_mime or "application/x-www-form-urlencoded", "text": req_body}
    entries.append(e)
    idx = len(entries) - 1
    lb = label or {"critical": False, "role": "noise", "business_action": None}
    labels.append({"index": idx, "method": method, "url": url, **lb})
    t += timedelta(milliseconds=wait)
    return idx


def L(role, action=None, critical=True, note=None):
    d = {"critical": critical, "role": role, "business_action": action}
    if note:
        d["note"] = note
    return d


# ---------- reusable noise ----------
def page_assets(page_url, first=False):
    """Lo que carga cualquier página WebForms: .axd, css, js, imágenes."""
    st = 200 if first else 304
    add("GET", f"{APP}/App_Themes/Clasico/estilos.css?v=4.2", st, "text/css", res_text="" if not first else "body{font:11px Verdana}...", referer=page_url, size=18231)
    add("GET", f"{APP}/WebResource.axd?d=pynGkmcFUV13He1Qd6_TZA{gen()}&t=637810282300000000", st, "application/x-javascript", referer=page_url, size=21722)
    add("GET", f"{APP}/ScriptResource.axd?d=NJmAwtEo3Ipnlaxl6CMhvl{gen()}&t=ffffffffecf19baa", st, "application/x-javascript", referer=page_url, size=98431)
    add("GET", f"{APP}/Imagenes/logo_empresa.gif", st, "image/gif", referer=page_url, size=6230)
    if first:
        add("GET", f"{APP}/ScriptResource.axd?d=dwY9oWetJoJoVpgL6Zq8O{gen()}&t=ffffffffecf19baa", st, "application/x-javascript", referer=page_url, size=40112)
        add("GET", f"{APP}/Scripts/jquery-1.7.2.min.js", st, "application/javascript", referer=page_url, size=94840)
        add("GET", f"{APP}/Imagenes/fondo_menu.jpg", 200, "image/jpeg", referer=page_url, size=12011)
        add("GET", f"{HOST}/favicon.ico", 200, "image/x-icon", size=1150)
        add("GET", "https://www.googletagmanager.com/gtag/js?id=G-7QX1EXAMPLE", 200, "application/javascript", size=88012)


def analytics(page_url, title):
    add("POST", "https://region1.google-analytics.com/g/collect?v=2&tid=G-7QX1EXAMPLE&en=page_view&dl=" + page_url + "&dt=" + title,
        204, "text/plain", req_body="", req_mime="text/plain")


def keepalive(ref):
    add("GET", f"{APP}/KeepAlive.ashx?_={int(t.timestamp()*1000)}", 200, "text/plain", res_text="OK", referer=ref, xhr=True, gap=(20, 60))


def timer_tick(page_url, viewstate):
    """UpdatePanel con Timer que refresca el contador de 'mensajes'. Polling puro."""
    body = urlencode({"ctl00$ScriptManager1": "ctl00$upMensajes|ctl00$tmrMensajes", "__EVENTTARGET": "ctl00$tmrMensajes",
                      "__EVENTARGUMENT": "", "__VIEWSTATE": viewstate, "__VIEWSTATEGENERATOR": "CA0B0334", "__ASYNCPOST": "true"})
    add("POST", page_url, 200, "text/plain; charset=utf-8", req_body=body,
        res_text="1|#||4|38|updatePanel|ctl00_upMensajes|<span class=\"badge\">0</span>|0|hiddenField|__EVENTTARGET||",
        req_extra={"X-MicrosoftAjax": "Delta=true"}, referer=page_url, xhr=True, gap=(10, 30))


def wf_body(fields, viewstate, target="", arg="", validation=None):
    d = {"__EVENTTARGET": target, "__EVENTARGUMENT": arg, "__LASTFOCUS": "", "__VIEWSTATE": viewstate,
         "__VIEWSTATEGENERATOR": "8D0E13E6", "__EVENTVALIDATION": validation or ev()}
    d.update(fields)
    return urlencode(d)


def html_page(title, viewstate, extra=""):
    return (f"<!DOCTYPE html PUBLIC \"-//W3C//DTD XHTML 1.0 Transitional//EN\"><html><head><title>{title}</title></head><body>"
            f"<form method=\"post\" action=\"./{title.replace(' ', '')}.aspx\" id=\"form1\">"
            f"<input type=\"hidden\" name=\"__VIEWSTATE\" id=\"__VIEWSTATE\" value=\"{viewstate}\" />"
            f"<input type=\"hidden\" name=\"__VIEWSTATEGENERATOR\" id=\"__VIEWSTATEGENERATOR\" value=\"8D0E13E6\" />"
            f"<input type=\"hidden\" name=\"__EVENTVALIDATION\" id=\"__EVENTVALIDATION\" value=\"{ev()}\" />{extra}</form></body></html>")


# =================== WORKDAY ===================
# 1. Login
login = f"{APP}/Login.aspx"
v = vs(600)
add("GET", login, 200, res_text=html_page("Login", v, '<input name="txtUsuario" type="text" /><input name="txtClave" type="password" /><input type="submit" name="btnIngresar" value="Ingresar" />'),
    label=L("auth", "log in", note="Provides the __VIEWSTATE the login POST needs"))
page_assets(login, first=True)
analytics(login, "Login")
AUTH_VAL = base64.b16encode(random.randbytes(96)).decode()
i_login = add("POST", login, 302, req_body=wf_body({"txtUsuario": "mgonzalez", "txtClave": "Carga.2026", "btnIngresar": "Ingresar"}, v),
              res_headers=[("Location", "/SGT/Inicio.aspx"), ("Set-Cookie", f".ASPXAUTH={AUTH_VAL}; path=/; HttpOnly")], referer=login,
              gap=(6, 9), label=L("auth", "log in"))
AUTH = f".ASPXAUTH={AUTH_VAL}"

inicio = f"{APP}/Inicio.aspx"
v = vs()
add("GET", inicio, 200, res_text=html_page("Inicio", v, '<div id="menu">Guías | Órdenes de Transporte | Reportes</div><span id="lblUsuario">M. González - Digitación Sucursal Santiago</span>'),
    referer=login, label=L("navigation", None, False, "Home page after login"))
page_assets(inicio)
add("GET", f"{APP}/Imagenes/banner_seguridad_vial.png", 200, "image/png", referer=inicio, size=88220)
analytics(inicio, "Inicio")
add("GET", f"{APP}/Handlers/Avisos.ashx?sucursal=STGO", 200, "application/json; charset=utf-8",
    res_text='{"d":[{"Id":12,"Texto":"Corte de sistema domingo 22:00"}]}', referer=inicio, xhr=True,
    label=L("ui_support", None, False, "Portal internal notices"))
timer_tick(inicio, v)

# 2. Search the Transport Order (OT) that arrived by email
ot_url = f"{APP}/OT/BuscarOT.aspx"
v = vs()
add("GET", ot_url, 200, res_text=html_page("BuscarOT", v, '<input name="ctl00$cph$txtNumeroOT" /><select name="ctl00$cph$ddlSucursal"></select>'),
    referer=inicio, gap=(3, 6), label=L("navigation", "search transport order", True, "Search form; provides __VIEWSTATE"))
page_assets(ot_url)
analytics(ot_url, "Buscar OT")
# branch dropdown -> reloads the customer dropdown (UpdatePanel): UI support
body = urlencode({"ctl00$ScriptManager1": "ctl00$cph$upFiltros|ctl00$cph$ddlSucursal", "ctl00$cph$ddlSucursal": "STGO",
                  "__EVENTTARGET": "ctl00$cph$ddlSucursal", "__EVENTARGUMENT": "", "__VIEWSTATE": v, "__ASYNCPOST": "true"})
add("POST", ot_url, 200, "text/plain; charset=utf-8", req_body=body, req_extra={"X-MicrosoftAjax": "Delta=true"}, xhr=True, referer=ot_url,
    res_text="1|#||4|512|updatePanel|ctl00_cph_upFiltros|<select name=\"ctl00$cph$ddlCliente\"><option>...</option></select>|",
    gap=(2, 4), label=L("ui_support", None, False, "Cascading dropdown postback"))
v2 = vs()
i_buscar = add("POST", ot_url, 200, req_body=wf_body({"ctl00$cph$txtNumeroOT": "OT-2026-118734", "ctl00$cph$ddlSucursal": "STGO", "ctl00$cph$btnBuscar": "Buscar"}, v, "ctl00$cph$btnBuscar"),
               res_text=html_page("BuscarOT", v2, '<table id="ctl00_cph_gvResultados"><tr><td><a href="javascript:__doPostBack(\'ctl00$cph$gvResultados\',\'Select$0\')">OT-2026-118734</a></td><td>76.543.210-K</td><td>ACEROS DEL PACIFICO SPA</td><td>Pendiente</td></tr></table>'),
               referer=ot_url, gap=(5, 9), label=L("business_read", "search transport order"))
page_assets(ot_url)
i_det = add("GET", f"{APP}/OT/DetalleOT.aspx?id=118734", 200,
            res_text=html_page("DetalleOT", vs(), '<span id="lblOrigen">Santiago - Bodega Lo Espejo</span><span id="lblDestino">Antofagasta - Av. Grecia 1450</span><span id="lblBultos">14</span><span id="lblPeso">3.250 kg</span><span id="lblRutCliente">76.543.210-K</span>'),
            referer=ot_url, gap=(2, 4), label=L("business_read", "view transport order detail"))
page_assets(f"{APP}/OT/DetalleOT.aspx?id=118734")
keepalive(inicio)

# 3. Create a dispatch guide from the OT
ng = f"{APP}/Guias/NuevaGuia.aspx?ot=118734"
v = vs(2600)
add("GET", ng, 200, res_text=html_page("NuevaGuia", v, '<input name="ctl00$cph$txtRutCliente" /><select name="ctl00$cph$ddlRegion"></select><select name="ctl00$cph$ddlComuna"></select><table id="ctl00_cph_gvItems"></table>'),
    referer=f"{APP}/OT/DetalleOT.aspx?id=118734", gap=(4, 8), label=L("navigation", "create dispatch guide", True, "Form; provides the initial __VIEWSTATE"))
page_assets(ng)
add("GET", f"{APP}/Imagenes/iconos/calendario.gif", 304, "image/gif", referer=ng)
add("GET", f"{APP}/Scripts/calendar_es.js", 304, "application/javascript", referer=ng)
analytics(ng, "Nueva Guia")
# customer autocomplete by RUT (page method / asmx, JSON)
add("POST", f"{APP}/Servicios/Clientes.asmx/BuscarPorRut", 200, "application/json; charset=utf-8",
    req_body='{"rut":"76543210-K"}', req_mime="application/json; charset=utf-8", xhr=True, referer=ng, gap=(6, 10),
    res_text='{"d":{"__type":"SGT.Cliente","IdCliente":40213,"Rut":"76543210-K","RazonSocial":"ACEROS DEL PACIFICO SPA","Giro":"Fabricacion de productos de acero","Direccion":"Av. Grecia 1450","IdComuna":2101}}',
    label=L("business_read", "search customer by RUT"))
# cascading region -> comuna dropdowns (UI)
for target, val in (("ctl00$cph$ddlRegion", "2"), ("ctl00$cph$ddlComuna", "2101")):
    body = urlencode({"ctl00$ScriptManager1": "ctl00$cph$upDestino|" + target, target: val, "__EVENTTARGET": target,
                      "__EVENTARGUMENT": "", "__VIEWSTATE": v, "__ASYNCPOST": "true"})
    add("POST", ng, 200, "text/plain; charset=utf-8", req_body=body, req_extra={"X-MicrosoftAjax": "Delta=true"}, xhr=True, referer=ng,
        res_text="1|#||4|880|updatePanel|ctl00_cph_upDestino|<select>...</select>|", gap=(2, 5),
        label=L("ui_support", None, False, "Cascading region/comuna dropdown"))
add("GET", f"{APP}/Handlers/Tarifas.ashx?origen=13101&destino=2101&peso=3250", 200, "application/json",
    res_text='{"tarifa":412500,"moneda":"CLP"}', xhr=True, referer=ng, gap=(1, 2),
    label=L("business_read", "check rate", True, "Used for the guide amount"))
timer_tick(ng, v)

# items: add 3
items = [("Planchas de acero 2mm", "6", "1500"), ("Perfiles L 50x50", "5", "1100"), ("Pernos y tuercas (caja)", "3", "650")]
for desc, bultos, peso in items:
    v_new = vs(2600 + 300 * len(desc) // 10)
    add("POST", ng, 200, req_body=wf_body({"ctl00$cph$txtRutCliente": "76543210-K", "ctl00$cph$ddlRegion": "2", "ctl00$cph$ddlComuna": "2101",
                                           "ctl00$cph$txtDescripcionItem": desc, "ctl00$cph$txtBultos": bultos, "ctl00$cph$txtPesoKg": peso,
                                           "ctl00$cph$btnAgregarItem": "Agregar"}, v, "ctl00$cph$btnAgregarItem"),
        res_text=html_page("NuevaGuia", v_new, f'<table id="ctl00_cph_gvItems"><tr><td>{desc}</td><td>{bultos}</td><td>{peso}</td></tr></table>'),
        referer=ng, gap=(12, 25), label=L("business_write", "add item to guide"))
    v = v_new
    page_assets(ng)
keepalive(ng)
# edit item 2 (edit mode + update)
v_new = vs(3000)
add("POST", ng, 200, req_body=wf_body({}, v, "ctl00$cph$gvItems", "Edit$1"), res_text=html_page("NuevaGuia", v_new, '<input name="ctl00$cph$gvItems$ctl03$txtBultosEdit" value="5" />'),
    referer=ng, gap=(8, 14), label=L("ui_support", "edit guide item", True, "Puts the row in edit mode; the update fails without it"))
v = v_new; v_new = vs(3000)
add("POST", ng, 200, req_body=wf_body({"ctl00$cph$gvItems$ctl03$txtBultosEdit": "4", "ctl00$cph$gvItems$ctl03$txtPesoEdit": "900"}, v, "ctl00$cph$gvItems$ctl03$lnkActualizar"),
    res_text=html_page("NuevaGuia", v_new), referer=ng, gap=(6, 10), label=L("business_write", "edit guide item"))
v = v_new
page_assets(ng)
# delete item 3
v_new = vs(2900)
add("POST", ng, 200, req_body=wf_body({}, v, "ctl00$cph$gvItems", "Delete$2"), res_text=html_page("NuevaGuia", v_new),
    referer=ng, gap=(5, 9), label=L("business_write", "delete guide item"))
v = v_new
timer_tick(ng, v)
# attach the scanned purchase order (multipart)
boundary = "----WebKitFormBoundary" + gen() + gen()
mp = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"__EVENTTARGET\"\r\n\r\nctl00$cph$btnSubirAdjunto\r\n"
      f"--{boundary}\r\nContent-Disposition: form-data; name=\"__VIEWSTATE\"\r\n\r\n{v}\r\n"
      f"--{boundary}\r\nContent-Disposition: form-data; name=\"ctl00$cph$fuAdjunto\"; filename=\"OC_4500991823.pdf\"\r\nContent-Type: application/pdf\r\n\r\n%PDF-1.4 (binario omitido)\r\n--{boundary}--")
v_new = vs(3100)
add("POST", ng, 200, req_body=mp, req_mime=f"multipart/form-data; boundary={boundary}",
    res_text=html_page("NuevaGuia", v_new, '<span id="ctl00_cph_lblAdjunto">OC_4500991823.pdf (212 KB)</span>'),
    referer=ng, gap=(15, 30), label=L("business_write", "attach document"))
v = v_new
page_assets(ng)
# save guide -> redirect with folio
FOLIO = "884512"
add("POST", ng, 302, req_body=wf_body({"ctl00$cph$txtRutCliente": "76543210-K", "ctl00$cph$ddlRegion": "2", "ctl00$cph$ddlComuna": "2101",
                                       "ctl00$cph$txtObservaciones": "Entregar en horario AM, rampa 3", "ctl00$cph$chkSeguro": "on",
                                       "ctl00$cph$btnGuardar": "Guardar Guía"}, v, "ctl00$cph$btnGuardar"),
    res_headers=[("Location", f"/SGT/Guias/DetalleGuia.aspx?folio={FOLIO}&msg=creada")], referer=ng, gap=(10, 20),
    label=L("business_write", "create dispatch guide"))
det = f"{APP}/Guias/DetalleGuia.aspx?folio={FOLIO}&msg=creada"
v = vs(2200)
add("GET", det, 200, res_text=html_page("DetalleGuia", v, f'<span id="ctl00_cph_lblFolio">{FOLIO}</span><span id="ctl00_cph_lblEstado">Emitida</span><select name="ctl00$cph$ddlEstado"><option value="EMI">Emitida</option><option value="TRA">En tránsito</option></select>'),
    referer=ng, label=L("business_read", "view guide detail", True, "Confirms the created folio"))
page_assets(det)
add("GET", f"{APP}/Imagenes/sello_emitida.png", 200, "image/png", referer=det, size=4012)
analytics(det, "Detalle Guia")
# print the guide PDF
add("GET", f"{APP}/Reportes/GuiaPDF.ashx?folio={FOLIO}", 200, "application/pdf", referer=det, gap=(3, 6), size=88123,
    label=L("business_read", "print guide", True))

# 4. Change status to "En tránsito" (in transit)
v_new = vs(2200)
add("POST", det, 200, req_body=wf_body({"ctl00$cph$ddlEstado": "TRA", "ctl00$cph$txtComentarioEstado": "Retirado por camión patente KXTR-21",
                                        "ctl00$cph$btnCambiarEstado": "Actualizar estado"}, v, "ctl00$cph$btnCambiarEstado"),
    res_text=html_page("DetalleGuia", v_new, '<span id="ctl00_cph_lblEstado">En tránsito</span>'), referer=det, gap=(20, 40),
    label=L("business_write", "change guide status"))
page_assets(det)
keepalive(det)
timer_tick(det, v_new)

# 5. Void a guide issued wrongly yesterday
bg = f"{APP}/Guias/BuscarGuia.aspx"
v = vs()
add("GET", bg, 200, res_text=html_page("BuscarGuia", v), referer=det, gap=(30, 60), label=L("navigation", "search guide", True, "Provides __VIEWSTATE"))
page_assets(bg)
analytics(bg, "Buscar Guia")
v2 = vs()
add("POST", bg, 200, req_body=wf_body({"ctl00$cph$txtFolio": "884377", "ctl00$cph$btnBuscar": "Buscar"}, v, "ctl00$cph$btnBuscar"),
    res_text=html_page("BuscarGuia", v2, '<table id="ctl00_cph_gvGuias"><tr><td><a href="DetalleGuia.aspx?folio=884377">884377</a></td><td>Emitida</td></tr></table>'),
    referer=bg, gap=(5, 9), label=L("business_read", "search guide"))
det2 = f"{APP}/Guias/DetalleGuia.aspx?folio=884377"
v = vs()
add("GET", det2, 200, res_text=html_page("DetalleGuia", v, '<span id="ctl00_cph_lblFolio">884377</span><input type="submit" name="ctl00$cph$btnAnular" value="Anular" />'),
    referer=bg, label=L("business_read", "view guide detail"))
page_assets(det2)
# confirmation modal: postback that only opens the panel (UI)
body = urlencode({"ctl00$ScriptManager1": "ctl00$cph$upAnular|ctl00$cph$btnAnular", "__EVENTTARGET": "ctl00$cph$btnAnular",
                  "__EVENTARGUMENT": "", "__VIEWSTATE": v, "__ASYNCPOST": "true"})
add("POST", det2, 200, "text/plain; charset=utf-8", req_body=body, req_extra={"X-MicrosoftAjax": "Delta=true"}, xhr=True, referer=det2,
    res_text="1|#||4|402|updatePanel|ctl00_cph_upAnular|<div class=\"modal\">Motivo de anulación: <textarea name=\"ctl00$cph$txtMotivo\"></textarea></div>|",
    gap=(4, 8), label=L("ui_support", "void guide", False, "Only opens the modal"))
add("POST", det2, 200, req_body=wf_body({"ctl00$cph$txtMotivo": "RUT de destinatario mal ingresado", "ctl00$cph$btnConfirmarAnulacion": "Confirmar"}, v, "ctl00$cph$btnConfirmarAnulacion"),
    res_text=html_page("DetalleGuia", vs(), '<span id="ctl00_cph_lblEstado">Anulada</span>'), referer=det2, gap=(10, 18),
    label=L("business_write", "void guide"))
page_assets(det2)
keepalive(det2)

# 6. Export the day's guides to Excel for the supervisor
rep = f"{APP}/Reportes/ReporteGuias.aspx"
v = vs()
add("GET", rep, 200, res_text=html_page("ReporteGuias", v), referer=det2, gap=(40, 90), label=L("navigation", "export guides report", True, "Provides __VIEWSTATE"))
page_assets(rep)
add("GET", f"{APP}/Scripts/calendar_es.js", 304, "application/javascript", referer=rep)
analytics(rep, "Reporte Guias")
add("POST", rep, 200, "application/vnd.ms-excel",
    req_body=wf_body({"ctl00$cph$txtDesde": "07-12-2026", "ctl00$cph$txtHasta": "07-12-2026", "ctl00$cph$ddlSucursal": "STGO", "ctl00$cph$btnExportar": "Exportar Excel"}, v, "ctl00$cph$btnExportar"),
    res_headers=[("Content-Disposition", "attachment; filename=Guias_20261207.xls")], referer=rep, gap=(8, 15), size=40960,
    label=L("business_read", "export guides report"))
timer_tick(rep, v)

# 7. Logout
add("GET", f"{APP}/Logout.aspx", 302, res_headers=[("Location", "/SGT/Login.aspx?salir=1"), ("Set-Cookie", ".ASPXAUTH=; expires=Mon, 11-Oct-1999 00:00:00 GMT; path=/")],
    referer=rep, gap=(20, 40), label=L("auth", "log out"))
AUTH = None
add("GET", f"{APP}/Login.aspx?salir=1", 200, res_text=html_page("Login", vs(600)), referer=rep, label=L("navigation", None, False))
page_assets(f"{APP}/Login.aspx?salir=1")

# =================== output ===================
har = {"log": {"version": "1.2", "creator": {"name": "WebInspector", "version": "537.36"},
               "pages": [], "entries": entries}}
os.makedirs(OUT, exist_ok=True)
json.dump(har, open(os.path.join(OUT, "operator_workday.har"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
crit = [l for l in labels if l["critical"]]
json.dump({"total": len(labels), "critical": len(crit),
           "business_actions": sorted({l["business_action"] for l in labels if l["business_action"]}),
           "labels": labels}, open(os.path.join(OUT, "labels.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"{len(entries)} requests, {len(crit)} critical")
