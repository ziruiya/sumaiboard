#!/usr/bin/env python3
"""SumaiBoard offsite backup encryption (spec 7.2).

PBKDF2-HMAC-SHA256 (480k iterations, random 16B salt) derives a Fernet key.
The plaintext payload is: 8-byte big-endian manifest length + manifest bytes +
archive bytes. The payload is split into 4 MiB chunks; every chunk's Fernet
plaintext internally binds backup_id, archive name, chunk index and total
chunk count, so chunks cannot be mixed across generations, replaced or
reordered. Memory use is bounded (<64 MiB) regardless of archive size:
encryption streams chunk by chunk and decryption (M-03-R1) authenticates
and writes chunk by chunk to temp files, atomically publishing the result
only after every chunk, the total length and the exact EOF are verified.
The manifest is streamed too (GPT round-5, M-03-R1a): on encryption it is
fed from its file in bounded reads, and on decryption its bytes are
written straight to the manifest temp file as they are authenticated -
the manifest is never accumulated in memory, so a maximum-size manifest
(16 MiB) no longer pushes peak RSS over the frozen 64 MiB cap.
"""
import argparse
import base64
import hashlib
import json
import os
import struct
import sys
import tempfile

from cryptography.fernet import Fernet, InvalidToken

CHUNK = 4 * 1024 * 1024
ITERATIONS = 480_000
# Input bounds (M-03-R1a): every externally supplied byte stream is read
# with an explicit cap - the manifest on the encrypt side, the header line
# on the decrypt side - and decrypt outputs go to exclusive random temp
# files so concurrent runs can never overwrite each other.
MAX_MANIFEST = 16 * 1024 * 1024
MAX_HEADER = 64 * 1024


def _tame_allocator() -> None:
    """Keep peak RSS at the true working set (round-5 M-03-R1a).

    glibc raises its mmap threshold dynamically (up to 32 MiB), so the
    per-chunk multi-MiB blocks (chunk plaintext, Fernet token) end up
    served from the heap arena and are not returned to the OS when
    freed - RSS ratchets upward chunk after chunk even though live
    memory stays flat (measured: 69.5 MiB peak without this, 61.8 MiB
    with it, at maximum manifest + archive input). Pinning the mmap
    threshold to 256 KiB makes every large block mmap-backed and
    immediately releasable. Best-effort: a no-op without glibc.
    """
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").mallopt(-3, 256 * 1024)  # M_MMAP_THRESHOLD
    except Exception:
        pass


def derive_key(passphrase: bytes, salt: bytes) -> bytes:
    key = hashlib.pbkdf2_hmac("sha256", passphrase, salt, ITERATIONS, dklen=32)
    return base64.urlsafe_b64encode(key)


def read_passphrase(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read().strip()


def encrypt(archive_path: str, manifest_path: str, out_path: str,
            passphrase_file: str, backup_id: str) -> None:
    _tame_allocator()
    passphrase = read_passphrase(passphrase_file)
    salt = os.urandom(16)
    fernet = Fernet(derive_key(passphrase, salt))
    # Bounded manifest (M-03-R1a + round-5 M-03-R1a memory): refuse
    # oversize manifests by size; the manifest is then fed into the
    # payload via readinto (see below) - never held in memory in full.
    manifest_size = os.path.getsize(manifest_path)
    if manifest_size > MAX_MANIFEST:
        raise SystemExit(f"manifest exceeds {MAX_MANIFEST} bytes - refusing to encrypt")
    archive_name = os.path.basename(archive_path)
    payload_size = 8 + manifest_size + os.path.getsize(archive_path)
    total_chunks = max(1, (payload_size + CHUNK - 1) // CHUNK)
    header = {
        "format": "sumaiboard-backup-crypto-v1",
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": ITERATIONS,
        "salt_b64": base64.b64encode(salt).decode("ascii"),
        "chunk_size": CHUNK,
        "chunks": total_chunks,
        "backup_id": backup_id,
        "archive": archive_name,
    }
    with open(manifest_path, "rb") as mfh, open(archive_path, "rb") as archive, \
            open(out_path, "wb") as out:
        out.write(json.dumps(header).encode("utf-8") + b"\n")
        # Zero-copy payload assembly (round-5 M-03-R1a memory): each
        # chunk's plaintext buffer is allocated at its final size, the
        # binding header is written into its head, and the payload bytes
        # are readinto() the rest of the buffer straight from the
        # manifest/archive files - the payload is never copied through
        # intermediate buffers. (This cryptography build's Fernet.encrypt
        # accepts bytes only, so one bytes() copy of the assembled chunk
        # remains; it is the minimum the format allows.)
        reader = _PayloadReader(struct.pack(">Q", manifest_size), [mfh, archive])
        for index in range(total_chunks):
            size = min(CHUNK, payload_size - index * CHUNK)
            binding = json.dumps({
                "backup_id": backup_id, "archive": archive_name,
                "index": index, "total": total_chunks,
            }).encode("utf-8")
            start = len(binding) + 1
            plain = bytearray(start + size)
            plain[:len(binding)] = binding
            plain[len(binding)] = 0x0A  # b"\n"
            if reader.readinto(memoryview(plain)[start:]) != size:
                raise SystemExit("payload shorter than declared input sizes")
            token = fernet.encrypt(bytes(plain))
            out.write(struct.pack(">Q", len(token)))
            out.write(token)


class _PayloadReader:
    """Sequential readinto over the payload: 8-byte manifest-length
    prefix, then the manifest file, then the archive file."""

    def __init__(self, prefix: bytes, files):
        self._prefix = memoryview(prefix)
        self._files = list(files)

    def readinto(self, view) -> int:
        n = 0
        while n < len(view):
            if len(self._prefix):
                take = min(len(self._prefix), len(view) - n)
                view[n:n + take] = self._prefix[:take]
                self._prefix = self._prefix[take:]
                n += take
                continue
            if not self._files:
                break
            got = self._files[0].readinto(view[n:])
            if got:
                n += got
            else:
                self._files.pop(0)
        return n


def decrypt(enc_path: str, out_archive: str, out_manifest: str,
            passphrase_file: str, expect_backup_id: str = "") -> dict:
    """Streaming decrypt (M-03-R1).

    Authenticates and writes chunk by chunk. Peak memory is bounded by
    one chunk plus small fixed buffers: neither the archive nor the
    manifest is ever accumulated in memory - manifest bytes are written
    straight to the manifest temp file as they are authenticated
    (round-5 M-03-R1a; previously the size-capped manifest was buffered
    whole, which pushed a maximum-size manifest over the 64 MiB cap).
    Token length, manifest length and chunk count are validated before
    data is trusted. Results are written to temp files in the
    destination directory and atomically renamed only after every chunk,
    the total payload length and the exact end-of-file position verify;
    any failure removes the temp outputs.
    """
    MAX_TOKEN = CHUNK * 2
    MAX_CHUNKS = 100000
    _tame_allocator()
    passphrase = read_passphrase(passphrase_file)
    out_dir = os.path.dirname(os.path.abspath(out_archive)) or "."
    # Exclusive random temp files (M-03-R1a): mkstemp creates with
    # O_EXCL, so two decrypts targeting the same outputs never share a
    # temp path.
    fd_a, tmp_archive = tempfile.mkstemp(dir=out_dir, prefix=".dec-archive-", suffix=".tmp")
    os.close(fd_a)
    fd_m, tmp_manifest = tempfile.mkstemp(dir=out_dir, prefix=".dec-manifest-", suffix=".tmp")
    os.close(fd_m)
    try:
        with open(enc_path, "rb") as fh:
            # Bounded header read (M-03-R1a): the header is a single
            # newline-terminated JSON line; anything longer is refused.
            raw_header = fh.readline(MAX_HEADER + 1)
            if len(raw_header) > MAX_HEADER or not raw_header.endswith(b"\n"):
                raise SystemExit("crypto header line missing or exceeds length limit")
            header = json.loads(raw_header.decode("utf-8"))
            if header.get("format") != "sumaiboard-backup-crypto-v1":
                raise SystemExit("unknown backup crypto format")
            if int(header.get("chunk_size", 0)) != CHUNK:
                raise SystemExit("unexpected chunk_size in header")
            total = int(header["chunks"])
            if total < 1 or total > MAX_CHUNKS:
                raise SystemExit("chunk count out of bounds")
            fernet = Fernet(derive_key(passphrase, base64.b64decode(header["salt_b64"])))
            if expect_backup_id and header["backup_id"] != expect_backup_id:
                raise SystemExit("backup_id mismatch in header")
            manifest_len = None
            manifest_written = 0
            prefix_buf = bytearray()
            archive_bytes = 0
            with open(tmp_archive, "wb") as archive_out, \
                    open(tmp_manifest, "wb") as manifest_out:
                for index in range(total):
                    raw_len = fh.read(8)
                    if len(raw_len) != 8:
                        raise SystemExit(f"truncated chunk header at {index}")
                    (token_len,) = struct.unpack(">Q", raw_len)
                    if token_len < 1 or token_len > MAX_TOKEN:
                        raise SystemExit(f"chunk {index} token length out of bounds")
                    token = fh.read(token_len)
                    if len(token) != token_len:
                        raise SystemExit(f"truncated chunk at {index}")
                    try:
                        plain = fernet.decrypt(token)
                    except InvalidToken:
                        raise SystemExit(f"chunk {index} authentication failed")
                    nl = plain.find(b"\n")
                    if nl < 0:
                        raise SystemExit(f"chunk {index} binding separator missing")
                    binding = json.loads(plain[:nl].decode("utf-8"))
                    if (binding["backup_id"] != header["backup_id"]
                            or binding["archive"] != header["archive"]
                            or binding["index"] != index or binding["total"] != total):
                        raise SystemExit(f"chunk {index} binding mismatch")
                    # memoryview: the payload slice is written to disk
                    # without copying the chunk a second time.
                    view = memoryview(plain)[nl + 1:]
                    if manifest_len is None:
                        need = 8 - len(prefix_buf)
                        head = view[:need]
                        prefix_buf += head.tobytes()
                        view = view[len(head):]
                        if len(prefix_buf) < 8:
                            continue
                        (manifest_len,) = struct.unpack(">Q", bytes(prefix_buf))
                        if manifest_len < 0 or manifest_len > MAX_MANIFEST:
                            raise SystemExit("manifest length out of bounds")
                        prefix_buf = bytearray()
                    if manifest_written < manifest_len:
                        take = min(manifest_len - manifest_written, len(view))
                        if take:
                            manifest_out.write(view[:take])
                            manifest_written += take
                            view = view[take:]
                    if len(view):
                        archive_out.write(view)
                        archive_bytes += len(view)
                if fh.read(1):
                    raise SystemExit("trailing data after final chunk")
            if manifest_len is None or manifest_written != manifest_len:
                raise SystemExit("payload shorter than declared manifest")
            if archive_bytes <= 0:
                raise SystemExit("empty archive payload")
        os.replace(tmp_manifest, out_manifest)
        os.replace(tmp_archive, out_archive)
    except BaseException:
        for p in (tmp_archive, tmp_manifest):
            try:
                os.unlink(p)
            except OSError:
                pass
        raise
    return header


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    enc = sub.add_parser("encrypt")
    enc.add_argument("--archive", required=True)
    enc.add_argument("--manifest", required=True)
    enc.add_argument("--out", required=True)
    enc.add_argument("--passphrase-file", required=True)
    enc.add_argument("--backup-id", required=True)
    dec = sub.add_parser("decrypt")
    dec.add_argument("--in", dest="inp", required=True)
    dec.add_argument("--out-archive", required=True)
    dec.add_argument("--out-manifest", required=True)
    dec.add_argument("--passphrase-file", required=True)
    dec.add_argument("--backup-id", default="")
    args = parser.parse_args()
    if args.cmd == "encrypt":
        encrypt(args.archive, args.manifest, args.out, args.passphrase_file, args.backup_id)
    else:
        header = decrypt(args.inp, args.out_archive, args.out_manifest,
                         args.passphrase_file, args.backup_id)
        print(json.dumps({"backup_id": header["backup_id"], "archive": header["archive"],
                          "chunks": header["chunks"]}))


if __name__ == "__main__":
    main()
