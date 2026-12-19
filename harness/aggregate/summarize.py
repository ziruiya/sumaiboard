#!/usr/bin/env python3
"""Dual-method aggregation for a freeze-regression run.

Method A: totals from the runner-produced summary.tsv.
Method B: independent recount of the raw per-suite logs
(^PASS / ^FAIL lines, the FIX-S generation's definitions).

The run is adopted only if A == B exactly, per suite and in total
(the long-standing evidence rule). Also writes signatures.txt with
every FAIL line of the run for baseline signature comparison.

Usage: summarize.py EVIDENCE_DIR
  EVIDENCE_DIR/summary.tsv   runner output (suite<TAB>pass<TAB>fail<TAB>exit)
  EVIDENCE_DIR/logs/<suite>.log
Outputs: totals.txt, signatures.txt; exit 0 iff A == B.
"""
import os
import sys

EVID = sys.argv[1]
summary_path = os.path.join(EVID, "summary.tsv")
logs_dir = os.path.join(EVID, "logs")

rows_a = {}
with open(summary_path) as fh:
    for line in fh:
        parts = line.rstrip("\n").split("\t")
        if len(parts) >= 3 and parts[0]:
            rows_a[parts[0]] = (int(parts[1]), int(parts[2]))

rows_b = {}
fail_lines = []
for name in sorted(os.listdir(logs_dir)):
    if not name.endswith(".log"):
        continue
    suite = name[:-4]
    p = f = 0
    with open(os.path.join(logs_dir, name), errors="replace") as fh:
        for line in fh:
            if line.startswith("PASS "):
                p += 1
            elif line.startswith("FAIL "):
                f += 1
                fail_lines.append(f"{suite}\t{line.rstrip()}")
    rows_b[suite] = (p, f)

lines = []
ok = True
tot_a = [0, 0]
tot_b = [0, 0]
for suite in sorted(set(rows_a) | set(rows_b)):
    a = rows_a.get(suite)
    b = rows_b.get(suite)
    if a is None or b is None or a != b:
        ok = False
    if a:
        tot_a[0] += a[0]
        tot_a[1] += a[1]
    if b:
        tot_b[0] += b[0]
        tot_b[1] += b[1]
    lines.append(f"{suite}\tA={a}\tB={b}")
lines.append(f"TOTAL A: {tot_a[0]} PASS / {tot_a[1]} FAIL")
lines.append(f"TOTAL B: {tot_b[0]} PASS / {tot_b[1]} FAIL")
lines.append("DUAL-COUNT: " + ("MATCH" if ok and tot_a == tot_b
                               else "MISMATCH"))
with open(os.path.join(EVID, "totals.txt"), "w") as fh:
    fh.write("\n".join(lines) + "\n")
with open(os.path.join(EVID, "signatures.txt"), "w") as fh:
    fh.write("\n".join(fail_lines) + ("\n" if fail_lines else ""))
print("\n".join(lines))
sys.exit(0 if ok and tot_a == tot_b else 1)
