import unittest

from sim.decider import NONE_CHOICE, DecisionApiDecider

CATALOG = {"tools": [{"name": "listar_tramites", "description": "Listar"}, {"name": "ver_requisitos", "description": "Ver"}]}
SCENARIO = {"id": "s", "role": "vecino", "goal": "g", "importance": "alta", "expected_steps": []}


class DecisionApiTest(unittest.TestCase):
    def test_request_and_answer(self):
        seen = {}

        def fake_post(url, body, key):
            seen.update(url=url, body=body, key=key)
            return {"answers": [{"type": "choice", "name": "next_tool", "choice": "ver_requisitos", "confidence": 0.9}]}

        d = DecisionApiDecider(CATALOG, api_key="test", post=fake_post)
        out = d.choose(SCENARIO, {"intent": "ver requisitos"}, [])
        self.assertEqual(out["tool"], "ver_requisitos")
        self.assertEqual(seen["url"], "https://api.openai.com/v1/decisions")
        self.assertEqual(seen["body"]["model"], "gpt-6-luna")
        q = seen["body"]["questions"][0]
        self.assertEqual(q["type"], "choice")
        self.assertEqual([c["value"] for c in q["choices"]][-1], NONE_CHOICE)

    def test_refusal_and_none(self):
        for ans in ({"type": "refusal", "name": "next_tool"}, {"type": "choice", "name": "next_tool", "choice": NONE_CHOICE}):
            d = DecisionApiDecider(CATALOG, api_key="test", post=lambda u, b, k, a=ans: {"answers": [a]})
            self.assertIsNone(d.choose(SCENARIO, {"intent": "x"}, [])["tool"])


if __name__ == "__main__":
    unittest.main()

