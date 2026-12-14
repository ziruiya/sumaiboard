"""G1-06 B8 v34 schema verification (live).

Verifies the B8 migration v34 (build brief section 3, module A
ownership) against information_schema: portal_enablement
(spec 14), data_classification_registry (15.1), export_packages
(15.3), support_tickets / support_ticket_replies (16.2),
incident_notices (16.3), audit_anchors / anchor_triggers (17).
Also pins the product shape after v34: 259 tables and the
migration registry exactly {1..34}, plus the portal unique
pair (decision-row key and the single-active-credential key).
The expectations below are stated independently of the
migration code.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

FAILURES = []


def expect(name, condition, detail=""):
    if condition:
        print(f"PASS {name}")
    else:
        print(f"FAIL {name} :: {detail}")
        FAILURES.append(name)


def col(table, column):
    return h.sql(
        "SELECT CONCAT(COLUMN_TYPE, '/', IS_NULLABLE) FROM "
        "information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND COLUMN_NAME='{column}'")


COLUMN_SPECS = [
    ('portal_enablement', 'tenant_id', 'int/NO'),
    ('portal_enablement', 'row_kind', 'varchar(24)/NO'),
    ('portal_enablement', 'enablement_key', 'int/YES'),
    ('portal_enablement', 'decision', 'varchar(16)/YES'),
    ('portal_enablement', 'decided_by', 'int/YES'),
    ('portal_enablement', 'decided_at', 'datetime/YES'),
    ('portal_enablement', 'checklist', 'json/YES'),
    ('portal_enablement', 'evidence_file_id', 'int/YES'),
    ('portal_enablement', 'premise_digests', 'json/YES'),
    ('portal_enablement', 'suspension_reason', 'varchar(300)/YES'),
    ('portal_enablement', 'party_id', 'int/YES'),
    ('portal_enablement', 'contract_id', 'int/YES'),
    ('portal_enablement', 'credential_hash', 'char(64)/YES'),
    ('portal_enablement', 'invitation_status', 'varchar(16)/YES'),
    ('portal_enablement', 'issued_by', 'int/YES'),
    ('portal_enablement', 'issued_at', 'datetime/YES'),
    ('portal_enablement', 'expires_at', 'datetime/YES'),
    ('portal_enablement', 'previous_invitation_id', 'bigint/YES'),
    ('portal_enablement', 'active_key', 'varchar(80)/YES'),
    ('portal_enablement', 'bound_user_id', 'int/YES'),
    ('portal_enablement', 'invitation_id', 'bigint/YES'),
    ('portal_enablement', 'binding_status', 'varchar(16)/YES'),
    ('portal_enablement', 'bound_at', 'datetime/YES'),
    ('portal_enablement', 'version', 'int/NO'),
    ('portal_enablement', 'created_at', 'datetime/NO'),
    ('portal_enablement', 'updated_at', 'datetime/NO'),
    ('data_classification_registry', 'tenant_id', 'int/NO'),
    ('data_classification_registry', 'table_name', 'varchar(120)/NO'),
    ('data_classification_registry', 'classification', 'varchar(24)/NO'),
    ('data_classification_registry', 'excluded_fields', 'json/YES'),
    ('data_classification_registry', 'basis', 'varchar(500)/NO'),
    ('data_classification_registry', 'registered_by', 'int/NO'),
    ('data_classification_registry', 'approved_by', 'int/YES'),
    ('data_classification_registry', 'status', 'varchar(20)/NO'),
    ('data_classification_registry', 'version', 'int/NO'),
    ('data_classification_registry', 'created_at', 'datetime/NO'),
    ('data_classification_registry', 'updated_at', 'datetime/NO'),
    ('export_packages', 'tenant_id', 'int/NO'),
    ('export_packages', 'package_code', 'varchar(32)/NO'),
    ('export_packages', 'requested_by', 'int/NO'),
    ('export_packages', 'approved_by', 'int/YES'),
    ('export_packages', 'reason', 'varchar(500)/NO'),
    ('export_packages', 'status', 'varchar(16)/NO'),
    ('export_packages', 'designated_downloader_id', 'int/YES'),
    ('export_packages', 'manifest_file_id', 'int/YES'),
    ('export_packages', 'archive_file_id', 'int/YES'),
    ('export_packages', 'snapshot_at', 'datetime/YES'),
    ('export_packages', 'pinned_file_ids', 'json/YES'),
    ('export_packages', 'expires_at', 'datetime/YES'),
    ('export_packages', 'delivered_by', 'int/YES'),
    ('export_packages', 'delivered_at', 'datetime/YES'),
    ('export_packages', 'execution_key', 'varchar(200)/YES'),
    ('export_packages', 'version', 'int/NO'),
    ('export_packages', 'created_at', 'datetime/NO'),
    ('export_packages', 'updated_at', 'datetime/NO'),
    ('support_tickets', 'tenant_id', 'int/NO'),
    ('support_tickets', 'ticket_code', 'varchar(32)/NO'),
    ('support_tickets', 'category', 'varchar(24)/NO'),
    ('support_tickets', 'title', 'varchar(200)/NO'),
    ('support_tickets', 'body', 'text/NO'),
    ('support_tickets', 'related_refs', 'json/YES'),
    ('support_tickets', 'status', 'varchar(16)/NO'),
    ('support_tickets', 'assignee', 'int/YES'),
    ('support_tickets', 'customer_visibility', 'varchar(16)/NO'),
    ('support_tickets', 'internal_note', 'text/YES'),
    ('support_tickets', 'created_by', 'int/NO'),
    ('support_tickets', 'created_at', 'datetime/NO'),
    ('support_tickets', 'updated_at', 'datetime/NO'),
    ('support_ticket_replies', 'tenant_id', 'int/NO'),
    ('support_ticket_replies', 'ticket_id', 'bigint/NO'),
    ('support_ticket_replies', 'speaker_user_id', 'int/NO'),
    ('support_ticket_replies', 'speaker_role', 'varchar(40)/NO'),
    ('support_ticket_replies', 'body', 'text/NO'),
    ('support_ticket_replies', 'attachment_file_id', 'int/YES'),
    ('support_ticket_replies', 'created_at', 'datetime/NO'),
    ('incident_notices', 'tenant_id', 'int/NO'),
    ('incident_notices', 'notice_key', 'varchar(64)/NO'),
    ('incident_notices', 'title', 'varchar(200)/NO'),
    ('incident_notices', 'body', 'text/NO'),
    ('incident_notices', 'severity', 'varchar(16)/NO'),
    ('incident_notices', 'status', 'varchar(16)/NO'),
    ('incident_notices', 'effective_from', 'datetime/YES'),
    ('incident_notices', 'effective_to', 'datetime/YES'),
    ('incident_notices', 'visible_scope', 'varchar(24)/NO'),
    ('incident_notices', 'visible_tenants', 'json/YES'),
    ('incident_notices', 'source', 'varchar(16)/NO'),
    ('incident_notices', 'signature', 'varchar(512)/YES'),
    ('incident_notices', 'supersedes_id', 'bigint/YES'),
    ('incident_notices', 'created_by', 'int/YES'),
    ('incident_notices', 'created_at', 'datetime/NO'),
    ('audit_anchors', 'tenant_id', 'int/NO'),
    ('audit_anchors', 'chain_id', 'varchar(120)/NO'),
    ('audit_anchors', 'anchor_request_id', 'varchar(120)/NO'),
    ('audit_anchors', 'last_event_seq', 'bigint/NO'),
    ('audit_anchors', 'chain_head_hash', 'char(64)/NO'),
    ('audit_anchors', 'snapshot_at', 'datetime/NO'),
    ('audit_anchors', 'anchored_at', 'datetime/YES'),
    ('audit_anchors', 'environment_id', 'varchar(120)/NO'),
    ('audit_anchors', 'anchor_storage_ref', 'varchar(300)/YES'),
    ('audit_anchors', 'trigger_kind', 'varchar(24)/NO'),
    ('audit_anchors', 'status', 'varchar(20)/NO'),
    ('audit_anchors', 'failure_reason', 'text/YES'),
    ('audit_anchors', 'attempt_no', 'int/NO'),
    ('audit_anchors', 'next_retry_at', 'datetime/YES'),
    ('audit_anchors', 'channel', 'varchar(64)/NO'),
    ('audit_anchors', 'version', 'int/NO'),
    ('audit_anchors', 'created_at', 'datetime/NO'),
    ('audit_anchors', 'updated_at', 'datetime/NO'),
    ('anchor_triggers', 'tenant_id', 'int/NO'),
    ('anchor_triggers', 'trigger_kind', 'varchar(24)/NO'),
    ('anchor_triggers', 'target_ref', 'varchar(300)/YES'),
    ('anchor_triggers', 'idempotency_key', 'varchar(200)/NO'),
    ('anchor_triggers', 'process_status', 'varchar(16)/NO'),
    ('anchor_triggers', 'result_summary', 'json/YES'),
    ('anchor_triggers', 'created_at', 'datetime/NO'),
    ('anchor_triggers', 'processed_at', 'datetime/YES'),
]

for table, column, expected in COLUMN_SPECS:
    actual = col(table, column)
    expect(f"{table}.{column} is {expected}", actual == expected,
           actual)

UNIQUES = [
    ('portal_enablement', 'enablement_key'),
    ('portal_enablement', 'tenant_id,party_id,active_key'),
    ('data_classification_registry', 'tenant_id,table_name,version'),
    ('export_packages', 'tenant_id,package_code'),
    ('support_tickets', 'tenant_id,ticket_code'),
    ('audit_anchors', 'tenant_id,anchor_request_id'),
    ('anchor_triggers', 'tenant_id,idempotency_key'),
]

for table, cols in UNIQUES:
    n = h.sql(
        "SELECT COUNT(*) FROM (SELECT GROUP_CONCAT(COLUMN_NAME "
        "ORDER BY SEQ_IN_INDEX) AS cols FROM "
        "information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND NON_UNIQUE=0 "
        "GROUP BY INDEX_NAME) u "
        f"WHERE u.cols='{cols}'")
    expect(f"business UNIQUE {table}({cols})", n == "1", n)

NEW_TABLES = ['portal_enablement', 'data_classification_registry', 'export_packages', 'support_tickets', 'support_ticket_replies', 'incident_notices', 'audit_anchors', 'anchor_triggers']

for table in NEW_TABLES:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}'")
    expect(f"new B8 table {table} exists", n == "1", n)

versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
expect("migrations registry is exactly {1..34}",
       versions == ",".join(str(i) for i in range(1, 35)), versions)

tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME<>'sc_m05_probe'")
expect("table count is 259 (251 at v33 + 8 B8 tables)",
       tables == "259", tables)

TOTAL = (len(COLUMN_SPECS) + len(UNIQUES) + len(NEW_TABLES) + 2)
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
