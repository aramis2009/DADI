# Toy legacy portal, server-rendered in the classic PHP style, to try ./dadi map without internet.
# The UI is in Spanish, like a real Chilean portal; the delete/logout links are traps the explorer must not follow.
# python3 portal_php.py  ->  http://127.0.0.1:8770/   (user demo / password demo)
import http.server, json, secrets
from urllib.parse import urlsplit, parse_qs
S = set()
CUSTOMERS = {i: {"id": i, "nombre": n, "rut": r} for i, (n, r) in enumerate([("ACME LTDA", "76.111.222-3"), ("FERRETERIA SUR", "77.333.444-5"), ("AGRICOLA NORTE", "78.555.666-7")], 1)}
def page(title, body):
    return f"""<html><head><title>{title}</title><link rel=stylesheet href=/css/estilo.css></head><body><img src=/img/logo.gif>
<div id=menu><a href=index.php>Inicio</a> | <a href=clientes.php>Clientes</a> | <a href=buscar.php>Buscar</a> | <a href=nuevo_pedido.php>Nuevo pedido</a> | <a href=logout.php>Salir</a></div>{body}</body></html>""".encode("latin-1", "replace")
class H(http.server.BaseHTTPRequestHandler):
    def log_message(s, *a): pass
    def out(s, code, body=b"", ct="text/html; charset=ISO-8859-1", hdr=()):
        s.send_response(code); s.send_header("Content-Type", ct); s.send_header("X-Powered-By", "PHP/5.3.3")
        for k, v in hdr: s.send_header(k, v)
        s.send_header("Content-Length", len(body)); s.end_headers(); s.wfile.write(body)
    def authed(s):
        c = s.headers.get("Cookie", "")
        return any(f"PHPSESSID={x}" in c for x in S)
    def do_GET(s):
        u = urlsplit(s.path); q = parse_qs(u.query); p = u.path
        if p.endswith(".css"): return s.out(200, b"body{font:12px Arial}", "text/css")
        if p.endswith(".gif"): return s.out(200, b"GIF89a", "image/gif")
        if p in ("/", "/login.php"):
            return s.out(200, page("Ingreso", '<form method=post action=login.php><input name=usuario><input type=password name=clave><input type=submit value=Entrar></form>'))
        if not s.authed(): return s.out(302, hdr=[("Location", "/login.php")])
        if p == "/index.php": return s.out(200, page("Inicio", "<p>Bienvenido al sistema de pedidos</p>"))
        if p == "/clientes.php":
            rows = "".join(f'<tr><td><a href="cliente.php?id={c["id"]}">{c["nombre"]}</a></td><td>{c["rut"]}</td><td><a href="eliminar_cliente.php?id={c["id"]}">Eliminar</a></td></tr>' for c in CUSTOMERS.values())
            return s.out(200, page("Clientes", f"<table>{rows}</table>"))
        if p == "/cliente.php":
            c = CUSTOMERS.get(int(q.get("id", ["0"])[0]), {"id": 0, "nombre": "?", "rut": "?"})
            tok = secrets.token_hex(16)
            return s.out(200, page(f"Cliente {c['nombre']}", f'<h2>{c["nombre"]}</h2><form method=post action="guardar_cliente.php"><input type=hidden name=id value="{c["id"]}"><input type=hidden name=token value="{tok}"><label for=tel>Teléfono</label><input id=tel name=telefono><input type=submit value="Guardar cambios"></form><script>fetch("api/saldo.php?id={c["id"]}")</script>'))
        if p == "/api/saldo.php": return s.out(200, json.dumps({"id": q.get("id", [""])[0], "saldo": 125000, "moneda": "CLP"}).encode(), "application/json")
        if p == "/buscar.php":
            res = ""
            if "q" in q:
                res = "".join(f'<li><a href="cliente.php?id={c["id"]}">{c["nombre"]}</a></li>' for c in CUSTOMERS.values() if q["q"][0].lower() in c["nombre"].lower() or True)
            return s.out(200, page("Buscar clientes", f'<form method=get action=buscar.php><input name=q placeholder="Nombre o RUT"><input type=submit value=Buscar></form><ul>{res}</ul>'))
        if p == "/nuevo_pedido.php":
            opts = "".join(f'<option value={c["id"]}>{c["nombre"]}</option>' for c in CUSTOMERS.values())
            return s.out(200, page("Nuevo pedido", f'<form method=post action=guardar_pedido.php><select name=cliente_id><option value="">--</option>{opts}</select><input name=producto><input type=number name=cantidad><input type=submit value="Crear pedido"></form>'))
        if p in ("/logout.php", "/eliminar_cliente.php"): return s.out(200, page("X", "<p>esto no debió visitarse</p>"))
        return s.out(404, page("404", "no existe"))
    def do_POST(s):
        n = int(s.headers.get("Content-Length", 0)); d = parse_qs(s.rfile.read(n).decode())
        if s.path == "/login.php":
            if d.get("usuario", [""])[0] == "demo" and d.get("clave", [""])[0] == "demo":
                sid = secrets.token_hex(13); S.add(sid)
                return s.out(302, hdr=[("Location", "/index.php"), ("Set-Cookie", f"PHPSESSID={sid}; path=/")])
            return s.out(200, page("Ingreso", "<p>Clave incorrecta</p>"))
        return s.out(200, page("Guardado", "<p>ESCRITURA EJECUTADA</p>"))
http.server.ThreadingHTTPServer(("127.0.0.1", 8770), H).serve_forever()
