# Cómo usamos la OpenAI Decisions API en la simulación de herramientas MCP

DADI convierte los requests de red de un sitio legacy en herramientas MCP. El mapeo genera más herramientas de las que conviene mantener, así que simulamos los casos de uso del sitio. Cada paso le pregunta a la Decisions API qué herramienta usaría un agente, y así vemos cuáles se usan de verdad.

La simulación es offline: ninguna herramienta se ejecuta contra el sitio. El resultado de cada herramienta sale de lo que declara el catálogo (`simulation.fails`).

## Piezas

| Etapa | Qué hace | Código |
|---|---|---|
| Contexto del sitio | Páginas públicas con Firecrawl (`site-from-url`), o un HAR más una descripción para sitios internos | `sim/firecrawl.py`, `sim/har_catalog.py` |
| Escenarios | Opus 5.5 High (`claude-opus-5-5`, effort `high`) define tipo de sitio, roles, casos de uso, objetivo y pasos | `sim/analyzer.py`, `sim/prompts/site_analyzer.md`, `sim/schemas/site_analysis.schema.json` |
| Decisión por paso | Decisions API, una pregunta `choice` por paso | `sim/decider.py` (`DecisionApiDecider`) |
| Ejecución simulada | Marca cada paso como exitoso o fallido según el catálogo y corta el escenario en la primera falla | `sim/runner.py` |
| Reporte | Tabla por herramienta, faltantes, dudosas y rondas | `sim/report.py`, `sim/cli.py` |

## La llamada

- Endpoint: `POST https://api.openai.com/v1/decisions`
- Modelo: `gpt-6-luna`
- Autenticación: `Authorization: Bearer $OPENAI_API_KEY`. La clave es un secreto del Bot y no se guarda en el repositorio.
- Referencia: https://developers.openai.com/api/docs/guides/decisions

Por cada paso de cada escenario mandamos un request como este (catálogo abreviado):

```json
{
  "model": "gpt-6-luna",
  "input": [{"role": "user", "content": [
    {"type": "input_text", "text": "Un agente usa herramientas MCP de un sitio para cumplir el objetivo del escenario."},
    {"type": "input_json", "data": {
      "scenario": {"id": "S12_imprimir_guia_pdf", "role": "operador", "goal": "Imprimir la guía recién guardada"},
      "current_step": "Abrir el detalle de la guía por su folio",
      "previous_steps": [{"intent": "Iniciar sesión", "tool": "post_login", "ok": true}]
    }}
  ]}],
  "questions": [{
    "type": "choice",
    "name": "next_tool",
    "instructions": "Elige la herramienta que el agente debe llamar para el paso actual.",
    "choices": [
      {"value": "get_detalleguia", "description": "GET /SGT/Guias/DetalleGuia.aspx ..."},
      {"value": "get_guiapdf", "description": "GET /SGT/Reportes/GuiaPDF.ashx ..."},
      {"value": "__ninguna__", "description": "Ninguna herramienta del catálogo sirve para este paso"}
    ]
  }]
}
```

Decisiones de diseño:

- Las opciones son el catálogo completo: el nombre de cada herramienta más su descripción. La descripción es lo único que la API ve de la herramienta, así que una mala descripción se nota como confusión en los resultados.
- Siempre agregamos la opción `__ninguna__`. Así la API puede decir que el catálogo no cubre un paso, en vez de forzar una herramienta, y de ahí salen las herramientas faltantes.
- El contexto (`input_json`) incluye solo el objetivo del escenario, el paso actual y los pasos anteriores con la herramienta elegida y si salió bien. No mandamos valores reales, cookies ni credenciales.
- Hacemos una pregunta por paso, en orden. Cada respuesta pasa al historial del paso siguiente.

## Cómo leemos la respuesta

Buscamos en `answers` la respuesta con `name: "next_tool"`.

| Respuesta | Qué registramos |
|---|---|
| `type: "choice"` con una herramienta | Esa herramienta y su `confidence` |
| `choice: "__ninguna__"` | `tool: null` y la confianza. Si el escenario también esperaba `null` (un paso fuera del portal, como leer un correo), el paso cuenta como completado |
| Sin respuesta `next_tool`, o de otro tipo (por ejemplo un rechazo) | `tool: null`, con el motivo "rechazo o respuesta sin elección" |

Por cada paso, la traza (`traces.json`) guarda `order`, `intent`, `tool`, `expected_tool`, `matches_expected`, `ok`, `detail` y `confidence`.

## De las respuestas a la recomendación

`tools.csv` tiene una fila por herramienta con usos, escenarios, fallas, tasa de errores y una recomendación preliminar. La decisión final es del equipo.

| Recomendación | Regla |
|---|---|
| sacar | 0 usos |
| revisar (dudosa) | tasa de errores (fallas más pasos que no coinciden con lo esperado, dividido por usos) mayor a 25%, o un solo uso en un caso que no es de importancia alta |
| mantener | el resto: aparece en un caso alto o en varios escenarios |

`gaps.csv` lista los pasos con `__ninguna__` (falta herramienta) y las elecciones con confianza menor a 0.6 (cobertura dudosa).

## Rondas para las dudosas

Con `--max-rounds 3`, si después de una ronda quedan dudosas, Opus genera escenarios nuevos y distintos a los anteriores, enfocados en esas herramientas, y se vuelven a pasar por la Decisions API. Esto se repite hasta que no queden dudosas o se llegue al máximo. `report.md` trae una tabla con las dudosas que quedan al final de cada ronda.

## Lo que aprendimos con el portal SGT

- Con el catálogo derivado del HAR (36 herramientas), la API confundía la carga GET de una página con su acción (por ejemplo `get_buscarguia` y `post_buscarguia_btnbuscar`), y en 3 rondas no quedó sin dudosas.
- Con `har-catalog --merge-pages`, que fusiona la carga de cada página sin parámetros con su postback de acción, el catálogo bajó a 32 herramientas y en 2 rondas quedó sin dudosas. El catálogo original no se toca.

## Cómo correrlo

```bash
# Contexto de un sitio público
python3 -m sim.cli site-from-url --url https://sitio.example/ --site-id sitio --max-pages 15 --site site.json

# Catálogo candidato desde un HAR, sin valores, cookies ni cabeceras
python3 -m sim.cli har-catalog --merge-pages --har jornada.har --site site.json --catalog catalog.json

# Escenarios con Opus y simulación con la Decisions API
python3 -m sim.cli all --site site.json --catalog catalog.json \
  --decider openai-decisions --min-scenarios 15 --max-rounds 3 --out out/sitio
```

Variables de entorno: `OPENAI_API_KEY` (Decisions API), `ANTHROPIC_API_KEY` (Opus) y `FIRECRAWL_API_KEY` (contexto del sitio). `DADI_ANALYZER_MODEL` permite cambiar el modelo de Opus de forma explícita. Con `--decider mock` y `--analysis <archivo>` se corre sin llamadas externas.

Salidas en `--out`: `analysis.json`, `traces.json`, `tools.csv`, `gaps.csv` y `report.md`.

Pruebas: `python3 -m unittest discover -s sim/tests -t .`
