
Hackathon team repository

## Contents

- [research-code-daniel/](research-code-daniel/README.md): agent-built integrations for Harness. Includes the code snapshot, the plans, the agent skill and a developer guide.
- [mapping/](mapping/README.md): from the link of a legacy site (or a HAR) to its business actions, each with a stable `action_id`, an integration definition v2 and `dadi-run`, the runner that replays them.
- [connector/](connector/README.md): remote MCP server that exposes the mapped actions as tools.
- [sim/](docs/simulacion-decisions-api.md): simulación de casos de uso con Opus 5.5 High y la OpenAI Decisions API para decidir qué herramientas MCP mantener.

## Piloto de simulación de herramientas MCP

`sim/` evalúa offline qué herramientas de un catálogo MCP se usan en los casos de uso de un sitio. Con el decisor `mock` no hace llamadas de red ni usa credenciales. Las herramientas nunca se ejecutan contra el sitio: sus resultados se simulan desde el catálogo.

Flujo:

1. `analyze`: Opus 5.5 High (`claude-opus-5-5`, `output_config.effort: high`, verificado en la API de Anthropic) lee el sitio y el catálogo y produce escenarios en JSON (`sim/schemas/site_analysis.schema.json`). Requiere `ANTHROPIC_API_KEY`. Con `--analysis` se reutiliza un análisis guardado.
2. `run`: cada paso de cada escenario se envía como pregunta `choice` a la OpenAI Decisions API (`POST /v1/decisions`, modelo `gpt-6-luna`), con las herramientas del catálogo como opciones. Usa `--decider openai-decisions` y `OPENAI_API_KEY`. El decisor `mock` es local, determinista y solo de prueba.
3. `report`: genera trazas, la tabla por herramienta y una clasificación preliminar (mantener, revisar, sacar) y la lista de pasos sin herramienta en el catálogo o elegidos con baja confianza (`gaps.csv`), que indican herramientas faltantes.
4. Rondas: con `--max-rounds 3`, si quedan herramientas dudosas, Opus genera escenarios nuevos y distintos enfocados en ellas y se vuelve a simular, hasta que no queden dudosas o se llegue al máximo.

Para un HAR: `python3 -m sim.cli har-catalog --har jornada.har --site site.json --catalog catalog.json` genera el catálogo candidato sin valores, cookies ni cabeceras.

```bash
python3 -m sim.cli all \
  --site sim/examples/portal_tramites/site.json \
  --catalog sim/examples/portal_tramites/catalog.json \
  --analysis sim/examples/portal_tramites/analysis.json \
  --out out/portal_tramites
python3 -m unittest discover -s sim/tests -t .
```

El ejemplo es un sitio ficticio. `analysis.json` y `analysis_extended.json` los escribió Devin a mano; `analysis_opus.json` es salida de Opus 5.5 High.

Guía completa: [docs/simulacion-decisions-api.md](docs/simulacion-decisions-api.md).
