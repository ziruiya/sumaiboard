"""Module D live checks. Run against an isolated sample app and MySQL via G104_*."""
import hashlib
import json
import subprocess
import uuid
from urllib.parse import urlparse

import g104harness as h

G106 = "/api/rental/g106"
G103 = "/api/rental/g103"


def guard_environment():
    """These fixtures write only to the sample app's own local database."""
    parsed = urlparse(h.BASE)
    assert parsed.hostname == "127.0.0.1"
    assert h._container_http_binding(h.APP_CONTAINER, parsed.port)
    env = subprocess.check_output(
        ["docker", "exec", h.APP_CONTAINER, "printenv", "DEPLOYMENT_PROFILE",
         "DEPLOYMENT_ID", "DB_HOST", "DB_NAME", "DEPLOYMENT_TENANT_ID", "PUBLIC_SAMPLE_MODE"],
        text=True, timeout=h.DOCKER_TIMEOUT).splitlines()
    assert env == ["sample", h.EXPECTED_DEPLOYMENT_ID, h.MYSQL_CONTAINER,
                   h.DB_NAME, "1", "false"], env
    assert h.sql("SELECT DATABASE()") == h.DB_NAME


def request(client, method, path, payload=None, *, expect=200, code=None):
    status, body = client.call(method, path, payload)
    message = str(body.get("detail", "")) if isinstance(body, dict) else ""
    h.check(f"{method} {path} -> {expect}" + (f" {code}" if code else ""),
            status == expect and (code is None or message.startswith(code)), (status, body))
    assert status == expect and (code is None or message.startswith(code)), (status, body)
    return body


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def fixture(tag, manager_id, poster_id):
    return tuple(map(int, h.sql(f"""
        INSERT INTO onboarding_plans
          (plan_code,customer_name,cutoff_date,first_open_month,required_scopes,
           status,approved_by,approved_at)
        VALUES ('{tag}','B5D fixture','2026-11-30','2026-12-01',
          '{{"OPENING_ACCOUNTS":{{"status":"REQUIRED","identity_keys":["A","B"]}},
             "UNRESOLVED":{{"status":"REQUIRED","identity_keys":["F11"]}}}}',
          'READY_FOR_FIRST_MONTH',{poster_id},UTC_TIMESTAMP(6));
        SET @plan=LAST_INSERT_ID();
        INSERT INTO onboarding_import_jobs
          (job_code,plan_id,track,source_system,source_namespace,source_description,
           cutoff_date,first_open_month,template_code,template_version,status,
           file_set,declared_totals,requested_by,posted_by)
        VALUES ('{tag}',@plan,'OPENING','B5D','{tag}','fixture','2026-11-30',
                '2026-12-01','F',1,'POSTED','[]','{{"amount":300}}',{manager_id},{poster_id});
        SET @job=LAST_INSERT_ID();
        INSERT INTO migration_batches
          (batch_code,migration_kind,source_description,cutoff_date,first_open_month,
           status,posted_by,control_totals)
        VALUES ('OPN-{tag}','INITIAL_ONBOARDING','fixture','2026-11-30','2026-12-01',
                'POSTED',{poster_id},'{{}}');
        SET @batch=LAST_INSERT_ID();
        INSERT INTO fund_accounts (account_code,account_name,account_type,is_simulated,status)
        VALUES ('{tag}-A','fixture','OWNER_FUNDS',1,'ACTIVE'),
               ('{tag}-B','fixture','OWNER_FUNDS',1,'ACTIVE');
        INSERT INTO import_staging_rows
          (job_id,file_seq,sheet_kind,row_no,source_record_key,object_category,raw_payload,
           normalized_payload,payload_hash,row_status,candidate_flag)
        VALUES
          (@job,1,'F1',1,'A','OPENING_BALANCE','{{}}',
           '{{"account_key":"{tag}-A","proven_amount":100}}',REPEAT('a',64),'VALIDATED',1),
          (@job,1,'F1',2,'B','OPENING_BALANCE','{{}}',
           '{{"account_key":"{tag}-B","proven_amount":200}}',REPEAT('b',64),'VALIDATED',1),
          (@job,1,'F11',1,'F11','UNRESOLVED','{{}}',
           '{{"amount":1,"assignee_key":"EX-01"}}',REPEAT('c',64),'VALIDATED',1);
        INSERT INTO migration_batch_items
          (batch_id,source_system,source_namespace,source_record_key,source_identity_key,
           object_category,source_payload_hash,source_payload,source_amount,posted_amount,
           result,follow_up_due,follow_up_status)
        VALUES
          (@batch,'B5D','{tag}','F1:{tag}-A:2026-11-30',
           'B5D:{tag}:OPENING_BALANCE:F1:{tag}-A:2026-11-30',
           'OPENING_BALANCE',REPEAT('a',64),'{{}}',100,100,'POSTED',NULL,NULL),
          (@batch,'B5D','{tag}','F1:{tag}-B:2026-11-30',
           'B5D:{tag}:OPENING_BALANCE:F1:{tag}-B:2026-11-30',
           'OPENING_BALANCE',REPEAT('b',64),'{{}}',200,200,'POSTED',NULL,NULL),
          (@batch,'B5D','{tag}','F11','B5D:{tag}:UNRESOLVED:F11',
           'UNRESOLVED',REPEAT('c',64),'{{"amount":1,"assignee_key":"EX-01"}}',
           0,NULL,'POSTED','2026-12-31','PENDING');
        INSERT INTO fund_ledger_entries
          (entry_code,transaction_group_id,fund_account_id,fund_category,entry_type,direction,
           amount,posting_date,accounting_month,source_type,source_id,migration_batch_id)
        SELECT CONCAT('{tag}-',m.id), '{tag}', a.id,'OWNER_FUNDS','OPENING_BALANCE','IN',
               m.source_amount,'2026-11-30','2026-12-01','OPENING_BALANCE',m.id,@batch
          FROM migration_batch_items m JOIN fund_accounts a
            ON m.source_record_key=CONCAT('F1:',a.account_code,':2026-11-30')
         WHERE m.batch_id=@batch;
        INSERT INTO opening_fund_segments (fund_entry_id,segment_key,purpose,amount)
        SELECT id,'free','UNATTRIBUTED_FREE',amount FROM fund_ledger_entries
         WHERE migration_batch_id=@batch;
        INSERT INTO system_configs (config_key,value_json,updated_at)
        VALUES ('cutover_state:management_fee','"ACTIVATED"',UTC_TIMESTAMP()),
               ('cutover_state:expenses','"ACTIVATED"',UTC_TIMESTAMP()),
               ('cutover_state:remittance','"ACTIVATED"',UTC_TIMESTAMP())
        ON DUPLICATE KEY UPDATE value_json='"ACTIVATED"';
        SELECT @plan,@job,@batch;
    """).split()))


def main():
    guard_environment()
    h.check("migration v31 applied", h.sql(
        "SELECT COUNT(*) FROM rental_schema_migrations WHERE version=31") == "1")
    tag = "B5D-" + uuid.uuid4().hex[:8]
    manager_id = int(h.sql("SELECT id FROM users WHERE employee_code='SM-01'"))
    poster_id = int(h.sql("SELECT id FROM users WHERE employee_code='EX-01'"))
    executive_id = int(h.sql(f"""
        INSERT INTO users (name,role,store_id,employee_code,display_name,password_hash,
                           account_status,must_change_password)
        SELECT name,role,store_id,'{tag}',display_name,password_hash,'ACTIVE',0
          FROM users WHERE id={poster_id};
        SELECT LAST_INSERT_ID();
    """))
    manager = h.demo(manager_id)
    poster = h.demo(poster_id)
    executive = h.demo(executive_id)
    gate_check = G106 + "/first-month-gate/check"
    request(manager, "POST", gate_check, {"operation": "payment_allocation"},
            expect=403, code="E-GATE-CLOSED")
    request(manager, "POST", gate_check, {"operation": "not-a-known-operation"},
            expect=403, code="E-GATE-AMBIGUOUS")
    request(manager, "POST", gate_check, {"operation": "bank_statement_evidence_import"})

    plan_id, job_id, batch_id = fixture(tag, manager_id, poster_id)
    job = f"{G106}/jobs/{job_id}"
    plan = f"{G106}/plans/{plan_id}"
    reconcile = job + "/reconcile"
    confirm = reconcile + "/confirm"
    gate = plan + "/first-month-gate"
    snapshots = job + "/control-snapshots"
    initial = request(manager, "POST", reconcile)
    initial_id = initial["report"]["id"]
    result = initial["reconciliation"]
    h.check("F11 is isolated and blocks until evidence exists",
            result["unresolved"]["blocking"] and not result["zero_diff"] and
            len(result["fund_equation"]) == 2 and all(e["ok"] for e in result["fund_equation"]),
            result)
    h.check("canonical fact version hash", initial["fact_version_hash"] == digest(initial["fact_version"]))
    rows = request(manager, "GET", snapshots)
    h.check("three snapshots use integer current facts",
            {row["snapshot_kind"] for row in rows} == {"DECLARED", "VALIDATED", "POSTED"}
            and all(row["version"] == 1 and row["amounts"]["total"] == 300
                    and row["amounts"]["new_posted"] == 300
                    and row["snapshot_hash"] == digest({
                        "job_id": job_id, "kind": row["snapshot_kind"],
                        "version": row["version"], "amounts": row["amounts"],
                    }) for row in rows), rows)
    request(poster, "POST", confirm, {"report_id": initial_id},
            expect=403, code="E-RECONCILER-QUALIFICATION")
    request(executive, "POST", job + "/transition", {"to_status": "RECONCILED"},
            expect=409, code="E-RECONCILE-STATE")
    request(executive, "POST", confirm, {"report_id": initial_id},
            expect=422, code="E-CTRL-TOTAL")
    for path, payload in (
        ("/payments/0/allocations", {"charge_id": 0, "amount": 1}),
        ("/tenant-refunds/0/execute", {"evidence_bank_transaction_id": 0}),
        ("/settlements/generate", {"management_contract_id": 0, "period_month": "2026-12-01"}),
        ("/payment-instructions", {"instruction_code": "B5D", "payee_party_id": 0,
         "payer_fund_source": "OWNER_DEPOSIT", "fund_account_id": 1,
         "scheduled_date": "2026-12-01", "idempotency_key": "B5D", "lines": [{}]}),
        ("/expenses/direct-payments", {"liability_id": 0, "amount": 1,
         "paid_date": "2026-12-01", "payee_party_id": 0,
         "evidence_ref": "B5D", "idempotency_key": "B5D"}),
    ):
        request(executive, "POST", G103 + path, payload, expect=403, code="E-GATE-CLOSED")

    h.sql(f"""UPDATE migration_batch_items
              SET source_payload=JSON_SET(source_payload,'$.evidence_ref','reviewed-evidence')
              WHERE batch_id={batch_id} AND object_category='UNRESOLVED'""")
    ready = request(manager, "POST", reconcile)
    report = ready["report"]
    h.check("fresh zero-diff report with stored canonical JSON", ready["reconciliation"]["zero_diff"]
            and report["report_hash"] == h.sql(
                f"SELECT sha256 FROM stored_files WHERE id={report['report_file_id']}"), ready)
    storage_key = h.sql(f"SELECT storage_key FROM stored_files WHERE id={report['report_file_id']}")
    file_hash = subprocess.check_output(
        ["docker", "exec", h.APP_CONTAINER, "sha256sum", f"/app/attachments/{storage_key}"],
        text=True, timeout=h.DOCKER_TIMEOUT).split()[0]
    h.check("report bytes match the stored SHA-256", file_hash == report["report_hash"])
    request(executive, "POST", confirm, {"report_id": initial_id},
            expect=409, code="E-RECONCILE-STALE")
    request(executive, "POST", confirm, {"report_id": report["id"]})
    state = request(manager, "GET", gate)
    h.check("nine conditions open the first-month gate", state["open"]
            and len(state["conditions"]) == 9, state)
    request(manager, "POST", gate_check, {"operation": "payment_allocation", "plan_id": plan_id})

    h.sql(f"""UPDATE import_staging_rows SET source_record_key='replacement'
              WHERE job_id={job_id} AND source_record_key='A'""")
    changed = request(manager, "GET", gate)
    h.check("staged substitution closes the gate on read",
            not changed["open"] and not changed["conditions"]["c3_identity_complete"]["ok"], changed)
    h.sql(f"""UPDATE import_staging_rows SET source_record_key='A'
              WHERE job_id={job_id} AND source_record_key='replacement'""")

    h.sql(f"""UPDATE opening_fund_segments s JOIN fund_ledger_entries e ON e.id=s.fund_entry_id
              SET s.amount=s.amount+IF(e.amount=100,1,-1),s.updated_at=UTC_TIMESTAMP(6)
              WHERE e.migration_batch_id={batch_id}""")
    broken = request(manager, "POST", reconcile)
    h.check("equal grand totals still fail entry equations and suspend the plan",
            broken["suspended"] and sum(d.startswith("E-FUND-EQ")
                                       for d in broken["reconciliation"]["differences"]) == 2,
            broken)
    closed = request(manager, "GET", gate)
    h.check("suspension closes the read-time gate", closed["suspended"] and not closed["open"], closed)
    request(poster, "POST", plan + "/recover", {"correction_actor_id": poster_id},
            expect=403, code="E-RECOVERY-QUALIFICATION")
    request(executive, "POST", plan + "/recover", {"correction_actor_id": poster_id},
            expect=422, code="E-RECOVERY-PRECONDITION")
    h.sql(f"""UPDATE opening_fund_segments s JOIN fund_ledger_entries e ON e.id=s.fund_entry_id
              SET s.amount=e.amount,s.updated_at=UTC_TIMESTAMP(6)
              WHERE e.migration_batch_id={batch_id}""")
    corrected = request(manager, "POST", reconcile)
    request(executive, "POST", confirm, {"report_id": corrected["report"]["id"]})
    recovered = request(executive, "POST", plan + "/recover", {"correction_actor_id": poster_id})
    h.check("recovery returns IN_PROGRESS and records the confirmed report",
            recovered["status"] == "IN_PROGRESS" and recovered["recovery"]["report_ids"]
            == [corrected["report"]["id"]] and recovered["recovery"]["audit_id"], recovered)
    request(manager, "GET", job + "/reconciliation-reports")
    request(manager, "GET", G106 + "/first-month-gate/blocking-items")
    h.finish()


if __name__ == "__main__":
    main()
