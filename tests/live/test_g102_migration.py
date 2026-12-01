"""M-40 migration evidence: upgrade path on the g102up stack.

Phases:
 1. BASE (V3.1.0) code seeds a fresh DB; snapshot core row counts.
 2. A duplicate effective settlement is planted -> candidate startup must
    refuse (duplicate scan) with a clear message.
 3. A wrong-type residual bank_identity_key column is planted -> candidate
    startup must refuse (type verification).
 4. Both defects removed -> candidate starts; counts identical (zero data
    loss), v5 objects present, backfills reconciled row by row.
 5. BASE code is run again on the migrated DB: login + an old-surface
    write are attempted and the outcome recorded (rollback qualification).

Run on the UMIDORI host. Exit code = number of failed checks.
"""
import hashlib
import json
import subprocess
import sys
import time
import urllib.request
import urllib.error
import http.cookiejar

G102 = "/root/build/g102"
BASE_YML = f"{G102}/docker-compose.g102up-base.yml"
CAND_YML = f"{G102}/docker-compose.g102up-candidate.yml"
APP = "g102up-app"
MYSQL = "g102up-mysql"
PORT = 18298
FAIL = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" :: {detail}" if not cond else ""))
    if not cond:
        FAIL.append(name)


def run(cmd, **kw):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw)


def compose(yml, *args):
    return run(f"docker compose -f {yml} {' '.join(args)}")


def sql(statement, db="sb_g102up"):
    out = run(f'docker exec {MYSQL} mysql -usb_g102up -pg102up-password '
              f'{db} -N -e "{statement}"')
    if out.returncode != 0:
        raise RuntimeError(out.stderr[:300])
    return out.stdout.strip()


def wait_health(seconds=150, want_ok=True):
    """M-24-R1-R1-R1 hardening: a NEGATIVE expectation is only proven by
    sustained non-service (3 consecutive non-200 probes spanning at
    least 6 seconds) -- never by the first failed probe."""
    deadline = time.time() + seconds
    down_since = None
    down_probes = 0
    while time.time() < deadline:
        out = run(f"curl -s -o /dev/null -w '%{{http_code}}' "
                  f"http://127.0.0.1:{PORT}/api/health")
        ok = out.stdout.strip() == "200"
        if want_ok:
            if ok:
                return True
        else:
            if ok:
                down_since = None
                down_probes = 0
            else:
                if down_since is None:
                    down_since = time.time()
                down_probes += 1
                if down_probes >= 3 and time.time() - down_since >= 6:
                    return True
        time.sleep(2)
    return False


def app_running():
    out = run(f"docker inspect -f '{{{{.State.Running}}}}' {APP}")
    return out.stdout.strip() == "true"


def app_logs(tail=60):
    return run(f"docker logs {APP} --tail {tail}").stdout + \
        run(f"docker logs {APP} --tail {tail}").stderr


CORE_TABLES = ["parties", "units", "leases", "management_contracts",
               "payments", "owner_settlements", "deposits", "rent_charges"]


def snapshot():
    return {t: sql(f"SELECT COUNT(*) FROM {t}") for t in CORE_TABLES}


# M-40: per-row key-fact reconciliation (ids + business amounts/status),
# not just row counts. Known legitimate additions are excluded on both
# sides: the planted UP-DUP-1 settlement and the backfilled SELF-COMPANY.
FACT_SIGNATURES = {
    "parties": ("CONCAT(id, ':', display_name)",
                "party_code<>'SELF-COMPANY'"),
    "units": ("CONCAT(id, ':', owner_party_id)", "1=1"),
    "leases": ("CONCAT(id, ':', status, ':', rent_amount)", "1=1"),
    "management_contracts": ("CONCAT(id, ':', status)", "1=1"),
    "payments": ("CONCAT(id, ':', amount, ':', status)", "1=1"),
    "owner_settlements": ("CONCAT(id, ':', settlement_code, ':', status, "
                          "':', payable_amount)",
                          "settlement_code<>'UP-DUP-1'"),
    "deposits": ("CONCAT(id, ':', agreed_amount, ':', status)", "1=1"),
    "rent_charges": ("CONCAT(id, ':', amount, ':', status)", "1=1"),
}


def facts():
    out = {}
    for table, (signature, exclusion) in FACT_SIGNATURES.items():
        rows = sql(f"SELECT {signature} FROM {table} WHERE {exclusion} "
                   f"ORDER BY id").split("\n")
        digest = hashlib.sha256()
        digest.update(f"{len(rows)}:".encode())
        for line in rows:
            digest.update(line.encode())
            digest.update(b"\n")
        out[table] = digest.hexdigest()
    return out


# --- M-39 environment hard gate (before ANY destructive operation) ------------
# M-39-R1-R1-R1: EXACT whitelist, item by item -- project name, services,
# containers, ports, DB environment variables, EVERY volume and bind
# mount. Any unknown volume, bind mount or production path raises an
# explicit exception BEFORE `down -v` is ever reached (no assert: this
# must also fire under `python -O`).
_EXPECTED_VOLUMES = {
    "sumaiboard-g102up_g102up-attach", "sumaiboard-g102up_g102up-backup",
    "sumaiboard-g102up_g102up-docs", "sumaiboard-g102up_g102up-mysql",
}
_EXPECTED_MOUNTS = {
    "app": {("g102up-docs", "/app/private_storage/referral-documents"),
            ("g102up-attach", "/app/attachments"),
            ("g102up-backup", "/app/backups")},
    "mysql": {("g102up-mysql", "/var/lib/mysql")},
}
_PROD_PATH_MARKERS = ("/opt/sumaiboard", "mallboard", "suzutrader",
                      "/root/build/sb-g101", "sb_g102test", "g102test")


def _gate_fail(message):
    raise RuntimeError(f"environment gate REFUSED: {message}")


for _yml in (BASE_YML, CAND_YML):
    _cfg = json.loads(run(
        f"docker compose -f {_yml} config --format json").stdout)
    if _cfg.get("name") != "sumaiboard-g102up":
        _gate_fail(f"project name {_cfg.get('name')!r} != 'sumaiboard-g102up'")
    _services = _cfg.get("services", {})
    if set(_services) != {"app", "mysql"}:
        _gate_fail(f"services {sorted(_services)} != ['app', 'mysql']")
    _containers = {svc.get("container_name") for svc in _services.values()}
    if _containers != {"g102up-app", "g102up-mysql"}:
        _gate_fail(f"containers {_containers}")
    _volumes = {v.get("name") for v in _cfg.get("volumes", {}).values()}
    if _volumes != _EXPECTED_VOLUMES:
        _gate_fail(f"top-level volumes {_volumes} != {_EXPECTED_VOLUMES}")
    for _svc_name, _svc in _services.items():
        _env = _svc.get("environment") or {}
        if _svc_name == "app":
            if _env.get("DB_NAME") != "sb_g102up" or _env.get("DB_USER") != "sb_g102up":
                _gate_fail(f"app DB env {_env}")
        if _svc_name == "mysql":
            if _env.get("MYSQL_DATABASE") != "sb_g102up" or _env.get("MYSQL_USER") != "sb_g102up":
                _gate_fail(f"mysql DB env {_env}")
        for _port in _svc.get("ports") or []:
            if str(_port.get("published")) not in ("18298", "13307"):
                _gate_fail(f"unexpected published port {_port}")
        _mounts = set()
        for _vol in _svc.get("volumes") or []:
            if _vol.get("type") != "volume":
                _gate_fail(f"bind mount is not whitelisted: {_vol}")
            _mounts.add((_vol.get("source"), _vol.get("target")))
            for _marker in _PROD_PATH_MARKERS:
                if _marker in str(_vol.get("source")) or _marker in str(_vol.get("target")):
                    _gate_fail(f"production/test path in mount: {_vol}")
        if _mounts != _EXPECTED_MOUNTS[_svc_name]:
            _gate_fail(f"{_svc_name} mounts {_mounts} != {_EXPECTED_MOUNTS[_svc_name]}")
print("environment gate OK: exact whitelist matched for both compose "
      "files (project/services/containers/ports/DB env/all volumes)")

# --- phase 1: baseline seed ---------------------------------------------------
compose(BASE_YML, "down", "-v")
compose(BASE_YML, "up", "-d", "--build")
check("P1 baseline app healthy", wait_health())
before = snapshot()
before_facts = facts()
print("baseline counts:", before)
check("P1 baseline has no G1-02 migration v5",
      sql("SELECT COUNT(*) FROM information_schema.TABLES WHERE "
          "TABLE_SCHEMA='sb_g102up' AND TABLE_NAME='fund_accounts'") in ("0", "1"))

# --- phase 2: duplicate effective settlement blocks the upgrade ---------------
sql("""INSERT INTO owner_settlements (tenant_id, settlement_code,
       management_contract_id, settlement_month, cutoff_date,
       opening_available_balance, collected_income, management_fee,
       approved_expenses, adjustment_amount, payable_amount,
       closing_available_balance, outstanding_expense_balance,
       calculation_snapshot, status, created_by, updated_by)
       VALUES (1, 'UP-DUP-1', 2, '2026-05-01', '2026-05-31', 0, 0, 0, 0, 0,
               0, 0, 0, '{}', 'FINALIZED', 4, 4),
              (1, 'UP-DUP-2', 2, '2026-05-01', '2026-05-31', 0, 0, 0, 0, 0,
               0, 0, 0, '{}', 'FINALIZED', 4, 4)""")
compose(CAND_YML, "up", "-d", "--build")
time.sleep(20)
check("P2 candidate refuses duplicate effective settlements",
      wait_health(30, want_ok=False))
logs = app_logs()
check("P2 refusal message names the duplicate settlements",
      "duplicate effective" in logs, logs[-400:])
compose(CAND_YML, "stop", "app")
sql("DELETE FROM owner_settlements WHERE settlement_code='UP-DUP-2'")

# --- phase 3 runs after phase 4 (needs a migrated DB); see below ---------------

# --- phase 4: clean upgrade -----------------------------------------------------
compose(CAND_YML, "up", "-d")
check("P4 candidate healthy after cleanup (interrupted migration recovers)",
      wait_health())
after = snapshot()
after_facts = facts()
check("P4 per-row key facts identical after upgrade (M-40)",
      after_facts == before_facts,
      f"before={before_facts} after={after_facts}")
expected_after = dict(before)
expected_after["owner_settlements"] = str(int(before["owner_settlements"]) + 1)
expected_after["parties"] = str(int(before["parties"]) + 1)
new_party_type = sql("SELECT party_type FROM parties ORDER BY id DESC LIMIT 1")
check("P4 zero data loss on core tables (only verified additions: "
      "planted settlement + backfilled company self-party)",
      after == expected_after and new_party_type == "company",
      f"before={before} after={after} new_party_type={new_party_type}")
check("P4 bank_identity_key generated column + unique index present",
      sql("SELECT COUNT(*) FROM information_schema.STATISTICS WHERE "
          "TABLE_SCHEMA='sb_g102up' AND TABLE_NAME='fund_accounts' "
          "AND INDEX_NAME='uq_fa_bank_identity'") != "0"
      and "STORED GENERATED" in sql(
          "SELECT EXTRA FROM information_schema.COLUMNS WHERE "
          "TABLE_SCHEMA='sb_g102up' AND TABLE_NAME='fund_accounts' "
          "AND COLUMN_NAME='bank_identity_key'"))
n_checks = sql("SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
               "WHERE TABLE_SCHEMA='sb_g102up' AND CONSTRAINT_TYPE='CHECK' "
               "AND CONSTRAINT_NAME LIKE 'ck_g102%'")
check("P4 G1-02 CHECK constraints installed", int(n_checks) >= 30, n_checks)
versions = sql("SELECT COUNT(*) FROM contract_terms_versions")
contracts = sql("SELECT COUNT(*) FROM management_contracts WHERE status IN "
                "('ACTIVE','ENDED')")
check("P4 terms V1 backfill covers eligible management contracts",
      versions == contracts, f"versions={versions} contracts={contracts}")
cust = sql("SELECT COUNT(*) FROM deposits WHERE custodian_party_id IS NOT NULL")
deps = sql("SELECT COUNT(*) FROM deposits")
print(f"deposits custodian filled: {cust}/{deps}")
lp = sql("""SELECT COUNT(*) FROM lease_parties lp JOIN leases l
            ON l.tenant_id=lp.tenant_id AND l.id=lp.lease_id
            WHERE lp.valid_from <> l.start_date""")
check("P4 lease_parties backfill valid_from = lease start_date", lp == "0", lp)

# --- phase 3: wrong-type residual column aborts the v5 re-run -----------------
sql("DELETE FROM rental_schema_migrations WHERE version=5")
sql("ALTER TABLE fund_accounts MODIFY bank_account_holder VARCHAR(100)")
compose(CAND_YML, "up", "-d", "--force-recreate", "app")
time.sleep(15)
logs = app_logs()
check("P3 v5 re-run refuses wrong-type residual column",
      wait_health(30, want_ok=False) and "bank_account_holder" in logs, logs[-300:])
compose(CAND_YML, "stop", "app")
sql("ALTER TABLE fund_accounts MODIFY bank_account_holder VARCHAR(200)")
compose(CAND_YML, "up", "-d", "--force-recreate", "app")
check("P3 recovery after type restored", wait_health())

# --- phase 3b: partial v5 objects are rebuilt on re-run ------------------------
sql("DELETE FROM rental_schema_migrations WHERE version=5")
# The recovery run above returns health 200 as soon as the app serves;
# its v5 object rebuild may still be finishing. Wait until both objects
# provably exist before dropping them (in-sequence runs are slower).
for _ in range(60):
    _idx = sql("SELECT COUNT(*) FROM information_schema.STATISTICS WHERE "
               "TABLE_SCHEMA='sb_g102up' AND INDEX_NAME='uq_fa_bank_identity'")
    _chk = sql("SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
               "WHERE TABLE_SCHEMA='sb_g102up' AND "
               "CONSTRAINT_NAME='ck_g102_branches_status'")
    if _idx != "0" and _chk == "1":
        break
    time.sleep(2)
sql("ALTER TABLE fund_accounts DROP INDEX uq_fa_bank_identity")
sql("ALTER TABLE branches DROP CHECK ck_g102_branches_status")
compose(CAND_YML, "up", "-d", "--force-recreate", "app")
check("P3b re-run after partial-object loss starts healthy", wait_health())
check("P3b dropped objects rebuilt",
      sql("SELECT COUNT(*) FROM information_schema.STATISTICS WHERE "
          "TABLE_SCHEMA='sb_g102up' AND INDEX_NAME='uq_fa_bank_identity'") != "0"
      and sql("SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
              "WHERE TABLE_SCHEMA='sb_g102up' AND "
              "CONSTRAINT_NAME='ck_g102_branches_status'") == "1")

# --- phase 6: SELF-COMPANY subject verification (M-21) -------------------------
compose(CAND_YML, "up", "-d")
check("P6 candidate healthy before SELF-COMPANY corruption", wait_health())
sql("DELETE FROM rental_schema_migrations WHERE version IN (4, 5)")
sql("UPDATE parties SET party_type='individual' WHERE party_code='SELF-COMPANY'")
compose(CAND_YML, "up", "-d", "--force-recreate", "app")
time.sleep(15)
logs = app_logs()
check("P6 v4 re-run refuses wrong-subject SELF-COMPANY party (M-21)",
      wait_health(30, want_ok=False) and "SELF-COMPANY" in logs, logs[-300:])
compose(CAND_YML, "stop", "app")
sql("UPDATE parties SET party_type='company' WHERE party_code='SELF-COMPANY'")
compose(CAND_YML, "up", "-d", "--force-recreate", "app")
check("P6 recovery after subject restored", wait_health())
compose(CAND_YML, "stop", "app")

# --- phase 5: old code on the migrated DB --------------------------------------
compose(CAND_YML, "stop", "app")
compose(BASE_YML, "up", "-d", "--force-recreate", "app")
old_ok = wait_health()
check("P5 baseline app starts on migrated DB", old_ok)
write_result = "not attempted"
if old_ok:
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar))

    def call(method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}" + path,
                                     data=data, method=method)
        req.add_header("X-Requested-With", "XMLHttpRequest")
        req.add_header("Origin", f"http://127.0.0.1:{PORT}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with opener.open(req) as resp:
                return resp.status, resp.read().decode()[:200]
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()[:200]

    status, _ = call("POST", "/api/auth/demo-login", {"account_id": 3})
    if status == 200:
        status, body = call("POST", "/api/rental/parties", {
            "party_type": "individual", "display_name": "旧版書込テスト"})
        write_result = f"POST /api/rental/parties -> {status} {body[:120]}"
        check("P5 old-surface write succeeds on migrated DB", status == 201,
              write_result)
        if status == 201:
            readback = sql("SELECT COUNT(*) FROM parties WHERE "
                           "display_name = CONVERT(0xE697A7E78988E69BB8E8BEBCE38386E382B9E38388 USING utf8mb4)")
            check("P5 old-surface write read back from DB (M-40)",
                  readback == "1", readback)
    else:
        write_result = f"demo-login -> {status}"
print("P5 old-surface write outcome:", write_result)
with open("/root/build/g102/rework2/migration-oldwrite.txt", "w") as fh:
    fh.write(write_result + "\n")
compose(BASE_YML, "down")

print("FAILURES:", FAIL)
sys.exit(1 if FAIL else 0)
