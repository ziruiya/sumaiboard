#!/usr/bin/env bash
# Freeze-regression runner (reconstructed 2026-12-20; design:
# sumaiboard-harness-rebuild-design-20261220.md sections 4-1 and 5).
#
# Runs the suites of SUITES_FILE (default suites-all45.txt) serially
# (taskset 2 CPUs + nice, concurrency 1), each against a freshly
# booted isolated stack of its shape (main / g103 / fixa / fixd),
# with the anchor-store liveness proof recorded before every
# anchor-using suite. Raw per-suite logs and summary.tsv are written
# to EVIDENCE_DIR; dual counting is done by harness/aggregate/
# summarize.py (Method A = summary.tsv, Method B = raw-log recount).
#
# Required env: REPO_DIR (clone of this repository at the target
# commit), RUN_DIR (runtime dir for run secrets), EVIDENCE_DIR.
# Optional env: SUITES_FILE, ONLY (comma-separated suite ids),
# FAKETIME (default "2026-11-30 12:00:00"), APP_CPUS (default 0.5),
# SUITE_TIMEOUT (seconds, default 1800).
set -u
REPO_DIR=${REPO_DIR:?set REPO_DIR}
RUN_DIR=${RUN_DIR:?set RUN_DIR}
EVIDENCE_DIR=${EVIDENCE_DIR:?set EVIDENCE_DIR}
SUITES_FILE=${SUITES_FILE:-$REPO_DIR/harness/runner/suites-all45.txt}
FAKETIME=${FAKETIME:-"2026-11-30 12:00:00"}
APP_CPUS=${APP_CPUS:-0.5}
SUITE_TIMEOUT=${SUITE_TIMEOUT:-1800}
PRODUCT_IMAGE=sumaiboard-freeze-product:local
ONLY=${ONLY:-}

mkdir -p "$EVIDENCE_DIR/logs" "$RUN_DIR/secrets"
DRIVER="$EVIDENCE_DIR/driver.log"
SUMMARY="$EVIDENCE_DIR/summary.tsv"
: > "$DRIVER"
: > "$SUMMARY"
log() { echo "[$(date +%H:%M:%S)] $*" >> "$DRIVER"; }

log "RUN START repo=$REPO_DIR head=$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null) faketime=$FAKETIME app_cpus=$APP_CPUS"

# --- product image (derived per-stack images build on it) ----------
docker build -t "$PRODUCT_IMAGE" "$REPO_DIR" >> "$DRIVER" 2>&1
if [ $? -ne 0 ]; then log "PRODUCT IMAGE BUILD FAILED"; echo "BUILD FAILED" >> "$DRIVER"; exit 1; fi
log "product image built: $PRODUCT_IMAGE"
export PRODUCT_IMAGE
export BUILD_REVISION=$(git -C "$REPO_DIR" rev-parse HEAD)
export G104_CANDIDATE_TREE=$(git -C "$REPO_DIR" rev-parse "HEAD^{tree}")
export REPO_DIR FAKETIME APP_CPUS

# --- run secrets: anchor tokens + vendor test key (never in repo) --
python3 "$REPO_DIR/harness/anchor/setup_anchor_tokens.py" \
  --stack-dir "$RUN_DIR/secrets" --store-url http://127.0.0.1:19531 \
  --vendor >> "$DRIVER" 2>&1 || { log "SECRET SETUP FAILED"; exit 1; }
set -a
. "$RUN_DIR/secrets/anchor.env"
. "$RUN_DIR/secrets/vendor.env"
set +a
export VENDOR_STUB_KEY_FILE="$RUN_DIR/secrets/vendor-private.b64"
STORE_HASH=$(sha256sum "$REPO_DIR/harness/anchor/anchor_store.py" | cut -d" " -f1)
log "anchor store sha256=$STORE_HASH"

# --- suite-side fixture paths hardcoded in the suites --------------
# test_g106_b8.py reads docs/manual at /root/build/g106-b8/mod-c/repo
# and the vendor stub at /root/build/g106-b8/vendor-stub/;
# test_g103_schema.py reads passwords from /root/build/g103/.
mkdir -p /root/build/g106-b8/mod-c /root/build/g106-b8/vendor-stub /root/build/g103
ln -sfn "$REPO_DIR" /root/build/g106-b8/mod-c/repo
cp "$REPO_DIR/harness/vendor-stub/make_package.py" /root/build/g106-b8/vendor-stub/make_package.py
cp "$REPO_DIR/harness/stack/docker-compose.g103test.yml" /root/build/g103/docker-compose.g103test.yml
log "fixture paths deployed (mod-c symlink, vendor stub, g103 compose)"

wait_ready() { # $1=port $2=mode(health|demo)
  python3 - "$1" "$2" <<'PYEOF'
import json, sys, time, urllib.request
port, mode = sys.argv[1], sys.argv[2]
deadline = time.time() + 420
while time.time() < deadline:
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/health", timeout=5) as r:
            data = json.loads(r.read().decode() or "{}")
        if data.get("db") == "ok":
            if mode == "health":
                sys.exit(0)
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/auth/demo-login",
                data=json.dumps({"account_id": 2}).encode(),
                method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("X-Requested-With", "XMLHttpRequest")
            req.add_header("Origin", f"http://127.0.0.1:{port}")
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    if r.status == 200:
                        sys.exit(0)
            except Exception:
                pass
    except Exception:
        pass
    time.sleep(3)
sys.exit(1)
PYEOF
}

anchor_proof() { # $1=store port; writes ANCHOR-LIVE into driver log
  python3 - "$RUN_DIR/secrets/anchor-tokens.txt" "$1" <<'PYEOF' >> "$DRIVER" 2>&1
import sys, urllib.request
tokens = {}
with open(sys.argv[1]) as fh:
    for line in fh:
        if "=" in line:
            k, v = line.strip().split("=", 1)
            tokens[k.strip()] = v.strip()
url = f"http://127.0.0.1:{sys.argv[2]}/objects/harness-proof"
body = b"freeze-regression anchor liveness proof"
req = urllib.request.Request(url, data=body, method="PUT")
req.add_header("Authorization", "Bearer " + tokens["write"])
try:
    with urllib.request.urlopen(req, timeout=10) as r:
        put_status = r.status
except Exception as exc:
    print("ANCHOR-PROOF FAILED put:", exc)
    sys.exit(1)
req = urllib.request.Request(url, method="GET")
req.add_header("Authorization", "Bearer " + tokens["read"])
with urllib.request.urlopen(req, timeout=10) as r:
    got = r.read()
assert got == body, "anchor round-trip bytes differ"
print(f"anchor round-trip OK (PUT {put_status} -> GET bytes match)")
PYEOF
  if [ $? -eq 0 ]; then
    log "ANCHOR-LIVE store.py sha256=$STORE_HASH round-trip OK port=$1"
    return 0
  fi
  log "ANCHOR PROOF FAILED port=$1"
  return 1
}

# --- per-shape stack control ----------------------------------------
shape_env() { # $1=shape
  case "$1" in
    main)
      FREEZE_PROJECT=sumaiboard-g107freeze
      APP_IMAGE=sumaiboard-g107freeze-app:latest
      APP_CONTAINER=sumaiboard-g107freeze-app
      MYSQL_CONTAINER=sumaiboard-g107freeze-mysql
      STORE_CONTAINER=sumaiboard-g107freeze-anchorstore
      APP_PORT=18499; STORE_PORT=19531; STORE_RELAY_PORT=19631
      DB_NAME=sb_g104; DB_USER=sb_g104; DB_PASS=g104test-password
      MYSQL_ROOT_PASSWORD=freeze-root-password
      DEPLOYMENT_ID=sumaiboard-g107freeze
      PUBLIC_SAMPLE_MODE=true
      COMPOSE_FILE=$REPO_DIR/harness/stack/docker-compose.freeze.yml
      ;;
    fixa)
      FREEZE_PROJECT=sumaiboard-g107fixa
      APP_IMAGE=sumaiboard-g107fixa-app:latest
      APP_CONTAINER=sumaiboard-g107fixa-app
      MYSQL_CONTAINER=sumaiboard-g107fixa-mysql
      STORE_CONTAINER=sumaiboard-g107fixa-anchorstore
      APP_PORT=18599; STORE_PORT=19532; STORE_RELAY_PORT=19632
      DB_NAME=sb_g104; DB_USER=sb_g104; DB_PASS=g104test-password
      MYSQL_ROOT_PASSWORD=freeze-root-password
      DEPLOYMENT_ID=sumaiboard-g107fixa
      PUBLIC_SAMPLE_MODE=false
      COMPOSE_FILE=$REPO_DIR/harness/stack/docker-compose.freeze.yml
      ;;
    fixd)
      FREEZE_PROJECT=sumaiboard-g107fixd
      APP_IMAGE=sumaiboard-g107fixd-app:latest
      APP_CONTAINER=sumaiboard-g107fixd-app
      MYSQL_CONTAINER=sumaiboard-g107fixd-mysql
      STORE_CONTAINER=sumaiboard-g107fixd-anchorstore
      APP_PORT=18699; STORE_PORT=19533; STORE_RELAY_PORT=19633
      DB_NAME=sb_g104; DB_USER=sb_g104; DB_PASS=g104test-password
      MYSQL_ROOT_PASSWORD=freeze-root-password
      DEPLOYMENT_ID=sumaiboard-g107fixd
      PUBLIC_SAMPLE_MODE=true
      COMPOSE_FILE=$REPO_DIR/harness/stack/docker-compose.freeze.yml
      ;;
    g103)
      FREEZE_PROJECT=g103test
      APP_IMAGE=sumaiboard-g103test-app:latest
      APP_CONTAINER=g103test-app
      MYSQL_CONTAINER=g103test-mysql
      STORE_CONTAINER=""
      APP_PORT=18299; STORE_PORT=""; STORE_RELAY_PORT=""
      DB_NAME=sb_g103; DB_USER=sb_g103; DB_PASS=g103test-password
      MYSQL_ROOT_PASSWORD=g103test-root-password
      DEPLOYMENT_ID=sumaiboard-g103test
      PUBLIC_SAMPLE_MODE=true
      COMPOSE_FILE=$REPO_DIR/harness/stack/docker-compose.g103test.yml
      ;;
  esac
  export FREEZE_PROJECT APP_IMAGE APP_CONTAINER MYSQL_CONTAINER \
    STORE_CONTAINER APP_PORT STORE_PORT STORE_RELAY_PORT DB_NAME DB_USER DB_PASS \
    MYSQL_ROOT_PASSWORD DEPLOYMENT_ID COMPOSE_FILE PUBLIC_SAMPLE_MODE
}

suite_env() { # $1=shape: env for g104harness-bound suites
  case "$1" in
    g103) : ;;
    *)
      export G104_BASE="http://127.0.0.1:$APP_PORT"
      export G104_APP_CONTAINER=$APP_CONTAINER
      export G104_MYSQL_CONTAINER=$MYSQL_CONTAINER
      export G104_DB_NAME=$DB_NAME
      export G104_DB_USER=$DB_USER
      export G104_DB_PASS=$DB_PASS
      export G104_DEPLOYMENT_ID=$DEPLOYMENT_ID
      export G106_B8_TOKENS_FILE="$RUN_DIR/secrets/anchor-tokens.txt"
      export G106_B8_REPO="$REPO_DIR"
      ;;
  esac
}

grant_process() { # app DB user needs PROCESS to see innodb_trx
  docker exec "$MYSQL_CONTAINER" mysql -uroot -p"$MYSQL_ROOT_PASSWORD" \
    -e "GRANT PROCESS ON *.* TO '$DB_USER'@'%'; FLUSH PRIVILEGES;" \
    >> "$DRIVER" 2>&1
}

run_suite() { # $1=id $2=file $3=shape
  local id=$1 file=$2 shape=$3
  local slog="$EVIDENCE_DIR/logs/$id.log"
  shape_env "$shape"
  log "START $id ($file) stack=$shape project=$FREEZE_PROJECT"
  docker compose -p "$FREEZE_PROJECT" -f "$COMPOSE_FILE" up -d --build >> "$DRIVER" 2>&1
  if [ $? -ne 0 ]; then
    log "STACK UP FAILED $id"
    echo "STACK-UP-FAILED" > "$slog"
    printf "%s\t0\t0\tstack-up-failed\n" "$id" >> "$SUMMARY"
    docker compose -p "$FREEZE_PROJECT" -f "$COMPOSE_FILE" down -v >> "$DRIVER" 2>&1
    return
  fi
  local mode=demo
  [ "$shape" = "g103" ] && mode=health
  if ! wait_ready "$APP_PORT" "$mode"; then
    log "STACK NOT READY $id port=$APP_PORT"
    docker compose -p "$FREEZE_PROJECT" -f "$COMPOSE_FILE" logs >> "$DRIVER" 2>&1
    echo "STACK-NOT-READY" > "$slog"
    printf "%s\t0\t0\tnot-ready\n" "$id" >> "$SUMMARY"
    docker compose -p "$FREEZE_PROJECT" -f "$COMPOSE_FILE" down -v >> "$DRIVER" 2>&1
    return
  fi
  if ! grant_process; then
    log "GRANT PROCESS FAILED $id"
    echo "GRANT-PROCESS-FAILED" > "$slog"
    printf "%s\t0\t0\tgrant-failed\n" "$id" >> "$SUMMARY"
    docker compose -p "$FREEZE_PROJECT" -f "$COMPOSE_FILE" down -v >> "$DRIVER" 2>&1
    return
  fi
  log "db grants OK $id (PROCESS for $DB_USER)"
  : > "$slog"
  if [ -n "$STORE_PORT" ]; then
    if anchor_proof "$STORE_PORT"; then
      echo "ANCHOR-LIVE store.py sha256=$STORE_HASH" >> "$slog"
    else
      log "ABORT $id (anchor proof failed)"
      printf "%s\t0\t0\tanchor-proof-failed\n" "$id" >> "$SUMMARY"
      docker compose -p "$FREEZE_PROJECT" -f "$COMPOSE_FILE" down -v >> "$DRIVER" 2>&1
      return
    fi
  fi
  suite_env "$shape"
  ( cd "$REPO_DIR/tests/live" && timeout "$SUITE_TIMEOUT" \
      taskset -c 0,1 nice -n 10 python3 "$file" ) >> "$slog" 2>&1
  local rc=$?
  local p f
  p=$(grep -c '^PASS ' "$slog" || true); p=${p:-0}
  f=$(grep -c '^FAIL ' "$slog" || true); f=${f:-0}
  printf "%s\t%s\t%s\t%s\n" "$id" "$p" "$f" "$rc" >> "$SUMMARY"
  log "DONE $id pass=$p fail=$f exit=$rc"
  docker compose -p "$FREEZE_PROJECT" -f "$COMPOSE_FILE" down -v >> "$DRIVER" 2>&1
}

# --- main loop -------------------------------------------------------
while IFS=$'\t' read -r sid sfile sshape; do
  case "$sid" in ''|'#'*) continue;; esac
  if [ -n "$ONLY" ]; then
    case ",$ONLY," in *",$sid,"*) ;; *) continue;; esac
  fi
  run_suite "$sid" "$sfile" "$sshape"
done < "$SUITES_FILE"

log "RUN ALL DONE"
echo "FREEZE-REGRESSION-ALL-DONE" >> "$DRIVER"
