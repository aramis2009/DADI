# Generalist mapping: from network requests to business actions

The stage between CUA-GUI and Build/Catalog. Input: the HAR of a workday (plus, when there is one, the click log from `capture.js`) and the description of the person's task. Output: `mapping.json` (PoData) with the business actions, their real verb, the HTTP steps of each one, their dependencies and their usage % for prioritizing, plus the team's integration definition v2 and `replay.json` for the runner.

## Quick start: give it the link of a legacy site

```bash
cd mapping
npm install && npm run setup                   # once: Playwright + Chromium
export DADI_USER='user' DADI_PASS='password'   # optional, if the site needs a login (never on the command line)
export OPENROUTER_API_KEY=...                  # optional, turns Jev on; without a key it runs on universal rules only
./dadi map https://legacy-portal.example.cl \
   --task "Clerk who enters orders and looks up customers" \
   --actions "search customer,view customer,create order"   # optional
```

Options: `--max-pages=20`, `--login-url=URL` (when the login is on another page), `--headed` (watch the browser), `--allow-writes` (also submits forms that write; test sites only), `--out=dir`. The old Spanish flags `--tarea`, `--tarea-file` and `--acciones` still work.

What `explore.js` does (generic, it knows nothing about the site):
- With `DADI_USER`/`DADI_PASS`, it finds the form with a password field and logs in.
- It walks the site's links breadth-first, up to `--max-pages`. It never opens logout, delete, remove or void links, and never downloads files.
- On each page it lists the forms. It submits with test data only the safe ones (GET or search). The ones that write (create, save, etc.) stay in `forms.json` as detected actions, not submitted.
- It records `network.har` and `actions.jsonl` (which page or form it was exploring at each moment) and hands them to `mapper.py`.

Results in `runs/<site>_<time>/`:
- **`integration_definition.json`**: the final output, in the v2 format of the team's base (`research-code-daniel/docs/03-integration-definition.md`). Each critical business action is an `operation` whose id is the action's `action_id`; `effect` comes from the verb Jev decides (create/update/delete = `write`, read = `read`); write forms detected and not submitted also become `write` operations. It is checked at the end with the team's real validator (`validator/`, a copy of `definition.mjs` and `validation.mjs`).
- `replay.json`: the HTTP steps of each operation (method, URL, body, dependencies), keyed by `action_id`, for the runner.
- `mapping.json` (PoData), `report.md`, `forms.json`, `network.har`, `decisions_per_request.json`.

Why `transport: cli` (`dadi-run`) and not `http`: the host's http transport sends the input as JSON, sends no query string on GET, handles no session cookies, urlencoded forms or ViewState, and requires https. A legacy portal needs all of that. Each operation calls `dadi-run run --site <id> --op <action_id>` with the input on stdin; the credential arrives in `DADI_<SITE>_SECRET` as `user:password`.

To map real writes (create, edit, void) on a real site, a person or the CUA agent should do the work with `capture.js` (it records the same things while someone operates), because the automatic explorer must not write to real systems.

## action_id: one stable id per action

Every mapped action gets an `action_id`, so the API catalog and the MCP catalog can be built from the same ids. The same id is:
- `actions[<name>].action_id` (and `unexecuted_forms[].action_id`) in `mapping.json`,
- the key of `operations` (and `operations[<id>].action_id`) in `replay.json`,
- the operation id in `integration_definition.json`, and what `dadi-run run --op` takes.

Format: `<site>__<verb>_<resource>`, snake_case ASCII, at most 64 characters (the MCP tool-name limit).

| Part | Rule | Examples |
|---|---|---|
| `site` | The site's registrable name without the TLD; IPs and localhost keep the port | `bcentral.cl` -> `bcentral`, `www.sii.gob.cl` -> `sii`, `intranet.transportes-ejemplo.cl` -> `transportes_ejemplo`, `127.0.0.1:8771` -> `127_0_0_1_8771` |
| `verb` | `read`, `create`, `update`, `delete`, `auth`, or `write` (a form seen but never submitted) | |
| `resource` | Path of the step that carries the action's effect (the last write step, else the last business read), without value segments (`{id}`), extensions, `api`, `rest` or `v1`; plus what was triggered on that URL, because several actions often share it: the button, or the `__EVENTTARGET` / `javax.faces.source` control (WebForms, JSF), or a dispatch parameter such as `?accion=emitir` | `/SGT/Guias/DetalleGuia.aspx` + `ctl00$cph$btnCambiarEstado` -> `sgt_guias_detalleguia_cambiarestado` |

Examples from the WebForms test portal: `127_0_0_1_8771__create_sgt_guias_nuevaguia_guardar`, `127_0_0_1_8771__update_sgt_guias_detalleguia_cambiarestado`, `127_0_0_1_8771__delete_sgt_guias_detalleguia_confirmaranulacion`, `127_0_0_1_8771__read_sgt_reportes_guiapdf`.

Properties:
- Deterministic: it depends only on the requests, never on the action's human name or on Jev's answers, so re-mapping the same site (the 48 h maintenance loop) gives the same ids.
- Unique within a site: if two actions end on the very same request, the second one gets `_2` (in order of appearance). If the id does not fit in 64 characters, the leading path segments are dropped and a 4-hex hash of the full id is appended.
- The words in `resource` come from the site's own URLs and controls, so they are in the site's language. The human, English name of the action is the key in `mapping.json` and `action` in `replay.json`.
- The code is `action_id()` in `universal.py`.

## dadi-run: run the mapped operations (Build stage)

`dadi-run` replays over HTTP what the Mapping left in `replay.json`, the way the browser would, and returns JSON. It is the `command` of the integration definition's `cli` transport.

```bash
./dadi-run install runs/<site>_<time>            # puts replay.json in sites/<id>/
export DADI_PORTAL_SECRET='user:password'        # the exact name is in credentialEnv
echo '{"estado":"Emitida"}' | ./dadi-run run --site <id> --op <action_id>   # or the action's name: --op "search guide"
./dadi-run list                                  # operations (action_id, name, inputs) of each site
./dadi-run verify --site <id> [--allow-writes]   # replays each operation with the recorded values and looks for the change
ln -s "$PWD/dadi-run" /usr/local/bin/dadi-run    # so Harness finds it on the PATH
```

Output: `{"ok", "action_id", "action", "via": "http"|"browser", "errors", "result", "steps", "ms"}`, where `result` is a summary of the last response (title, messages, tables, form fields, links, JSON, or the downloaded file).

What it resolves on its own, with universal rules: login and cookies (and it logs in again if the session expires), fresh page state before each POST (`__VIEWSTATE`, `__EVENTVALIDATION`, `javax.faces.ViewState`, csrf, with no fixed names), ids and tokens that come from earlier responses, anti-cache timestamps, and dropdowns by their visible text ("Metropolitana" -> the option's value). If the HTTP replay fails, it repeats the operation in a real browser filling the same fields (`DADI_FORCE_BROWSER=1` forces it); a field or button that is not on the page makes it fail before submitting anything. It does not fall back to the browser when an input is unknown or when a write step was already accepted (even if the page after it failed), so a write is never sent twice. The browser only types the credentials if the login page is still on the mapped site, and rejects invalid HTTPS certificates unless `DADI_INSECURE_TLS=1`. `replay.json` files installed with the old Spanish keys (`operaciones`, `pasos`, `formulario`, `campos`...) are read as-is. `verify --allow-writes` runs create before update and delete, and feeds the id the create just produced (from the result URL or JSON) to the update and delete, so it never touches recorded records.

Each field of each step is classified in `replay.json`: `parameter` (the person types it; it goes into the inputSchema named after its visible label and, for a fixed dropdown, with an `enum`), `page_state`, `dependency`, `session`, `button`, `constant`, `timestamp`, `secret`, `user`, `file` or `external`. With two passes using different inputs (`capture.js --repeat=2`) the variation between passes confirms what is a parameter. Input names come from the site's visible labels, so they are in the site's language (`rut_cliente`, `region_destino`).

Live test portal, ASP.NET WebForms style with a signed ViewState and real EventValidation: `python3 examples/portals/webforms.py` (user `operador`, password `sgt2026`), with the operator's flow in `examples/flows/webforms.js`.

Passwords never stay in the artifacts: `capture.js` and `explore.js` replace them (and mark the username) in the HAR and in the action log, field values are never logged as labels, and the mapper masks them by field name or by value.

## Principle: nothing site-specific in the code

The code only has rules that hold for any site and stack. Everything that depends on the site is decided by OpenRouter's **Decisions API (Jev)**.

| Step | Who decides | What it does |
|---|---|---|
| 1. Universal rules | code | Drops static files (by extension or MIME), known telemetry and trackers, OPTIONS, third parties, failed requests and polling (the same request repeated at regular intervals). |
| 2. Compact description | code | Per request: method, URL with generic ids, body with opaque tokens cut, summarized response (JSON, visible text of the HTML/XML), previous and next request, the click that triggered it. |
| 3. Decision | **Jev** | Per request, 4 typed questions: `role` (choice), `critical` (noul), the real `verb` (create/read/update/delete/auth/none, whatever the HTTP method) and `business_action` (choice among the task's actions). |
| 4. Dependencies | code | If a critical request uses a value that came from another response (token, id, ViewState, hidden input, Set-Cookie, Location), that other one becomes critical too. |
| 5. Catalog | code | Groups consecutive critical steps by action, computes `usage_pct` (times it appears / total) to prioritize tools, and gives each action its `action_id`. |

The state sent to Jev has these keys: `person_task`, `request` (`method`, `url`, `query`, `relevant_headers`, `body`), `response` (`status`, `summary`), `triggering_ui_action`, `prev_request`, `next_request`. `dataset2/example_jev_call.json` shows one full call.

This way a POST to the same URL in ASP.NET WebForms, JSF or PHP is told apart by what it really does, without per-framework rules.

## Usage

```bash
# capture (or use a HAR exported from DevTools)
node capture.js https://portal.example.cl capture/

export OPENROUTER_API_KEY=...          # without a key it runs the baseline (HTTP rules only)
python3 mapper.py capture/ --task-file task.md --actions "action 1,action 2,..."
python3 mapper.py capture/ ... --dump-jev jev.jsonl   # see exactly what is sent to Jev
python3 evaluate.py capture/decisions_per_request.json labels.json
```

## Test datasets (two different stacks, same pipeline unchanged)

| Dataset | Stack | Requests | Actually critical | Baseline without Jev |
|---|---|---|---|---|
| `dataset/` dispatch-guide operator | ASP.NET WebForms | 131 | 26 | precision 0.68, recall 1.00 |
| `dataset2/` medical center admissions | JSF/PrimeFaces + classic PHP + REST | 79 | 22 | precision 0.55, recall 1.00 |

The baseline finds everything critical (thanks to the dependency closure), but it confuses interface POSTs (dropdowns, autocomplete, opening modals, selecting a row, polling with ViewState) with business writes. That is exactly what Jev has to solve. With English action names on a Spanish site the baseline also cannot name the operations (it falls back to verb + path); Jev matches them across languages.

Pending: run with a real `OPENROUTER_API_KEY` and compare against the baseline. The call format follows OpenRouter's docs and was tested against a simulator of the contract.

## Files
- `dadi`: CLI `./dadi map <url>` (explore + map).
- `explore.js`: safe automatic explorer.
- `capture.js`: Playwright; records the HAR + the click/submit/intent log while a person (or a flow script) works.
- `instrument.js`: script injected in each page to log clicks, submits and intents.
- `scrub.js`: removes the login credentials from the HAR and the action logs.
- `mapper.py`: the pipeline (standard library only).
- `universal.py`: universal rules shared by the mapper and dadi-run (noise and ids ported from har2sdk, MIT, see NOTICE; `action_id`).
- `to_definition.py`: mapping.json -> integration definition v2 + replay.json.
- `dadi-run`, `dadi_run.py`, `browser_replay.js`: the runner and its fallback browser.
- `validator/`: the team's validator (definition.mjs, validation.mjs) with a stub of `workers/validation.mjs` per docs/03.
- `evaluate.py`: precision and recall against labels.
- `examples/`: toy portals and flows. `portal_php.py` (login demo/demo, lists, search, write forms, delete links) is for trying `./dadi map http://127.0.0.1:8770/` without internet; `portal_legacy.py` is a single page over a JSON API; `portals/webforms.py` is the live WebForms portal.
