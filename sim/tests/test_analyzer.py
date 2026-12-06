import json
import os
import unittest
from pathlib import Path
from unittest import mock

from sim.analyzer import analyze

EX = Path(__file__).resolve().parents[1] / "examples/portal_tramites"


class AnalyzerTest(unittest.TestCase):
    def test_opus_request_and_parse(self):
        site = json.loads((EX / "site.json").read_text())
        catalog = json.loads((EX / "catalog.json").read_text())
        fixture = (EX / "analysis.json").read_text()
        seen = {}

        def fake(body, key):
            seen.update(body)
            return {"model": "claude-opus-5-5", "content": [{"type": "text", "text": "```json\n" + fixture + "```"}]}

        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test"}):
            analysis, meta = analyze(site, catalog, post=fake)
        self.assertEqual(seen["model"], "claude-opus-5-5")
        self.assertEqual(seen["output_config"], {"effort": "high"})
        self.assertEqual(len(analysis["scenarios"]), 5)
        self.assertIn("claude-opus-5-5", meta["source"])


if __name__ == "__main__":
    unittest.main()

