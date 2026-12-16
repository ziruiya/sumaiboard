#!/usr/bin/env python3
"""G1-07 fixture generator (spec 3.2 / 3.2.1 deterministic rules).

Executor implementation, written independently from the spec text only.
Produces a machine-readable fixture registry (JSON): dataset id, sha256
digest of the canonical registry body, counts, amounts and the full
254-row lease allocation table, plus the C-07-13 lease-type allocation.

C-07-13 allocation rule (deterministic, recorded in the registry):
  - fixed-term (定期) = B-06 k1 (the one fixed-term expiry identifiable
    in the spec) + the LAST 16 leases when all 254 leases are ordered by
    (building ascending, k ascending), excluding B-06 k1 if it were in
    that tail (it is not).
  - ordinary (普通) = all remaining 237 leases; the 6 renewal targets
    are B-04 k1..k6 as fixed by the spec (they are ordinary).
  This allocation is a fixture-side deterministic fixing; final
  confirmation is deferred to the Approver's prior review of the
  completion package (see evidence memo).

Usage: fixture_gen.py --out registry.json

Extension basis (G107-FIXTURE-002): FIX-C ruling P3-1 and RUN-002 contract
section 3.2 (PARK-ASGN-1) - parking contract PK-nnn is assigned the dedicated
fixture party PT-nnn with the same number (1:1, deterministic).
"""
import argparse, hashlib, json
from datetime import datetime, timezone, timedelta

JST = timezone(timedelta(hours=9))
DATASET_ID = "G107-FIXTURE-002"

BUILDINGS = [("B-01",32,28),("B-02",28,24),("B-03",26,23),("B-04",24,21),
             ("B-05",24,20),("B-06",22,19),("B-07",22,19),("B-08",20,17),
             ("B-09",20,17),("B-10",26,23),("B-11",24,21),("B-12",26,22)]
NEGATIVE = [("B-13",10),("B-14",8)]

# Tracked overrides keyed by (building,k): (rent, common, deposit, custodian)
OVERRIDES = {
    ("B-01",1): (85000,5000,170000,"COMPANY"),
    ("B-01",2): (85000,5000,170000,"COMPANY"),
    ("B-02",1): (72000,8000,144000,"COMPANY"),
    ("B-02",2): (85000,5000,170000,"COMPANY"),
    ("B-03",1): (68000,5000,136000,"COMPANY"),
    ("B-03",2): (70000,5000,140000,"COMPANY"),   # L-301 GA-06
    ("B-05",1): (80000,5000,160000,"COMPANY"),   # L-302 GA-09 MANAGER
    ("B-05",2): (66000,5000,80000,"OWNER"),      # L-303 GA-09b OWNER
}
RESERVED_BY_KEY = {("B-01",1):"L-101",("B-01",2):"L-102",("B-02",1):"L-103",
                   ("B-02",2):"L-104",("B-03",1):"L-105",("B-03",2):"L-301",
                   ("B-05",1):"L-302",("B-05",2):"L-303"}
RESERVED_NUMS = {101,102,103,104,105,301,302,303}

F9 = [980000,920000,860000,790000,720000,680000,540000,460000,370000]  # MC-001..009
F3 = [36000,34000,32000,30000,28000,27000,26000,25000,24000,23000,22000,
      21000,20000,18000,16000,15000,15000]  # L-201..L-217
F2 = [{"amount":95000,"attributed":False},{"amount":70000,"attributed":False},
      {"amount":50000,"attributed":True}]
F6 = [5000,4500]
F5 = {"opening_receivable":95000,"historical":150000}
F7 = 65000
F10 = 90000
F8 = {"determined":480000,"paid":180000,"in_process":0,"unpaid":300000}
ACCT_A_TOTAL = 48250000
ACCT_B_TOTAL = 3860000

def build():
    # lease ID allocation: building order, k ascending; reserved keys fixed;
    # remaining 246 get ascending numbers from L-001 skipping reserved 101-105.
    non_reserved = []
    for b, units, occ in BUILDINGS:
        for k in range(1, occ+1):
            if (b,k) not in RESERVED_BY_KEY:
                non_reserved.append((b,k))
    assert len(non_reserved) == 246, len(non_reserved)
    nums, n = [], 1
    while len(nums) < 246:
        if n not in RESERVED_NUMS:
            nums.append(n)
        n += 1
    assert nums[-1] == 251
    id_map = dict(zip(non_reserved, [f"L-{x:03d}" for x in nums]))
    id_map.update(RESERVED_BY_KEY)

    leases = []
    for b, units, occ in BUILDINGS:
        for k in range(1, occ+1):
            if (b,k) in OVERRIDES:
                rent, common, dep, cust = OVERRIDES[(b,k)]
            else:
                rent = 62000 + 500*k
                common = 5000
                dep = 2*rent
                cust = "COMPANY"
            leases.append({"lease_id": id_map[(b,k)], "building": b, "k": k,
                           "room": 100+k, "rent": rent, "common_fee": common,
                           "deposit": dep, "deposit_custodian": cust,
                           "management_fee_rate": 0.05})

    # C-07-13 lease-type allocation
    ordered = sorted(leases, key=lambda l: (l["building"], l["k"]))
    tail16 = ordered[-16:]
    fixed_term_keys = {("B-06",1)} | {(l["building"], l["k"]) for l in tail16}
    assert len(fixed_term_keys) == 17, len(fixed_term_keys)
    renewal_keys = {("B-04",k) for k in range(1,7)}
    for l in leases:
        key = (l["building"], l["k"])
        l["lease_type"] = "FIXED_TERM" if key in fixed_term_keys else "ORDINARY"
        l["renewal_target"] = key in renewal_keys
        l["fixed_term_expiry_target"] = key == ("B-06",1)

    metering = [l["lease_id"] for l in ordered
                if (l["building"]=="B-03" and l["k"]<=12)
                or (l["building"]=="B-07" and l["k"]<=12)]

    deposit_all = sum(l["deposit"] for l in leases)
    deposit_company = sum(l["deposit"] for l in leases
                          if l["deposit_custodian"]=="COMPANY")
    unattributed = (ACCT_A_TOTAL - deposit_company - sum(F9) - F10
                    - sum(x["amount"] for x in F2) - F8["unpaid"])

    registry = {
        "dataset_id": DATASET_ID,
        "generated_at": datetime.now(JST).isoformat(timespec="seconds"),
        "spec_basis": "G1-07 spec 3.2/3.2.1/3.3 (V1.0 work file; frozen original sha256 db93a91a31f8b8bab0d909630ca5fa195eaadebcae5f04c1d078ca21624aff01)",
        "cutoff": "2026-03-31", "month1": "2026-04", "month2": "2026-05",
        "counts": {
            "total_units": sum(u for _,u,_ in BUILDINGS) + sum(u for _,u in NEGATIVE),
            "operating_units": sum(u for _,u,_ in BUILDINGS),
            "occupied": sum(o for _,_,o in BUILDINGS),
            "vacant": sum(u for _,u,_ in BUILDINGS) - sum(o for _,_,o in BUILDINGS),
            "negative_units": sum(u for _,u in NEGATIVE),
            "negative_buildings": len(NEGATIVE),
            "operating_buildings": len(BUILDINGS),
            "rights_holders": 46, "rights_individual": 43, "rights_corporate": 3,
            "management_contracts_declared": 46,
            "management_contracts_placed": 44,
            "management_contracts_rejected": 2,
            "management_contracts_rejected_ids": ["MC-045","MC-046"],
            "leases": len(leases),
            "leases_ordinary": sum(1 for l in leases if l["lease_type"]=="ORDINARY"),
            "leases_fixed_term": sum(1 for l in leases if l["lease_type"]=="FIXED_TERM"),
            "leases_renewal_targets": sum(1 for l in leases if l["renewal_target"]),
            "parking_lots": 38, "parking_contracts": 31,
            "parking_counterparties": 31,
            "metering_units": len(metering),
        },
        "amounts": {
            "deposit_all_254": deposit_all,
            "deposit_company_held": deposit_company,
            "deposit_owner_held_excluded": deposit_all - deposit_company,
            "F9_total": sum(F9), "F9_items": F9,
            "F3_total": sum(F3), "F3_items": F3, "F3_lease_ids": [f"L-{x}" for x in range(201,218)],
            "F2_total": sum(x["amount"] for x in F2), "F2_items": F2,
            "F6_total": sum(F6), "F6_items": F6,
            "F5": F5, "F7": F7, "F10": F10, "F8": F8,
            "account_A_total": ACCT_A_TOTAL,
            "account_A_composition": {
                "F4_deposit_company": deposit_company, "F9": sum(F9),
                "F10": F10, "F2": sum(x["amount"] for x in F2),
                "F8_unpaid": F8["unpaid"], "unattributed": unattributed},
            "unattributed": unattributed,
            "account_B_total": ACCT_B_TOTAL,
        },
        "management_contracts": [
            {"contract_id": f"MC-{i:03d}", "owner_id": f"O-{i:03d}",
             "status": "PLACED" if i <= 44 else "REJECTED",
             "management_fee_rate": 0.05} for i in range(1,47)],
        "parking": {
            "lots": [{"lot_id": f"P-{i:02d}", "building": "B-01" if i<=20 else "B-02",
                      "rent": 8000} for i in range(1,39)],
            "contracts": [{"contract_id": f"PK-{i:03d}", "lot_id": f"P-{i:02d}",
                           "counterparty_party_id": f"PT-{i:03d}",
                           "rent": 8000} for i in range(1,32)],
            "parking_counterparty_assignment_rule_P3-1": (
                "PARK-ASGN-1: parking contract PK-nnn (n=1..31) counterparty is the dedicated "
                "fixture party PT-nnn with the same number, a deterministic 1:1 assignment by "
                "contract number; PT-001..PT-031 are dedicated to parking contracts only and "
                "are not reused as owners (O-001..O-046) or lease tenants."),
        },
        "metering_lease_ids": metering,
        "metering_usage_rule": "usage_m3 = 6 + ((k + month_number) mod 7); GA-06 L-301 fixed values in spec 20 take precedence",
        "lease_type_allocation_rule_C-07-13": (
            "FIXED_TERM(17) = B-06 k1 (spec-identifiable fixed-term expiry) + last 16 leases "
            "in (building asc, k asc) order over all 254 leases; ORDINARY(237) = all others; "
            "renewal targets = B-04 k1..k6 (ordinary, per spec). Deterministic fixture-side "
            "fixing; final confirmation deferred to Approver prior review of completion package."),
        "fixed_term_lease_ids": [l["lease_id"] for l in ordered if l["lease_type"]=="FIXED_TERM"],
        "renewal_target_lease_ids": [l["lease_id"] for l in ordered if l["renewal_target"]],
        "leases": leases,
    }
    body = {k: v for k, v in registry.items()}
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",",":"))
    registry["sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return registry

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    reg = build()
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False, indent=2)
    print(json.dumps({"dataset_id": reg["dataset_id"], "sha256": reg["sha256"],
                      "counts": reg["counts"],
                      "deposit_company_held": reg["amounts"]["deposit_company_held"],
                      "unattributed": reg["amounts"]["unattributed"]},
                     ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
