# Expected-artifact registry (P3-S1, G1-07 hygiene batch)

Purpose: known environment artifacts are registered HERE, on the
expected-values side, so regression accounting does not re-derive the
carve-out interpretation ad hoc at every baseline rebuild (X0
spot-check verdict P3-S1 record obligation).

## Registered artifacts

### ART-1: g106-b9 d9_196_reimport / d9_196_norevival (rows=0 form)
- Signature: `FAIL d9_196_reimport ... rows=0` and the dependent
  `FAIL d9_196_norevival ... orig=REJECTED:0` in test_g106_b9.
- Root cause (adjudicated, B9 follow-up verdict 2026-12-15): the
  sample-profile write limiter (60 writes / 60 s per session,
  backend/main.py allow_write) drops the fixture upload inside a
  rate-limit window; the new job then holds zero staging rows.
- Counting rule (T-14, standing): when this pair appears, FIRST
  confirm whether the job's staging rows actually exist (the suite
  prints UPLOAD-STATUS lines since H-3, and the check detail prints
  rows=). Rows ABSENT -> known artifact: count as artifact, NOT as a
  new FAIL signature, and do not return to the reviewer. Rows PRESENT
  -> NOT this artifact: stop and return to the reviewer.
- Status after H-3 (G1-07 hygiene batch): the fixture upload retries
  with bounded backoff until rows land (upload_until_landed), so the
  pair is expected to stop appearing; the registration stays as the
  counting rule for any residual occurrence.

## Baseline note
X0 closing baseline (main 4ee20e3): totals A 6,472 / B 6,503,
FAIL 11 = 9 adjudicated + ART-1 pair (2). Raw totals are always
recorded unmodified alongside this classification; the raw values
are never rewritten (X0 spot-check verdict §4).
