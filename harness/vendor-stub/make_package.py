#!/usr/bin/env python3
"""Vendor stub: build signed incident-notice packages for the B8 suite
(tests/live/test_g106_b8.py, module C, checks C12-*).

Reconstructed 2026-12-20 from the application's own verification
scheme (backend/domain_g106.py, b8c_import_vendor_notice): a package
is the nine notice fields plus "signature" -- the base64 Ed25519
signature over the canonical JSON of the fields (json.dumps with
ensure_ascii=False, sort_keys=True, separators=(",", ":")). The app
verifies against the public key in its VENDOR_NOTICE_PUBLIC_KEY env.

Modes:
  valid    sign the spec as-is with the vendor test key
  tamper   sign the spec, then alter the body so verification fails
  wrongkey sign the spec with an unrelated key

The vendor test private key is read from the file named by
VENDOR_STUB_KEY_FILE (base64 raw 32 bytes, mode 0o600, generated per
run by harness/anchor/setup_anchor_tokens.py --vendor). No key
material is stored in this repository.

Usage: make_package.py make --mode MODE --spec '<json>'
Stdout: the package as one JSON object.
"""
import argparse
import base64
import json
import os

FIELDS = ("notice_key", "title", "body", "severity", "status",
          "effective_from", "effective_to", "visible_scope",
          "visible_tenants")


def canonical(fields):
    return json.dumps(fields, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def load_key():
    path = os.environ.get("VENDOR_STUB_KEY_FILE", "")
    if not path:
        raise SystemExit("VENDOR_STUB_KEY_FILE is not set")
    with open(path) as fh:
        raw = base64.b64decode(fh.read().strip())
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey)
    return Ed25519PrivateKey.from_private_bytes(raw)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["make"])
    ap.add_argument("--mode", default="valid")
    ap.add_argument("--spec", required=True)
    args = ap.parse_args()
    spec = json.loads(args.spec)
    fields = {name: spec.get(name) for name in FIELDS}
    if args.mode == "wrongkey":
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey)
        key = Ed25519PrivateKey.generate()
    else:
        key = load_key()
    signature = base64.b64encode(key.sign(canonical(fields))).decode()
    package = dict(fields)
    package["signature"] = signature
    if args.mode == "tamper":
        package["body"] = (package.get("body") or "") + " (tampered)"
    print(json.dumps(package, ensure_ascii=False))


if __name__ == "__main__":
    main()
