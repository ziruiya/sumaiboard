#!/usr/bin/env python3
"""Append-only anchor store (G1-06 B8 verification entity, spec 17.2).

A deliberately minimal external storage service with an append-only
interface:

- PUT /objects/<key>   (write token)  create-only; 409 if the key exists.
- GET /objects/<key>   (read|write)   fetch one object.
- GET /objects         (read|write)   list {key, size, sha256}.
- GET /health          (no auth)      liveness only, returns no data.

There is intentionally NO update and NO delete operation: any other
method is answered 405. Credentials are two independent bearer tokens
(write / read) supplied only through this service's own environment;
they are never stored in the business DB or the application env files.
Objects are files under ANCHOR_STORE_DIR (one file per key, plus a
.sha256 sidecar written at creation time).
"""
import hashlib
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STORE_DIR = os.environ.get("ANCHOR_STORE_DIR", "/data")
WRITE_TOKEN = os.environ.get("ANCHOR_STORE_WRITE_TOKEN", "")
READ_TOKEN = os.environ.get("ANCHOR_STORE_READ_TOKEN", "")
PORT = int(os.environ.get("ANCHOR_STORE_PORT", "19531"))
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def _path_for(key):
    if not KEY_RE.match(key) or ".." in key.split("/"):
        return None
    return os.path.join(STORE_DIR, key)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep logs terse
        pass

    def _auth(self):
        hdr = self.headers.get("Authorization", "")
        if hdr == f"Bearer {WRITE_TOKEN}" and WRITE_TOKEN:
            return "write"
        if hdr == f"Bearer {READ_TOKEN}" and READ_TOKEN:
            return "read"
        return None

    def _send(self, code, body=b"", ctype="application/octet-stream"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        if self.path == "/health":
            return self._json(200, {"status": "ok"})
        role = self._auth()
        if role is None:
            return self._json(401, {"error": "unauthorized"})
        if self.path == "/objects":
            items = []
            for root, _dirs, files in os.walk(STORE_DIR):
                for name in files:
                    if name.endswith(".sha256"):
                        continue
                    full = os.path.join(root, name)
                    key = os.path.relpath(full, STORE_DIR)
                    with open(full + ".sha256") as fh:
                        digest = fh.read().strip()
                    items.append({"key": key,
                                  "size": os.path.getsize(full),
                                  "sha256": digest})
            items.sort(key=lambda x: x["key"])
            return self._json(200, {"objects": items})
        if self.path.startswith("/objects/"):
            key = self.path[len("/objects/"):]
            path = _path_for(key)
            if path is None or not os.path.isfile(path):
                return self._json(404, {"error": "not_found"})
            with open(path, "rb") as fh:
                return self._send(200, fh.read())
        return self._json(404, {"error": "not_found"})

    def do_PUT(self):
        role = self._auth()
        if role is None:
            return self._json(401, {"error": "unauthorized"})
        if role != "write":
            return self._json(403, {"error": "write_token_required"})
        if not self.path.startswith("/objects/"):
            return self._json(404, {"error": "not_found"})
        key = self.path[len("/objects/"):]
        path = _path_for(key)
        if path is None:
            return self._json(400, {"error": "bad_key"})
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            return self._json(409, {"error": "already_exists"})
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
        digest = hashlib.sha256(body).hexdigest()
        with open(path + ".sha256", "w") as fh:
            fh.write(digest)
        return self._json(201, {"key": key, "size": len(body),
                                "sha256": digest})

    def do_POST(self):
        return self._json(405, {"error": "method_not_allowed"})

    def do_DELETE(self):
        return self._json(405, {"error": "method_not_allowed"})

    def do_PATCH(self):
        return self._json(405, {"error": "method_not_allowed"})


if __name__ == "__main__":
    os.makedirs(STORE_DIR, exist_ok=True)
    if not WRITE_TOKEN or not READ_TOKEN or WRITE_TOKEN == READ_TOKEN:
        raise SystemExit("anchor store tokens missing or not separated")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
