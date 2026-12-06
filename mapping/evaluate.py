#!/usr/bin/env python3
"""Compares decisions_per_request.json (mapper.py output) with labels.json (ground truth).
Usage: python3 evaluate.py capture_dir/decisions_per_request.json dataset/labels.json
Requests the mapper dropped in the deterministic filter count as 'not critical'."""
import json, sys
pred = {r["index"]: r for r in json.load(open(sys.argv[1]))}
gold_file = json.load(open(sys.argv[2]))
gold = gold_file.get("labels") or gold_file.get("etiquetas")
tp = fp = fn = tn = 0
errors = []
for g in gold:
    p = pred.get(g["index"], {"critical": False, "role": "filtered"})
    if g["critical"] and p["critical"]: tp += 1
    elif not g["critical"] and p["critical"]: fp += 1; errors.append(("FALSE POSITIVE", g, p))
    elif g["critical"] and not p["critical"]: fn += 1; errors.append(("MISSED", g, p))
    else: tn += 1
prec = tp / (tp + fp) if tp + fp else 0
rec = tp / (tp + fn) if tp + fn else 0
print(f"{len(gold)} requests | actually critical {tp+fn} | predicted {tp+fp}")
print(f"precision {prec:.2f}  recall {rec:.2f}  (tp={tp} fp={fp} fn={fn} tn={tn})")
for kind, g, p in errors:
    print(f"- {kind}: #{g['index']} {g['method']} {g['url'][-55:]} | real={g['role']}/{g['business_action']} pred={p['role']}")
