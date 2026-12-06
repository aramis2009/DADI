import json
import os
import re
import urllib.request
from pathlib import Path

from .models import ANALYZER_EFFORT, analyzer_model
from .validate import validate_analysis

ROOT = Path(__file__).parent
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2026-10-21"
COVERAGE = ("\nCobertura: define al menos {n} escenarios. Incluye variantes de un mismo objetivo con otras "
            "palabras, casos de importancia media y baja, y casos que el sitio permite pero que el catálogo no cubre "
            "(con expected_tool null). Sigue sin inventar funciones que el sitio no muestre.\n")


def build_prompt(site, catalog, min_scenarios=None):
    schema = (ROOT / "schemas/site_analysis.schema.json").read_text()
    prompt = (ROOT / "prompts/site_analyzer.md").read_text()
    return (prompt.replace("{{schema}}", schema)
            .replace("{{site}}", json.dumps(site, ensure_ascii=False, indent=2))
            .replace("{{catalog}}", json.dumps(catalog, ensure_ascii=False, indent=2))
            + (COVERAGE.format(n=min_scenarios) if min_scenarios else ""))


def _post_anthropic(body, api_key, timeout=600):
    req = urllib.request.Request(ANTHROPIC_URL, data=json.dumps(body).encode(), method="POST", headers={
        "x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def extract_json(text):
    match = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if match:
        text = match.group(1)
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


FOLLOWUP = ("\nRonda {n}: estas herramientas quedaron dudosas en las rondas anteriores: {tools}.\n"
            "Define escenarios NUEVOS y distintos a los de rondas anteriores (objetivos ya usados: {goals}) "
            "que pongan a prueba si de verdad se necesitan: otros objetivos, otras formulaciones, otros roles u "
            "órdenes de pasos. Usa ids que empiecen con R{n}_. Sigue sin inventar funciones que el sitio no muestre.\n")


def analyze_followup(site, catalog, prior, doubtful, round_no=2, post=_post_anthropic, min_scenarios=None):
    goals = "; ".join(s["goal"] for s in prior["scenarios"])
    extra = FOLLOWUP.format(n=round_no, tools=", ".join(doubtful), goals=goals)
    analysis, meta = analyze(site, catalog, post=post, min_scenarios=min_scenarios, extra=extra)
    prior_ids = {s["id"] for s in prior["scenarios"]}
    for s in analysis["scenarios"]:
        prefix = f"R{round_no}_"
        if not s["id"].startswith(prefix):
            s["id"] = prefix + s["id"]
        while s["id"] in prior_ids:
            s["id"] += "_b"
        prior_ids.add(s["id"])
    return analysis, meta


def analyze(site, catalog, analysis_path=None, post=_post_anthropic, min_scenarios=None, extra=""):
    if analysis_path:
        analysis = json.loads(Path(analysis_path).read_text())
        validate_analysis(analysis, catalog)
        return analysis, {"source": "archivo", "path": str(analysis_path)}
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("Falta ANTHROPIC_API_KEY para el análisis con Opus 5.5 High.")
    model = analyzer_model()
    body = {"model": model, "max_tokens": 32000, "output_config": {"effort": ANALYZER_EFFORT},
            "messages": [{"role": "user", "content": build_prompt(site, catalog, min_scenarios) + extra}]}
    response = post(body, api_key)
    text = "".join(b.get("text", "") for b in response.get("content", []) if b.get("type") == "text")
    analysis = extract_json(text)
    validate_analysis(analysis, catalog)
    return analysis, {"source": f"{response.get('model', model)} effort {ANALYZER_EFFORT}"}

