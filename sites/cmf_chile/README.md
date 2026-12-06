# CMF Chile de punta a punta

Sitio público sin login ni captcha (www.cmfchile.cl), usado para probar DADI completo con tools que corren en vivo.

| Paso | Archivo |
|---|---|
| Reverse engineering de las requests (solo consultas públicas de lectura) | `build_mapping.py` genera `connector/catalog/cmf_chile/mapping.json` |
| Servidor MCP | el conector (`connector/`, `npm run demo:cmf`) expone las 8 tools |
| Prueba en vivo | `cd connector && npm run test:cmf -- '[["ver_mayores_accionistas",{"rut":"90749000","tipoentidad":"RVEMI","mercado":"V"}]]'` |
| Contexto del sitio con Firecrawl | `site.json` (9 páginas y restricciones observadas) |
| Catálogo para la simulación | `catalog.json` |
| Simulación (Opus 5.5 High + Decisions API gpt-6-luna) | `simulacion/` (`report.md`, `tools.csv`, `gaps.csv`, `traces.json`) |
| Rondas para dudosas (máximo 3) | `rondas.py`, salida en `simulacion/rounds.json` y `simulacion/final_tools.csv` |
| Recomendaciones | `recomendaciones.md` |

Tools: `buscar_entidad`, `ver_ficha_entidad`, `ver_hechos_esenciales_entidad`, `ver_mayores_accionistas`, `ver_sanciones_entidad`, `ver_directores_entidad`, `hechos_esenciales_recientes`, `listar_sanciones_cmf`.

Fuera del catálogo: la búsqueda global de hechos esenciales (`hechos.php` -> `hechos2.php`) pide captcha de imagen, así que no se usa.

Para correr la simulación se usa el piloto `sim/` (PR del simulador):

```bash
python3 -m sim.cli all --site sites/cmf_chile/site.json --catalog sites/cmf_chile/catalog.json \
  --min-scenarios 24 --decider openai-decisions --out sites/cmf_chile/simulacion
PYTHONPATH=. python3 sites/cmf_chile/rondas.py
```
