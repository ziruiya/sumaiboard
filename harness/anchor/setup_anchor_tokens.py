#!/usr/bin/env python3
"""Generate anchor-store tokens (and the test vendor key) for a
freeze-regression run.

Reconstructed 2026-12-20 from the surviving B8-generation setup code
(/root/build/b8_setup.py, lines 43-84): write/read tokens are
secrets.token_hex(24); the same values are injected into both the app
environment and the anchor-store environment; and an
anchor-tokens.txt (write=/read=/store_url=) is written with mode
0o600. Token values are generated at run time and are NEVER committed
to this repository; this script is the only part that is stored.

With --vendor it also generates the test-only Ed25519 vendor keypair
used by harness/vendor-stub/make_package.py: the private half stays in
the run secrets directory (0o600, outside the repository) and only the
public half is exported for the app (VENDOR_NOTICE_PUBLIC_KEY).

Outputs in --stack-dir:
  anchor-tokens.txt   write=/read=/store_url= lines, mode 0o600
  anchor.env          ANCHOR_WRITE_TOKEN=/ANCHOR_READ_TOKEN=
  vendor-private.b64  base64 raw Ed25519 private key, mode 0o600
  vendor.env          VENDOR_NOTICE_PUBLIC_KEY=<base64 raw public key>
"""
import argparse
import base64
import os
import secrets


def write_file(path, text, mode=0o600):
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, mode)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stack-dir", required=True)
    ap.add_argument("--store-url", required=True)
    ap.add_argument("--vendor", action="store_true",
                    help="also generate the test vendor Ed25519 keypair")
    args = ap.parse_args()
    os.makedirs(args.stack_dir, exist_ok=True)
    wtok = secrets.token_hex(24)
    rtok = secrets.token_hex(24)
    write_file(os.path.join(args.stack_dir, "anchor-tokens.txt"),
               f"write={wtok}\nread={rtok}\nstore_url={args.store_url}\n")
    write_file(os.path.join(args.stack_dir, "anchor.env"),
               f"ANCHOR_WRITE_TOKEN={wtok}\n"
               f"ANCHOR_READ_TOKEN={rtok}\n")
    if args.vendor:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey)
        key = Ed25519PrivateKey.generate()
        raw_priv = key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption())
        raw_pub = key.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw)
        write_file(os.path.join(args.stack_dir, "vendor-private.b64"),
                   base64.b64encode(raw_priv).decode() + "\n")
        write_file(os.path.join(args.stack_dir, "vendor.env"),
                   "VENDOR_NOTICE_PUBLIC_KEY="
                   + base64.b64encode(raw_pub).decode() + "\n")
    print("run secrets written to", args.stack_dir)


if __name__ == "__main__":
    main()
