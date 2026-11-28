#!/bin/bash
# SumaiBoard deploy (spec 8): immutable source from git archive, pinned
# pre-upgrade backup, snapshot, serial build via the resource-limited
# builder, readiness + smoke.
# Usage: deploy.sh --source <git worktree> --sha <full SHA> --target <dir> --profile <sample|product>
#
# Rework (GPT round-2): M-02-R1/R2/R3, M-08, M-11, M-13.
#  - Migration state is NEVER inferred from startup logs. Before the new
#    tree is installed we record an explicit schema summary hash of the
#    live DB; after a failed start we record it again. Auto-rollback is
#    allowed only when (a) the schema summary is byte-identical (proof no
#    migration changed the schema), or (b) a verified compatibility proof
#    exists at $TARGET/schema-compat/<snapshot_sha>.proof naming the exact
#    post-failure schema hash (old code proven runnable on the new schema,
#    spec D-05). Otherwise the deployment stays in maintenance.
#  - g1_01_secure=true is written ONLY for result=success releases
#    (M-02-R2). Rollback targets must match the full SHA + result=success
#    + the secure flag.
#  - First upgrade (target has no scripts/backup.sh yet, e.g. the legacy
#    V3.0.2 sample site) performs a baseline-compatible pinned backup
#    using the NEW tree's backup tooling against the still-running old
#    stack BEFORE any tree/container/DB change (M-02-R3); if it cannot be
#    produced and verified, the deploy aborts.
#  - The app is stopped by deploy.sh itself before the internal backup
#    runs, and backup.sh verifies the stopped state (M-08).
#  - Preflight runs against every other SumaiBoard deployment found on
#    this host (M-11); when the inventory cannot be completed the deploy
#    refuses instead of silently passing.
#  - Builds go through the dedicated resource-limited buildx builder
#    sb-builder (M-13, spec 8.4).
#  - A failed deploy (including a successful auto-rollback) exits nonzero
#    so automation never mistakes it for a successful release (M-02-R2).
#
# Rework (GPT round-3): M-02-R1a/R2b, M-09-R1, M-11-R1, M-13-R1, smoke.
#  - schema_hash fails closed (a failed/empty summary query yields no
#    hash at all). Auto-rollback now requires EITHER schema equality
#    plus a full data fingerprint identical to the pinned backup
#    manifest (counts, key summaries, audit head), OR a compatibility
#    proof naming a valid non-empty post-failure SHA-256 (R1a).
#  - The auto-rollback build/run stamps the snapshot SHA (R2b).
#  - The smoke runs entirely under the maintenance flag through the
#    controlled internal acceptance entry (X-Maintenance-Bypass token);
#    the flag is never lifted before acceptance.
#  - The dedicated builder is a hard gate (require_builder, R13-R1
#    style): missing/non-conforming builder refuses the deploy; there
#    is no unlimited fallback build.
#  - Deployment inventory failures abort the deploy (M-11-R1), and
#    preflight runs a second time against the staged tree.
#  - Host backup paths are resolved like backup.sh (M-09-R1); a failed
#    pinned backup restores the original app or leaves a recorded
#    controlled maintenance state, never an unrecorded stop.
set -euo pipefail
SOURCE=""; SHA=""; TARGET=""; PROFILE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --source) SOURCE="$2"; shift 2;;
    --sha) SHA="$2"; shift 2;;
    --target) TARGET="$2"; shift 2;;
    --profile) PROFILE="$2"; shift 2;;
    *) echo "unknown arg: $1" >&2; exit 2;;
  esac
done
[ -n "$SOURCE" ] && [ -n "$SHA" ] && [ -n "$TARGET" ] && [ -n "$PROFILE" ] || {
  echo "--source --sha --target --profile are all required" >&2; exit 2; }
case "$SHA" in *[!0-9a-f]*|???????????????????????????????????????) echo "SHA must be a full 40-char hex commit id" >&2; exit 2;; esac
[ ${#SHA} -eq 40 ] || { echo "SHA must be a full 40-char hex commit id" >&2; exit 2; }
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
mkdir -p /run/lock
DEPLOYMENT_ID=$(grep -E "^DEPLOYMENT_ID=" "$TARGET/.env" 2>/dev/null | tail -1 | cut -d= -f2- || echo "unknown")
LOCK_FILE="/run/lock/sumaiboard-${DEPLOYMENT_ID}.lock"
exec 9>"$LOCK_FILE"
flock -w 600 9 || { echo "could not acquire deployment lock" >&2; exit 1; }

env_get() { grep -E "^$1=" "$TARGET/.env" 2>/dev/null | tail -1 | cut -d= -f2- || true; }

# Schema summary hash of the live DB (deploy-canonical serialization,
# consistent with the schema_after values recorded in releases.log).
# M-02-R1a: a failed or empty summary query is a FAILURE (nonzero, no
# output), never the hash of an empty stream - an empty hash must not be
# able to compare "equal" and clear the migration gate.
schema_hash() {
  local out
  out=$(cd "$TARGET" && docker compose exec -T mysql sh -c \
    'mysql -u"$MYSQL_USER" -p"$MYSQL_PASSWORD" -N "$MYSQL_DATABASE" -e "
SELECT CONCAT(TABLE_NAME,CHAR(124),COLUMN_NAME,CHAR(124),COLUMN_TYPE,CHAR(124),IS_NULLABLE,CHAR(124),COALESCE(COLUMN_DEFAULT,CHAR(45))) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION;
SELECT CONCAT(TABLE_NAME,CHAR(124),INDEX_NAME,CHAR(124),GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX)) FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() GROUP BY TABLE_NAME,INDEX_NAME ORDER BY TABLE_NAME,INDEX_NAME;"' 2>/dev/null) || return 1
  [ -n "$out" ] || return 1
  printf '%s' "$out" | sha256sum | cut -d' ' -f1
}

# Host-side backup dir (M-09-R1): .env may carry the container path
# (/app/backups); host tooling resolves the real host location exactly
# like backup.sh does (declared host path -> rendered bind source ->
# deployment-local ./backups).
resolve_host_backup_dir() {
  local declared bind
  declared=$(env_get BACKUP_DIR)
  bind=$((cd "$TARGET" && docker compose config --format json 2>/dev/null) | python3 -c "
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
  case "$declared" in
    /app/*|"") [ -n "$bind" ] && echo "$bind" || echo "$TARGET/backups" ;;
    *) echo "$declared" ;;
  esac
}
HOST_BACKUP_DIR=$(resolve_host_backup_dir)

# Dedicated resource-limited builder gate (M-13-R1): the builder must
# exist, be running, and carry exactly the frozen limits (2 CPU / 8 GiB).
# There is NO fallback to an unlimited plain build.
require_builder() {
  docker buildx inspect sb-builder >/dev/null 2>&1 || {
    echo "refusing: dedicated builder sb-builder is unavailable (M-13-R1)" >&2; exit 1; }
  local cid nano mem
  cid=$(docker ps --filter "name=buildkit_sb-builder" --format '{{.ID}}' | head -1)
  [ -n "$cid" ] || { echo "refusing: sb-builder container is not running (M-13-R1)" >&2; exit 1; }
  nano=$(docker inspect "$cid" --format '{{.HostConfig.NanoCpus}}') || exit 1
  mem=$(docker inspect "$cid" --format '{{.HostConfig.Memory}}') || exit 1
  if [ "$nano" != "2000000000" ] || [ "$mem" != "8589934592" ]; then
    echo "refusing: sb-builder limits non-conforming (NanoCpus=$nano Memory=$mem, expected 2000000000/8589934592) (M-13-R1)" >&2; exit 1
  fi
}
require_builder

# 1. Preflight against this deployment AND every other deployment on the
#    host (M-11). Inventory: sibling dirs with a SumaiBoard .env.
OTHERS=()
CAND_DIRS=(/opt/sumaiboard /root/build/*/)
# Also inventory every live compose project's working directory - the
# authoritative host deployment list - so no deployment is missed.
# M-11-R1: an inventory failure (docker or JSON parse) ABORTS the deploy;
# it is never silently treated as "no other deployments".
INV_TMP=$(mktemp)
docker compose ls -a --format json > "$INV_TMP" 2>/dev/null || {
  echo "deployment inventory failed (docker compose ls) - aborting deploy (M-11-R1)" >&2; exit 1; }
python3 - "$INV_TMP" > "$INV_TMP.dirs" <<'PYEOF' || { echo "deployment inventory parse failed - aborting deploy (M-11-R1)" >&2; exit 1; }
import json, os, sys
with open(sys.argv[1]) as fh:
    projects = json.load(fh)
for p in projects:
    for c in (p.get("ConfigFiles") or "").split(","):
        if c:
            print(os.path.dirname(c))
PYEOF
while IFS= read -r wd; do [ -n "$wd" ] && CAND_DIRS+=("$wd"); done < "$INV_TMP.dirs"
rm -f "$INV_TMP" "$INV_TMP.dirs"
declare -A SEEN_DIRS=()
for cand in "${CAND_DIRS[@]}"; do
  cand="${cand%/}"
  [ -f "$cand/.env" ] || continue
  RP="$(cd "$cand" 2>/dev/null && pwd)" || continue
  [ "$RP" = "$(cd "$TARGET" && pwd)" ] && continue
  [ -n "${SEEN_DIRS[$RP]:-}" ] && continue
  SEEN_DIRS[$RP]=1
  if grep -qE "^(DEPLOYMENT_ID|DB_NAME)=" "$cand/.env" 2>/dev/null; then OTHERS+=("$cand/.env"); fi
done
PRE_ARGS=(--env "$TARGET/.env")
for o in "${OTHERS[@]}"; do PRE_ARGS+=(--other-env "$o"); done
"$SCRIPT_DIR/preflight-isolation.sh" "${PRE_ARGS[@]}"
AVAIL_KB=$(df --output=avail -k "$TARGET" | tail -1)
BACKUP_KB=$(du -sk "$HOST_BACKUP_DIR" 2>/dev/null | cut -f1 || echo 0)
NEED_KB=$(( BACKUP_KB * 2 + 2 * 1024 * 1024 ))
[ "$AVAIL_KB" -ge "$NEED_KB" ] || { echo "insufficient disk: avail ${AVAIL_KB}KB < need ${NEED_KB}KB" >&2; exit 1; }
if [ "$PROFILE" = "product" ]; then
  if crontab -l 2>/dev/null | grep -F "$TARGET" | grep -qi reset; then
    echo "refusing: a reset cron points at the product target" >&2; exit 1
  fi
fi

# 2. Immutable release tree from git archive.
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
git -C "$SOURCE" archive "$SHA" | tar -x -C "$STAGE"
TREE_HASH=$(git -C "$SOURCE" rev-parse "$SHA^{tree}")
python3 - "$STAGE/RELEASE.json" "$SHA" "$TREE_HASH" <<'PYEOF'
import json, sys, datetime
path, sha, tree = sys.argv[1:4]
json.dump({"sha": sha, "tree_hash": tree,
           "exported_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")},
          open(path, "w"), indent=2)
PYEOF
# Preflight AGAIN against the staged tree (M-11-R1): the isolation check
# must cover the configuration about to be installed (rendered from the
# staging dir), not only the target's current old configuration.
"$SCRIPT_DIR/preflight-isolation.sh" "${PRE_ARGS[@]}" --render-dir "$STAGE"

# 3. Maintenance + stop app (M-08: deploy owns the stop; backup verifies)
#    + pinned pre-upgrade backup.
mkdir -p "$TARGET/run"; HOST_FLAG="$TARGET/run/maintenance.flag"
printf '{"owner":"deploy.sh","pid":%s,"started_at":"%s"}\n' "$$" "$(date -Is)" > "$HOST_FLAG"
FROM_SHA=$(python3 -c "import json; print(json.load(open('$TARGET/RELEASE.json')).get('sha',''))" 2>/dev/null || echo "")
SCHEMA_BEFORE=""
if (cd "$TARGET" && docker compose ps mysql --status running -q 2>/dev/null | grep -q .); then
  SCHEMA_BEFORE=$(schema_hash || echo "")
fi
APP_WAS_RUNNING=0
if (cd "$TARGET" && docker compose ps app --status running -q 2>/dev/null | grep -q .); then
  APP_WAS_RUNNING=1
  (cd "$TARGET" && docker compose stop -t 30 app)
fi
BACKUP_ID=""
run_pinned_backup() {
  # $1 = directory whose scripts/backup.sh to use (target tree, or the new
  # staged tree for a first upgrade). Runs with cwd=$TARGET so compose and
  # .env resolve to the target deployment.
  (cd "$TARGET" && SUMAIBOARD_DEPLOY_DIR="$TARGET" BACKUP_INTERNAL_MODE=1 bash "$1/scripts/backup.sh" --pinned)
  BACKUP_ID=$(python3 -c "import json; print(json.load(open('$HOST_BACKUP_DIR/status/last-success.json'))['backup_id'])" 2>/dev/null || echo "")
  [ -n "$BACKUP_ID" ] && [ -f "$HOST_BACKUP_DIR/$BACKUP_ID/.complete" ]
}
# Failure path BEFORE any tree/container/DB change (GPT round-3, first
# upgrade note): a failed pinned backup must never leave an unrecorded
# stopped state. The original app is restored; only if that fails do we
# remain in controlled maintenance - and either way the outcome is
# written to releases.log.
abort_backup_failure() {
  echo "$1" >&2
  local restored=0
  if [ "$APP_WAS_RUNNING" = "1" ]; then
    if (cd "$TARGET" && docker compose start app >/dev/null 2>&1); then restored=1; fi
  else
    restored=1
  fi
  if [ "$restored" = "1" ]; then rm -f "$HOST_FLAG"; fi
  echo "$(date -Is) from=${FROM_SHA:-none} to=$SHA operator=${USER:-root} backup=none result=failed_backup g1_01_secure=false schema_before=${SCHEMA_BEFORE:-unknown} schema_after=unknown restored_original=$restored" >> "$TARGET/releases.log"
  exit 1
}
if [ -f "$TARGET/scripts/backup.sh" ]; then
  run_pinned_backup "$TARGET" || abort_backup_failure "pre-upgrade pinned backup failed - aborting deploy"
elif [ -f "$STAGE/scripts/backup.sh" ]; then
  # First upgrade (M-02-R3): the legacy tree has no backup tooling. Use the
  # NEW tree's backup.sh against the old (stopped) stack before touching
  # anything; the backup format/manifest is produced and verified first.
  echo "first upgrade: producing baseline pinned backup with new backup tooling" >&2
  run_pinned_backup "$STAGE" || abort_backup_failure "first-upgrade pinned backup failed - aborting deploy"
else
  abort_backup_failure "no backup tooling available (target or staged tree) - aborting deploy"
fi

# 4. Snapshot current tree (code/compose/docs/scripts + .env only).
SNAP="$TARGET.snapshot-$(date +%Y%m%dT%H%M%S)"
mkdir -p "$SNAP"; chmod 700 "$SNAP"
(cd "$TARGET" && tar -cf - --exclude='*.tar' --exclude='backups' .env docker-compose.yml \
  docker-compose.verify.yml Dockerfile README.md DEPLOY.md RELEASE.json backend frontend scripts docs 2>/dev/null) \
  | tar -xf - -C "$SNAP" || true
ls -dt "$TARGET".snapshot-* 2>/dev/null | tail -n +4 | xargs -r rm -rf

# Controlled internal acceptance entry: ensure the deployment-local
# bypass token exists in .env (generated once, never part of the git
# archive). The app only honours it for the maintenance gate; an empty
# token disables the entry entirely.
BYPASS_TOKEN=$(env_get MAINTENANCE_BYPASS_TOKEN)
if [ -z "$BYPASS_TOKEN" ]; then
  BYPASS_TOKEN=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
  printf '\nMAINTENANCE_BYPASS_TOKEN=%s\n' "$BYPASS_TOKEN" >> "$TARGET/.env"
  echo "generated MAINTENANCE_BYPASS_TOKEN into $TARGET/.env (deployment-local secret)"
fi

# 5. Install new tree + build via the limited builder (M-13) + up.
# .env is deployment-local and never part of the archive; it is preserved.
(cd "$STAGE" && tar -cf - .) | (cd "$TARGET" && tar -xf -)
build_tree() { # $1 = revision to stamp (default: the release SHA)
  local rev="${1:-$SHA}"
  (cd "$TARGET" && BUILD_REVISION="$rev" BUILDX_BUILDER=sb-builder docker compose build)
}
if ! build_tree; then
  echo "build failed - old containers untouched" >&2
  echo "$(date -Is) from=${FROM_SHA:-none} to=$SHA operator=${USER:-root} backup=${BACKUP_ID:-none} result=failed_build g1_01_secure=false schema_before=${SCHEMA_BEFORE:-unknown} schema_after=unknown" >> "$TARGET/releases.log"
  if [ "$APP_WAS_RUNNING" = "1" ]; then (cd "$TARGET" && docker compose start app) || true; fi
  rm -f "$HOST_FLAG"; exit 1
fi
(cd "$TARGET" && BUILD_REVISION="$SHA" docker compose up -d)

# Data fingerprint comparison (M-02-R1a): recomputes, from the live DB
# (app stopped, MySQL up - the same quiesced state backup.sh used), the
# exact evidence set stored in the pinned backup's manifest: per-table
# row counts, schema summary (backup canonicalisation), key-record
# summaries and the audit chain head. Exit 0 only when EVERY element is
# identical, i.e. the failed release provably changed no data state.
# Any query failure is a mismatch (fail closed).
data_fingerprint_matches() {
  [ -n "$BACKUP_ID" ] || return 1
  python3 - "$TARGET" "$HOST_BACKUP_DIR/$BACKUP_ID/manifest.json" <<'PYEOF'
import hashlib, json, subprocess, sys
target, manifest_path = sys.argv[1], sys.argv[2]
try:
    manifest = json.load(open(manifest_path))
except Exception:
    raise SystemExit(1)
def q(sql):
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "mysql", "sh", "-c",
         'mysql -u"$MYSQL_USER" -p"$MYSQL_PASSWORD" -N "$MYSQL_DATABASE"'],
        input=sql, capture_output=True, text=True, cwd=target, timeout=120)
    if r.returncode != 0:
        raise SystemExit(1)
    return r.stdout
def sha_text(text):
    return hashlib.sha256(text.encode()).hexdigest()
try:
    tables = [ln.strip() for ln in q(
        "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'\n"
    ).splitlines() if ln.strip()]
    counts = {}
    for t in tables:
        out = q(f"SELECT COUNT(*) FROM `{t}`\n").strip()
        counts[t] = int(out)
    if counts != manifest.get("table_counts"):
        raise SystemExit(1)
    schema_src = q(
        "SELECT CONCAT(TABLE_NAME,'|',COLUMN_NAME,'|',COLUMN_TYPE,'|',IS_NULLABLE,'|',COALESCE(COLUMN_DEFAULT,'')) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION;\n")
    schema_src += q(
        "SELECT CONCAT(TABLE_NAME,'|',INDEX_NAME,'|',GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX)) FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() GROUP BY TABLE_NAME,INDEX_NAME ORDER BY TABLE_NAME,INDEX_NAME;\n")
    if sha_text(schema_src) != manifest.get("schema_summary_sha256"):
        raise SystemExit(1)
    ks = manifest.get("key_summaries") or {}
    has_company = q("SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='company_settings'\n").strip() == "1"
    tenant_id = manifest.get("tenant_id") or 1
    if has_company:
        company = q(f"SELECT COALESCE(JSON_OBJECT('company_name',company_name,'registration_number',registration_number,'account_number',account_number,'logo_file_key',logo_file_key),'null') FROM company_settings WHERE tenant_id={tenant_id}\n")
    else:
        company = "absent\n"
    if sha_text(company) != ks.get("company_settings"):
        raise SystemExit(1)
    has_totp = q("SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='users' AND COLUMN_NAME='totp_enabled'\n").strip() == "1"
    totp_col = "totp_enabled" if has_totp else "0"
    admins = q(f"SELECT CONCAT(id,'|',employee_code,'|',role,'|',account_status,'|',COALESCE(password_hash,''),'|',{totp_col}) FROM users WHERE role IN ('executive','administrator') ORDER BY id\n")
    if sha_text(admins) != ks.get("admin_users"):
        raise SystemExit(1)
    has_audit = q("SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='audit_events'\n").strip() == "1"
    if has_audit:
        audit_head = q("SELECT CONCAT(COALESCE(MAX(id),0),'|',(SELECT last_hash FROM audit_chain WHERE id=1)) FROM audit_events\n").strip()
    else:
        audit_head = "absent"
    if audit_head != manifest.get("audit_head"):
        raise SystemExit(1)
except SystemExit:
    raise
except Exception:
    raise SystemExit(1)
print("data fingerprint identical to pinned backup manifest")
PYEOF
}

# 6. Readiness (<=120s) + smoke.
PORT=$(grep -oE '127.0.0.1:[0-9]+' "$TARGET/docker-compose.yml" | head -1 | cut -d: -f2)
PORT=${PORT:-18080}
READY=0
for i in $(seq 1 40); do
  if curl -sf "http://127.0.0.1:$PORT/api/health/ready" >/dev/null 2>&1; then READY=1; break; fi
  sleep 3
done
SMOKE="failed"
if [ "$READY" = "1" ]; then
  # Controlled internal acceptance entry (GPT round-3 smoke ruling): the
  # maintenance flag STAYS UP for the entire smoke - it is never lifted
  # before the release is accepted. The app lets requests carrying the
  # deployment-local bypass token (X-Maintenance-Bypass) through the
  # maintenance gate; every other caller keeps receiving 503, so no
  # external business request can enter an unaccepted release.
  if curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null \
     && curl -sf -H "X-Maintenance-Bypass: $BYPASS_TOKEN" "http://127.0.0.1:$PORT/api/public-config" >/dev/null; then
    SMOKE="ok"
    if [ "$PROFILE" = "sample" ]; then
      curl -sf -X POST "http://127.0.0.1:$PORT/api/auth/guest-login" \
        -H "X-Requested-With: XMLHttpRequest" -H "X-Maintenance-Bypass: $BYPASS_TOKEN" \
        -H "Content-Type: application/json" -d '{}' >/dev/null || SMOKE="guest-login-failed"
    fi
  fi
fi
RESULT="success"
SECURE_FLAG="false"
SCHEMA_AFTER=""
if [ "$SMOKE" = "ok" ]; then
  SCHEMA_AFTER=$(schema_hash || echo "")
else
  RESULT="failed"
  # Migration-state gate (M-02-R1 + R1a): stop the failed release first
  # so the data fingerprint is taken in the same quiesced state as the
  # pinned backup manifest. Never inferred from startup logs.
  (cd "$TARGET" && docker compose stop -t 30 app) || true
  SCHEMA_AFTER=$(schema_hash || echo "")
  MIGRATION_CLEAR=0
  # Route (a): schema summary identical AND full data fingerprint
  # identical to the pinned backup manifest.
  if [ -n "$SCHEMA_BEFORE" ] && [ -n "$SCHEMA_AFTER" ] && [ "$SCHEMA_AFTER" = "$SCHEMA_BEFORE" ] \
     && data_fingerprint_matches; then
    MIGRATION_CLEAR=1
  # Route (b): a verified compatibility proof naming the exact
  # post-failure schema hash. The post-failure hash must be a valid
  # non-empty SHA-256 (M-02-R1a): a failed summary query (empty
  # SCHEMA_AFTER) can never satisfy this route.
  elif [ -n "$FROM_SHA" ] && [[ "$SCHEMA_AFTER" =~ ^[0-9a-f]{64}$ ]] \
       && [ -f "$TARGET/schema-compat/$FROM_SHA.proof" ] \
       && grep -q "^schema_sha256=$SCHEMA_AFTER\$" "$TARGET/schema-compat/$FROM_SHA.proof" 2>/dev/null; then
    MIGRATION_CLEAR=1
  fi
  GATE_OK=1
  [ -f "$SNAP/RELEASE.json" ] || GATE_OK=0
  SNAP_SHA=""
  if [ "$GATE_OK" = "1" ]; then
    SNAP_SHA=$(python3 -c "import json; print(json.load(open('$SNAP/RELEASE.json'))['sha'])" 2>/dev/null || echo "")
    [ -n "$SNAP_SHA" ] || GATE_OK=0
  fi
  if [ "$GATE_OK" = "1" ] && [ "$PROFILE" = "product" ]; then
    # Full SHA + successful release + secure flag (M-02-R2).
    if ! grep -F "to=$SNAP_SHA" "$TARGET/releases.log" 2>/dev/null | grep "result=success" | grep -q "g1_01_secure=true"; then
      GATE_OK=0
    fi
  fi
  [ "$MIGRATION_CLEAR" = "1" ] || GATE_OK=0
  if [ "$GATE_OK" != "1" ]; then
    echo "smoke failed ($SMOKE); auto-rollback gates not met (migration_clear=$MIGRATION_CLEAR) - left in maintenance" >&2
    (cd "$TARGET" && BUILD_REVISION="$SHA" docker compose up -d >/dev/null 2>&1) || true
  elif (cd "$SNAP" && tar -cf - --exclude=".env" .) | (cd "$TARGET" && tar -xf -); then
    echo "smoke failed ($SMOKE); rolling back to snapshot $SNAP" >&2
    # M-02-R2b: the rollback build, the running containers and the
    # release record all carry the SNAPSHOT's SHA, never the failed
    # release's.
    if build_tree "$SNAP_SHA" >/dev/null 2>&1 && (cd "$TARGET" && BUILD_REVISION="$SNAP_SHA" docker compose up -d >/dev/null 2>&1); then
      for i in $(seq 1 40); do
        if curl -sf "http://127.0.0.1:$PORT/api/health/ready" >/dev/null 2>&1; then
          RESULT="failed_rolled_back"; break
        fi
        sleep 3
      done
    fi
  fi
  if [ "$RESULT" != "failed_rolled_back" ] && [ "$GATE_OK" = "1" ]; then
    echo "auto-rollback did not restore readiness; left in maintenance" >&2
    (cd "$TARGET" && BUILD_REVISION="$SHA" docker compose up -d >/dev/null 2>&1) || true
  fi
fi
if [ "$RESULT" = "success" ]; then SECURE_FLAG="true"; fi
echo "$(date -Is) from=${FROM_SHA:-none} to=$SHA operator=${USER:-root} backup=${BACKUP_ID:-none} result=$RESULT g1_01_secure=$SECURE_FLAG schema_before=${SCHEMA_BEFORE:-unknown} schema_after=${SCHEMA_AFTER:-unknown}" >> "$TARGET/releases.log"
if [ "$RESULT" = "success" ] || [ "$RESULT" = "failed_rolled_back" ]; then rm -f "$HOST_FLAG"; fi
echo "deploy $RESULT: $SHA (backup: ${BACKUP_ID:-none}, snapshot: $SNAP)"
# M-02-R2: any non-success outcome (including a successful auto-rollback)
# exits nonzero so callers never record the new release as deployed.
[ "$RESULT" = "success" ]
