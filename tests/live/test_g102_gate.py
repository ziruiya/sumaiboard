"""T14 re-run: share gate on settlement generate + finalize, correct route."""
import http.cookiejar
import json
import subprocess
import sys
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:18299"


def sql(statement):
    out = subprocess.run(
        ["docker", "exec", "g102test-mysql", "mysql", "-usb_g102",
         "-pg102test-password", "sb_g102", "-N", "-e", statement],
        capture_output=True, text=True)
    return out.stdout.strip()

_guard = subprocess.run(["docker", "exec", "g102test-app", "printenv",
                         "DEPLOYMENT_ID"], capture_output=True, text=True)
assert _guard.stdout.strip().startswith("sumaiboard-g102"), _guard.stdout
assert sql("SELECT DATABASE()") == "sb_g102"
print("environment guard OK")


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method)
        req.add_header("X-Requested-With", "XMLHttpRequest")
        req.add_header("Origin", BASE)
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with self.opener.open(req) as resp:
                return resp.status, json.loads(resp.read().decode() or "null")
        except urllib.error.HTTPError as error:
            raw = error.read().decode()
            try:
                return error.code, json.loads(raw or "null")
            except json.JSONDecodeError:
                return error.code, {"raw": raw}


finance = Client()
status, _ = finance.call("POST", "/api/auth/demo-login", {"account_id": 3})
assert status == 200

failures = []

# Gate blocks generate while a shared period exists (fixture shares).
sql("""INSERT INTO ownership_shares (tenant_id, unit_id, party_id,
       share_numerator, share_denominator, valid_from, valid_to,
       acquisition_reason, created_by, updated_by)
       VALUES (1, 1, 2, 1, 2, '2026-04-01', NULL, 'OTHER', 4, 4),
              (1, 1, 3, 1, 2, '2026-04-01', NULL, 'OTHER', 4, 4)""")
sql("UPDATE units SET share_mode='EXPLICIT' WHERE id=1")
status, body = finance.call("POST", "/api/rental/settlements/generate", {
    "management_contract_id": 2, "settlement_month": "2026-11"})
print("generate with shared period:", status, str(body)[:140])
if status != 422:
    failures.append("gate-generate")

sql("DELETE FROM ownership_shares WHERE acquisition_reason='OTHER' AND unit_id=1 AND party_id IN (2,3)")
sql("UPDATE units SET share_mode='LEGACY_SINGLE' WHERE id=1")
status, body = finance.call("POST", "/api/rental/settlements/generate", {
    "management_contract_id": 2, "settlement_month": "2026-11"})
print("generate after fixture cleanup:", status, str(body)[:140])
if status != 201:
    failures.append("generate-ok")
settlement_id = body.get("id") if status == 201 else None

# Full settlement flow regression on the test stack (baseline behaviour):
# submit (finance) -> approve (executive) -> finalize re-checks the gate.
if settlement_id:
    status, body = finance.call(
        "POST", f"/api/rental/settlements/{settlement_id}/submit",
        {"version": body["version"]})
    print("submit:", status, str(body)[:120])
    if status != 200:
        failures.append("submit")
    version = body["version"]
    exec_client = Client()
    exec_client.call("POST", "/api/auth/guest-login", {})
    status, body = exec_client.call(
        "POST", f"/api/rental/settlements/{settlement_id}/approve",
        {"version": version})
    print("approve:", status, str(body)[:120])
    if status != 200:
        failures.append("approve")
    version = body["version"]
    # Insert shared period again: finalize must now be blocked by the gate.
    sql("""INSERT INTO ownership_shares (tenant_id, unit_id, party_id,
           share_numerator, share_denominator, valid_from, valid_to,
           acquisition_reason, created_by, updated_by)
           VALUES (1, 1, 2, 1, 2, '2026-04-01', NULL, 'OTHER', 4, 4),
                  (1, 1, 3, 1, 2, '2026-04-01', NULL, 'OTHER', 4, 4)""")
    sql("UPDATE units SET share_mode='EXPLICIT' WHERE id=1")
    status, body = finance.call(
        "POST", f"/api/rental/settlements/{settlement_id}/finalize",
        {"version": version})
    print("finalize with shared period:", status, str(body)[:140])
    if status != 422:
        failures.append("gate-finalize")
    sql("DELETE FROM ownership_shares WHERE acquisition_reason='OTHER' AND unit_id=1 AND party_id IN (2,3)")
    sql("UPDATE units SET share_mode='LEGACY_SINGLE' WHERE id=1")
    status, body = finance.call(
        "POST", f"/api/rental/settlements/{settlement_id}/finalize",
        {"version": version})
    print("finalize after cleanup:", status, str(body)[:140])
    if status != 200:
        failures.append("finalize-ok")


# --- M-38 segment fixtures: each illegal class must fail closed -------------

def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name)
    if not condition:
        failures.append(name)
manager = Client()
_mstatus, _ = manager.call("POST", "/api/auth/demo-login", {"account_id": 2})
assert _mstatus == 200
unit_id = int(sql("SELECT unit_id FROM management_contract_units WHERE management_contract_id=2 LIMIT 1"))
seg_before = sql(f"SELECT COUNT(*) FROM ownership_shares WHERE unit_id={unit_id} AND valid_from='2026-11-01'")
status0, body0 = manager.call("PUT", f"/api/rental/g102/units/{unit_id}/shares", {
    "valid_from": "2026-11-01", "acquisition_reason": "OTHER", "shares": [
        {"party_id": 2, "numerator": 1, "denominator": 2}]})
check("segment sum != 1 rejected (not 500)", status0 == 422, str(status0))
check("segment sum rejection states the share reason (M-38)",
      "持分" in str(body0.get("detail", "")), str(body0)[:160])
status0, body0 = manager.call("PUT", f"/api/rental/g102/units/{unit_id}/shares", {
    "valid_from": "2026-11-01", "acquisition_reason": "OTHER", "shares": [
        {"party_id": 2, "numerator": 1, "denominator": 0}]})
check("zero denominator rejected (not 500)", status0 == 422, str(status0))
check("zero denominator rejection states the reason (M-38)",
      any(k in str(body0.get("detail", "")) for k in ("分母", "持分")),
      str(body0)[:160])
seg_after = sql(f"SELECT COUNT(*) FROM ownership_shares WHERE unit_id={unit_id} AND valid_from='2026-11-01'")
check("segment rejections have zero side effects (M-38)",
      seg_before == seg_after, f"{seg_before} -> {seg_after}")

# Blank coverage: a different unit whose only shares start in the future.
unit3 = int(sql("SELECT unit_id FROM management_contract_units WHERE management_contract_id=3 LIMIT 1"))
owner3 = sql("SELECT owner_party_id FROM units WHERE id=" + str(unit3))
sql(f"DELETE FROM ownership_shares WHERE unit_id={unit3}")
status0, _ = manager.call("PUT", f"/api/rental/g102/units/{unit3}/shares", {
    "valid_from": "2027-01-01", "acquisition_reason": "OTHER", "shares": [
        {"party_id": int(owner3), "numerator": 1, "denominator": 1}]})
check("future-only shares accepted as registration", status0 in (200, 201),
      str(status0))
count_before = sql("SELECT COUNT(*) FROM owner_settlements WHERE management_contract_id=3 AND settlement_month='2026-11-01'")
status, body = finance.call("POST", "/api/rental/settlements/generate",
                            {"management_contract_id": 3, "settlement_month": "2026-11"})
check("blank coverage (future-only) blocks with share reason",
      status == 422 and "持分" in str(body.get("detail", "")), str(body)[:160])
count_after = sql("SELECT COUNT(*) FROM owner_settlements WHERE management_contract_id=3 AND settlement_month='2026-11-01'")
check("blank coverage rejection has zero side effects",
      count_before == count_after, f"{count_before} -> {count_after}")
manager.call("PUT", f"/api/rental/g102/units/{unit3}/shares", {
    "valid_from": "2026-04-01", "acquisition_reason": "OTHER", "shares": [
        {"party_id": int(owner3), "numerator": 1, "denominator": 1}]})

print("FAILURES:", failures)
sys.exit(1 if failures else 0)
