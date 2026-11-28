#!/bin/bash
# Isolation preflight (spec 6): HARD refuse on overlap. Judged on realpaths,
# credentials, key fingerprints and the RENDERED compose configuration, not
# on name strings.
# Usage: preflight-isolation.sh --env <deployment .env> [--other-env <other .env>]... [--render-dir <dir>]
#
# Rework (GPT round-2, M-11): deploy.sh passes --other-env for every other
# SumaiBoard deployment inventoried on the host; cross-deployment checks
# execute for each of them.
# Rework (GPT round-3, M-11-R1):
#  - cross-deployment storage roots are compared as a FULL matrix (every
#    root of this deployment against every root of the other), not only
#    same-type pairs;
#  - named volumes are resolved from the rendered configuration: equal
#    resolved volume names across deployments (with different project
#    names, so the name cannot be project-generated on both sides) mean
#    an explicit name or an external volume on at least one side -> the
#    volume is shared -> refuse. Equal compose project names and equal
#    published host ports are likewise refused;
#  - when --render-dir is given (deploy's staged new tree), THIS
#    deployment's rendered configuration is taken from that directory
#    (interpolated with --env), so the isolation check covers the
#    configuration about to be installed, not only the old one;
#  - a deployment whose rendered configuration cannot be obtained fails
#    the check closed instead of being skipped.
# Rework (GPT round-4, M-11-R1a):
#  - the staged tree is rendered with the FINAL deployment directory as
#    the compose project directory, so relative bind sources resolve to
#    the paths the deployment will actually use (not the mktemp staging
#    dir) and the project name is the real one;
#  - rendered bind sources are compared as real host resources: any
#    realpath equality or parent/child overlap between this deployment's
#    and another deployment's bind sources is refused (previously only
#    exact string-set intersection was checked). Only rendered host bind
#    sources participate - container-internal paths never count.
set -euo pipefail
ENV_FILE=""; OTHER_ENVS=(); RENDER_DIR=""
while [ $# -gt 0 ]; do
  case "$1" in
    --env) ENV_FILE="$2"; shift 2;;
    --other-env) OTHER_ENVS+=("$2"); shift 2;;
    --render-dir) RENDER_DIR="$2"; shift 2;;
    *) echo "unknown arg: $1" >&2; exit 2;;
  esac
done
[ -n "$ENV_FILE" ] && [ -f "$ENV_FILE" ] || { echo "--env <file> required" >&2; exit 2; }
fail() { echo "PREFLIGHT REFUSED: $1" >&2; exit 1; }
getv() { grep -E "^$2=" "$1" | tail -1 | cut -d= -f2- || true; }

ATTACH=$(getv "$ENV_FILE" ATTACHMENT_STORAGE_DIR); REFERRAL=$(getv "$ENV_FILE" REFERRAL_STORAGE_DIR); BACKUP=$(getv "$ENV_FILE" BACKUP_DIR)
[ -n "$ATTACH" ] || fail "ATTACHMENT_STORAGE_DIR is empty"
[ -n "$BACKUP" ] || fail "BACKUP_DIR is empty"
python3 - "$ATTACH" "$REFERRAL" "$BACKUP" <<'PYEOF' || fail "storage roots overlap (realpath/parent-child)"
import os, sys
roots = [os.path.realpath(p) for p in sys.argv[1:] if p]
for i, a in enumerate(roots):
    for b in roots[i + 1:]:
        if a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep):
            raise SystemExit(f"overlap: {a} vs {b}")
PYEOF

# Rendered compose configuration of a deployment dir as JSON. Fails
# (nonzero) when the configuration cannot be rendered - callers treat
# that as a hard refusal (M-11-R1).
# With $3 (project directory), the compose file is taken from $1 but
# rendered AS IF installed in $3 (M-11-R1a): relative bind sources and
# the project name resolve against the final deployment directory.
rendered_json() { # $1 = dir, $2 = env file to interpolate with, $3 = optional project directory
  local dir="$1" envf="$2" projdir="${3:-}"
  if [ -n "$projdir" ]; then
    docker compose --project-directory "$projdir" -f "$dir/docker-compose.yml" \
      --env-file "$envf" config --format json 2>/dev/null \
      | python3 -c "import json, sys; json.dump(json.load(sys.stdin), sys.stdout)" 2>/dev/null
  else
    (cd "$dir" && docker compose --env-file "$envf" config --format json 2>/dev/null) \
      | python3 -c "import json, sys; json.dump(json.load(sys.stdin), sys.stdout)" 2>/dev/null
  fi
}
# Facts extracted from a rendered config: project name, bind sources,
# resolved volume names, published host ports (one JSON object).
config_facts() { # $1 = rendered config JSON
  python3 -c "
import json, sys
cfg = json.loads(sys.argv[1])
binds, vols, ports = set(), set(), set()
for svc in (cfg.get('services') or {}).values():
    for vol in svc.get('volumes') or []:
        if vol.get('type') == 'bind' and vol.get('source'):
            binds.add(vol['source'])
    for p in svc.get('ports') or []:
        if p.get('published'):
            ports.add(str(p['published']))
for v in (cfg.get('volumes') or {}).values():
    if v.get('name'):
        vols.add(v['name'])
print(json.dumps({'project': cfg.get('name'), 'binds': sorted(binds),
                  'volumes': sorted(vols), 'ports': sorted(ports)}))
" "$1"
}

DEPLOY_DIR="$(cd "$(dirname "$ENV_FILE")" && pwd)"
MY_RENDER_DIR="${RENDER_DIR:-$DEPLOY_DIR}"
if [ -n "$RENDER_DIR" ]; then
  # M-11-R1a: render the staged tree against the FINAL deployment
  # directory (project directory = the target), never against the
  # mktemp staging dir - the check must prove isolation of the
  # environment about to be installed, not of a temporary one.
  MY_JSON=$(rendered_json "$RENDER_DIR" "$ENV_FILE" "$DEPLOY_DIR") || fail "docker compose config does not render for $RENDER_DIR (as installed in $DEPLOY_DIR)"
else
  MY_JSON=$(rendered_json "$DEPLOY_DIR" "$ENV_FILE") || fail "docker compose config does not render for $DEPLOY_DIR"
fi
[ -n "$MY_JSON" ] || fail "could not render compose config for $MY_RENDER_DIR"
MY_FACTS=$(config_facts "$MY_JSON") || fail "could not extract rendered facts for $MY_RENDER_DIR"
echo "compose renders OK for $MY_RENDER_DIR; facts: $MY_FACTS"

for OTHER_ENV in "${OTHER_ENVS[@]}"; do
  [ -f "$OTHER_ENV" ] || fail "other deployment env not readable: $OTHER_ENV"
  # DB credentials must be independent (spec 6): password differs.
  [ "$(getv "$ENV_FILE" DB_PASSWORD)" != "$(getv "$OTHER_ENV" DB_PASSWORD)" ] || fail "DB password shared with $OTHER_ENV"
  [ "$(getv "$ENV_FILE" MYSQL_ROOT_PASSWORD)" != "$(getv "$OTHER_ENV" MYSQL_ROOT_PASSWORD)" ] || fail "MySQL root password shared with $OTHER_ENV"
  # MFA key fingerprint must differ.
  K1=$(getv "$ENV_FILE" MFA_ENCRYPTION_KEY); K2=$(getv "$OTHER_ENV" MFA_ENCRYPTION_KEY)
  if [ -n "$K1" ] && [ -n "$K2" ]; then
    FP1=$(printf '%s' "$K1" | sha256sum | cut -c1-16); FP2=$(printf '%s' "$K2" | sha256sum | cut -c1-16)
    [ "$FP1" != "$FP2" ] || fail "MFA key fingerprint shared with $OTHER_ENV"
  fi
  # Storage roots: FULL cross-type matrix (M-11-R1) - every root of this
  # deployment against every root of the other deployment.
  python3 - "$BACKUP" "$ATTACH" "$REFERRAL" \
            "$(getv "$OTHER_ENV" BACKUP_DIR)" "$(getv "$OTHER_ENV" ATTACHMENT_STORAGE_DIR)" "$(getv "$OTHER_ENV" REFERRAL_STORAGE_DIR)" \
            "$OTHER_ENV" <<'PYEOF' || fail "cross-deployment path overlap with $OTHER_ENV"
import os, sys
mine = [os.path.realpath(p) for p in sys.argv[1:4] if p]
other = [os.path.realpath(p) for p in sys.argv[4:7] if p]
for a in mine:
    for b in other:
        if a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep):
            raise SystemExit(f"overlap: {a} vs {b} (other={sys.argv[7]})")
PYEOF
  # Rendered configuration comparison (M-11-R1): project name, bind
  # sources, resolved volume names, published ports. The other
  # deployment's rendered config MUST be obtainable - fail closed.
  OTHER_DIR="$(cd "$(dirname "$OTHER_ENV")" && pwd)"
  OTHER_JSON=$(rendered_json "$OTHER_DIR" "$OTHER_ENV") || fail "docker compose config does not render for other deployment $OTHER_DIR"
  [ -n "$OTHER_JSON" ] || fail "could not render compose config for other deployment $OTHER_DIR"
  OTHER_FACTS=$(config_facts "$OTHER_JSON") || fail "could not extract rendered facts for other deployment $OTHER_DIR"
  python3 - "$MY_FACTS" "$OTHER_FACTS" "$OTHER_DIR" <<'PYEOF' || fail "rendered configuration collides with $OTHER_DIR"
import json, os, sys
mine, other, odir = json.loads(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3]
if mine.get("project") and mine.get("project") == other.get("project"):
    raise SystemExit(f"compose project name shared: {mine['project']} (other={odir})")
# M-11-R1a: bind sources are real host resources - compare by realpath
# with parent/child overlap semantics (same rule as the storage-root
# matrix), not by exact string intersection.
for a in mine["binds"]:
    for b in other["binds"]:
        ra, rb = os.path.realpath(a), os.path.realpath(b)
        if ra == rb or ra.startswith(rb + os.sep) or rb.startswith(ra + os.sep):
            raise SystemExit(f"rendered bind-mount source overlaps with {odir}: {a} vs {b} (realpath {ra} vs {rb})")
# Equal resolved volume names with different project names cannot be
# project-generated on both sides: at least one side declared the name
# explicitly or the volume is external -> shared volume -> refuse.
shared_vol = sorted(set(mine["volumes"]) & set(other["volumes"]))
if shared_vol:
    raise SystemExit(f"resolved volume name shared with {odir} (explicit/external volume): {shared_vol}")
shared_ports = sorted(set(mine["ports"]) & set(other["ports"]))
if shared_ports:
    raise SystemExit(f"published host port shared with {odir}: {shared_ports}")
PYEOF
  echo "cross-deployment checks OK vs $OTHER_ENV"
done
echo "preflight-isolation: OK"
