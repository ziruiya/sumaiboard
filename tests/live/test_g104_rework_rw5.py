"""G1-04 RW-5 rework counterexample suite (GPT R5 verdict RW5-M01, P1).

RW5-M01: report required-set READ integrity must close the package
binding. _report_valid_check must verify, in addition to the persisted
row's own content hash (RW4-M03, condition 1):
  2. row set_hash == package_manifest.required_set_hash (frozen at
     ISSUE in the issuance package);
  3. a package that declares required_set_hash but whose persisted
     report_required_sets row is missing fails closed (Valid=false) --
     no live recomputation fallback;
  4. the live fallback remains ONLY for historical documents whose
     package_manifest carries no required_set_hash binding;
  5. counterexample: required-set content AND its row set_hash changed
     together (self-consistent) while the package binding is unchanged
     -> Valid=false.
"""

import hashlib
import json as _json
import uuid

import g104harness as h


REPORT = "PERIODIC_REPORT"
PERIOD_START = "2026-04-01"
ANNUAL_END = "2027-03-31"


def canonical_json(value):
    return _json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def canonical_sha256(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def unique_key(tag):
    return f"rw5-{tag}-{uuid.uuid4().hex}"


def post(path, payload, *, client=None):
    return (client or manager).call("POST", f"{h.G104}{path}", payload)


def get(path):
    return manager.call("GET", f"{h.G104}{path}")


def setup_ok(name, result, expected_status):
    status, body = result
    ok = status == expected_status
    if not ok:
        h.check(f"{name} setup", False, f"expected {expected_status}, got {status}: {body}")
    return ok


def run_section(name, section):
    try:
        return section()
    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError, OSError) as exc:
        h.check(f"{name} setup", False, repr(exc))
        return None


def clone_pair(tag, **overrides):
    party = h.clone_party(tag)
    contract = h.clone_contract(tag, owner_party_id=party, extra_overrides=overrides)
    return party, contract


def execute(instance, method, destination, **extra):
    return post("/deliveries/execute", {
        "instance_id": instance["id"],
        "method": method,
        "destination_snapshot": destination,
        "execution_idempotency_key": unique_key("execute"),
        **extra,
    })


# ---------------------------------------------------------------- baseline
REPORT_BASE_ITEMS = [
    {"item_key": "management.inspection", "label": "巡回点検",
     "item_kind": "IMPLEMENTATION_ITEM"},
    {"item_key": "management.cleaning", "label": "清掃確認",
     "item_kind": "IMPLEMENTATION_ITEM"},
    {"item_key": "report.period", "label": "対象期間",
     "item_kind": "DOCUMENT_ITEM"},
]
# S4A fixture alignment (Q5 / COV03-M13, propositions unchanged):
# implemented items carry a fact reference to a real ACTIVE stored
# evidence file; the NOT_IMPLEMENTED item carries its explanation.
_RW5_EV_FILE_ID, _ = h.make_stored_file("rw5-report-evidence")
RW5_EV_REF = f"stored_file:{_RW5_EV_FILE_ID}"
IMPL_FULL = [
    {"item": "management.inspection", "status": "IMPLEMENTED",
     "evidence_ref": RW5_EV_REF},
    {"item": "management.cleaning", "status": "NOT_IMPLEMENTED",
     "note": "対象設備なしのため未実施"},
]


def create_baseline(items, ref_tag):
    ver_num = h.next_baseline_version("STATUTORY_REPORT")
    s, base = post("/baselines", {
        "legal_class": "STATUTORY_REPORT",
        "law_source_ref": f"{ref_tag}-v{ver_num}"[:32],
        "items": items,
        "version": ver_num,
        "effective_from": "2026-01-01",
    })
    assert s == 201, (s, base)
    s2, _ = post(f"/baselines/{base['id']}/confirm", {}, client=exec1)
    assert s2 == 200, s2
    return base["id"]


def make_report(contract, party, impl_items):
    snapshot = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", extra={"implementation_items": impl_items})
    instance = h.create_and_issue_doc(
        manager, exec1, REPORT, rep_ver_id, contract, party,
        content_snapshot=snapshot,
        subject_refs={"period_start": PERIOD_START, "period_end": ANNUAL_END},
    )
    s, d = execute(instance, "HAND", {"party_id": party, "address": "手交"})
    assert s == 201 and d.get("completed") is True, (s, d)
    s_e, b_e = post("/explanations", {
        "instance_id": instance["id"], "delivery_id": d["id"],
        "party_id": party, "method": "IN_PERSON",
        # R4-H fixture correction: the explanation is placed at the
        # bound delivery's completion time (was fixed 2026-11-20,
        # before the execute-time completion -- the R4-05 temporal
        # relation, same correction as sub-batch D). Assertions
        # unchanged.
        "started_at": d["events"][0]["occurred_at"],
        "ended_at": d["events"][0]["occurred_at"],
        "outcome": "COMPLETED", "understanding_confirmed": True,
    })
    assert s_e == 201, (s_e, b_e)
    return instance


def report_valid(instance):
    s, body = get(f"/criteria/report-valid?instance_id={instance['id']}")
    assert s == 200, (s, body)
    return body


def rs_row(instance_id):
    row = h.sql(
        "SELECT baseline_id, baseline_version, required_items, derived_items,"
        f" basis, set_hash FROM report_required_sets WHERE instance_id={instance_id}")
    parts = row.split("\t") if row else []
    assert len(parts) == 6, row
    return {
        "baseline_id": int(parts[0]),
        "baseline_version": int(parts[1]),
        "required": _json.loads(parts[2]),
        "derived": _json.loads(parts[3]),
        "basis": _json.loads(parts[4]),
        "set_hash": parts[5],
    }


def manifest_of(instance_id):
    s, body = get(f"/instances/{instance_id}")
    assert s == 200, (s, body)
    return body["package_manifest"]


# ---------------------------------------------------------------- cases
def binding_cases():
    # ---- (4) positive control: a normally issued report stays valid,
    # and its persisted row hash equals the frozen package binding.
    party, contract = clone_pair("RW5-POS", start_date="'2026-04-01'")
    inst = make_report(contract, party, list(IMPL_FULL))
    row = rs_row(inst["id"])
    manifest = manifest_of(inst["id"])
    body = report_valid(inst)
    h.check("RW5-M01 positive: issued report Valid=true and row set_hash == package required_set_hash",
            body["valid"] is True
            and manifest.get("required_set_hash") == row["set_hash"],
            f"valid={body} manifest_hash={manifest.get('required_set_hash')} row_hash={row['set_hash']}")

    # ---- (3) row set_hash tampered directly (content untouched):
    # Valid=false (already fail-closed via the row's own hash check;
    # the row hash also no longer equals the package binding).
    party, contract = clone_pair("RW5-HASH", start_date="'2026-04-01'")
    inst = make_report(contract, party, list(IMPL_FULL))
    assert report_valid(inst)["valid"] is True
    h.sql("UPDATE report_required_sets SET set_hash='"
          + "0" * 64 + f"' WHERE instance_id={inst['id']}")
    body = report_valid(inst)
    h.check("RW5-M01 row set_hash != package binding (direct hash tamper) -> Valid=false",
            body["valid"] is False, str(body))

    # ---- (5)/(1) SELF-CONSISTENT tamper: required-set content AND
    # the row set_hash are changed together so the recomputed hash
    # matches the row, while package_manifest.required_set_hash keeps
    # the original frozen value. The shrunken set is fully covered by
    # the submission, so ONLY the package-binding check can fail it.
    party, contract = clone_pair("RW5-SELF", start_date="'2026-04-01'")
    inst = make_report(contract, party, list(IMPL_FULL))
    assert report_valid(inst)["valid"] is True
    row = rs_row(inst["id"])
    new_required = ["management.cleaning"]
    new_hash = canonical_sha256({
        "instance_id": int(inst["id"]),
        "baseline_id": row["baseline_id"],
        "baseline_version": row["baseline_version"],
        "required": sorted(new_required),
        "derived": sorted(row["derived"]),
        "basis": row["basis"],
    })
    assert new_hash != row["set_hash"]
    h.sql("UPDATE report_required_sets SET required_items='"
          + h.sql_escape(canonical_json(new_required))
          + "', set_hash='" + new_hash
          + f"' WHERE instance_id={inst['id']}")
    body = report_valid(inst)
    h.check("RW5-M01 self-consistent tamper (content + row hash changed, package binding unchanged) -> Valid=false",
            body["valid"] is False
            and any("RW5-M01" in r or "required_set_hash" in r for r in body["reasons"]),
            str(body))

    # ---- (2) persisted row MISSING while the package declares the
    # binding: no live-recompute fallback, Valid=false. (The live
    # baseline still resolves to the same set, so the old fallback
    # would have judged this report valid.)
    party, contract = clone_pair("RW5-MISS", start_date="'2026-04-01'")
    inst = make_report(contract, party, list(IMPL_FULL))
    assert report_valid(inst)["valid"] is True
    assert manifest_of(inst["id"]).get("required_set_hash")
    h.sql(f"DELETE FROM report_required_sets WHERE instance_id={inst['id']}")
    body = report_valid(inst)
    h.check("RW5-M01 persisted row missing but package binding declared -> Valid=false (no fallback)",
            body["valid"] is False
            and any("RW5-M01" in r or "required_set_hash" in r for r in body["reasons"]),
            str(body))


def historical_compat():
    # ---- historical compatibility: a document with NO package
    # binding (manifest required_set_hash removed, persisted row
    # deleted -- the pre-v16 shape) keeps the live-recompute fallback
    # and is judged against the CURRENT live required set.
    party, contract = clone_pair("RW5-HIST", start_date="'2026-04-01'")
    inst = make_report(contract, party, list(IMPL_FULL))
    assert report_valid(inst)["valid"] is True
    h.sql(f"DELETE FROM report_required_sets WHERE instance_id={inst['id']}")
    h.sql("UPDATE document_instances SET package_manifest="
          "JSON_REMOVE(package_manifest, '$.required_set_hash')"
          f" WHERE id={inst['id']}")
    assert not manifest_of(inst["id"]).get("required_set_hash")
    # R4-H fixture correction: a genuine pre-binding (historical)
    # package would carry a package_hash computed over the manifest
    # WITHOUT the binding, stamped consistently on the instance, its
    # delivery, the explanation record and the delivery execution
    # receipt. Removing the binding alone
    # left canonical_sha256(manifest) != package_hash, so the R4-05
    # fact-chain predicate (which verifies manifest integrity) failed
    # for an unrelated reason and masked the live-fallback judgement
    # under test. Restamp the hash consistently, as the legacy shape
    # would have it. Assertions unchanged.
    legacy_hash = canonical_sha256(manifest_of(inst["id"]))
    h.sql(f"UPDATE document_instances SET package_hash='{legacy_hash}'"
          f" WHERE id={inst['id']}")
    h.sql(f"UPDATE document_deliveries SET package_hash='{legacy_hash}'"
          f" WHERE instance_id={inst['id']}")
    h.sql("UPDATE explanation_records SET "
          f"materials_package_hash='{legacy_hash}'"
          f" WHERE instance_id={inst['id']}"
          " AND materials_package_hash IS NOT NULL")
    h.sql(f"UPDATE delivery_execution_receipts "
          f"SET package_hash='{legacy_hash}'"
          " WHERE delivery_id IN (SELECT id FROM document_deliveries"
          f" WHERE instance_id={inst['id']})")
    body = report_valid(inst)
    h.check("RW5-M01 historical (no package binding): live fallback preserved, Valid=true",
            body["valid"] is True, str(body))

    # The fallback really is a LIVE determination: a later baseline
    # revision adding a required item makes the same historical
    # document invalid (its submission does not cover the new item).
    create_baseline(REPORT_BASE_ITEMS + [
        {"item_key": "management.extra_rw5", "label": "追加項目",
         "item_kind": "IMPLEMENTATION_ITEM"}], "RW5-EXTRA")
    body = report_valid(inst)
    h.check("RW5-M01 historical fallback judges against the live required set (new item -> Valid=false)",
            body["valid"] is False
            and any("management.extra_rw5" in r for r in body["reasons"]),
            str(body))


if __name__ == "__main__":
    h.guard_environment()
    exec1 = h.guest()
    manager = h.demo(2)

    rep_t = run_section("RW5 report template",
                        lambda: h.ensure_active_template(manager, exec1, REPORT))
    if rep_t is not None:
        _, _, rep_ver_id = rep_t
        if run_section("RW5 report baseline",
                       lambda: create_baseline(REPORT_BASE_ITEMS, "RW5-REPORT")) is not None:
            run_section("RW5-M01 binding", binding_cases)
            run_section("RW5-M01 historical", historical_compat)

    h.finish()
