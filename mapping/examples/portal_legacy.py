# Toy single-page portal over a JSON API (Bearer token + X-CSRF-Token), with polling, i18n and tracking noise.
# python3 portal_legacy.py  ->  http://127.0.0.1:8765/   (any user/password)
import json, http.server, uuid
orders={}
PAGE=b"""<html><body><h1>Portal Legacy</h1>
<form id=login><input id=u name=user><input id=p name=pass type=password><button id=loginbtn>Ingresar</button></form>
<input id=q placeholder=Buscar><button id=search>Buscar producto</button><ul id=res></ul>
<button id=create>Crear orden</button><button id=cancel>Anular orden</button><div id=out></div>
<img src="/logo.png"><script src="/app.js"></script>
<script>
let tok,csrf,prod,oid;
setInterval(()=>fetch('/api/notifications/count'),300);
fetch('/api/i18n?lang=es');fetch('/track?e=pageview');
login.onsubmit=async e=>{e.preventDefault();const r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user:u.value,pass:p.value})});const j=await r.json();tok=j.token;csrf=j.csrf;};
search.onclick=async()=>{const r=await fetch('/api/products?q='+q.value,{headers:{Authorization:'Bearer '+tok}});const j=await r.json();prod=j.items[0].sku;res.textContent=prod;};
create.onclick=async()=>{const r=await fetch('/api/orders',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf,Authorization:'Bearer '+tok},body:JSON.stringify({sku:prod,qty:2})});oid=(await r.json()).order_id;out.textContent=oid;};
cancel.onclick=async()=>{await fetch('/api/orders/'+oid,{method:'DELETE',headers:{'X-CSRF-Token':csrf,Authorization:'Bearer '+tok}});};
</script></body></html>"""
class H(http.server.BaseHTTPRequestHandler):
    def log_message(s,*a):pass
    def send(s,code,body,ct='application/json'):
        b=body if isinstance(body,bytes) else json.dumps(body).encode()
        s.send_response(code);s.send_header('Content-Type',ct);s.send_header('Content-Length',len(b));s.end_headers();s.wfile.write(b)
    def do_GET(s):
        p=s.path
        if p=='/':return s.send(200,PAGE,'text/html')
        if p=='/app.js':return s.send(200,b'console.log(1)','application/javascript')
        if p=='/logo.png':return s.send(200,b'\x89PNG','image/png')
        if p.startswith('/track'):return s.send(200,b'','text/plain')
        if p.startswith('/api/notifications'):return s.send(200,{"count":0})
        if p.startswith('/api/i18n'):return s.send(200,{"hello":"hola"})
        if p.startswith('/api/products'):return s.send(200,{"items":[{"sku":"SKU-77812","name":"Pallet","price":1200}]})
    def do_POST(s):
        n=int(s.headers.get('Content-Length',0));b=json.loads(s.rfile.read(n) or b'{}')
        if s.path=='/api/auth/login':return s.send(200,{"token":"tok_"+uuid.uuid4().hex,"csrf":"csrf_"+uuid.uuid4().hex[:12]})
        if s.path=='/api/orders':
            oid=str(uuid.uuid4());orders[oid]=b;return s.send(201,{"order_id":oid,"status":"created"})
    def do_DELETE(s):return s.send(200,{"ok":True})
http.server.ThreadingHTTPServer(('127.0.0.1',8765),H).serve_forever()
