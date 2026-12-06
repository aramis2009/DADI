import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import dadi_run as D  # noqa: E402

OP = {"inputs": {"q": {"targets": [[0, "body.q"]], "sample": "acme"}},
      "steps": [{"method": "POST", "url": "https://sitio.cl/guardar", "fields": {}},
                {"method": "GET", "url": "https://sitio.cl/confirmar", "fields": {}}]}
REPLAY = {"id": "sitio", "origin": "https://sitio.cl", "operations": {"guardar": OP}}


class UpgradeReplayTest(unittest.TestCase):
    def test_spanish_keys_are_renamed(self):
        old = {"id": "s", "operaciones": {"buscar": {
            "inputs": {"q": {"targets": [[0, "body.q"]], "muestra": "acme", "valores": ["acme"]}},
            "pasos": [{"method": "POST", "url": "https://s.cl/b", "pagina": "https://s.cl/p",
                       "respuesta": {"titulo": "Resultados", "mime": "text/html"},
                       "campos": {"body.q": {"campo": "q", "tipo": "parametro", "donde": "body", "muestra": "acme"},
                                  "body.btn": {"campo": "btn", "tipo": "boton", "donde": "body"}}}]},
            "nuevo": {"inputs": {}, "formulario": {"accion": "/n", "boton": "Guardar", "campos": {"x": {"campo": "x", "tipo": "constante"}}}}},
            "login": {"campos": {"u": {"campo": "u", "tipo": "usuario"}, "p": {"campo": "p", "tipo": "secreto"}}}}
        new = D.upgrade_replay(old)
        st = new["operations"]["buscar"]["steps"][0]
        self.assertEqual(st["page"], "https://s.cl/p")
        self.assertEqual(st["fields"]["body.q"], {"field": "q", "kind": "parameter", "location": "body", "sample": "acme"})
        self.assertEqual(st["fields"]["body.btn"]["kind"], "button")
        self.assertEqual(new["operations"]["buscar"]["inputs"]["q"]["values"], ["acme"])
        self.assertEqual(new["operations"]["nuevo"]["form"]["action"], "/n")
        self.assertEqual(new["operations"]["nuevo"]["form"]["button"], "Guardar")
        self.assertEqual(st["response"], {"title": "Resultados", "mime": "text/html"})
        self.assertEqual(new["operations"]["nuevo"]["form"]["fields"]["x"]["kind"], "constant")
        self.assertEqual([f["kind"] for f in new["login"]["fields"].values()], ["user", "secret"])

    def test_english_replay_is_unchanged(self):
        self.assertEqual(D.upgrade_replay(REPLAY), REPLAY)

    def test_field_keys_are_not_renamed(self):
        st = {"method": "POST", "url": "u", "fields": {"pagina": {"field": "pagina", "kind": "parameter"}}}
        new = D.upgrade_replay({"operations": {"o": {"inputs": {}, "steps": [st]}}})
        self.assertIn("pagina", new["operations"]["o"]["steps"][0]["fields"])


class FallbackTest(unittest.TestCase):
    def run_op(self, given, run):
        with mock.patch.object(D.Runner, "run", run), mock.patch.object(D, "run_browser") as browser:
            browser.return_value = {"status": 200, "url": "u", "mime": "text/html", "text": "", "html": "", "headers": [], "raw": b"", "trace": []}
            try:
                return D.run_op(REPLAY, "guardar", given, "u", "p", "/tmp/dadi-test-state"), browser
            except D.Failure as ex:
                return ex, browser

    def test_unknown_input_never_reaches_the_browser(self):
        out, browser = self.run_op({"otro": "x"}, mock.Mock())
        self.assertIsInstance(out, D.Failure)
        self.assertIn("Unknown inputs", str(out))
        browser.assert_not_called()

    def test_no_browser_replay_after_a_write_went_through(self):
        def run(self, opname, given):
            self.committed = True
            raise D.Failure("Step 2 (GET /confirmar) answered 500")
        out, browser = self.run_op({"q": "x"}, run)
        self.assertIsInstance(out, D.Failure)
        self.assertIn("not repeating", str(out))
        browser.assert_not_called()

    def test_a_write_redirected_to_a_failing_page_counts_as_sent(self):
        r = D.Runner(REPLAY, "u", "p", "/tmp/dadi-test-state")

        def step(i, st, tgt, given, by_sample):
            r.s.trace += [{"step": "POST /guardar", "status": 302}, {"step": "GET /confirmar", "status": 500}]
            return {"status": 500, "url": "https://sitio.cl/confirmar", "mime": "text/html", "text": ""}
        r.step = step
        r.tracked_step(0, OP["steps"][0], {}, {}, {})
        self.assertTrue(r.committed)

    def test_a_rejected_write_does_not_count_as_sent(self):
        r = D.Runner(REPLAY, "u", "p", "/tmp/dadi-test-state")

        def step(i, st, tgt, given, by_sample):
            r.s.trace.append({"step": "POST /guardar", "status": 500})
            raise D.Failure("answered 500")
        r.step = step
        with self.assertRaises(D.Failure):
            r.tracked_step(0, OP["steps"][0], {}, {}, {})
        self.assertFalse(r.committed)

    def test_browser_fallback_when_nothing_was_written(self):
        def run(self, opname, given):
            raise D.Failure("Step 1 (POST /guardar) answered 500")
        out, browser = self.run_op({"q": "x"}, run)
        browser.assert_called_once()
        self.assertEqual(out["via"], "browser")


if __name__ == "__main__":
    unittest.main()
