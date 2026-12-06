# DADI connector: el portal legacy como conector MCP

Servidor MCP remoto (Streamable HTTP) que toma el `mapping.json` que produce el Mapping (`mapper.py` / `./dadi map`) y expone cada acción del portal como una herramienta, para ChatGPT, Claude y Claude Code. Incluye la página donde el dev saca su token.

```
Mapping (mapping.json + network.har)  →  catalog/  →  DADI connector  →  Claude / ChatGPT / Claude Code
```

## Probarlo en 1 minuto

```bash
cd connector
npm install
npm run demo           # levanta el portal PHP de juguete (demo/demo) y el conector en http://localhost:8787
npm test -- '[["form_buscar_get_buscar",{"q":"acme"}],["crear_pedido",{"cliente_id":"1","producto":"Tornillos","cantidad":"5"}]]'
npm run test:unit      # pruebas offline: catálogo (claves en inglés y español), resúmenes y filtros
npm run test:oauth     # simula el flujo OAuth que hacen Claude.ai y ChatGPT
```

Abre http://localhost:8787 para la página del token.

## Sitio real: CMF Chile (en vivo, sin login ni captcha)

`catalog/cmf_chile/mapping.json` expone 8 consultas públicas de www.cmfchile.cl (buscar entidad, ficha, hechos esenciales, 12 mayores accionistas, sanciones, directores, hechos de los últimos 7 días y sanciones cursadas). Sale del reverse engineering en `sites/cmf_chile/`.

```bash
npm run demo:cmf     # conector solo con CMF en http://localhost:8787
npm run test:cmf -- '[["buscar_entidad",{"mercado":"V","entidad":"RVEMI","Estado":"VI","filter":"falabella"}],["ver_mayores_accionistas",{"rut":"90749000","tipoentidad":"RVEMI","mercado":"V"}]]'
```

El mapping puede anotar cada acción con `tool` (nombre), `descripcion`, `parametros` (descripción, requerido, ejemplo) y `filtro` (también en inglés: `description`, `params`, `filter`; agrega el parámetro `filter`, que deja solo las filas de tablas o CSV que contienen ese texto).

## Cómo se conecta cada cliente

| Cliente | Cómo | Auth |
|---|---|---|
| Claude (web/desktop) | Ajustes > Conectores > Agregar conector personalizado, URL `https://<host>/mcp` | OAuth: se abre la pantalla de DADI y el dev pega su token |
| ChatGPT | Ajustes > Conectores > Modo desarrollador > Crear, URL `https://<host>/mcp`, auth OAuth | igual que Claude |
| Claude Code | `claude mcp add dadi https://<host>/mcp --transport http --header "Authorization: Bearer dadi_..."` | Bearer directo |
| Clientes que solo aceptan URL | `https://<host>/mcp/t/<token>` | token en la ruta |

Claude.ai y ChatGPT no dejan poner un header fijo en sus conectores, por eso el servidor trae un OAuth mínimo (descubrimiento, registro dinámico, PKCE): el token DADI del dev pasa a ser el access token. Así es un solo token por usuario para todos los clientes.

## Qué hace con el mapping (sin nada específico del sitio)

- **Acciones** (`actions` del mapping; también lee el formato viejo `acciones`/`pasos`): cada acción trae su `action_id` estable, que va en la descripción de la tool. Una tool por acción. Sus parámetros salen de los pasos HTTP: ids en la ruta, query params y campos del body. Los campos opacos (token, csrf, ViewState) y los que el mapping marca en `depends_on` no se le piden al agente: se resuelven solos con lo que devolvieron las respuestas anteriores (inputs ocultos, links, JSON, cookies).
- **Formularios de escritura** (`unexecuted_forms`, antes `formularios_sin_ejecutar`, que el explorador vio pero no envió): una tool por formulario. Al ejecutarla abre la página del formulario, toma sus campos ocultos y lo envía con lo que pasó el agente.
- **Login**: si el mapping tiene un paso `auth`, el conector inicia sesión solo con las credenciales del usuario para ese sitio, guardadas cifradas (AES-256-GCM). Si la sesión se cae, vuelve a entrar y reintenta.
- **Login manual** (opcional, por sitio): si el mapping trae `login_manual`, la primera acción abre una ventana visible del navegador en la página de login y espera. La persona inicia sesión y resuelve el captcha; el conector no rellena ni hace clic. Cuando detecta el fin del login (`exito`: URL, selector o request 2xx) guarda cookies y headers de autenticación cifrados por usuario y sitio, y las tools siguientes los usan sin navegador. Si la sesión vence intenta la renovación del propio sitio (`renovar`) y, si no alcanza, vuelve a abrir el login y retoma la acción. Las rutas en `rutas_con_captcha` (captcha nuevo en cada consulta) no se llaman. Necesita `DADI_CHROME_PATH` y una pantalla en la máquina del conector, así que sirve corriendo el conector en local, no en un servidor sin pantalla. Ejemplo: `catalog/conservador/mapping.json`; prueba: `npm run test:manual`.
- **Respuesta**: JSON tal cual; HTML resumido a título, tablas, texto visible, links y formularios, para que el agente lo entienda.
- **Anotaciones MCP**: `readOnlyHint` en lecturas y `destructiveHint` en updates/deletes, para que Claude y ChatGPT pidan confirmación antes de escribir.
- `dadi_catalog`: lista portales, acciones, % de uso y si faltan credenciales.

## Seguridad

- Los tokens se guardan solo como SHA-256; el token en claro se muestra una vez. Generar otro con el mismo correo invalida el anterior.
- Las credenciales de los portales se guardan cifradas (`DADI_SECRET` o una llave generada en `data/secret.key`).
- El conector solo hace requests al origen de cada sitio mapeado (no se puede usar para llamar a otros hosts).

## API de la página

- `POST /api/token {email}` → `{token, mcp_url, mcp_url_with_token}`
- `POST /api/credentials {site, user, pass}` con `Authorization: Bearer dadi_...` → guarda las credenciales del portal (cifradas)
- `GET /api/info` → URL del conector y lista de tools
- `GET /api/me`, `GET /health`

## Variables

| Variable | Para qué |
|---|---|
| `PUBLIC_URL` | URL pública (https) con que lo ven Claude/ChatGPT. Obligatoria fuera de localhost. |
| `DADI_CATALOG` | Carpeta con los runs del Mapping (busca `mapping.json` recursivo). Por defecto `./catalog`. |
| `DADI_DATA_DIR` | Dónde guarda usuarios, credenciales y clientes OAuth. Por defecto `./data`. |
| `DADI_SECRET` | Llave para cifrar credenciales y sesiones guardadas. |
| `DADI_CHROME_PATH` | Chrome o Chromium para el login manual (ventana visible). |
| `DADI_SITE_CREDS` | Solo demo: credenciales por host, `{"host:puerto":{"user":"..","pass":".."}}`. |
| `PORT` | Por defecto 8787. |

## Desplegar

Claude.ai y ChatGPT necesitan una URL https pública. Cualquier host de Node o Docker sirve (`Dockerfile` incluido). Para la demo desde un notebook: `cloudflared tunnel --url http://localhost:8787` y `PUBLIC_URL=<la url que entrega>`.

Stack: TypeScript + SDK oficial de MCP (`@modelcontextprotocol/sdk`) + Express. La página es un diseño de Juice usado tal cual, con el JS conectado a la API.
