#!/bin/bash
# SumaiBoard restore into the ISOLATED restore stack only (spec 7.3).
# Usage: restore.sh --backup <dir> [--project sumaiboard-restore]
# Never touches the running stack or the standing verify stack: the target
# project name must carry the -restore marker and all existing docker
# resources are inventoried first (including stopped ones).
set -euo pipefail
BACKUP_DIR_ARG=""
PROJECT="sumaiboard-restore"
ALLOW_LEGACY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --backup) BACKUP_DIR_ARG="$2"; shift 2;;
    --project) PROJECT="$2"; shift 2;;
    --allow-legacy) ALLOW_LEGACY=1; shift;;
    *) echo "unknown arg: $1" >&2; exit 2;;
  esac
done
export ALLOW_LEGACY
[ -n "$BACKUP_DIR_ARG" ] || { echo "--backup is required" >&2; exit 2; }
case "$PROJECT" in
  *-restore) ;;
  *) echo "refusing: restore project must end with -restore (got: $PROJECT)" >&2; exit 1;;
esac
[ -f "$BACKUP_DIR_ARG/.complete" ] || { echo "backup is not a complete generation" >&2; exit 1; }
[ -f "$BACKUP_DIR_ARG/manifest.json" ] || { echo "manifest.json missing" >&2; exit 1; }

# Deployment operation lock (spec 8.4): restore shares the deployment
# flock with deploy/rollback/backup/reset (M-12-R1).
RESTORE_DEPLOYMENT_ID=$(python3 -c "import json; print(json.load(open('$BACKUP_DIR_ARG/manifest.json'))['deployment_id'])" 2>/dev/null || echo "")
[ -n "$RESTORE_DEPLOYMENT_ID" ] || { echo "manifest has no deployment_id - refusing restore" >&2; exit 1; }
mkdir -p /run/lock
exec 9>"/run/lock/sumaiboard-${RESTORE_DEPLOYMENT_ID}.lock"
flock -w 600 9 || { echo "could not acquire deployment lock" >&2; exit 1; }

# Restore-target lock (M-12-R1a): the restore stack's fixed resource
# names (-restore containers/volumes/networks) are shared by EVERY
# restore regardless of source deployment, so all restores serialise on
# one dedicated target lock in addition to the per-deployment lock
# above. Two restores from different source deployments can no longer
# operate on the same restore target concurrently.
exec 8>"/run/lock/sumaiboard-restore-target.lock"
flock -w 600 8 || { echo "could not acquire restore-target lock" >&2; exit 1; }

# Manifest format gate (M-10-R1 + round-4 M-10-R1a): format >= 2 backups
# MUST carry the complete frozen verification evidence set; a missing,
# empty or illegal evidence field is a hard refusal. A backup must never
# downgrade ITSELF to legacy: a missing manifest_format field is a hard
# refusal by default, and an illegal value is refused unconditionally.
# Historical (legacy) restores are possible only through the explicit
# legacy mode: --allow-legacy AND LEGACY_RESTORE_BACKUP_ID exactly
# matching the manifest backup_id (trusted-source confirmation by the
# operator).
MANIFEST_FORMAT=$(python3 - "$BACKUP_DIR_ARG/manifest.json" <<'PYEOF'
import json, os, re, sys
m = json.load(open(sys.argv[1]))
allow_legacy = os.environ.get("ALLOW_LEGACY") == "1"
confirm_id = os.environ.get("LEGACY_RESTORE_BACKUP_ID", "")
def legacy_confirmed():
    return allow_legacy and bool(confirm_id) and confirm_id == m.get("backup_id")
raw = m.get("manifest_format")
if raw is None:
    if not legacy_confirmed():
        raise SystemExit("manifest_format missing - refusing restore (M-10-R1a): a backup must not downgrade itself to legacy by omitting the format field; historical restores require --allow-legacy plus LEGACY_RESTORE_BACKUP_ID matching the manifest backup_id")
    fmt = 1
    print("manifest_format missing: accepted as legacy ONLY via explicit legacy mode with backup_id source confirmation (M-10-R1a)", file=sys.stderr)
elif isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
    raise SystemExit(f"manifest_format illegal ({raw!r}) - refusing restore (M-10-R1a)")
elif raw < 2:
    if not legacy_confirmed():
        raise SystemExit("legacy-format backup - refusing restore without explicit legacy mode (--allow-legacy + LEGACY_RESTORE_BACKUP_ID matching the manifest backup_id) (M-10-R1a)")
    fmt = raw
else:
    fmt = raw
if fmt >= 2:
    errors = []
    def need_sha(key, value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value or ""):
            errors.append(f"{key} missing/not a sha256")
    for key in ("backup_id", "deployment_id", "profile"):
        if not m.get(key):
            errors.append(f"{key} missing")
    if not isinstance(m.get("tenant_id"), int) or m["tenant_id"] < 1:
        errors.append("tenant_id missing/illegal")
    need_sha("db_sha256", m.get("db_sha256"))
    need_sha("storage_sha256", m.get("storage_sha256"))
    if not isinstance(m.get("table_counts"), dict) or not m["table_counts"]:
        errors.append("table_counts missing/empty")
    need_sha("schema_summary_sha256", m.get("schema_summary_sha256"))
    ks = m.get("key_summaries") or {}
    need_sha("key_summaries.company_settings", ks.get("company_settings"))
    need_sha("key_summaries.admin_users", ks.get("admin_users"))
    ah = m.get("audit_head")
    if ah != "absent" and not (isinstance(ah, str) and re.fullmatch(r"[0-9]+\|[0-9a-f]{64}", ah or "")):
        errors.append("audit_head missing/illegal")
    if not isinstance(m.get("storage_files"), list):
        errors.append("storage_files missing/not a list")
    if errors:
        raise SystemExit("format-2 manifest evidence incomplete - refusing restore (M-10-R1): " + "; ".join(errors))
print(fmt)
PYEOF
) || exit 1
if [ "$MANIFEST_FORMAT" -ge 2 ]; then
  echo "manifest format $MANIFEST_FORMAT: full verification evidence set present"
else
  echo "manifest format $MANIFEST_FORMAT (legacy): reduced verification set, accepted via explicit legacy mode + backup_id source confirmation (M-10-R1a)"
fi
export MANIFEST_FORMAT

# Verify hashes before anything is loaded (spec 7.3: verify first).
python3 - "$BACKUP_DIR_ARG" <<'PYEOF'
import hashlib, json, os, sys
root = sys.argv[1]
manifest = json.load(open(os.path.join(root, "manifest.json")))
for key in ("db_sha256", "storage_sha256"):
    if not manifest.get(key):
        raise SystemExit(f"manifest {key} missing - refusing restore")
def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
if sha(os.path.join(root, "db.sql")) != manifest["db_sha256"]:
    raise SystemExit("db.sql hash mismatch - refusing restore")
if sha(os.path.join(root, "storage.tar")) != manifest["storage_sha256"]:
    raise SystemExit("storage.tar hash mismatch - refusing restore")
print("hash verification OK for", manifest["backup_id"])
PYEOF

# Safe unpack check for the storage tar (M-10-R2 + round-4 M-10-R2a):
# equivalent of tarfile filter='data'. ONLY regular files and
# directories with safe relative names may be extracted; device files,
# FIFOs, sockets, links and any name escaping the target root are
# refused. Members are additionally confined to the two storage
# subtrees the backup actually contains - attachments/ and
# private_storage/referral-documents/ (plus their directory entries) -
# so no other path under /app can be written by a crafted archive. The
# restored file set is verified file-by-file against the manifest below.
python3 - "$BACKUP_DIR_ARG/storage.tar" <<'PYEOF'
import posixpath, sys, tarfile
SUBTREE_ROOTS = ("attachments", "private_storage", "private_storage/referral-documents")
SUBTREE_PREFIXES = ("attachments/", "private_storage/referral-documents/")
with tarfile.open(sys.argv[1]) as tf:
    for member in tf.getmembers():
        name = member.name
        if member.isdev() or member.isfifo() or member.issym() or member.islnk():
            raise SystemExit(f"unsafe tar member type: {name}")
        if not (member.isfile() or member.isdir()):
            raise SystemExit(f"unsafe tar member type: {name}")
        if name.startswith("/") or "\x00" in name:
            raise SystemExit(f"unsafe tar member name: {name!r}")
        norm = posixpath.normpath(name)
        if norm == ".." or norm.startswith("../") or norm.startswith("/"):
            raise SystemExit(f"tar member escapes target root: {name}")
        if norm not in SUBTREE_ROOTS and not norm.startswith(SUBTREE_PREFIXES):
            raise SystemExit(f"tar member outside the storage subtrees (attachments/, private_storage/referral-documents/): {name}")
print("tar safety check OK (data-filter equivalent + storage subtree confinement, M-10-R2/R2a)")
PYEOF

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
export VERIFY_PROJECT="$PROJECT"
export VERIFY_PORT="${RESTORE_PORT:-18190}"
export VERIFY_SUFFIX="-restore"
# Restore DB credentials are fresh and restore-local.
export VERIFY_DB_NAME="sb_restore"
export VERIFY_DB_USER="sb_restore"
export VERIFY_DB_PASSWORD="$(head -c 24 /dev/urandom | base64 | tr -d '/+= ' | head -c 24)"
export VERIFY_MYSQL_ROOT_PASSWORD="$(head -c 24 /dev/urandom | base64 | tr -d '/+= ' | head -c 24)"
# Side-effect isolation (spec 7.3): no webhook, no cron, loopback only.
export MONITOR_WEBHOOK_URL=""
PROFILE=$(python3 -c "import json,sys; print(json.load(open('$BACKUP_DIR_ARG/manifest.json')).get('profile') or 'sample')")
export DEPLOYMENT_PROFILE="$PROFILE"
export DEPLOYMENT_ID="$(python3 -c "import json; print(json.load(open('$BACKUP_DIR_ARG/manifest.json'))['deployment_id'])")"
export DEPLOYMENT_TENANT_ID="$(python3 -c "import json; print(json.load(open('$BACKUP_DIR_ARG/manifest.json'))['tenant_id'])")"
export DEMO_MODE="$([ "$PROFILE" = "sample" ] && echo true || echo false)"
export PUBLIC_SAMPLE_MODE="$DEMO_MODE"
export SAMPLE_RESET_TOKEN=""
export PUBLIC_ORIGIN="http://127.0.0.1:$VERIFY_PORT"
export ATTACHMENT_STORAGE_DIR="/app/attachments"
export BACKUP_DIR="/app/backups"
export MFA_ENCRYPTION_KEY="${MFA_ENCRYPTION_KEY:-}"
export OPS_STATUS_TOKEN=""

COMPOSE="docker compose -f $REPO_DIR/docker-compose.verify.yml"

# Precise resource verification (M-12-R1, spec 7.3 R33-R3): the exact set
# of resources the upcoming down -v / up will delete or reuse is derived
# from the RENDERED compose configuration of this restore project -
# never from name-pattern matching. Every existing resource in that set
# is checked for name, compose project label and actual mounts; every
# existing resource carrying this project's label must be in the set.
# Any inventory/inspect failure is a hard refusal.
echo "== docker inventory (all, incl. stopped; display only) =="
docker compose ls -a
docker volume ls
docker network ls
RENDERED=$($COMPOSE config --format json) || { echo "cannot render restore compose config - refusing restore (M-12-R1)" >&2; exit 1; }
python3 - "$PROJECT" "$RENDERED" <<'PYEOF'
import json, subprocess, sys
project = sys.argv[1]
rendered = json.loads(sys.argv[2])
def run(args):
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"inventory command failed ({' '.join(args)}): {r.stderr.strip()} - refusing restore (M-12-R1)")
    return r.stdout
if rendered.get("name") != project:
    raise SystemExit(f"rendered project name {rendered.get('name')!r} != target project {project!r} - refusing restore (M-12-R1)")
exp_containers, exp_binds = set(), set()
for svc in (rendered.get("services") or {}).values():
    if svc.get("container_name"):
        exp_containers.add(svc["container_name"])
    for vol in svc.get("volumes") or []:
        if vol.get("type") == "bind" and vol.get("source"):
            exp_binds.add(vol["source"])
exp_volumes = {v.get("name") for v in (rendered.get("volumes") or {}).values() if v.get("name")}
exp_networks = {n.get("name") for n in (rendered.get("networks") or {}).values() if n.get("name")}
for cid in run(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"]).split():
    info = json.loads(run(["docker", "inspect", cid]))[0]
    name = info["Name"].lstrip("/")
    if name not in exp_containers:
        raise SystemExit(f"container {name} carries project label {project} but is not in the rendered resource list - refusing restore (M-12-R1)")
    for m in info.get("Mounts") or []:
        if m.get("Type") == "volume" and m.get("Name") not in exp_volumes:
            raise SystemExit(f"container {name} mounts unexpected volume {m.get('Name')} - refusing restore (M-12-R1)")
        if m.get("Type") == "bind" and m.get("Source") not in exp_binds:
            raise SystemExit(f"container {name} mounts unexpected bind source {m.get('Source')} - refusing restore (M-12-R1)")
# M-12-R1a: name-based conflict check across ALL containers. A fixed
# restore container name may already be occupied by a container of
# another project (or of no project at all); the label-filtered pass
# above cannot see such containers, yet the upcoming down/up would
# collide with them.
for name in run(["docker", "ps", "-a", "--format", "{{.Names}}"]).split():
    if name in exp_containers:
        info = json.loads(run(["docker", "inspect", name]))[0]
        owner = (info.get("Config", {}).get("Labels") or {}).get("com.docker.compose.project")
        if owner != project:
            raise SystemExit(f"container name {name} is already used by a container of project {owner!r} - refusing restore (M-12-R1a)")
for vol in run(["docker", "volume", "ls", "-q"]).split():
    info = json.loads(run(["docker", "volume", "inspect", vol]))[0]
    owner = (info.get("Labels") or {}).get("com.docker.compose.project")
    if vol in exp_volumes and owner != project:
        raise SystemExit(f"volume {vol} is in the rendered resource list but owned by project {owner!r} - refusing restore (M-12-R1)")
    if owner == project and vol not in exp_volumes:
        raise SystemExit(f"volume {vol} carries project label {project} but is not in the rendered resource list - refusing restore (M-12-R1)")
for net in run(["docker", "network", "ls", "-q"]).split():
    info = json.loads(run(["docker", "network", "inspect", net]))[0]
    owner = (info.get("Labels") or {}).get("com.docker.compose.project")
    if info["Name"] in exp_networks and owner != project:
        raise SystemExit(f"network {info['Name']} is in the rendered resource list but owned by project {owner!r} - refusing restore (M-12-R1)")
    if owner == project and info["Name"] not in exp_networks:
        raise SystemExit(f"network {info['Name']} carries project label {project} but is not in the rendered resource list - refusing restore (M-12-R1)")
print(f"precise resource verification OK for project {project}: containers={sorted(exp_containers)} volumes={sorted(exp_volumes)} networks={sorted(exp_networks)}")
PYEOF
# M-12: down -v runs only after the precise verification above passed;
# its failure is fatal, never ignored.
$COMPOSE down -v
$COMPOSE up -d mysql
for i in $(seq 1 40); do
  if $COMPOSE exec -T mysql mysqladmin ping -h 127.0.0.1 -uroot -p"$VERIFY_MYSQL_ROOT_PASSWORD" --silent >/dev/null 2>&1; then break; fi
  sleep 3
done
$COMPOSE exec -T mysql mysql -uroot -p"$VERIFY_MYSQL_ROOT_PASSWORD" -e "DROP DATABASE IF EXISTS sb_restore; CREATE DATABASE sb_restore CHARACTER SET utf8mb4;"
$COMPOSE exec -T mysql mysql -uroot -p"$VERIFY_MYSQL_ROOT_PASSWORD" sb_restore < "$BACKUP_DIR_ARG/db.sql"

# ---- Stage 1: pristine verification (app NOT started, no new writes) ----
$COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e \
  "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'" > "$WORK/tables.txt"
: > "$WORK/counts.txt"
while read -r t; do
  [ -z "$t" ] && continue
  c=$($COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e "SELECT COUNT(*) FROM \`$t\`" < /dev/null)
  echo "$t $c" >> "$WORK/counts.txt"
done < "$WORK/tables.txt"
python3 - "$BACKUP_DIR_ARG/manifest.json" "$WORK/counts.txt" <<'PYEOF'
import json, sys
manifest = json.load(open(sys.argv[1]))
counts = {}
for line in open(sys.argv[2]):
    p = line.split()
    if len(p) == 2:
        counts[p[0]] = int(p[1])
expected = manifest["table_counts"]
diff = {k: (expected.get(k), counts.get(k)) for k in set(expected) | set(counts)
        if expected.get(k) != counts.get(k)}
# Tables created by a later app start are not in the dump state; the dump
# itself defines the expected set, so any diff is a real mismatch.
if diff:
    raise SystemExit(f"stage-1 row count mismatch: {diff}")
print("stage-1 row counts OK")
PYEOF

# Stage-1 full verification matrix (M-10, spec 7.3 R34-R1): schema summary,
# key-record summaries and the audit chain head + full chain integrity are
# recomputed against the pristine restored DB (app still NOT started) and
# compared with the manifest. Any mismatch aborts before stage-2.
$COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e \
  "SELECT CONCAT(TABLE_NAME,'|',COLUMN_NAME,'|',COLUMN_TYPE,'|',IS_NULLABLE,'|',COALESCE(COLUMN_DEFAULT,'')) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION" > "$WORK/schema-summary-src.txt"
$COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e \
  "SELECT CONCAT(TABLE_NAME,'|',INDEX_NAME,'|',GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX)) FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() GROUP BY TABLE_NAME,INDEX_NAME ORDER BY TABLE_NAME,INDEX_NAME" >> "$WORK/schema-summary-src.txt"
TENANT_ID=$(python3 -c "import json; print(json.load(open('$BACKUP_DIR_ARG/manifest.json'))['tenant_id'])")
if [ "$($COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='company_settings'")" = "1" ]; then
  $COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e \
    "SELECT COALESCE(JSON_OBJECT('company_name',company_name,'registration_number',registration_number,'account_number',account_number,'logo_file_key',logo_file_key),'null') FROM company_settings WHERE tenant_id=$TENANT_ID" > "$WORK/key-company.txt"
else
  echo "absent" > "$WORK/key-company.txt"
fi
TOTP_COL="totp_enabled"
if [ "$($COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='users' AND COLUMN_NAME='totp_enabled'")" != "1" ]; then TOTP_COL="0"; fi
$COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e \
  "SELECT CONCAT(id,'|',employee_code,'|',role,'|',account_status,'|',COALESCE(password_hash,''),'|',$TOTP_COL) FROM users WHERE role IN ('executive','administrator') ORDER BY id" > "$WORK/key-admins.txt"
if [ "$($COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='audit_events'")" = "1" ]; then
  $COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e \
    "SELECT CONCAT(COALESCE(MAX(id),0),'|',(SELECT last_hash FROM audit_chain WHERE id=1)) FROM audit_events" > "$WORK/audit-head.txt"
else
  echo "absent" > "$WORK/audit-head.txt"
fi
# Full audit-chain recomputation is done by verify_audit_chain.py (shipped
# with the repo) running in a one-off app container against the pristine
# restored DB - the exact same algorithm the application itself uses.
python3 - "$BACKUP_DIR_ARG/manifest.json" "$WORK" <<'PYEOF'
import hashlib, json, os, sys
manifest = json.load(open(sys.argv[1]))
work = sys.argv[2]
fmt = int(os.environ.get("MANIFEST_FORMAT", "1"))
def h(name):
    return hashlib.sha256(open(os.path.join(work, name), "rb").read()).hexdigest()
errors, skipped = [], []
# M-10-R1: format >= 2 manifests passed the evidence gate at load time,
# so EVERY check below is unconditional - a field can no longer skip its
# own verification by being absent. Legacy formats keep the conditional
# behaviour, but every skipped check is named explicitly.
def check(label, expected, actual):
    if expected:
        if actual != expected:
            errors.append(f"{label} mismatch")
    elif fmt >= 2:
        errors.append(f"{label}: expected value missing in format-{fmt} manifest")
    else:
        skipped.append(label)
check("schema summary", manifest.get("schema_summary_sha256"), h("schema-summary-src.txt"))
ks = manifest.get("key_summaries") or {}
check("company_settings key summary", ks.get("company_settings"), h("key-company.txt"))
check("admin users key summary", ks.get("admin_users"), h("key-admins.txt"))
audit_head = open(os.path.join(work, "audit-head.txt")).read().strip()
check("audit head", manifest.get("audit_head"), audit_head)
if errors:
    raise SystemExit("stage-1 verification FAILED: " + "; ".join(errors))
if skipped:
    print("stage-1 legacy format: checks skipped by explicit format distinction (M-10-R1): " + ", ".join(skipped))
print("stage-1 pristine verification OK: counts + schema + key summaries + audit head")
PYEOF
if [ "$($COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='audit_events'")" != "1" ]; then
  echo "stage-1 audit chain recomputation skipped: legacy backup without audit tables"
elif ! $COMPOSE run --rm -T --no-deps -v "$SCRIPT_DIR/verify_audit_chain.py:/tmp/verify_audit_chain.py:ro" app python3 /tmp/verify_audit_chain.py; then
  echo "stage-1 audit chain full recomputation FAILED - aborting restore" >&2
  exit 1
fi
echo "stage-1 audit chain full recomputation OK"

# Storage restore into the restore stack volumes. M-10: a failed storage
# restore is FATAL - the run must not continue to stage-2 or report success.
if ! $COMPOSE run --rm -T --no-deps app sh -c 'mkdir -p /app/attachments /app/private_storage && tar -xf - -C /app' < "$BACKUP_DIR_ARG/storage.tar"; then
  echo "storage restore FAILED - aborting restore (M-10)" >&2
  exit 1
fi
# Per-file verification against the manifest inventory (M-10).
STORAGE_LIST=$($COMPOSE run --rm -T --no-deps app python3 -c "
import hashlib, json, os
out = []
for root in ('/app/attachments', '/app/private_storage'):
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if name == '.keep':
                continue  # placeholder marker, not data
            p = os.path.join(dirpath, name)
            rel = os.path.relpath(p, '/app')
            h = hashlib.sha256()
            with open(p, 'rb') as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b''):
                    h.update(chunk)
            out.append({'path': rel, 'size': os.path.getsize(p), 'sha256': h.hexdigest()})
print(json.dumps(sorted(out, key=lambda e: e['path'])))
")
python3 - "$BACKUP_DIR_ARG/manifest.json" "$STORAGE_LIST" <<'PYEOF'
import json, os, sys
manifest = json.load(open(sys.argv[1]))
expected = manifest.get("storage_files")
if expected is None:
    if int(os.environ.get("MANIFEST_FORMAT", "1")) >= 2:
        raise SystemExit("format>=2 manifest without storage_files inventory - refusing (M-10-R1)")
    print("manifest has no storage_files inventory (legacy format generation) - skipping per-file check")
    raise SystemExit(0)
actual = json.loads(sys.argv[2])
exp = {e["path"]: e for e in expected}
act = {e["path"]: e for e in actual}
diff = []
for p in sorted(set(exp) | set(act)):
    if p not in exp: diff.append(f"unexpected file {p}")
    elif p not in act: diff.append(f"missing file {p}")
    elif exp[p]["sha256"] != act[p]["sha256"] or exp[p]["size"] != act[p]["size"]: diff.append(f"hash/size mismatch {p}")
if diff:
    raise SystemExit("storage per-file verification FAILED: " + "; ".join(diff[:10]))
print(f"storage per-file verification OK ({len(exp)} files)")
PYEOF

# DB -> file reference existence (M-10-R2 + round-4 M-10-R2a): per-file
# hash equality does not prove the restored database's file references
# resolve. Every file key the DB points at (company_settings.logo_file_key,
# referral document storage_keys) must exist in the restored storage set.
# Referral rows whose file the business has legitimately deleted are
# exempt: the cleanup flow deletes the file and stamps the row EXPIRED
# with deleted_at set, so only rows with deleted_at IS NULL (AVAILABLE /
# QUARANTINED - the file must still be there) are existence-checked.
LOGO_KEY=""
if [ "$($COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='company_settings'")" = "1" ]; then
  LOGO_KEY=$($COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e "SELECT COALESCE(logo_file_key,'') FROM company_settings LIMIT 1" < /dev/null)
fi
REF_KEYS=""
if [ "$($COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='referral_document_files'")" = "1" ]; then
  REF_KEYS=$($COMPOSE exec -T mysql mysql -u"$VERIFY_DB_USER" -p"$VERIFY_DB_PASSWORD" -N sb_restore -e "SELECT storage_key FROM referral_document_files WHERE deleted_at IS NULL" < /dev/null)
fi
python3 - "$LOGO_KEY" "$REF_KEYS" "$STORAGE_LIST" <<'PYEOF'
import json, sys
logo_key, ref_keys_raw, storage_list = sys.argv[1], sys.argv[2], sys.argv[3]
actual = {e["path"] for e in json.loads(storage_list)}
missing = []
if logo_key.strip():
    p = "attachments/" + logo_key.strip()
    if p not in actual:
        missing.append(f"company_settings.logo_file_key -> {p} not in restored storage")
for key in ref_keys_raw.splitlines():
    key = key.strip()
    if key:
        p = "private_storage/referral-documents/" + key
        if p not in actual:
            missing.append(f"referral_document_files.storage_key -> {p} not in restored storage")
if missing:
    raise SystemExit("DB file-reference verification FAILED (M-10-R2): " + "; ".join(missing[:10]))
print("DB file-reference verification OK (M-10-R2)")
PYEOF

# ---- Stage 2: safe start (sessions/challenges/enrollments/grants revoked) ----
$COMPOSE exec -T mysql mysql -uroot -p"$VERIFY_MYSQL_ROOT_PASSWORD" sb_restore -e \
  "DELETE FROM auth_sessions; DELETE FROM auth_mfa_challenges; DELETE FROM mfa_enrollments; DELETE FROM mfa_recovery_grants;"
echo "stage-2 safety cleanup done (revoked rows recorded as expected stage-2 delta)"
$COMPOSE up -d app
for i in $(seq 1 40); do
  if curl -sf "http://127.0.0.1:$VERIFY_PORT/api/health/ready" >/dev/null 2>&1; then
    echo "restore stack ready on http://127.0.0.1:$VERIFY_PORT (project $PROJECT)"
    exit 0
  fi
  sleep 3
done
echo "restore stack did not become ready" >&2
$COMPOSE logs app | tail -30 >&2
exit 1
