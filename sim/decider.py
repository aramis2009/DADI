import json
import os
import re
import unicodedata
import urllib.request

NONE_CHOICE = "__ninguna__"


def _words(text):
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return set(re.findall(r"[a-z0-9]+", text))


class MockDecider:
    """Decisor local y determinista: elige por coincidencia de palabras. No representa a la Decisions API."""

    name = "mock"

    def __init__(self, catalog, min_score=2):
        self.tools = catalog["tools"]
        self.min_score = min_score

    def choose(self, scenario, step, history):
        intent = _words(step["intent"])
        ranked = []
        for tool in self.tools:
            vocab = _words(tool["name"].replace("_", " ") + " " + tool.get("description", "") + " " + " ".join(tool.get("keywords", [])))
            ranked.append((len(intent & vocab), tool["name"]))
        ranked.sort(key=lambda x: (-x[0], x[1]))
        score, name = ranked[0]
        if score < self.min_score:
            return {"tool": None, "reason": "sin coincidencia suficiente"}
        return {"tool": name, "reason": f"coincidencia {score}"}


def _post_json(url, body, api_key, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


class DecisionApiDecider:
    """OpenAI Decisions API: una pregunta choice por paso, con el catálogo como opciones."""

    name = "openai-decisions"
    model = "gpt-6-luna"

    def __init__(self, catalog, api_key=None, url="https://api.openai.com/v1/decisions", post=_post_json):
        self.catalog = catalog
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY")
        if not self.api_key:
            raise RuntimeError("Falta OPENAI_API_KEY para usar la Decisions API.")
        self.url = url
        self.post = post

    def request_body(self, scenario, step, history):
        choices = [{"value": t["name"], "description": t.get("description", "")} for t in self.catalog["tools"]]
        choices.append({"value": NONE_CHOICE, "description": "Ninguna herramienta del catálogo sirve para este paso"})
        evidence = {"scenario": {k: scenario[k] for k in ("id", "role", "goal")},
                    "current_step": step["intent"],
                    "previous_steps": [{"intent": h["intent"], "tool": h["tool"], "ok": h["ok"]} for h in history]}
        return {"model": self.model,
                "input": [{"role": "user", "content": [
                    {"type": "input_text", "text": "Un agente usa herramientas MCP de un sitio para cumplir el objetivo del escenario."},
                    {"type": "input_json", "data": evidence}]}],
                "questions": [{"type": "choice", "name": "next_tool", "choices": choices,
                               "instructions": "Elige la herramienta que el agente debe llamar para el paso actual."}]}

    def choose(self, scenario, step, history):
        response = self.post(self.url, self.request_body(scenario, step, history), self.api_key)
        answer = next((a for a in response.get("answers", []) if a.get("name") == "next_tool"), None)
        if not answer or answer.get("type") != "choice":
            return {"tool": None, "reason": "rechazo o respuesta sin elección"}
        tool = answer["choice"]
        if tool == NONE_CHOICE:
            return {"tool": None, "reason": "la API no eligió herramienta", "confidence": answer.get("confidence")}
        return {"tool": tool, "reason": "Decisions API", "confidence": answer.get("confidence")}

