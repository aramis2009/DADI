import json
import unittest

from sim.har_catalog import har_to_catalog

SECRETS = ["s3cr3t-cookie", "Bearer abc.def", "operador01", "Clave#2026", "12345678-9", "dGhpc2lzdmlld3N0YXRl"]


def entry(method, url, status=200, mime="text/html", post=None, headers=()):
    req = {"method": method, "url": url,
           "headers": [{"name": "Cookie", "value": "ASP.NET_SessionId=s3cr3t-cookie"},
                       {"name": "Authorization", "value": "Bearer abc.def"}, *headers],
           "cookies": [{"name": "ASP.NET_SessionId", "value": "s3cr3t-cookie"}]}
    if post:
        req["postData"] = post
    return {"request": req, "response": {"status": status, "content": {"mimeType": mime},
                                         "headers": [{"name": "Set-Cookie", "value": "ASP.NET_SessionId=s3cr3t-cookie"}]}}


def har():
    form = "application/x-www-form-urlencoded"
    return {"log": {"entries": [
        entry("GET", "https://sgt.ejemplo.cl/Login.aspx"),
        entry("POST", "https://sgt.ejemplo.cl/Login.aspx", post={"mimeType": form, "text": "txtUsuario=operador01&txtClave=Clave%232026&__VIEWSTATE=dGhpc2lzdmlld3N0YXRl"}),
        entry("GET", "https://sgt.ejemplo.cl/css/site.css", mime="text/css"),
        entry("GET", "https://sgt.ejemplo.cl/BuscarOT.aspx"),
        entry("POST", "https://sgt.ejemplo.cl/BuscarOT.aspx", post={"mimeType": form, "text": "__EVENTTARGET=ctl00%24btnBuscar&__VIEWSTATE=dGhpc2lzdmlld3N0YXRl&ctl00%24txtRut=12345678-9"}),
        entry("POST", "https://sgt.ejemplo.cl/BuscarOT.aspx", post={"mimeType": form, "text": "__EVENTTARGET=ctl00%24btnBuscar&ctl00%24txtRut=98765432-1"}),
        entry("POST", "https://sgt.ejemplo.cl/BuscarOT.aspx", post={"mimeType": form, "text": "__EVENTTARGET=ctl00%24ddlSucursal&__ASYNCPOST=true"},
              headers=[{"name": "X-MicrosoftAjax", "value": "Delta=true"}]),
        entry("GET", "https://sgt.ejemplo.cl/DetalleGuia.aspx?id=12345678-9"),
        entry("POST", "https://sgt.ejemplo.cl/api/items", mime="application/json", post={"mimeType": "application/json", "text": '{"codigo": "12345678-9", "cantidad": 3}'}),
    ]}}


class HarCatalogTest(unittest.TestCase):
    def setUp(self):
        self.catalog = har_to_catalog(har(), "sgt")
        self.tools = {t["name"]: t for t in self.catalog["tools"]}

    def test_never_keeps_values_cookies_or_headers(self):
        dump = json.dumps(self.catalog, ensure_ascii=False)
        for secret in SECRETS:
            self.assertNotIn(secret, dump)
        self.assertNotIn("Cookie", dump)
        self.assertNotIn("Authorization", dump)

    def test_login_fields_are_omitted(self):
        self.assertIn("(campos de acceso omitidos)", self.tools["post_login"]["description"])
        self.assertNotIn("txtClave", self.tools["post_login"]["description"])

    def test_tools_per_page_control_and_kind(self):
        self.assertEqual(sorted(self.tools), ["get_buscarot", "get_detalleguia", "get_login", "post_buscarot_btnbuscar",
                                              "post_buscarot_ddlsucursal", "post_items", "post_login"])
        self.assertEqual(self.tools["post_buscarot_btnbuscar"]["observed_calls"], 2)
        self.assertIn("txtRut", self.tools["post_buscarot_btnbuscar"]["description"])
        self.assertNotIn("VIEWSTATE", self.tools["post_buscarot_btnbuscar"]["description"])
        self.assertTrue(self.tools["post_buscarot_ddlsucursal"]["ajax"])
        self.assertIn("campos json: cantidad, codigo", self.tools["post_items"]["description"])

    def test_page_load_flag(self):
        self.assertTrue(self.tools["get_buscarot"]["page_load"])
        self.assertFalse(self.tools["get_detalleguia"]["page_load"])
        self.assertFalse(self.tools["post_buscarot_btnbuscar"]["page_load"])

    def test_static_resources_skipped_unless_asked(self):
        self.assertNotIn("get_site", self.tools)
        with_static = {t["name"] for t in har_to_catalog(har(), "sgt", include_static=True)["tools"]}
        self.assertIn("get_site", with_static)


if __name__ == "__main__":
    unittest.main()
