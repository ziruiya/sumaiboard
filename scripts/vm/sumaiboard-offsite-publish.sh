#!/bin/bash
# SumaiBoard offsite privileged publish (spec 7.2, R30-R2).
# Runs ONLY as the hatch-side privileged identity on Muse VM. The push
# account (sbbackup) can write the staging tree only; this script verifies
# EVERY encrypted chunk (full decrypt with the escrow passphrase, which
# checks each chunk's Fernet authentication and its backup_id/archive/
# index/total binding), cross-checks the internal manifest against the
# crypto header, then moves the generation into the hatch-owned archive
# tree and makes it read-only. sbbackup can neither modify nor delete
# published generations (no write permission on the archive tree).
set -euo pipefail
STAGING="${SB_STAGING:-/home/sbbackup/staging}"
ARCHIVE="${SB_ARCHIVE:-/home/hatch/workspace/backups/sumaiboard-offsite}"
ESCROW_PASS="${SB_ESCROW_PASS:-/home/hatch/workspace/tools/secrets-sumaiboard/backup-passphrase}"
CRYPTO="${SB_CRYPTO:-/home/hatch/workspace/tools/sumaiboard-backup_crypto.py}"
PYTHON="${SB_PYTHON:-/home/hatch/workspace/tools/sb-venv/bin/python}"
LOG="$ARCHIVE/publish.log"
mkdir -p "$ARCHIVE"
published=0
for dep_dir in "$STAGING"/*/; do
  [ -d "$dep_dir" ] || continue
  for enc in "$dep_dir"*.tar.enc; do
    [ -f "$enc" ] || continue
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    # Full verification: decrypt() authenticates every chunk and its binding.
    hdr=$("$PYTHON" "$CRYPTO" decrypt --in "$enc" --out-archive "$tmp/archive.tar" \
            --out-manifest "$tmp/manifest.json" --passphrase-file "$ESCROW_PASS")
    bid=$("$PYTHON" -c "import json,sys; print(json.loads(sys.argv[1])['backup_id'])" "$hdr")
    read dep_id m_bak_id < <("$PYTHON" -c "import json; m=json.load(open('$tmp/manifest.json')); print(m['deployment_id'], m['backup_id'])")
    if [ "$bid" != "$m_bak_id" ]; then
      echo "$(date -Is) REJECT $enc header backup_id $bid != manifest $m_bak_id" >> "$LOG"
      echo "REJECTED (backup_id mismatch): $enc" >&2
      rm -rf "$tmp"; trap - EXIT
      continue
    fi
    dest_dir="$ARCHIVE/$dep_id"
    mkdir -p "$dest_dir"
    dest="$dest_dir/$bid.tar.enc"
    if [ -e "$dest" ]; then
      echo "$(date -Is) SKIP already-published $dest" >> "$LOG"
      rm -f "$enc"
      rm -rf "$tmp"; trap - EXIT
      continue
    fi
    mv "$enc" "$dest"
    chown root:root "$dest" 2>/dev/null || true
    chmod 444 "$dest"
    echo "$(date -Is) PUBLISHED $dest (deployment=$dep_id backup=$bid)" >> "$LOG"
    echo "published: $dest"
    published=$((published+1))
    rm -rf "$tmp"; trap - EXIT
  done
done
echo "publish run complete: $published new generation(s)"
