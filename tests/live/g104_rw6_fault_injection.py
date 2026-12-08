"""Run in the G104 app container with PYTHONPATH=/app and the app's DB environment."""

import errno
import hashlib
import os
import sys
import uuid
from contextlib import ExitStack, contextmanager
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from backend import domain_g104 as domain
from backend.main import connect


TENANT_ID = domain.TENANT_ID
ACTOR = SimpleNamespace(user_id=4)
PREPARER_ID = 3


def route(name):
    return next(item.endpoint for item in domain.router.routes if item.name == name)


def captured(function, name):
    return dict(zip(function.__code__.co_freevars, function.__closure__))[name]


@contextmanager
def patch_audit(endpoint, replacement):
    # The registered endpoints share their route-local audit104 closure.
    cell = captured(endpoint, "audit104")
    original = cell.cell_contents
    cell.cell_contents = replacement
    try:
        yield
    finally:
        cell.cell_contents = original


def fetch(db, table, row_id):
    return db.execute(
        f"SELECT * FROM {table} WHERE tenant_id=? AND id=?", (TENANT_ID, row_id),
    ).fetchone()


def delete(table, row_id):
    with connect() as db:
        db.execute(f"DELETE FROM {table} WHERE tenant_id=? AND id=?", (TENANT_ID, row_id))


def add_fixture(db, cleanup, table, **values):
    values["tenant_id"] = TENANT_ID
    placeholders = ", ".join("?" for _ in values)
    row_id = db.execute(
        f"INSERT INTO {table} ({', '.join(values)}) VALUES ({placeholders})",
        tuple(values.values()),
    ).lastrowid
    cleanup.callback(delete, table, row_id)
    return row_id


def contract_fixture(db):
    contract = db.execute(
        """SELECT id, owner_party_id FROM management_contracts
           WHERE tenant_id=? AND owner_party_id IS NOT NULL ORDER BY id LIMIT 1""",
        (TENANT_ID,),
    ).fetchone()
    assert contract is not None, "G104 harness must supply a management contract with an owner"
    return contract


def draft_fixture(cleanup):
    tag = uuid.uuid4().hex
    with connect() as db:
        contract = contract_fixture(db)
        template = add_fixture(db, cleanup, "document_templates",
                               document_type="OPERATIONAL", template_name=f"RW6 FI {tag}")
        body = {"items": [
            {"item_key": "item1", "label": "管理受託者の商号等"},
            {"item_key": "item2", "label": "管理業務の内容"},
            {"item_key": "item3", "label": "管理報酬の額"},
        ]}
        snapshot = {"title": "RW6 FI", "items": {
            "item1": {"value_state": "SET", "value": "株式会社テスト管理"},
            "item2": {"value_state": "SET", "value": "建物維持管理"},
            "item3": {"value_state": "SET", "value": "月額賃料の5%"},
        }}
        version = add_fixture(
            db, cleanup, "document_template_versions", template_id=template, version_no=1,
            body_definition=domain.canonical_json(body),
            # Fixture-fact alignment: the stored content hash must be
            # the product template-version hash (Gate DC-15 recomputes
            # template_version_content_hash over body/layout/legal
            # refs); a bare canonical hash of the body no longer
            # matches after the Stage-2 template-hash normalisation.
            content_hash=domain.template_version_content_hash(body, "", {}),
            legal_source_refs="{}", planned_from=date(2000, 1, 1), status="ACTIVE",
            # Fixture-fact alignment: an ACTIVE version that is meant to
            # be applicable must carry its actual application period
            # (Gate 1 / DC-14 requires actual_from); the previous
            # fixture omitted it and FI-1/FI-2 failed at the gate on
            # both the Stage-3 baseline and this candidate (pre-existing
            # fixture drift, not a product regression).
            actual_from=date(2000, 1, 1),
        )
        return add_fixture(
            db, cleanup, "document_instances", document_type="OPERATIONAL",
            legal_class="OPERATIONAL", legal_applicability="NOT_APPLICABLE",
            template_version_id=version, management_contract_id=contract["id"],
            recipient_party_id=contract["owner_party_id"], subject_refs="{}",
            business_root_key=f"rw6-fi-{tag}",
            content_snapshot=domain.canonical_json(snapshot),
            content_hash=domain.canonical_sha256(snapshot),
        )


def closure_fixture(cleanup):
    tag = f"RW6-FI-{uuid.uuid4().hex[:12]}"
    with connect() as db:
        contract = contract_fixture(db)
        # R4 fixture alignment (disclosed, continued): the closure
        # scenario runs on a CLONE of the seed contract (the harness
        # clone pattern, as in rework_rw6).  The seed contract itself
        # carries a real unit assignment (サンプル物件 01 / 101) whose
        # authoritative housing set takes precedence over any terms
        # snapshot housing in the M21 predicate, so the recorded
        # housing fact of this fixture (帳簿検証住宅 101号室) can only
        # be proven on a contract with no assignment record, where
        # the bound terms document is the housing source (A-3).
        seed_contract = db.execute(
            "SELECT * FROM management_contracts WHERE tenant_id=? AND id=?",
            (TENANT_ID, contract["id"]),
        ).fetchone()
        clone_values = {
            key: value for key, value in dict(seed_contract).items()
            if key not in ("id", "created_at", "updated_at", "tenant_id")
        }
        clone_values["contract_code"] = f"FI-{tag}"[:40]
        contract_id = add_fixture(db, cleanup, "management_contracts", **clone_values)
        branch = add_fixture(db, cleanup, "branches", branch_code=tag, branch_name=tag)
        year = db.execute(
            "SELECT fiscal_year, end_date FROM fiscal_years WHERE tenant_id=? AND end_date < '2026-11-30' ORDER BY id LIMIT 1",
            (TENANT_ID,),
        ).fetchone()
        if year is None:
            year = db.execute(
                "SELECT fiscal_year, end_date FROM fiscal_years WHERE tenant_id=? ORDER BY id LIMIT 1",
                (TENANT_ID,),
            ).fetchone()
        if year is None:
            end = date(2026, 3, 31)
            add_fixture(db, cleanup, "fiscal_years", fiscal_year=2025,
                        start_date=date(2025, 4, 1), end_date=end)
            year = dict(fiscal_year=2025, end_date=end)
        fiscal_year = year["fiscal_year"]
        # Fixture-fact alignment (S3-R1-11 / D-S3-2a): the recorded
        # entrustor name must be the actual entrustor fact of the
        # fixture contract's owner party, so the M21 source-consistency
        # revalidation at closure binds to a real fact.
        owner_name = db.execute(
            "SELECT display_name FROM parties WHERE tenant_id=? AND id=?",
            (TENANT_ID, contract["owner_party_id"]),
        ).fetchone()["display_name"]
        import json as _json
        # R4 fixture alignment (disclosed): bind a REAL terms document
        # stating the six facts recorded in fixture_items (N05) -- the
        # same alignment the R4 A cluster applied to the neighbour
        # closure suites and the r4fix single-point fix applied to
        # rework_rw6.  The entry previously carried
        # terms_version_id=NULL: no terms document, a bare
        # source_event_ref tag (no bound conclusion event), no source
        # confirmation and no gap disposition proved five of its six
        # items (only the entrustor name was proven, by the owner
        # party record), and it passed closure only through the
        # shape-pass compatibility fallback that R4 eliminated
        # (S3-R3-01/03).  Assertions below are unchanged.
        terms_snapshot = _json.dumps(
            {"owner_party_id": contract["owner_party_id"],
             "fee_amount": 50000, "business": "維持管理",
             "special": "NONE_CONFIRMED", "conclusion_date": "2026-05-01",
             "housing": [{"building": "帳簿検証住宅", "unit": "101"}]},
            ensure_ascii=False)
        existing_versions = [row["terms_version"] for row in db.execute(
            "SELECT terms_version FROM contract_terms_versions "
            "WHERE tenant_id=? AND contract_id=?",
            (TENANT_ID, contract_id)).fetchall()]
        terms_version_no = 91 if 91 not in existing_versions else max(existing_versions) + 1
        terms_id = add_fixture(
            db, cleanup, "contract_terms_versions", contract_id=contract_id,
            terms_version=terms_version_no, terms_snapshot=terms_snapshot,
            effective_from=date(2025, 4, 1), effective_to=None, created_by=2,
        )
        fixture_items = _json.dumps(
            {"委託者名": owner_name, "締結年月日": "2026-05-01",
             "対象住宅": "帳簿検証住宅 101号室", "受託業務内容": "維持管理",
             "報酬の額": 50000, "特約・参考事項": "NONE_CONFIRMED"},
            ensure_ascii=False)
        entry_id = add_fixture(
            db, cleanup, "statutory_book_entries", recorded_branch_id=branch,
            origin_branch_id=branch, recorded_fiscal_year=fiscal_year,
            origin_fiscal_year=fiscal_year, entry_kind="ORIGINAL",
            management_contract_id=contract_id, owner_party_id=contract["owner_party_id"],
            statutory_items=fixture_items, source_event_ref=tag, recorded_by=PREPARER_ID,
            terms_version_id=terms_id,
        )
        closure_id = add_fixture(
            db, cleanup, "statutory_book_closures", branch_id=branch, fiscal_year=fiscal_year,
            prepared_by=PREPARER_ID, prepared_at=domain._now_utc(),
            closure_base_date=year["end_date"],
        )
        return closure_id, entry_id


def fail_transaction(cleanup, endpoint, owner_table, owner_id, file_column, start_status):
    file_rows = []
    root = Path(os.environ.get("ATTACHMENT_STORAGE_DIR", "/app/attachments"))
    message = "RW6 FI audit failure"

    def fail_audit(db, actor, action, target_type, target_id, **kwargs):
        assert (target_type, target_id) == (owner_table, owner_id), action
        owner = fetch(db, owner_table, owner_id)
        row = fetch(db, "stored_files", owner[file_column])
        file_rows.append(row)
        cleanup.callback(delete, "stored_files", row["id"])
        cleanup.callback(delete, owner_table, owner_id)
        path = root / row["storage_key"]
        tmp_paths = list(path.parent.glob(path.name + ".tmp-*"))
        cleanup.callback(path.unlink, missing_ok=True)
        for tmp in tmp_paths:
            cleanup.callback(tmp.unlink, missing_ok=True)
        assert not path.exists() and len(tmp_paths) == 1, (path, tmp_paths)
        assert domain._g104_file_sha256(tmp_paths[0]) == row["sha256"]
        raise RuntimeError(message)

    try:
        with patch_audit(endpoint, fail_audit):
            endpoint(owner_id, {}, ACTOR)
    except RuntimeError as error:
        assert str(error) == message, error
    else:
        raise AssertionError("audit fault did not propagate")
    assert len(file_rows) == 1, file_rows
    row = file_rows[0]
    with connect() as db:
        assert fetch(db, "stored_files", row["id"]) is None, row
        owner = fetch(db, owner_table, owner_id)
        assert owner["status"] == start_status and owner[file_column] is None, owner
    path = root / row["storage_key"]
    assert not path.exists() and not list(path.parent.glob(path.name + ".tmp-*")), path


def fail_publish(cleanup, endpoint, owner_table, owner_id, file_column, end_status):
    attempts = []

    def fail_link(tmp_path, path):
        tmp = Path(tmp_path)
        path = Path(path)
        raw = tmp.read_bytes()
        attempts.append((path, raw))
        cleanup.callback(tmp.unlink, missing_ok=True)
        cleanup.callback(path.unlink, missing_ok=True)
        raise OSError(errno.EIO, "RW6 FI link failure", str(path))

    # Suppress fixture audit writes so no permanent audit rows are created.
    try:
        with patch_audit(endpoint, lambda *args, **kwargs: None):
            with patch.object(domain.os, "link", side_effect=fail_link):
                endpoint(owner_id, {}, ACTOR)
    except OSError as error:
        assert error.errno == errno.EIO and error.strerror == "RW6 FI link failure", error
    else:
        raise AssertionError("link fault did not propagate")
    assert len(attempts) == 1, attempts
    path, raw = attempts[0]
    with connect() as db:
        owner = fetch(db, owner_table, owner_id)
        row = fetch(db, "stored_files", owner[file_column])
        # Remove the referring row before deleting its stored file.
        cleanup.callback(delete, "stored_files", row["id"])
        cleanup.callback(delete, owner_table, owner_id)
        assert owner["status"] == end_status and row["status"] == "ACTIVE", (owner, row)
    assert not path.exists(), path
    assert hashlib.sha256(raw).hexdigest() == row["sha256"]
    return row, path, raw


def require_reconcile_status(row, status):
    reconcile = captured(route("get_files_reconciliation"), "_reconcile_g104_files").cell_contents
    with connect() as db:
        execute = db.execute

        def execute_for_fixture(query, params=()):
            # Keep real locking and rebuild queries while limiting repairs to our row.
            if query.startswith("SELECT id, storage_key, sha256 FROM stored_files"):
                query = query.replace("ORDER BY id", "AND id=? ORDER BY id")
                params = (*params, row["id"])
            return execute(query, params)

        with patch.object(db, "execute", side_effect=execute_for_fixture):
            result = reconcile(db, repair=True)
    expected = dict(storage_key=row["storage_key"], status=status, file_id=row["id"])
    assert expected in result["details"], result


def fi_1():
    with ExitStack() as cleanup:
        instance_id = draft_fixture(cleanup)
        fail_transaction(cleanup, route("issue_instance"), "document_instances",
                         instance_id, "file_id", "DRAFT")


def fi_2():
    with ExitStack() as cleanup:
        instance_id = draft_fixture(cleanup)
        row, path, raw = fail_publish(cleanup, route("issue_instance"), "document_instances",
                                      instance_id, "file_id", "ISSUED")
        require_reconcile_status(row, "REPAIRED")
        assert path.read_bytes() == raw and domain._g104_file_sha256(path) == row["sha256"]


def fi_3():
    with ExitStack() as cleanup:
        closure_id, entry_id = closure_fixture(cleanup)
        endpoint = route("close_book_closure")
        fail_transaction(cleanup, endpoint, "statutory_book_closures",
                         closure_id, "export_file_id", "PREPARED")
        row, path, raw = fail_publish(cleanup, endpoint, "statutory_book_closures",
                                      closure_id, "export_file_id", "CLOSED")
        with connect() as db:
            assert fetch(db, "statutory_book_closures", closure_id)["export_hash"] == row["sha256"]
        require_reconcile_status(row, "REPAIRED")
        assert path.read_bytes() == raw and domain._g104_file_sha256(path) == row["sha256"]
        with connect() as db:
            db.execute(
                """UPDATE statutory_book_entries SET statutory_items=?
                   WHERE tenant_id=? AND id=?""",
                ('{"fee": "9%"}', TENANT_ID, entry_id),
            )
        path.unlink()
        require_reconcile_status(row, "REPAIR_REFUSED_HASH")
        assert not path.exists(), path


def fi_4():
    with TemporaryDirectory() as directory:
        path = Path(directory) / "target"
        tmp = Path(directory) / "candidate"
        existing = b"existing bytes"
        candidate = b"candidate bytes"
        path.write_bytes(existing)
        tmp.write_bytes(candidate)
        try:
            domain._publish_g104_file(tmp, path, hashlib.sha256(candidate).hexdigest())
        except RuntimeError as error:
            assert str(error) == f"g104 publish refused: existing file hash mismatch: {path}"
        else:
            raise AssertionError("publish accepted a mismatched file")
        assert path.read_bytes() == existing and not tmp.exists()
        tmp.write_bytes(existing)
        outcome = domain._publish_g104_file(tmp, path, hashlib.sha256(existing).hexdigest())
        assert outcome == "already_present", outcome
        assert path.read_bytes() == existing and not tmp.exists()


def main():
    failures = 0
    for number, check in enumerate((fi_1, fi_2, fi_3, fi_4), 1):
        try:
            check()
        except Exception as error:
            failures += 1
            print(f"FAIL FI-{number} {error!r}", flush=True)
        else:
            print(f"PASS FI-{number}", flush=True)
    print(f"FI_DONE failures={failures}", flush=True)
    return int(failures != 0)


if __name__ == "__main__":
    sys.exit(main())
