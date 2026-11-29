#!/bin/bash
# SumaiBoard offsite privileged publish (spec 7.2, R30-R2).
# Runs ONLY as the hatch-side privileged identity on Muse VM. The push
# account (sbbackup) can write the staging tree only; this script verifies
# EVERY encrypted chunk (full decrypt with the escrow passphrase, which
# checks each chunk's Fernet authentication and its backup_id/archive/
# index/total binding), cross-checks the internal manifest against the
# crypto header, then publishes the generation into the hatch-owned
# archive tree and makes it read-only. sbbackup can neither modify nor
# delete published generations (no write permission on the archive tree).
#
# Rework (GPT round-4, M-03-PUBLISH-R1): the file that is verified is the
# file that is published. The staging file is first COPIED into a
# privileged-only intake directory inside the archive tree (sbbackup has
# no write access there); the copy is fully verified, hashed, and then
# atomically renamed (same filesystem) to the destination - so a swap
# of the staging file between verification and publication cannot change
# what gets published (no verify-then-move TOCTOU). Ownership and
# permissions must be set successfully AND read back (owner root:root,
# mode 444, sha256 equal to the verified copy); any failure is a failed
# publish: the staging file is kept for a later retry, and nothing is
# recorded as published.
#
# Rework (GPT round-5, M-03-PUBLISH-R1a): finalisation ORDER. Ownership,
# permissions, stat and hash readback ALL complete on the intake copy
# BEFORE the generation becomes visible in the archive; the atomic
# rename into the archive is the very last step. An interruption at any
# earlier point therefore leaves nothing in the archive - important
# because the pull side builds its published-confirmation purely from
# archive filenames, so a non-finalised file in the archive would be
# misreported as published.
set -euo pipefail
STAGING="${SB_STAGING:-/home/sbbackup/staging}"
ARCHIVE="${SB_ARCHIVE:-/home/hatch/workspace/backups/sumaiboard-offsite}"
ESCROW_PASS="${SB_ESCROW_PASS:-/home/hatch/workspace/tools/secrets-sumaiboard/backup-passphrase}"
CRYPTO="${SB_CRYPTO:-/home/hatch/workspace/tools/sumaiboard-backup_crypto.py}"
PYTHON="${SB_PYTHON:-/home/hatch/workspace/tools/sb-venv/bin/python}"
LOG="$ARCHIVE/publish.log"
mkdir -p "$ARCHIVE"
INTAKE_ROOT="$ARCHIVE/.intake"
mkdir -p "$INTAKE_ROOT"
published=0
for dep_dir in "$STAGING"/*/; do
  [ -d "$dep_dir" ] || continue
  for enc in "$dep_dir"*.tar.enc; do
    [ -f "$enc" ] || continue
    tmp=$(mktemp -d)
    intake=$(mktemp -d "$INTAKE_ROOT/gen-XXXXXX")
    trap 'rm -rf "$tmp" "$intake"' EXIT
    # Copy FIRST into the privileged-only intake dir; every verification
    # step below acts on this copy, which sbbackup cannot modify.
    cp "$enc" "$intake/verified.tar.enc"
    # Full verification: decrypt() authenticates every chunk and its binding.
    hdr=$("$PYTHON" "$CRYPTO" decrypt --in "$intake/verified.tar.enc" --out-archive "$tmp/archive.tar" \
            --out-manifest "$tmp/manifest.json" --passphrase-file "$ESCROW_PASS")
    bid=$("$PYTHON" -c "import json,sys; print(json.loads(sys.argv[1])['backup_id'])" "$hdr")
    read dep_id m_bak_id < <("$PYTHON" -c "import json; m=json.load(open('$tmp/manifest.json')); print(m['deployment_id'], m['backup_id'])")
    if [ "$bid" != "$m_bak_id" ]; then
      echo "$(date -Is) REJECT $enc header backup_id $bid != manifest $m_bak_id" >> "$LOG"
      echo "REJECTED (backup_id mismatch): $enc" >&2
      rm -rf "$tmp" "$intake"; trap - EXIT
      continue
    fi
    dest_dir="$ARCHIVE/$dep_id"
    mkdir -p "$dest_dir"
    dest="$dest_dir/$bid.tar.enc"
    if [ -e "$dest" ]; then
      echo "$(date -Is) SKIP already-published $dest" >> "$LOG"
      rm -f "$enc"
      rm -rf "$tmp" "$intake"; trap - EXIT
      continue
    fi
    verified_sha=$(sha256sum "$intake/verified.tar.enc" | cut -d' ' -f1)
    # Finalisation ENTIRELY inside the intake (M-03-PUBLISH-R1a):
    # ownership, permissions, stat and hash readback must all succeed on
    # the intake copy before anything appears in the archive. On failure
    # the intake copy is discarded with the temp dirs, the staging file
    # is kept for a later retry, and the archive is never touched.
    PUBLISH_OK=1
    chown root:root "$intake/verified.tar.enc" 2>/dev/null || PUBLISH_OK=0
    if [ "$PUBLISH_OK" = "1" ]; then chmod 444 "$intake/verified.tar.enc" || PUBLISH_OK=0; fi
    if [ "$PUBLISH_OK" = "1" ]; then
      [ "$(stat -c '%U:%G' "$intake/verified.tar.enc" 2>/dev/null)" = "root:root" ] || PUBLISH_OK=0
    fi
    if [ "$PUBLISH_OK" = "1" ]; then
      [ "$(stat -c '%a' "$intake/verified.tar.enc" 2>/dev/null)" = "444" ] || PUBLISH_OK=0
    fi
    if [ "$PUBLISH_OK" = "1" ]; then
      [ "$(sha256sum "$intake/verified.tar.enc" | cut -d' ' -f1)" = "$verified_sha" ] || PUBLISH_OK=0
    fi
    if [ "$PUBLISH_OK" != "1" ]; then
      echo "$(date -Is) REJECT $enc publish finalisation failed inside intake (ownership/permission/hash readback) - staging file kept for retry (M-03-PUBLISH-R1a)" >> "$LOG"
      echo "PUBLISH FAILED (finalisation/readback in intake): $enc" >&2
      rm -rf "$tmp" "$intake"; trap - EXIT
      continue
    fi
    # Atomic publish LAST (intake and archive share a filesystem): the
    # rename lands the generation in the archive already owned root:root,
    # mode 444, with a read-back-verified hash.
    mv "$intake/verified.tar.enc" "$dest"
    echo "$(date -Is) PUBLISHED $dest (deployment=$dep_id backup=$bid)" >> "$LOG"
    echo "published: $dest"
    published=$((published+1))
    rm -f "$enc"
    rm -rf "$tmp" "$intake"; trap - EXIT
  done
done
echo "publish run complete: $published new generation(s)"
