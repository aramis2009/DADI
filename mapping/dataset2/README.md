# Dataset 2: an admissions workday at a medical center (another stack)

- `admissions_workday.har`: the raw capture, HAR 1.2 (79 requests). Scheduling in JSF/PrimeFaces (AJAX POSTs with `javax.faces.ViewState` to the same `.xhtml`), a cashier in classic PHP (`boleta.php?accion=...`, csrf in a hidden input) and REST JSON to validate health insurance.
- `labels.json`: ground truth (22 critical), kept apart.
- `task_admissions.md`: the job and the business actions.
- `example_jev_call.json`: the exact body the mapper sends to Jev for an ambiguous request (selecting a row of available slots, which books nothing).
- `generate_dataset2.py`: regenerates everything. Fictitious data; the portal UI is in Spanish.
- `integration_definition.json`: what the mapper produces from this HAR with the baseline (no Jev).

Traps: autocomplete, dropdowns, paging, row selection and dialogs are AJAX POSTs just like the writes; a `p:poll` every 15 s; Hotjar and Sentry analytics.

Evaluate: the same as `dataset/`, with `admissions_workday.har`, `task_admissions.md` and `--site sistemas.centromedico-ejemplo.cl`. Baseline: precision 0.55, recall 1.00.
