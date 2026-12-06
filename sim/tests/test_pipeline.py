import json
import tempfile
import unittest
from pathlib import Path

from sim.cli import main
from sim.validate import ValidationError, validate_analysis

EX = Path(__file__).resolve().parents[1] / "examples/portal_tramites"


class PipelineTest(unittest.TestCase):
    def test_example_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            main(["all", "--site", str(EX / "site.json"), "--catalog", str(EX / "catalog.json"),
                  "--analysis", str(EX / "analysis.json"), "--out", tmp])
            traces = json.loads((Path(tmp) / "traces.json").read_text())
            done = {r["scenario_id"]: r["completed"] for r in traces["results"]}
            self.assertFalse(done["pagar_aprobada"])
            self.assertEqual(sum(done.values()), 4)
            table = (Path(tmp) / "tools.csv").read_text()
            self.assertIn("cambiar_idioma,0,,False,sacar", table)
            self.assertIn("pagar_derechos,1,pagar_aprobada,True,revisar", table)
            self.assertIn("descargar_comprobante,0,,False,revisar", table)

    def test_gaps(self):
        from sim.report import tool_gaps
        results = [{"scenario_id": "s", "role": "r", "importance": "baja", "trace": [
            {"intent": "agendar", "tool": None, "confidence": 0.9},
            {"intent": "ver", "tool": "ver_requisitos", "confidence": 0.4},
            {"intent": "ok", "tool": "listar_tramites", "confidence": 0.95}]}]
        self.assertEqual([g["kind"] for g in tool_gaps(results)], ["falta herramienta", "cobertura dudosa"])

    def test_unknown_tool_rejected(self):
        catalog = json.loads((EX / "catalog.json").read_text())
        analysis = json.loads((EX / "analysis.json").read_text())
        analysis["scenarios"][0]["expected_steps"][0]["expected_tool"] = "no_existe"
        with self.assertRaises(ValidationError):
            validate_analysis(analysis, catalog)


if __name__ == "__main__":
    unittest.main()

