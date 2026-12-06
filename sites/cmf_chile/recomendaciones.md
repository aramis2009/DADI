# CMF Chile: recomendaciones para Ignacio

## Qué se hizo
- Reverse engineering de las consultas públicas de www.cmfchile.cl: 8 tools de lectura, sin login ni captcha.
- El conector MCP las expone y corren en vivo. Las 8 se probaron contra el sitio real con datos de Falabella y Banco de Chile.
- Firecrawl leyó 9 páginas del sitio como contexto. Opus 5.5 High (effort high) definió el tipo de sitio, 3 roles (ciudadano, inversionista o analista, supervisado) y 38 escenarios. La Decisions API (gpt-6-luna) eligió la tool de cada paso.
- Hubo 3 rondas extra con escenarios distintos para las dudosas (14, 12 y 10 escenarios). En total se simularon 74 escenarios.

## Tabla por tool
| Tool | Usos | Recomendación | Comentario |
|---|---:|---|---|
| buscar_entidad | 50 | mantener | Es la puerta de entrada (da el RUT). Quedó resuelta en la ronda 3 |
| listar_sanciones_cmf | 15 | mantener | Sigue dudosa tras las rondas, pero en pasos de análisis: clasificar resoluciones o cruzarlas con directores. Eso lo hace el agente, no otra tool |
| ver_hechos_esenciales_entidad | 15 | mantener | Quedó resuelta en la ronda 2 |
| ver_directores_entidad | 13 | mantener y agregar ver_gerentes_entidad | Se eligió con confianza 0.28 para el Registro de Gerentes (pestaña 47), que no tiene tool |
| ver_ficha_entidad | 8 | mantener | |
| hechos_esenciales_recientes | 5 | mantener y aclarar la descripción | Sigue dudosa por uso aislado. Cuando el paso dice "filtrar por nombre", la API eligió buscar_entidad (0.33 y 0.51). Conviene decir en la descripción que el filtro acepta el nombre de la entidad |
| ver_sanciones_entidad | 5 | mantener | |
| ver_mayores_accionistas | 4 | mantener | |

## Tools que faltan (por importancia según la simulación)
1. Estados financieros de un emisor (pestaña 3, formulario POST con período y tipo de norma). Importancia alta.
2. Alertas ciudadanas (entidades no autorizadas). Importancia alta. Es una página pública.
3. Ver documento de un hecho esencial o de una resolución: los links `ver_sgd.php` de las tablas. Hoy el agente ve la lista, pero no puede abrir el documento.
4. Valor cuota y rentabilidad de fondos mutuos. Hoy se descarga como Excel desde un formulario.
5. Otras pestañas de la ficha: lista de accionistas, OPAS, constitución legal, manual de manejo de información y comunicaciones. Una sola tool `ver_pestania_entidad` con la pestaña como parámetro cubre las cinco.

## Fuera de alcance
- La búsqueda global de hechos esenciales pide captcha de imagen. Esos casos se cubren con hechos por entidad y con los de los últimos 7 días.
- Conoce tu deuda, Conoce tus seguros, acreencias bancarias y Atención en línea son trámites personales con identificación.

## Decisiones de baja confianza (menos de 0.6)
- Buscador global de hechos con captcha: ver_hechos_esenciales_entidad, 0.47 y 0.48. Es correcto que no haya tool.
- Obtener el RUT de la entidad: buscar_entidad, 0.48 y 0.57. La elección es correcta. Si la descripción dice "obtener el RUT", la confianza sube.
- Hechos de los últimos 7 días filtrando por nombre: se eligió buscar_entidad (0.33) y hechos_esenciales_recientes (0.51). Hay que aclarar la descripción (ver tabla).
- Separar sanciones de reposiciones y cruzar directores con sanciones: listar_sanciones_cmf, 0.38 y 0.47. Es análisis del agente.
- Registro de Gerentes: ver_directores_entidad, 0.28. Falta esa tool.
