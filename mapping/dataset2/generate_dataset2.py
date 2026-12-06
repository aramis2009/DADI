#!/usr/bin/env python3
"""Second HAR, another stack: scheduling in JSF/PrimeFaces + cashier in classic PHP + health insurance check over REST.
Job: admissions clerk at a medical center. Same output format as dataset 1 (admissions_workday.har, labels.json).
Fictitious data; the portal UI is in Spanish, as a real Chilean portal would be."""
import base64, json, os, random, sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

random.seed(77)
OUT = sys.argv[1] if len(sys.argv) > 1 else "."
H = "https://sistemas.centromedico-ejemplo.cl"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0"
t = datetime(2026, 12, 7, 8, 31, 5, 400000, tzinfo=timezone(timedelta(hours=-3)))
JSID = "JSESSIONID=" + "%032X" % random.getrandbits(128)
PHPS = "PHPSESSID=" + "".join(random.choices("abcdefghijklmnopqrstuv0123456789", k=26))
entries, labels = [], []
VS = [None]


def newvs():
    VS[0] = f"{random.randint(-9*10**18, -10**18)}:{random.randint(10**18, 9*10**18)}"
    return VS[0]


def L(role, action=None, critical=True, note=None):
    d = {"critical": critical, "role": role, "business_action": action}
    if note:
        d["note"] = note
    return d


def add(method, url, status=200, mime="text/html;charset=UTF-8", body=None, body_mime=None, res="", res_headers=(),
        req_extra=None, gap=(0.02, 0.2), size=None, label=None, ref=None):
    global t
    t += timedelta(seconds=random.uniform(*gap))
    static = mime.startswith(("image", "text/css", "application/javascript", "font"))
    wait = random.randint(8, 50) if static else random.randint(60, 700)
    hs = [("Host", url.split("/")[2]), ("User-Agent", UA), ("Accept-Language", "es-CL,es;q=0.8"), ("Cookie", f"{JSID}; {PHPS}; _hjSessionUser_31337=eyJpZCI6IjEyMyJ9")]
    if ref:
        hs.append(("Referer", ref))
    hs += list((req_extra or {}).items())
    e = {"startedDateTime": t.isoformat(timespec="milliseconds"), "time": wait + 2,
         "request": {"method": method, "url": url, "httpVersion": "HTTP/1.1", "headers": [{"name": k, "value": v} for k, v in hs],
                     "queryString": [], "cookies": [], "headersSize": -1, "bodySize": len(body or "")},
         "response": {"status": status, "statusText": {200: "OK", 302: "Found", 303: "See Other", 304: "Not Modified", 204: "No Content", 201: "Created"}.get(status, ""),
                      "httpVersion": "HTTP/1.1", "headers": [{"name": "Content-Type", "value": mime}] + [{"name": k, "value": v} for k, v in res_headers],
                      "cookies": [], "content": {"size": size or len(res), "mimeType": mime, "text": res},
                      "redirectURL": dict(res_headers).get("Location", ""), "headersSize": -1, "bodySize": size or len(res)},
         "cache": {}, "timings": {"send": 1, "wait": wait, "receive": 1}}
    if body is not None:
        e["request"]["postData"] = {"mimeType": body_mime or "application/x-www-form-urlencoded; charset=UTF-8", "text": body}
    entries.append(e)
    labels.append({"index": len(entries) - 1, "method": method, "url": url, **(label or {"critical": False, "role": "noise", "business_action": None})})
    t += timedelta(milliseconds=wait)


# ---------- noise ----------
def jsf_resources(page, first=False):
    st = 200 if first else 304
    add("GET", f"{H}/agenda/javax.faces.resource/theme.css.xhtml?ln=primefaces-saga&v=8.0", st, "text/css", ref=page, size=120334)
    add("GET", f"{H}/agenda/javax.faces.resource/jquery/jquery.js.xhtml?ln=primefaces&v=8.0", st, "application/javascript", ref=page, size=89476)
    add("GET", f"{H}/agenda/javax.faces.resource/core.js.xhtml?ln=primefaces&v=8.0", st, "application/javascript", ref=page, size=40211)
    if first:
        add("GET", f"{H}/agenda/javax.faces.resource/components.js.xhtml?ln=primefaces&v=8.0", 200, "application/javascript", ref=page, size=512002)
        add("GET", f"{H}/agenda/javax.faces.resource/fa/fontawesome-webfont.woff2.xhtml?ln=primefaces&v=4.7.0", 200, "font/woff2", ref=page, size=77160)
        add("GET", f"{H}/agenda/resources/img/logo_cm.png", 200, "image/png", ref=page, size=9120)
        add("GET", "https://static.hotjar.com/c/hotjar-31337.js?sv=6", 200, "application/javascript", size=5120)
        add("GET", "https://browser.sentry-cdn.com/7.99.0/bundle.min.js", 200, "application/javascript", size=70210)


def hotjar():
    add("POST", "https://in.hotjar.com/api/v2/client/sites/31337/visit-data?sv=6", 204, "text/plain", body='{"r":"","v":1}', body_mime="text/plain")


def sentry():
    add("POST", "https://o4504.ingest.sentry.io/api/450/envelope/?sentry_key=abc123&sentry_version=7", 200, "application/json",
        body='{"type":"session"}', body_mime="text/plain;charset=UTF-8", res='{"id":"f1"}')


def ajax(page, form, source, render, fields=None, res_body="", label=None, gap=(2, 8), event=None):
    d = {"javax.faces.partial.ajax": "true", "javax.faces.source": source, "javax.faces.partial.execute": source,
         "javax.faces.partial.render": render, source: source}
    if event:
        d["javax.faces.behavior.event"] = event
        d["javax.faces.partial.event"] = event
        del d[source]
    d[form] = form
    d.update(fields or {})
    d["javax.faces.ViewState"] = VS[0]
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><partial-response id="j_id1"><changes>'
           f'<update id="{render.split()[0]}"><![CDATA[{res_body}]]></update>'
           f'<update id="j_id1:javax.faces.ViewState:0"><![CDATA[{VS[0]}]]></update></changes></partial-response>')
    add("POST", page, 200, "text/xml;charset=UTF-8", body=urlencode(d), res=xml, ref=page, gap=gap, label=label,
        req_extra={"Faces-Request": "partial/ajax", "X-Requested-With": "XMLHttpRequest", "Accept": "application/xml, text/xml, */*; q=0.01"})


def poll(page):
    ajax(page, "frmTop", "frmTop:pollAvisos", "frmTop:avisos", res_body='<span class="ui-badge">2</span>', gap=(14.8, 15.2))


def jsf_page(title, extra=""):
    return (f'<!DOCTYPE html><html><head><title>{title}</title></head><body><form id="frmMain" name="frmMain" method="post">{extra}'
            f'<input type="hidden" name="javax.faces.ViewState" id="j_id1:javax.faces.ViewState:0" value="{newvs()}" autocomplete="off" /></form></body></html>')


# ================= WORKDAY =================
login = f"{H}/agenda/login.xhtml"
add("GET", login, 200, res=jsf_page("Ingreso - Agenda Médica", '<input name="j_username"/><input name="j_password" type="password"/>'),
    label=L("form_page", "log in", True, "Provides ViewState / session cookie"))
jsf_resources(login, True)
hotjar()
add("POST", f"{H}/agenda/j_security_check", 303, body=urlencode({"j_username": "cfuentes", "j_password": "Admision#2026"}),
    res_headers=[("Location", "/agenda/inicio.xhtml"), ("Set-Cookie", JSID.replace("=", "=A") + "; Path=/agenda; HttpOnly")],
    ref=login, gap=(5, 9), label=L("auth", "log in"))
JSID = JSID.replace("=", "=A")
inicio = f"{H}/agenda/inicio.xhtml"
add("GET", inicio, 200, res=jsf_page("Inicio", '<div>Bienvenida Carolina Fuentes - Admisión</div>'), ref=login, label=L("form_page", None, False, "Home page"))
jsf_resources(inicio)
add("GET", f"{H}/agenda/rest/menu?perfil=ADMISION", 200, "application/json", res='{"items":["Agenda","Pacientes","Caja"]}',
    req_extra={"X-Requested-With": "XMLHttpRequest"}, label=L("ui_support", None, False, "Menu"))
sentry()

# --- 1. a patient arrives: search by RUT ---
pac = f"{H}/agenda/pacientes/buscar.xhtml"
add("GET", pac, 200, res=jsf_page("Buscar paciente", '<input name="frmMain:txtRut"/>'), ref=inicio, gap=(10, 30),
    label=L("form_page", "search patient", True, "Provides ViewState"))
jsf_resources(pac)
# autocomplete while typing: UI
for q in ("15.8", "15.82"):
    ajax(pac, "frmMain", "frmMain:txtRut", "frmMain:txtRut", {"frmMain:txtRut_query": q}, '<ul><li>15.823....</li></ul>',
         label=L("ui_support", None, False, "Autocomplete while typing"), gap=(0.4, 0.9))
ajax(pac, "frmMain", "frmMain:btnBuscar", "frmMain:pnlResultado", {"frmMain:txtRut": "15.823.441-7"},
     '<table><tr><td>15.823.441-7</td><td>ROJAS PEÑA, MARÍA JOSÉ</td><td><a href="ficha.xhtml?idPaciente=208114">Ver ficha</a></td></tr></table>',
     label=L("business_read", "search patient"))
add("GET", f"{H}/agenda/pacientes/ficha.xhtml?idPaciente=208114", 200,
    res=jsf_page("Ficha paciente", '<span>María José Rojas Peña</span><span>Previsión: FONASA B</span><span>Tel: +56 9 8123 4411</span>'),
    ref=pac, gap=(2, 5), label=L("business_read", "view patient record"))
jsf_resources(f"{H}/agenda/pacientes/ficha.xhtml?idPaciente=208114")
poll(f"{H}/agenda/pacientes/ficha.xhtml?idPaciente=208114")
# update phone (JSF ajax)
ficha = f"{H}/agenda/pacientes/ficha.xhtml?idPaciente=208114"
ajax(ficha, "frmMain", "frmMain:btnEditar", "frmMain:dlgEditar", {}, '<div class="ui-dialog">Editar datos</div>',
     label=L("ui_support", "update patient data", False, "Only opens the dialog"), gap=(5, 10))
ajax(ficha, "frmMain", "frmMain:btnGuardarPaciente", "frmMain:pnlFicha frmMain:growl",
     {"frmMain:txtTelefono": "+56 9 7765 0021", "frmMain:txtEmail": "mj.rojas@correo-ejemplo.cl", "frmMain:selComuna_input": "13114"},
     '<span>Datos actualizados</span>', label=L("business_write", "update patient data"), gap=(15, 30))
poll(ficha)

# --- 2. validate health insurance (REST JSON) ---
add("GET", f"{H}/previsional/api/v1/beneficiarios/158234417?fecha=2026-12-07", 200, "application/json",
    res='{"rut":"158234417","prevision":"FONASA","tramo":"B","vigente":true,"copago":0.0}',
    req_extra={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json", "X-Api-Key": "pk_live_7f3a9c"}, ref=ficha,
    gap=(3, 6), label=L("business_read", "validate health insurance"))

# --- 3. book an appointment ---
ag = f"{H}/agenda/agenda/reservar.xhtml"
add("GET", ag, 200, res=jsf_page("Reservar hora", '<select name="frmMain:selEspecialidad_input"></select>'), ref=ficha, gap=(5, 12),
    label=L("form_page", "book appointment", True, "Provides ViewState"))
jsf_resources(ag)
hotjar()
ajax(ag, "frmMain", "frmMain:selEspecialidad", "frmMain:selProfesional", {"frmMain:selEspecialidad_input": "TRAUMATO"},
     '<select><option value="4411">Dr. Pérez</option></select>', event="change", label=L("ui_support", None, False, "Dependent dropdown"))
ajax(ag, "frmMain", "frmMain:btnBuscarHoras", "frmMain:tblHoras",
     {"frmMain:selEspecialidad_input": "TRAUMATO", "frmMain:selProfesional_input": "4411", "frmMain:calFecha_input": "09/12/2026"},
     '<table><tr data-rk="BLQ-99812"><td>09/12 10:15</td></tr><tr data-rk="BLQ-99813"><td>09/12 10:30</td></tr></table>',
     label=L("business_read", "search available slots"), gap=(4, 9))
ajax(ag, "frmMain", "frmMain:tblHoras", "frmMain:tblHoras", {"frmMain:tblHoras_pagination": "true", "frmMain:tblHoras_first": "10", "frmMain:tblHoras_rows": "10"},
     '<tr>...</tr>', label=L("ui_support", None, False, "Table pagination"), gap=(3, 6))
ajax(ag, "frmMain", "frmMain:tblHoras", "frmMain:pnlSeleccion", {"frmMain:tblHoras_instantSelection": "BLQ-99812"},
     '<span>Seleccionada 09/12 10:15</span>', event="rowSelect", label=L("ui_support", "book appointment", False, "Row selection, not saved"), gap=(3, 6))
poll(ag)
ajax(ag, "frmMain", "frmMain:btnReservar", "frmMain:growl frmMain:pnlComprobante",
     {"frmMain:tblHoras_selection": "BLQ-99812", "frmMain:idPaciente": "208114", "frmMain:txtMotivo": "Control post esguince"},
     '<span>Reserva N° RSV-5531907 confirmada</span>', label=L("business_write", "book appointment"), gap=(5, 10))
poll(ag)

# --- 4. reschedule another appointment (phone call) and cancel another ---
mis = f"{H}/agenda/agenda/reservas.xhtml?idPaciente=199002"
add("GET", mis, 200, res=jsf_page("Reservas del paciente", '<tr data-rk="RSV-5529001">11/12 09:00</tr><tr data-rk="RSV-5529444">15/12 16:00</tr>'),
    ref=ag, gap=(40, 90), label=L("business_read", "view patient bookings"))
jsf_resources(mis)
ajax(mis, "frmMain", "frmMain:tblReservas:0:btnReagendar", "frmMain:dlgReagendar", {}, '<div class="ui-dialog">Nueva fecha</div>',
     label=L("ui_support", "reschedule appointment", False, "Opens dialog"))
ajax(mis, "frmMain", "frmMain:btnConfirmarReagenda", "frmMain:tblReservas frmMain:growl",
     {"frmMain:idReserva": "RSV-5529001", "frmMain:calNuevaFecha_input": "12/12/2026", "frmMain:selBloque_input": "BLQ-99930"},
     '<span>Reserva reagendada</span>', label=L("business_write", "reschedule appointment"), gap=(8, 15))
ajax(mis, "frmMain", "frmMain:tblReservas:1:btnCancelar", "frmMain:dlgConfirm", {}, '<div>¿Cancelar?</div>',
     label=L("ui_support", "cancel appointment", False, "Opens confirmation"))
ajax(mis, "frmMain", "frmMain:btnSiCancelar", "frmMain:tblReservas frmMain:growl",
     {"frmMain:idReserva": "RSV-5529444", "frmMain:selMotivoCancel_input": "PACIENTE_AVISA"}, '<span>Reserva anulada</span>',
     label=L("business_write", "cancel appointment"), gap=(3, 6))
poll(mis)
poll(mis)
sentry()

# --- 5. cashier in classic PHP: issue the copay receipt ---
caja = f"{H}/caja/boleta.php?accion=nueva&reserva=RSV-5531907"
tok = "%040x" % random.getrandbits(160)
add("GET", caja, 200, "text/html; charset=ISO-8859-1",
    res=f'<html><head><title>Caja - Nueva boleta</title></head><body><form action="boleta.php" method="post"><input type="hidden" name="accion" value="guardar"><input type="hidden" name="csrf" value="{tok}"><input name="monto"></form></body></html>',
    ref=ag, gap=(20, 40), label=L("form_page", "issue receipt", True, "Provides the csrf token"), res_headers=[("X-Powered-By", "PHP/5.4.16")])
add("GET", f"{H}/caja/css/caja.css", 200, "text/css", ref=caja, size=4110)
add("GET", f"{H}/caja/js/funciones.js", 200, "application/javascript", ref=caja, size=8812)
add("GET", f"{H}/caja/img/timbre.gif", 200, "image/gif", ref=caja, size=2210)
add("GET", f"{H}/caja/ajax/medios_pago.php", 200, "text/html; charset=ISO-8859-1", res='<option value="EFE">Efectivo</option><option value="DEB">Débito</option>',
    req_extra={"X-Requested-With": "XMLHttpRequest"}, ref=caja, label=L("ui_support", None, False, "Fills a dropdown"))
add("POST", f"{H}/caja/boleta.php", 302, "text/html; charset=ISO-8859-1",
    body=urlencode({"accion": "guardar", "csrf": tok, "reserva": "RSV-5531907", "rut": "15823441-7", "monto": "8500", "medio_pago": "DEB", "glosa": "Copago consulta traumatología"}),
    res_headers=[("Location", "boleta.php?accion=ver&folio=3301877&ok=1")], ref=caja, gap=(15, 25), label=L("business_write", "issue receipt"))
ver = f"{H}/caja/boleta.php?accion=ver&folio=3301877&ok=1"
add("GET", ver, 200, "text/html; charset=ISO-8859-1", res='<html><head><title>Boleta 3301877</title></head><body>Boleta N° 3301877 emitida. <a href="imprimir.php?folio=3301877">Imprimir</a></body></html>',
    ref=caja, label=L("business_read", "issue receipt", True, "Confirms the folio"))
add("GET", f"{H}/caja/imprimir.php?folio=3301877", 200, "application/pdf", ref=ver, gap=(2, 5), size=33120, label=L("business_read", "print receipt"))
add("GET", f"{H}/caja/ajax/sesion_viva.php?t=1", 200, "text/plain", res="1", req_extra={"X-Requested-With": "XMLHttpRequest"}, gap=(30, 60))

# --- 6. register a new patient (someone without a record arrives) ---
nuevo = f"{H}/agenda/pacientes/nuevo.xhtml"
add("GET", nuevo, 200, res=jsf_page("Nuevo paciente"), ref=ver, gap=(60, 120), label=L("form_page", "register new patient", True, "Provides ViewState"))
jsf_resources(nuevo)
ajax(nuevo, "frmMain", "frmMain:selRegion", "frmMain:selComuna", {"frmMain:selRegion_input": "13"}, '<select>...</select>', event="change",
     label=L("ui_support", None, False, "Region/comuna dropdown"))
add("GET", f"{H}/previsional/api/v1/beneficiarios/212334558?fecha=2026-12-07", 200, "application/json",
    res='{"rut":"212334558","prevision":"ISAPRE","isapre":"CONSALUD","vigente":true}',
    req_extra={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json", "X-Api-Key": "pk_live_7f3a9c"}, ref=nuevo,
    gap=(10, 20), label=L("business_read", "validate health insurance"))
ajax(nuevo, "frmMain", "frmMain:btnCrearPaciente", "frmMain:growl",
     {"frmMain:txtRut": "21.233.455-8", "frmMain:txtNombres": "Tomás Ignacio", "frmMain:txtApellidos": "Muñoz Lagos",
      "frmMain:calNacimiento_input": "03/05/2003", "frmMain:selRegion_input": "13", "frmMain:selComuna_input": "13101",
      "frmMain:txtTelefono": "+56 9 9001 2233", "frmMain:selPrevision_input": "ISAPRE"},
     '<span>Paciente creado. ID 231559</span>', label=L("business_write", "register new patient"), gap=(40, 70))
poll(nuevo)

# --- 7. day list for the head of admissions (CSV export over REST) and logout ---
add("GET", f"{H}/agenda/rest/reportes/agenda-dia?fecha=2026-12-07&sucursal=PROV&formato=csv", 200, "text/csv; charset=UTF-8",
    res="hora;paciente;profesional\n08:30;...", res_headers=[("Content-Disposition", 'attachment; filename="agenda_20261207.csv"')],
    ref=nuevo, gap=(30, 60), label=L("business_read", "export day schedule"))
add("GET", f"{H}/agenda/logout.xhtml", 302, res_headers=[("Location", "/agenda/login.xhtml?bye=1")], ref=nuevo, gap=(10, 30), label=L("auth", "log out"))
add("GET", f"{H}/agenda/login.xhtml?bye=1", 200, res=jsf_page("Ingreso - Agenda Médica"), label=L("form_page", None, False))
jsf_resources(f"{H}/agenda/login.xhtml?bye=1")

os.makedirs(OUT, exist_ok=True)
json.dump({"log": {"version": "1.2", "creator": {"name": "Firefox", "version": "133.0"}, "pages": [], "entries": entries}},
          open(os.path.join(OUT, "admissions_workday.har"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
crit = [l for l in labels if l["critical"]]
json.dump({"total": len(labels), "critical": len(crit), "business_actions": sorted({l["business_action"] for l in labels if l["business_action"]}),
           "labels": labels}, open(os.path.join(OUT, "labels.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"{len(entries)} requests, {len(crit)} critical")
