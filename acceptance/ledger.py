#!/usr/bin/env python3
"""G1-07 acceptance ledger tool (C-07-6 recommended form).

Append-only JSONL ledger with a sha256 hash chain. This tool lives under
acceptance/ on the candidate branch only; it is NOT product code.

Each record is one JSON line:
  {seq, ts, run_id, kind, payload, prev_sha256, sha256}
where sha256 = sha256(prev_sha256 + canonical_json(record_without_sha256)).
The chain makes silent rewriting of earlier records detectable.

Usage:
  ledger.py --file LEDGER.jsonl append --kind KIND [--run-id ID] --payload JSON
  ledger.py --file LEDGER.jsonl verify
  ledger.py --file LEDGER.jsonl list [--kind KIND]
"""
import argparse, hashlib, json, sys
from datetime import datetime, timezone, timedelta

JST = timezone(timedelta(hours=9))
GENESIS = "0" * 64

def now_jst():
    return datetime.now(JST).isoformat(timespec="seconds")

def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def read_records(path):
    recs = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    recs.append(json.loads(line))
    except FileNotFoundError:
        pass
    return recs

def record_hash(rec):
    body = {k: v for k, v in rec.items() if k != "sha256"}
    return hashlib.sha256((rec["prev_sha256"] + canonical(body)).encode("utf-8")).hexdigest()

def append(path, kind, payload, run_id=None):
    recs = read_records(path)
    prev = recs[-1]["sha256"] if recs else GENESIS
    rec = {
        "seq": len(recs) + 1,
        "ts": now_jst(),
        "run_id": run_id,
        "kind": kind,
        "payload": payload,
        "prev_sha256": prev,
    }
    rec["sha256"] = record_hash(rec)
    with open(path, "a", encoding="utf-8") as f:
        f.write(canonical(rec) + "\n")
    return rec

def verify(path):
    recs = read_records(path)
    prev = GENESIS
    for i, rec in enumerate(recs, 1):
        if rec.get("seq") != i:
            return False, f"seq mismatch at line {i}"
        if rec.get("prev_sha256") != prev:
            return False, f"prev_sha256 mismatch at line {i}"
        if record_hash(rec) != rec.get("sha256"):
            return False, f"sha256 mismatch at line {i}"
        prev = rec["sha256"]
    return True, f"OK records={len(recs)} head={prev}"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("append")
    a.add_argument("--kind", required=True)
    a.add_argument("--run-id")
    a.add_argument("--payload", required=True, help="JSON string")
    sub.add_parser("verify")
    l = sub.add_parser("list")
    l.add_argument("--kind")
    args = ap.parse_args()
    if args.cmd == "append":
        rec = append(args.file, args.kind, json.loads(args.payload), args.run_id)
        print(json.dumps(rec, ensure_ascii=False))
    elif args.cmd == "verify":
        ok, msg = verify(args.file)
        print(("PASS " if ok else "FAIL ") + msg)
        sys.exit(0 if ok else 1)
    elif args.cmd == "list":
        for rec in read_records(args.file):
            if args.kind and rec["kind"] != args.kind:
                continue
            print(json.dumps(rec, ensure_ascii=False))

if __name__ == "__main__":
    main()
