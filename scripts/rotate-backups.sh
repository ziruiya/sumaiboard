#!/bin/bash
# SumaiBoard backup rotation (spec 7.1 + GPT round-3 M-03-R2a).
# Usage: rotate-backups.sh <deployment dir>
#
# Rotation is an independent, deployment-locked maintenance action. It
# re-evaluates the NEWEST valid generation's offsite publication state
# from status/offsite-published.json at the moment it runs, so it works
# with the asynchronous VM pull+publish flow: backup.sh calls it at the
# end of a run (ROTATE_ALREADY_LOCKED=1, the caller holds the lock), and
# the VM offsite puller calls it again right after writing a fresh
# publish confirmation. Rotation runs only when the newest valid
# generation is confirmed "published" (or offsite is not configured);
# otherwise it exits 0 without deleting anything and is retried at the
# next trigger.
set -euo pipefail
DEPLOY_DIR="${1:?usage: rotate-backups.sh <deployment dir>}"
cd "$DEPLOY_DIR"
set -a; [ -f .env ] && . ./.env; set +a
: "${DEPLOYMENT_ID:?DEPLOYMENT_ID required}"
: "${BACKUP_DIR:?BACKUP_DIR required}"

# Host path resolution: same rule as backup.sh (M-09-R1). An explicit
# RESOLVED_BACKUP_DIR from the caller wins; otherwise a genuine host path
# in .env, else the rendered /app/backups bind source, else ./backups.
HOST_BACKUP_DIR="${RESOLVED_BACKUP_DIR:-}"
if [ -z "$HOST_BACKUP_DIR" ]; then
  case "$BACKUP_DIR" in
    /app/*)
      HOST_BACKUP_DIR=$(docker compose config --format json 2>/dev/null | python3 -c "
import json, os, sys
try:
    cfg = json.load(sys.stdin)
except Exception:
    sys.exit(0)
vols = [vol for svc in (cfg.get('services') or {}).values() for vol in svc.get('volumes') or []]
for vol in vols:
    if vol.get('target') == '/app/backups' and vol.get('source'):
        print(vol['source']); sys.exit(0)
for vol in vols:
    if vol.get('target') == '/app/backups/status' and vol.get('source'):
        print(os.path.dirname(vol['source'])); sys.exit(0)
" 2>/dev/null || echo "")
      [ -n "$HOST_BACKUP_DIR" ] || HOST_BACKUP_DIR="$DEPLOY_DIR/backups"
      ;;
    *) HOST_BACKUP_DIR="$BACKUP_DIR" ;;
  esac
fi

if [ "${ROTATE_ALREADY_LOCKED:-0}" != "1" ]; then
  mkdir -p /run/lock
  exec 9>"/run/lock/sumaiboard-${DEPLOYMENT_ID}.lock"
  flock -w 600 9 || { echo "rotation: could not acquire deployment lock" >&2; exit 1; }
fi

OFFSITE_CONFIGURED=0
if [ -n "${BACKUP_ENCRYPTION_PASSPHRASE_FILE:-}" ] && { [ -n "${OFFSITE_STAGING_DIR:-}" ] || [ -n "${OFFSITE_RSYNC_TARGET:-}" ]; }; then
  OFFSITE_CONFIGURED=1
fi

python3 - "$HOST_BACKUP_DIR" "$OFFSITE_CONFIGURED" <<'PYEOF'
import datetime, json, os, shutil, sys
root, offsite_configured = sys.argv[1], sys.argv[2] == "1"
if not os.path.isdir(root):
    print("rotation: no backup dir yet - nothing to do")
    raise SystemExit(0)
gens = []
for name in sorted(os.listdir(root)):
    path = os.path.join(root, name)
    if name.startswith("backup-") and os.path.isdir(path) and os.path.exists(os.path.join(path, ".complete")):
        try:
            pinned = json.load(open(os.path.join(path, "manifest.json"))).get("pinned")
        except Exception:
            pinned = False
        gens.append((name, path, pinned))
if not gens:
    print("rotation: no valid generations - nothing to do")
    raise SystemExit(0)
if offsite_configured:
    pub_path = os.path.join(root, "status", "offsite-published.json")
    pub = {}
    if os.path.exists(pub_path):
        try:
            pub = json.load(open(pub_path))
        except Exception:
            pub = {}
    newest = gens[-1][0]
    entry = pub.get(newest)
    state = entry.get("state") if isinstance(entry, dict) else entry
    if state != "published":
        print(f"rotation: newest generation {newest} offsite state is {state!r}, not 'published' - skipping rotation (M-03-R2a)")
        raise SystemExit(0)
# Retention semantics are a faithful extraction of the pre-round-3
# backup.sh inline rotation (14 daily + 8 ISO-weekly, pinned kept);
# round 3 changes only WHEN rotation runs (the M-03-R2a gate above and
# the standalone/triggered entry points), never what it keeps.
keep = set()
keep.update(g[0] for g in gens[-14:])
weeks = {}
for g in gens:
    try:
        dt = datetime.datetime.strptime(g[0].replace("backup-", ""), "%Y%m%dT%H%M%S")
        weeks.setdefault(dt.isocalendar()[:2], g)
    except Exception:
        pass
keep.update(g[0] for g in list(weeks.values())[-8:])
removed = 0
for name, path, pinned in gens:
    if name not in keep and not pinned:
        real = os.path.realpath(path)
        if real.startswith(os.path.realpath(root) + os.sep):
            shutil.rmtree(real)
            removed += 1
print(f"rotation: kept {len(keep & {g[0] for g in gens})} generation(s), removed {removed}")
PYEOF
