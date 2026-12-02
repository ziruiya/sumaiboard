"""G1-03 B2 live tests: attribution, five states, allocation (section 4).

EX-07 items, EX-14 cash invariance across attribution -> advance
allocation -> maturity -> reversal, EX-15 concurrent allocation race,
five-state transitions with the evaluation-month rule, advance maturity
reclassification idempotency, the allocation precondition for
attribution changes, FINALIZED compensation corrections that leave the
original settlement untouched, and tenant refund cumulative limits
with liability decrease.

Runs against the isolated g103test stack (127.0.0.1:18299, DB sb_g103).
Exit code = number of failures.
"""
import base64
import http.cookiejar
import json
import subprocess
import sys
import threading
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:18299"
FAILURES = []


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name
          + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def sql(statement):
    out = subprocess.run(
        ["docker", "exec", "g103test-mysql", "mysql",
         "--default-character-set=utf8mb4", "-usb_g103",
         "-pg103test-password", "sb_g103", "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:120]}")
    return out.stdout.strip()


def sql_json(statement):
    raw = sql(statement + " -- json")
    return raw


def guard_environment():
    out = subprocess.run(["docker", "exec", "g103test-app", "printenv",
                          "DEPLOYMENT_ID"], capture_output=True, text=True)
    assert out.stdout.strip() == "sumaiboard-g103test", out.stdout
    assert sql("SELECT DATABASE()") == "sb_g103"
    print("environment guard OK")


class Client:
    def __init__(self):
        self._login = None
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None):
        # Under libfaketime the app's monotonic clock is frozen, so the
        # sample write limiter's 60s window never drains within a session.
        # Auth routes are exempt from the limiter: on 429, re-login to get
        # a fresh session bucket and retry (B3 harness fix, same as the
        # B3 suites).
        status, body = None, None
        for _attempt in range(6):
            status, body = self._call_once(method, path, payload)
            if status == 429 and self._login is not None:
                lmethod, lpath, lpayload = self._login
                self._call_once(lmethod, lpath, lpayload)
                continue
            return status, body
        return status, body

    def _call_once(self, method, path, payload=None):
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


def guest():
    client = Client()
    status, body = client.call("POST", "/api/auth/guest-login", {})
    assert status == 200, (status, body)
    client._login = ("POST", "/api/auth/guest-login", {})
    return client


def demo(account_id):
    client = Client()
    status, body = client.call("POST", "/api/auth/demo-login",
                               {"account_id": account_id})
    assert status == 200, (status, body)
    client._login = ("POST", "/api/auth/demo-login",
                     {"account_id": account_id})
    return client


def blockers_of(body):
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        return detail.get("blockers", [])
    return []


guard_environment()
# See test_g103_import.py: the seed's 2026-11 CLOSED / 2026-12 PREPARED
# rows are removed so November is the open working month for B2.
sql("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
exec1 = guest()   # user 4, executive
finance = demo(3)  # user 3, hq_finance
G103 = "/api/rental/g103"

CONTRACT = int(sql("""SELECT management_contract_id FROM rent_charges
                      WHERE status IN ('UNPAID','PARTIALLY_PAID')
                      GROUP BY management_contract_id
                      ORDER BY COUNT(*) DESC LIMIT 1"""))
TENANT_NAME = sql(f"""SELECT p.display_name FROM leases l
                      JOIN parties p ON p.id=l.tenant_party_id
                      JOIN rent_charges c ON c.lease_id=l.id
                      WHERE c.management_contract_id={CONTRACT} LIMIT 1""")
OTHER_CONTRACT = int(sql(f"""SELECT id FROM management_contracts
                             WHERE id<>{CONTRACT} AND status='ACTIVE'
                             LIMIT 1"""))

# --- fixtures: account, profile, charge clones -------------------------------
status, body = exec1.call("POST", f"{G103}/fund-accounts", {
    "account_code": "B2-ALLOC", "account_name": "B2消込口座",
    "account_type": "OWNER_FUNDS", "is_simulated": False,
    "bank_code": "0020", "branch_code": "020",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654321",
    "bank_account_holder": "ビーツー",
    "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
account_id = body["id"]
MAPPING = {"transaction_date": "取引日", "amount_in": "入金額",
           "amount_out": "出金額", "balance_after": "残高",
           "counterparty_name": "名義", "description": "摘要",
           "bank_transaction_ref": "取引ID"}
status, body = finance.call("POST", f"{G103}/bank-csv-profiles", {
    "bank_code": "0020", "profile_name": "B2消込行", "encoding": "UTF-8",
    "header_row_index": 0, "column_mapping": MAPPING,
    "date_format": "%Y/%m/%d", "amount_sign_rule": "IN_OUT_COLUMNS"})
profile_id = body["id"]
HEADER = "取引日,入金額,出金額,残高,名義,摘要,取引ID"


def make_payment(ref, date, amount, payer):
    csv_text = "\n".join([HEADER, f"{date},{amount},,{amount},{payer},家賃,{ref}"])
    status, body = finance.call("POST", f"{G103}/bank-imports", {
        "fund_account_id": account_id, "profile_id": profile_id,
        "filename": f"{ref}.csv",
        "content_base64": base64.b64encode(csv_text.encode()).decode()})
    assert status == 201 and not body["duplicate"], (status, body)
    file_id = body["file"]["id"]
    finance.call("POST", f"{G103}/bank-imports/{file_id}/precheck", {})
    s, b = finance.call("POST", f"{G103}/bank-imports/{file_id}/confirm", {})
    assert s == 200, (s, b)
    txn_id = int(sql(f"SELECT id FROM bank_transactions WHERE bank_transaction_ref='{ref}'"))
    finance.call("POST", f"{G103}/bank-transactions/{txn_id}/classify",
                 {"nature_kind": "RENT_COLLECTION"})
    status, body = finance.call("POST", f"{G103}/bank-transactions/{txn_id}/convert", {})
    assert status == 200, (status, body)
    return body["payment"]["id"], txn_id


def clone_charge(amount, service_month, tag):
    template = sql(f"""SELECT id FROM rent_charges
                       WHERE management_contract_id={CONTRACT}
                       ORDER BY id LIMIT 1""")
    cols = sql("""SET SESSION group_concat_max_len=100000;
              SELECT GROUP_CONCAT(column_name) FROM information_schema.columns
                  WHERE table_schema='sb_g103' AND table_name='rent_charges'
                    AND extra NOT LIKE '%GENERATED%' AND column_name<>'id'""")
    col_list = cols.split(",")
    overrides = {"amount": str(amount), "service_month": f"'{service_month}'",
                 "charge_code": f"'B2-{tag}'", "status": "'UNPAID'",
                 "source_reference": f"'B2-{tag}'",
                 "source_type": "'MANUAL'"}
    select_exprs = ", ".join(overrides.get(c, c) for c in col_list)
    sql(f"""INSERT INTO rent_charges ({cols}) SELECT {select_exprs}
            FROM rent_charges WHERE id={template}""")
    return int(sql(f"SELECT id FROM rent_charges WHERE charge_code='B2-{tag}'"))


def account_balance():
    return int(sql(f"""SELECT COALESCE(SUM(CASE direction WHEN 'IN'
                       THEN amount ELSE -amount END),0)
                       FROM fund_ledger_entries WHERE tenant_id=1
                         AND fund_account_id={account_id}"""))


def alloc_net(payment_id):
    return int(sql(f"""SELECT COALESCE(SUM(CASE WHEN reversal_of_id IS NULL
                       THEN amount ELSE -ABS(amount) END),0)
                       FROM payment_allocations WHERE payment_id={payment_id}"""))


def state_of(payment_id, eval_month=None):
    path = f"{G103}/payments/{payment_id}/state"
    if eval_month:
        path += f"?evaluation_month={eval_month}"
    status, body = finance.call("GET", path)
    assert status == 200, (status, body)
    return body


charge_a = clone_charge(40000, "2026-11-01", "CA")
charge_b = clone_charge(30000, "2026-11-01", "CB")
charge_future = clone_charge(20000, "2027-01-01", "CF")

# --- EX-07(2): unidentified funds are strictly isolated -----------------------
p1, _ = make_payment("TXN-B2A-001", "2026/11/16", 50000, "ダレカ")
check("A01 converted payment starts UNIDENTIFIED",
      state_of(p1)["state"] == "UNIDENTIFIED", str(state_of(p1)))
status, body = finance.call("GET", f"{G103}/unidentified-payments")
check("A02 unidentified pool lists the payment (always visible)",
      p1 in [item["id"] for item in body["items"]], str(body)[:200])
status, body = finance.call("POST", f"{G103}/payments/{p1}/allocations",
                            {"charge_id": charge_a, "amount": 1000})
check("A03 unidentified payment cannot be allocated (no settlement eligibility)",
      status == 422, str(body)[:200])
balance_after_convert = account_balance()
check("A04 cash booked once at conversion", balance_after_convert == 50000,
      str(balance_after_convert))

# --- attribution + EX-14 stage 1 ----------------------------------------------
status, body = finance.call("POST", f"{G103}/payments/{p1}/attributions", {
    "management_contract_id": CONTRACT, "basis_kind": "MANUAL",
    "basis_detail": {"note": "B2テスト帰属"}})
check("A05 manual attribution EFFECTIVE and cache synced",
      status == 201 and body["status"] == "EFFECTIVE"
      and sql(f"SELECT management_contract_id FROM payments WHERE id={p1}") == str(CONTRACT),
      str(body)[:240])
check("A06 EX-14 stage 1: attribution reclassification keeps cash total",
      account_balance() == balance_after_convert)
check("A07 state becomes IDENTIFIED_UNALLOCATED",
      state_of(p1)["state"] == "IDENTIFIED_UNALLOCATED", str(state_of(p1)))

# --- EX-15: concurrent allocation race -----------------------------------------
results = {}

def race(name, charge_id, amount):
    client = demo(3)
    results[name] = client.call(
        "POST", f"{G103}/payments/{p1}/allocations",
        {"charge_id": charge_id, "amount": amount})

t1 = threading.Thread(target=race, args=("auto40", charge_a, 40000))
t2 = threading.Thread(target=race, args=("manual30", charge_b, 30000))
t1.start(); t2.start(); t1.join(); t2.join()
statuses = sorted(r[0] for r in results.values())
check("A08 EX-15: exactly one of 40000/30000 concurrent allocations succeeds",
      statuses == [201, 422], str({k: v[0] for k, v in results.items()}))
check("A09 EX-15: effective allocations never exceed the payment amount",
      alloc_net(p1) <= 50000, str(alloc_net(p1)))
winner = [k for k, v in results.items() if v[0] == 201][0]
winner_alloc = results[winner][1]["id"]
status, body = finance.call("POST", f"{G103}/allocations/{winner_alloc}/reverse",
                            {"reason": "EX-15 勝者の取消（後続テスト準備）"})
check("A10 race winner reversed cleanly", status == 200
      and alloc_net(p1) == 0, str(body)[:200])
check("A11 EX-14: allocation + reversal keep cash total invariant",
      account_balance() == balance_after_convert)

# --- manual allocation, INV-11, five states ------------------------------------
status, body = finance.call("POST", f"{G103}/payments/{p1}/allocations",
                            {"charge_id": charge_a, "amount": 40000})
alloc_a = body["id"]
check("A12 manual allocation 40000 succeeds", status == 201, str(body)[:200])
state = state_of(p1)
check("A13 state PARTIALLY_ALLOCATED with components (current 40000 / unalloc 10000)",
      state["state"] == "PARTIALLY_ALLOCATED"
      and state["current_amount"] == 40000
      and state["unallocated_amount"] == 10000, str(state))
status, body = finance.call("POST", f"{G103}/payments/{p1}/allocations",
                            {"charge_id": charge_b, "amount": 30000})
check("A14 INV-11 payment side: allocation beyond the payment amount rejected",
      status == 422, str(body)[:200])
status, body = finance.call("POST", f"{G103}/payments/{p1}/allocations",
                            {"charge_id": charge_b, "amount": 10000})
check("A15 allocation of the remaining 10000 succeeds",
      status == 201, str(body)[:200])
check("A16 state FULLY_ALLOCATED",
      state_of(p1)["state"] == "FULLY_ALLOCATED", str(state_of(p1)))
check("A17 EX-14 stage 2: allocations keep cash total invariant",
      account_balance() == balance_after_convert)

# --- attribution change precondition (EX-07(5)) ---------------------------------
status, body = finance.call("POST", f"{G103}/payments/{p1}/attributions", {
    "management_contract_id": OTHER_CONTRACT, "basis_kind": "CORRECTION",
    "basis_detail": {"note": "付け替え試行"}})
check("A18 EX-07(5): attribution change blocked while allocations are effective",
      status == 422, str(body)[:200])

# --- advance allocation, evaluation month, maturity ----------------------------
p2, _ = make_payment("TXN-B2A-002", "2026/11/17", 20000, "ダレカ")
finance.call("POST", f"{G103}/payments/{p2}/attributions", {
    "management_contract_id": CONTRACT, "basis_kind": "MANUAL",
    "basis_detail": {"note": "前受テスト"}})
status, body = finance.call("POST", f"{G103}/payments/{p2}/allocations",
                            {"charge_id": charge_future, "amount": 20000})
alloc_future = body["id"]
check("A19 advance allocation to a future-month charge succeeds",
      status == 201, str(body)[:200])
state = state_of(p2)
check("A20 state ADVANCE at the November evaluation month (advance 20000)",
      state["state"] == "ADVANCE" and state["advance_amount"] == 20000,
      str(state))
state = state_of(p2, "2027-01-01")
check("A21 at the January evaluation month the same allocation counts as current",
      state["current_amount"] == 20000 and state["advance_amount"] == 0
      and state["state"] == "FULLY_ALLOCATED", str(state))
status, body = finance.call("POST", f"{G103}/allocations/advance-maturity",
                            {"evaluation_month": "2026-11-01"})
check("A22 maturity run for November does not touch the January advance",
      status == 200 and body["matured"] == 0, str(body)[:200])
status, body = finance.call("POST", f"{G103}/allocations/advance-maturity",
                            {"evaluation_month": "2027-01-01"})
check("A23 maturity run for January reclassifies ADVANCE to the rent category",
      status == 200 and body["matured"] >= 1
      and sql(f"""SELECT COUNT(*) FROM fund_ledger_entries
                  WHERE source_type='ADVANCE_MATURITY'
                    AND source_id={alloc_future}""") != "0",
      str(body)[:200])
status, body = finance.call("POST", f"{G103}/allocations/advance-maturity",
                            {"evaluation_month": "2027-01-01"})
check("A24 maturity re-run is idempotent (no second reclassification)",
      status == 200 and body["matured"] == 0, str(body)[:200])
check("A25 EX-14 stage 3: advance + maturity keep cash total invariant",
      account_balance() == balance_after_convert + 20000)

# --- reversal reverses reclassifications (EX-14 stage 4) -------------------------
status, body = finance.call("POST", f"{G103}/allocations/{alloc_future}/reverse",
                            {"reason": "前受消込の取消テスト"})
check("A26 advance allocation reversal succeeds and reverses its reclassifications",
      status == 200 and alloc_net(p2) == 0
      and sql(f"""SELECT COALESCE(SUM(CASE direction WHEN 'IN' THEN amount
                  ELSE -amount END),0) FROM fund_ledger_entries
                  WHERE source_type='payment_allocation_g103'
                    AND source_id IN ({alloc_future}, {body['reversal']['id']})""") == "0",
      str(body)[:240])
check("A27 EX-14 stage 4: reversal keeps cash total invariant",
      account_balance() == balance_after_convert + 20000)

# --- auto attribution gate + auto allocation (EX-07(3)(4)) ----------------------
p3, _ = make_payment("TXN-B2A-003", "2026/11/18", 30000, TENANT_NAME)
status, body = finance.call("POST", f"{G103}/payments/{p3}/attributions", {
    "management_contract_id": OTHER_CONTRACT, "basis_kind": "AUTO_NAME_MATCH",
    "basis_detail": {}})
check("A28 AUTO_NAME_MATCH to a non-matching contract is blocked by the gate",
      status == 422, str(body)[:240])
status, body = finance.call("POST", f"{G103}/payments/{p3}/attributions", {
    "management_contract_id": CONTRACT, "basis_kind": "AUTO_NAME_MATCH",
    "basis_detail": {}})
check("A29 AUTO_NAME_MATCH passes when all four gate conditions hold",
      status == 201, str(body)[:200])
charge_c = clone_charge(30000, "2026-11-01", "CC")
status, body = finance.call("POST", f"{G103}/payments/{p3}/allocations/auto-run", {})
check("A30 strong-basis auto allocation executes (name + unique full amount)",
      status == 200 and body["executed"] is True, str(body)[:240])
status, body = finance.call("POST", f"{G103}/payments/{p3}/allocations/auto-run", {})
check("A31 EX-07(3): auto allocation re-run changes no totals",
      status == 200 and body["executed"] is False and alloc_net(p3) == 30000,
      str(body)[:200])

# --- candidates: combined goes to the human queue, rejection sticks ------------
p4, _ = make_payment("TXN-B2A-004", "2026/11/19", 45000, TENANT_NAME)
finance.call("POST", f"{G103}/payments/{p4}/attributions", {
    "management_contract_id": CONTRACT, "basis_kind": "MANUAL",
    "basis_detail": {"note": "合算候補テスト"}})
charge_d = clone_charge(25000, "2026-11-01", "CD")
charge_e = clone_charge(20000, "2026-11-01", "CE")
status, body = finance.call("GET", f"{G103}/payments/{p4}/allocation-candidates")
cands = body["candidates"]
weak = [c for c in cands if c["charge_id"] in (charge_d, charge_e)]
check("A32 EX-07(4): combined/split matches are queued for humans, never auto",
      len(weak) >= 1 and all(c["strength"] == "WEAK" for c in weak),
      str(cands)[:300])
status, body = finance.call("POST", f"{G103}/payments/{p4}/allocations/auto-run", {})
check("A33 auto-run refuses weak/combined candidates",
      status == 200 and body["executed"] is False and alloc_net(p4) == 0,
      str(body)[:200])
if weak:
    target = weak[0]
    status, body = finance.call("POST", f"{G103}/allocation-candidates/reject", {
        "payment_id": p4, "charge_id": target["charge_id"],
        "fingerprint": target["fingerprint"], "reason": "合算は別途確認"})
    status2, body2 = finance.call(
        "GET", f"{G103}/payments/{p4}/allocation-candidates")
    check("A34 rejected candidate is not re-queued under the same basis",
          status == 200 and target["fingerprint"] not in
          [c["fingerprint"] for c in body2["candidates"]], str(body2)[:240])
else:
    check("A34 rejected candidate is not re-queued under the same basis",
          False, "no weak candidate fixture")
status, body = finance.call("POST", f"{G103}/payments/{p4}/allocations",
                            {"charge_id": charge_d, "amount": 25000})
s2, b2 = finance.call("POST", f"{G103}/payments/{p4}/allocations",
                      {"charge_id": charge_e, "amount": 20000})
check("A35 human combined allocation (25000 + 20000) succeeds via the queue path",
      status == 201 and s2 == 201 and alloc_net(p4) == 45000,
      f"{status} {s2}")

# --- FINALIZED compensation correction ------------------------------------------
p5, _ = make_payment("TXN-B2A-005", "2026/11/20", 28000, "ダレカ")
finance.call("POST", f"{G103}/payments/{p5}/attributions", {
    "management_contract_id": CONTRACT, "basis_kind": "MANUAL",
    "basis_detail": {"note": "FINALIZED更正テスト"}})
charge_f = clone_charge(28000, "2026-11-01", "CF2")
status, body = finance.call("POST", f"{G103}/payments/{p5}/allocations",
                            {"charge_id": charge_f, "amount": 28000})
alloc_f = body["id"]
sql(f"""INSERT INTO owner_settlements
        (settlement_code, management_contract_id, settlement_month,
         cutoff_date, opening_available_balance, collected_income,
         management_fee, approved_expenses, adjustment_amount,
         payable_amount, closing_available_balance,
         outstanding_expense_balance, calculation_snapshot, status,
         settlement_kind)
        VALUES ('B2-FIN-1', {CONTRACT}, '2026-11-01', '2026-11-30',
                0, 28000, 0, 0, 0, 123456, 0, 0, '{{}}', 'FINALIZED',
                'FINAL')""")
settlement_fin = int(sql("SELECT id FROM owner_settlements WHERE settlement_code='B2-FIN-1'"))
sql(f"""INSERT INTO settlement_lines (tenant_id, settlement_id, line_type,
        amount, source_type, source_id, description, tax_amount)
        VALUES (1, {settlement_fin}, 'COLLECTED', 28000,
                'payment_allocation', {alloc_f}, 'B2 FINALIZED参照', 0)""")
status, body = finance.call("POST", f"{G103}/allocations/{alloc_f}/reverse",
                            {"reason": "確定精算算入後の更正（補償事実）"})
check("A36 FINALIZED allocation correction is booked as an open-month compensation",
      status == 200 and body["compensation"] is True
      and body["finalized_settlement_id"] == settlement_fin
      and alloc_net(p5) == 0, str(body)[:300])
check("A37 the FINALIZED settlement itself is untouched",
      sql(f"SELECT CONCAT(status,':',payable_amount) FROM owner_settlements WHERE id={settlement_fin}")
      == "FINALIZED:123456")

# --- tenant refunds (section 4.6) -------------------------------------------------
p6, _ = make_payment("TXN-B2A-006", "2026/11/21", 20000, "ダレカ")
finance.call("POST", f"{G103}/payments/{p6}/attributions", {
    "management_contract_id": CONTRACT, "basis_kind": "MANUAL",
    "basis_detail": {"note": "返還テスト"}})
status, body = finance.call("POST", f"{G103}/tenant-refunds", {
    "source_payment_id": p6, "amount": 25000,
    "payee_snapshot": {"name": "ダレカ"}})
check("A38 refund above the unallocated remainder is rejected (cumulative cap)",
      status == 422, str(body)[:200])
# M-33 (RW-3): approval is a real executive action, never a supplied
# user id. A draft created by the executive cannot be self-approved.
status, body = exec1.call("POST", f"{G103}/tenant-refunds", {
    "source_payment_id": p6, "amount": 15000,
    "payee_snapshot": {"name": "ダレカ"}})
self_draft = body["id"] if status == 201 else 0
status, body = exec1.call("POST",
                          f"{G103}/tenant-refunds/{self_draft}/approve", {})
check("A39 approver must differ from the drafter (self-approval rejected)",
      status == 422, str(body)[:200])
finance.call("POST", f"{G103}/tenant-refunds/{self_draft}/cancel",
             {"reason": "A39 self-draft cleanup"})
status, body = finance.call("POST", f"{G103}/tenant-refunds", {
    "source_payment_id": p6, "amount": 15000,
    "payee_snapshot": {"name": "ダレカ"}})
refund_id = body["id"]
check("A40a refund is created as DRAFT by the drafter (no approval yet)",
      status == 201 and body["status"] == "DRAFT"
      and body["approved_by"] is None, str(body)[:200])
status, body = exec1.call("POST",
                          f"{G103}/tenant-refunds/{refund_id}/approve", {})
_snap = body.get("approval_snapshot") if status == 200 else None
if isinstance(_snap, str):
    _snap = json.loads(_snap)
check("A40 refund record APPROVED by the executive's own action (15000)",
      status == 200 and body["status"] == "APPROVED"
      and body["approved_by"] == 4
      and _snap["amount"] == 15000
      and _snap["drafter"] == 3, str(body)[:240])
status, body = finance.call("POST", f"{G103}/tenant-refunds", {
    "source_payment_id": p6, "amount": 10000,
    "payee_snapshot": {"name": "ダレカ"}})
check("A41 second refund pushing the cumulative total over the remainder is rejected (approved occupation counts)",
      status == 422, str(body)[:200])
status, body = finance.call("POST", f"{G103}/tenant-refunds/{refund_id}/execute",
                            {"evidence_bank_transaction_id": 1})
check("A42 execution without matched bank evidence is blocked",
      status == 422, str(body)[:200])
# matched OUT evidence: import an OUT row and match it to the refund
csv_out = "\n".join([HEADER, "2026/11/22,,15000,15000,ダレカ,返還,TXN-B2A-OUT1"])
status, body = finance.call("POST", f"{G103}/bank-imports", {
    "fund_account_id": account_id, "profile_id": profile_id,
    "filename": "refund-out.csv",
    "content_base64": base64.b64encode(csv_out.encode()).decode()})
out_file = body["file"]["id"]
finance.call("POST", f"{G103}/bank-imports/{out_file}/precheck", {})
lines_status, lines_body = finance.call("GET", f"{G103}/bank-imports/{out_file}")
parse_id = lines_body["lines"][0]["parse_id"]
finance.call("POST", f"{G103}/bank-imports/parses/{parse_id}/judge",
             {"decision": "CONFIRM_NEEDS", "note": "返還 OUT 確認"})
finance.call("POST", f"{G103}/bank-imports/{out_file}/confirm", {})
out_txn = int(sql("SELECT id FROM bank_transactions WHERE bank_transaction_ref='TXN-B2A-OUT1'"))
status, body = finance.call("POST", f"{G103}/bank-transactions/{out_txn}/match-out",
                            {"fact_type": "TENANT_REFUND", "fact_id": refund_id})
check("A43 refund OUT row matched in section 3.7", status == 200, str(body)[:200])
balance_before_refund = account_balance()
status, body = finance.call("POST", f"{G103}/tenant-refunds/{refund_id}/execute",
                            {"evidence_bank_transaction_id": out_txn})
check("A44 refund EXECUTED with evidence + ledger entry, liability decreased",
      status == 200 and body["status"] == "EXECUTED"
      and body["ledger_entry_id"] is not None
      and body["evidence_ref"] == f"BANK_TXN:{out_txn}"
      and account_balance() == balance_before_refund - 15000,
      str(body)[:300])
status, body = finance.call("GET", f"{G103}/tenant-refunds")
executed = [r for r in body["items"] if r["id"] == refund_id][0]
check("A45 executed refund is listed with its evidence reference",
      executed["status"] == "EXECUTED", str(executed)[:200])

# --- opening attribution sync (service-layer migration) -------------------------
# RW-6 / M-16 correction (reply-17 item 2): the old A46 escaped through
# "legacy_payment == 0 or ..." whenever the seed happened to contain no
# unattributed cached payment, asserting nothing. The fixture is now
# DETERMINISTIC: a legacy payment (cached contract, no attribution row)
# is inserted for OTHER_CONTRACT and the sync must attribute exactly it.
sql(f"""INSERT INTO payments
        (tenant_id, payment_code, received_date, amount, payer_name,
         payment_source, fund_account_id, management_contract_id,
         idempotency_key, status)
        VALUES (1, 'A46-LEGACY-1', '2026-11-10', 12345,
                'A46 legacy fixture', 'BANK', {account_id},
                {OTHER_CONTRACT}, 'a46-legacy-1', 'UNALLOCATED')""")
legacy_payment = int(sql(
    "SELECT id FROM payments WHERE payment_code='A46-LEGACY-1'"))
status, body = finance.call("POST", f"{G103}/attributions/sync-opening", {})
created = body["created"]
status2, body2 = finance.call("POST", f"{G103}/attributions/sync-opening", {})
check("A46 opening attribution sync is idempotent",
      status == 200 and status2 == 200 and body2["created"] == 0
      and created >= 1
      and sql(f"SELECT basis_kind FROM payment_attributions WHERE payment_id={legacy_payment} LIMIT 1") == "OPENING",
      f"created={created} again={body2.get('created')}")

print()
print(f"{len(FAILURES)} FAILURES" if FAILURES else "ALL PASS")
sys.exit(len(FAILURES))
