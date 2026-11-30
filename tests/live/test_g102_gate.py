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
       VALUES (1, 1, 2, 1, 2, '2026-04-01', NULL, 'FIXTURE', 4, 4),
              (1, 1, 3, 1, 2, '2026-04-01', NULL, 'FIXTURE', 4, 4)""")
sql("UPDATE units SET share_mode='EXPLICIT' WHERE id=1")
status, body = finance.call("POST", "/api/rental/settlements/generate", {
    "management_contract_id": 2, "settlement_month": "2026-11"})
print("generate with shared period:", status, str(body)[:140])
if status != 422:
    failures.append("gate-generate")

sql("DELETE FROM ownership_shares WHERE acquisition_reason='FIXTURE'")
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
           VALUES (1, 1, 2, 1, 2, '2026-04-01', NULL, 'FIXTURE', 4, 4),
                  (1, 1, 3, 1, 2, '2026-04-01', NULL, 'FIXTURE', 4, 4)""")
    sql("UPDATE units SET share_mode='EXPLICIT' WHERE id=1")
    status, body = finance.call(
        "POST", f"/api/rental/settlements/{settlement_id}/finalize",
        {"version": version})
    print("finalize with shared period:", status, str(body)[:140])
    if status != 422:
        failures.append("gate-finalize")
    sql("DELETE FROM ownership_shares WHERE acquisition_reason='FIXTURE'")
    sql("UPDATE units SET share_mode='LEGACY_SINGLE' WHERE id=1")
    status, body = finance.call(
        "POST", f"/api/rental/settlements/{settlement_id}/finalize",
        {"version": version})
    print("finalize after cleanup:", status, str(body)[:140])
    if status != 200:
        failures.append("finalize-ok")

print("FAILURES:", failures)
sys.exit(1 if failures else 0)
