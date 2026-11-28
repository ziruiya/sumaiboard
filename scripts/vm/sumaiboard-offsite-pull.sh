#!/bin/bash
# SumaiBoard offsite pull + privileged publish + publish confirmation
# (spec 7.2 + GPT round-2 M-03-R2).
#
# Transport direction (GPT-approved equivalent): the Muse VM PULLS new
# encrypted generations from UMIDORI's staging area over the existing
# ts-proxy SSH route, delivers them into the sbbackup-owned staging tree
# with install(1), then runs the privileged publisher (full per-chunk
# authentication with the escrow passphrase; sbbackup can neither read the
# escrow nor modify/delete published generations).
#
# After publishing, this script writes a per-deployment confirmation file
# back to UMIDORI at $BACKUP_DIR/status/offsite-published.json mapping
# backup_id -> "published"|"failed", so UMIDORI's monitor.sh can
# distinguish pending / published / failed and backup.sh's rotation gate
# only rotates once the newest generation is confirmed published.
#
# Usage: sumaiboard-offsite-pull.sh <deployment_id> <umidori_backup_status_dir> [umidori_deploy_dir]
# Config via env: SB_UMIDORI_HOST (default root@100.73.177.31),
# SB_UMIDORI_STAGING (default /var/offsite-staging),
# SB_UMIDORI_DEPLOY_DIR (same as the optional third argument).
set -euo pipefail
DEPLOYMENT_ID="${1:?usage: sumaiboard-offsite-pull.sh <deployment_id> <umidori_backup_status_dir> [umidori_deploy_dir]}"
UMIDORI_STATUS_DIR="${2:?usage: sumaiboard-offsite-pull.sh <deployment_id> <umidori_backup_status_dir> [umidori_deploy_dir]}"
UMIDORI_DEPLOY_DIR="${3:-${SB_UMIDORI_DEPLOY_DIR:-}}"
HOST="${SB_UMIDORI_HOST:-root@100.73.177.31}"
REMOTE_STAGING="${SB_UMIDORI_STAGING:-/var/offsite-staging}"
ussh() { ssh -o "ProxyCommand=python3 /home/hatch/workspace/tools/ts-proxy.py %h %p" -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/home/hatch/workspace/tools/box-known_hosts "$@"; }
STAGING="/home/sbbackup/staging"
INTAKE="$(mktemp -d)"
trap 'rm -rf "$INTAKE"' EXIT

# 1. Pull every encrypted generation waiting in UMIDORI's staging area.
ussh "$HOST" "ls $REMOTE_STAGING/$DEPLOYMENT_ID/ 2>/dev/null" > "$INTAKE/list.txt" || true
PULLED=0
while read -r name; do
  case "$name" in *.tar.enc) ;; *) continue;; esac
  ussh "$HOST" "cat $REMOTE_STAGING/$DEPLOYMENT_ID/$name" < /dev/null > "$INTAKE/$name"
  install -D -o sbbackup -g sbbackup -m 600 "$INTAKE/$name" "$STAGING/$DEPLOYMENT_ID/$name"
  PULLED=$((PULLED+1))
done < "$INTAKE/list.txt"
echo "pulled $PULLED generation(s) for $DEPLOYMENT_ID"

# 2. Privileged publish (full verification inside the publisher).
/home/hatch/workspace/tools/sumaiboard-offsite-publish.sh || true

# 3. Build the confirmation map from the archive + publish log and push
#    it back to UMIDORI's backup status directory.
python3 - "$DEPLOYMENT_ID" "$INTAKE/offsite-published.json" <<'PYEOF'
import json, os, sys
dep, out = sys.argv[1:3]
archive = f"/home/hatch/workspace/backups/sumaiboard-offsite/{dep}"
state = {}
if os.path.isdir(archive):
    for name in os.listdir(archive):
        if name.endswith(".tar.enc"):
            state[name[:-len(".tar.enc")]] = "published"
# Anything still sitting in staging after a publish run failed verification.
staging = f"/home/sbbackup/staging/{dep}"
if os.path.isdir(staging):
    for name in os.listdir(staging):
        if name.endswith(".tar.enc"):
            state.setdefault(name[:-len(".tar.enc")], "failed")
json.dump(state, open(out, "w"), indent=1, sort_keys=True)
print(f"confirmation map: {len(state)} generation(s)")
PYEOF
ussh "$HOST" "mkdir -p $UMIDORI_STATUS_DIR"
ussh "$HOST" "cat > $UMIDORI_STATUS_DIR/offsite-published.json.tmp" < "$INTAKE/offsite-published.json"
ussh "$HOST" "mv $UMIDORI_STATUS_DIR/offsite-published.json.tmp $UMIDORI_STATUS_DIR/offsite-published.json"
echo "publish confirmation written to UMIDORI $UMIDORI_STATUS_DIR/offsite-published.json"

# 4. Trigger rotation on UMIDORI now that fresh confirmations exist
#    (M-03-R2a): rotation is independently locked on the UMIDORI side and
#    re-evaluates the newest generation's confirmed state, so generations
#    published asynchronously still rotate. Best-effort - a failure is
#    retried at the next pull or backup run.
if [ -n "$UMIDORI_DEPLOY_DIR" ]; then
  ussh "$HOST" "bash '$UMIDORI_DEPLOY_DIR/scripts/rotate-backups.sh' '$UMIDORI_DEPLOY_DIR'" \
    || echo "rotation trigger failed (deferred to next cycle)" >&2
fi
