"""RW-6 Stage 2 R3 R2-02: explanation completion must bind the SAME fact
chain (explanation record -> its bound delivery attempt -> the materials
that delivery carried to the instance recipient). An unbound explanation
must never be retroactively qualified by a later, unrelated delivery on
the same instance (GPT ruling R2-02; hash equality alone is not a chain).
"""
import json

import g104harness as h
import test_g104_rework_stage2b as fixtures
import test_g104_rework_stage2c as s2c

BEFORE = "2026-11-19T10:00:00Z"
AFTER = "2026-11-30T13:00:00Z"


def post(path, payload, status=201, reason=None, client=None):
    return fixtures.post(path, payload, status, reason, client)


def ready(contract, at=AFTER):
    body = fixtures.get(f"/criteria/expl-ready?contract_id={contract}&at={at}")
    return body["ready"]


def materials_for(inst):
    file_id, _ = h.make_stored_file(
        "stage2j-materials-" + fixtures.tag(),
        json.dumps(inst["content_snapshot"], sort_keys=True,
                   ensure_ascii=False).encode(), "application/json")
    return dict(materials_content_hash=inst["content_hash"],
                materials_evidence_file_id=file_id)


def core_unbound_then_unrelated_delivery():
    # The exact R2-02 counterexample shape (stage2d old positive scene):
    # DRAFT explanation with equivalent materials -> ISSUE -> no delivery
    # -> later HAND delivery. The explanation never bound that delivery,
    # so the later delivery must NOT retroactively qualify it.
    contract, party = fixtures.contract_fixture()
    inst = post("/instances", fixtures.draft("EXPLANATION_INITIAL", contract, party))
    mats = materials_for(inst)
    post("/explanations", fixtures.explain(inst, party, ended_at=BEFORE, **mats))
    post(f"/instances/{inst['id']}/second-confirm", {}, 200,
         client=fixtures.executive)
    issued = post(f"/instances/{inst['id']}/issue", {}, 200)
    h.check("R2-02 unbound explanation without any delivery does not qualify",
            ready(contract) is False)
    delivery = fixtures.hand(issued, party)
    h.check("R2-02 later unrelated delivery does not retroactively qualify "
            "the unbound explanation", ready(contract) is False)
    # Same materials, now explicitly bound to that very delivery: the
    # fact chain (record -> bound delivery -> carried package/recipient)
    # is closed, so completion may qualify.
    post("/explanations", fixtures.explain(
        issued, party, delivery_id=delivery["id"],
        ended_at="2026-11-30T12:30:00Z", **mats))
    h.check("R2-02 explanation bound to the actual delivery qualifies",
            ready(contract) is True)


def bound_at_registration_manual_chain():
    # Existing legal path (no regression): manual HAND delivery at the
    # fact time, verified under RW3/RW4, explanation registered with
    # delivery_id bound to it and package materials from ISSUED state.
    inst, contract, party = s2c.issued()
    h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
          f"WHERE id={inst['id']}")
    row = s2c.manual(inst, party, "HAND", "DELIVERED_BASIS", at=BEFORE)
    s2c.verify(row, row["events"][0])
    s2c.completion("R2-02 bound manual delivery itself completes",
                   inst, row, "LEGAL", True)
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"], ended_at="2026-11-19T11:00:00Z"))
    h.check("R2-02 registration-time binding to a verified delivery qualifies",
            ready(contract) is True)


def different_chain_rejected():
    contract, party = fixtures.contract_fixture()
    other_contract, other_party = fixtures.contract_fixture()
    inst = fixtures.issue(fixtures.draft("EXPLANATION_INITIAL", contract, party))
    other = fixtures.issue(fixtures.draft("EXPLANATION_INITIAL",
                                          other_contract, other_party))
    other_delivery = fixtures.hand(other, other_party)
    # A delivery of a DIFFERENT document instance cannot be bound at
    # registration (cross-instance binding is rejected).
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=other_delivery["id"]), 422, "delivery_id")
    # Nor may it supplement by coexistence: this instance has an unbound
    # explanation and no delivery of its own yet.
    mats = materials_for(inst)
    post("/explanations", fixtures.explain(inst, party, ended_at=BEFORE, **mats))
    h.check("R2-02 delivery on a different document does not qualify",
            ready(contract) is False)
    # A delivery addressed to a different recipient is outside the chain
    # even when an explanation names it: destination party is part of
    # the bound chain.
    issued = fixtures.get(f"/instances/{inst['id']}")
    dest = json.dumps({"party_id": other_party, "address": "other recipient"})
    h.sql("INSERT INTO document_deliveries "
          "(tenant_id,instance_id,attempt_no,method,destination_snapshot,package_hash,"
          "initiated_by,initiated_at,channel,execution_idempotency_key,status) VALUES "
          f"(1,{inst['id']},1,'HAND','{h.sql_escape(dest)}',"
          f"'{issued['package_hash']}',2,'2026-11-30 12:00:00',"
          f"'MANUAL_REGISTERED','{fixtures.tag()}','COMPLETED')")
    fake_id = int(h.sql("SELECT MAX(id) FROM document_deliveries "
                        f"WHERE instance_id={inst['id']}"))
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=fake_id, ended_at="2026-11-30T12:30:00Z", **mats))
    h.check("R2-02 bound delivery to a different recipient does not qualify",
            ready(contract) is False)
    # A record whose materials package points at another chain (tampered
    # legacy row) must not qualify through its bound delivery either.
    good = fixtures.hand(inst, party)
    rec = post("/explanations", fixtures.explain(
        inst, party, delivery_id=good["id"],
        ended_at="2026-11-30T12:30:00Z", **mats))
    h.sql(f"UPDATE explanation_records SET materials_package_hash="
          f"'{other['package_hash']}' WHERE id={rec['id']}")
    h.check("R2-02 bound record with foreign-chain materials package does not qualify",
            ready(contract) is False)


if __name__ == "__main__":
    h.guard_environment()
    fixtures.manager, fixtures.executive, fixtures.finance = (
        h.demo(2), h.guest(), h.demo(3))
    s2c.evidence, _ = h.make_stored_file("stage2j")
    for section in (core_unbound_then_unrelated_delivery,
                    bound_at_registration_manual_chain,
                    different_chain_rejected):
        try:
            section()
        except (AssertionError, KeyError, RuntimeError, TypeError, ValueError,
                OSError) as error:
            h.check(section.__name__ + " fixture", False, repr(error))
    h.finish()
