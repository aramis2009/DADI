# Dataset: an operator's workday on a legacy portal

- `operator_workday.har`: the **raw** capture. HAR 1.2 as Chrome DevTools exports it, 131 requests in chronological order. No labels.
- `labels.json`: ground truth per request (`index` = position in `log.entries`): `critical`, `role` (business_write, business_read, auth, navigation, ui_support, noise) and `business_action`. 26 critical: 18 business, 3 auth and 5 page GETs that are needed because they provide the `__VIEWSTATE` of the next POST.
- `task_operator.md`: the person's task and the list of business actions.
- `generate_dataset.py`: regenerates everything (fixed seed). The data is fictitious; the portal UI is in Spanish, like a real Chilean portal.
- `integration_definition.json`: what the mapper produces from this HAR with the baseline (no Jev).

Traps it has on purpose: every POST goes to the same URL and only `__EVENTTARGET` changes; dropdown and timer postbacks that look like writes; the void modal is a POST that voids nothing; "edit" is two POSTs (edit mode and update); export and PDF come as downloads.

Evaluate:
```bash
mkdir cap && cp operator_workday.har cap/network.har
python3 ../mapper.py cap --site intranet.transportes-ejemplo.cl --task-file task_operator.md \
  --actions "$(tail -1 task_operator.md)"
python3 ../evaluate.py cap/decisions_per_request.json labels.json
```
Baseline without Jev (universal rules only): precision 0.68, recall 1.00. The errors are interface POSTs that look like writes: that is what Jev decides.
