"""Rental schema, sample data, and staff workflows."""

import hashlib
import json
import os
import random
import re
import uuid
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr
from pymysql.err import IntegrityError, OperationalError

from backend.deployment_context import deployment_tenant_id

TENANT_ID = deployment_tenant_id()
JST = ZoneInfo("Asia/Tokyo")


class ChargeTypeCreateInput(BaseModel):
    """FIX-P P-7 (FIX-D OpenAPI follow-up): typed request schema for
    POST /api/rental/charge-types so the FastAPI-generated schema (the
    contract surface; no standalone OpenAPI document exists in this
    repo) names the accepted fields. Strict types preserve the
    endpoint's existing acceptance semantics exactly: fields() below
    still performs the full validation (unknown keys, code pattern,
    beneficiary / tax-category membership, duplicate code) on the
    dumped payload, extra keys included (extra="allow" keeps them
    visible to fields(), which rejects them as before)."""
    model_config = ConfigDict(extra="allow")
    charge_code: StrictStr
    charge_name: StrictStr
    beneficiary_type: StrictStr
    tax_category: StrictStr
    refundable: StrictBool
    recurring: StrictBool
    settlement_eligible: StrictBool

# Tables are declared in dependency order so reset can drop them in reverse order.
TABLE_DEFINITIONS = {
    "parties": """
        party_code VARCHAR(40) NOT NULL, party_type VARCHAR(24) NOT NULL,
        display_name VARCHAR(200) NOT NULL, name_kana VARCHAR(200), postal_code VARCHAR(20),
        address VARCHAR(500), phone VARCHAR(50), email VARCHAR(255), contact_person VARCHAR(120),
        remittance_destination_ref VARCHAR(120), status VARCHAR(24) NOT NULL, notes TEXT,
        UNIQUE (tenant_id, party_code)
    """,
    "buildings": """
        building_code VARCHAR(40) NOT NULL, building_name VARCHAR(200) NOT NULL,
        postal_code VARCHAR(20), address VARCHAR(500) NOT NULL, building_type VARCHAR(40) NOT NULL,
        structure_type VARCHAR(40), construction_month DATE, floor_count INT,
        management_start_date DATE, status VARCHAR(24) NOT NULL, notes TEXT,
        UNIQUE (tenant_id, building_code)
    """,
    "parking_lots": """
        lot_code VARCHAR(40) NOT NULL, building_id BIGINT NOT NULL,
        monthly_rent BIGINT NOT NULL, status VARCHAR(24) NOT NULL,
        notes TEXT,
        registration_revoked_at DATETIME(6) NULL,
        registration_revoked_by INT NULL,
        registration_revoked_reason VARCHAR(255) NULL,
        UNIQUE (tenant_id, lot_code)
    """,
    "units": """
        building_id BIGINT NOT NULL, unit_number VARCHAR(32) NOT NULL, owner_party_id BIGINT NOT NULL,
        floor_number INT, floor_area DECIMAL(8,2), layout_type VARCHAR(32),
        advertised_rent BIGINT NOT NULL, advertised_common_fee BIGINT NOT NULL,
        management_status VARCHAR(24) NOT NULL, occupancy_status VARCHAR(24) NOT NULL, notes TEXT,
        UNIQUE (tenant_id, building_id, unit_number)
    """,
    "fee_plans": """
        plan_code VARCHAR(40) NOT NULL, plan_name VARCHAR(120) NOT NULL, plan_version INT NOT NULL,
        rate DECIMAL(9,6) NOT NULL, calculation_basis VARCHAR(32) NOT NULL,
        included_charge_types JSON NOT NULL, tax_inclusive BOOLEAN NOT NULL, tax_rate DECIMAL(9,6) NOT NULL,
        vacancy_exempt BOOLEAN NOT NULL, rounding_rule VARCHAR(24) NOT NULL,
        minimum_fee BIGINT NOT NULL, effective_from DATE NOT NULL, effective_to DATE,
        status VARCHAR(24) NOT NULL, UNIQUE (tenant_id, plan_code, plan_version)
    """,
    "management_contracts": """
        contract_code VARCHAR(40) NOT NULL, owner_party_id BIGINT NOT NULL,
        principal_party_id BIGINT NOT NULL, payee_party_id BIGINT NOT NULL,
        acquisition_channel VARCHAR(32) NOT NULL, accepted_date DATE NOT NULL, acquired_date DATE,
        start_date DATE NOT NULL, end_date DATE, previous_manager_name VARCHAR(200),
        assigned_user_id INT NOT NULL, fee_plan_id BIGINT NOT NULL, fee_plan_version INT NOT NULL,
        fee_plan_snapshot JSON NOT NULL, charge_rule_snapshot JSON NOT NULL,
        settlement_cutoff_day TINYINT NOT NULL, remittance_day TINYINT NOT NULL,
        deposit_custodian VARCHAR(32) NOT NULL, status VARCHAR(24) NOT NULL,
        termination_reason TEXT, notes TEXT, UNIQUE (tenant_id, contract_code)
    """,
    "management_contract_units": """
        management_contract_id BIGINT NOT NULL, unit_id BIGINT NOT NULL,
        valid_from DATE NOT NULL, valid_to DATE,
        UNIQUE (tenant_id, management_contract_id, unit_id, valid_from)
    """,
    "applications": """
        application_code VARCHAR(40) NOT NULL, unit_id BIGINT NOT NULL, applicant_party_id BIGINT NOT NULL,
        application_date DATE NOT NULL, application_channel VARCHAR(32) NOT NULL,
        desired_move_in_date DATE NOT NULL, proposed_rent BIGINT NOT NULL,
        proposed_common_fee BIGINT NOT NULL, screening_result VARCHAR(24) NOT NULL,
        external_procedure_status VARCHAR(32) NOT NULL, external_reference VARCHAR(120),
        cancellation_reason TEXT, assigned_user_id INT NOT NULL, status VARCHAR(24) NOT NULL,
        notes TEXT, UNIQUE (tenant_id, application_code)
    """,
    "leases": """
        lease_code VARCHAR(40) NOT NULL, application_id BIGINT, unit_id BIGINT NOT NULL,
        tenant_party_id BIGINT NOT NULL, guarantor_party_id BIGINT, contract_type VARCHAR(32) NOT NULL,
        signed_date DATE, start_date DATE NOT NULL, scheduled_end_date DATE, actual_move_in_date DATE,
        rent_amount BIGINT NOT NULL, common_fee_amount BIGINT NOT NULL,
        deposit_amount BIGINT NOT NULL, key_money_amount BIGINT NOT NULL,
        payment_due_day TINYINT NOT NULL, proration_rule VARCHAR(32) NOT NULL,
        external_signature_status VARCHAR(32) NOT NULL, termination_notice_date DATE,
        scheduled_move_out_date DATE, actual_move_out_date DATE, termination_reason TEXT,
        status VARCHAR(24) NOT NULL, UNIQUE (tenant_id, lease_code), UNIQUE (tenant_id, application_id)
    """,
    "parking_contracts": """
        contract_code VARCHAR(40) NOT NULL, parking_lot_id BIGINT NOT NULL,
        tenant_party_id BIGINT NOT NULL, start_date DATE NOT NULL,
        end_date DATE, monthly_rent BIGINT NOT NULL,
        status VARCHAR(24) NOT NULL, notes TEXT,
        registration_revoked_at DATETIME(6) NULL,
        registration_revoked_by INT NULL,
        registration_revoked_reason VARCHAR(255) NULL,
        UNIQUE (tenant_id, contract_code),
        INDEX (tenant_id, parking_lot_id)
    """,
    "charge_types": """
        charge_code VARCHAR(40) NOT NULL, charge_name VARCHAR(120) NOT NULL,
        beneficiary_type VARCHAR(32) NOT NULL, tax_category VARCHAR(24) NOT NULL,
        refundable BOOLEAN NOT NULL, recurring BOOLEAN NOT NULL, settlement_eligible BOOLEAN NOT NULL,
        status VARCHAR(24) NOT NULL, UNIQUE (tenant_id, charge_code)
    """,
    "rent_charges": """
        charge_code VARCHAR(40) NOT NULL, lease_id BIGINT NULL, parking_contract_id BIGINT NULL,
        management_contract_id BIGINT NOT NULL,
        charge_type_id BIGINT NOT NULL, service_month DATE NOT NULL, service_from DATE, service_to DATE,
        due_date DATE NOT NULL, amount BIGINT NOT NULL, tax_category VARCHAR(24) NOT NULL,
        tax_amount BIGINT NOT NULL, beneficiary_snapshot JSON NOT NULL, source_type VARCHAR(32) NOT NULL,
        source_reference VARCHAR(120) NOT NULL, status VARCHAR(24) NOT NULL, cancellation_reason TEXT,
        recurring_month DATE GENERATED ALWAYS AS
            (CASE WHEN source_type = 'MONTHLY_RECURRING' THEN service_month END) STORED,
        UNIQUE (tenant_id, charge_code),
        UNIQUE (tenant_id, lease_id, charge_type_id, recurring_month),
        UNIQUE (tenant_id, parking_contract_id, charge_type_id, recurring_month),
        UNIQUE (tenant_id, source_type, source_reference),
        CONSTRAINT ck_g107_fixi_charge_subject
            CHECK ((lease_id IS NOT NULL) + (parking_contract_id IS NOT NULL) = 1),
        INDEX (tenant_id, service_month),
        INDEX (tenant_id, parking_contract_id)
    """,
    "fund_accounts": """
        account_code VARCHAR(40) NOT NULL, account_name VARCHAR(120) NOT NULL,
        account_type VARCHAR(32) NOT NULL, currency CHAR(3) NOT NULL DEFAULT 'JPY',
        is_simulated BOOLEAN NOT NULL, status VARCHAR(24) NOT NULL, UNIQUE (tenant_id, account_code)
    """,
    "payments": """
        payment_code VARCHAR(40) NOT NULL, received_date DATE NOT NULL, amount BIGINT NOT NULL,
        payer_name VARCHAR(200) NOT NULL, payer_party_id BIGINT, payment_source VARCHAR(32) NOT NULL,
        fund_account_id BIGINT NOT NULL, management_contract_id BIGINT,
        external_reference VARCHAR(120), idempotency_key VARCHAR(120) NOT NULL,
        status VARCHAR(24) NOT NULL, notes TEXT,
        UNIQUE (tenant_id, payment_code), UNIQUE (tenant_id, idempotency_key), INDEX (tenant_id, status)
    """,
    "payment_allocations": """
        payment_id BIGINT NOT NULL, charge_id BIGINT NOT NULL, allocation_date DATE NOT NULL,
        amount BIGINT NOT NULL, allocated_by INT NOT NULL, idempotency_key VARCHAR(120) NOT NULL,
        reversal_of_id BIGINT, reason TEXT, UNIQUE (tenant_id, idempotency_key)
    """,
    "fund_ledger_entries": """
        entry_code VARCHAR(40) NOT NULL, transaction_group_id VARCHAR(80) NOT NULL,
        fund_account_id BIGINT NOT NULL, management_contract_id BIGINT, fund_category VARCHAR(32) NOT NULL,
        entry_type VARCHAR(32) NOT NULL, direction VARCHAR(8) NOT NULL, amount BIGINT NOT NULL,
        posting_date DATE NOT NULL, accounting_month DATE NOT NULL, source_type VARCHAR(40) NOT NULL,
        source_id BIGINT NOT NULL, reversal_of_id BIGINT, reason TEXT, UNIQUE (tenant_id, entry_code),
        INDEX (tenant_id, source_type, source_id)
    """,
    "deposits": """
        lease_id BIGINT NOT NULL, management_contract_id BIGINT NOT NULL, custodian_type VARCHAR(32) NOT NULL,
        agreed_amount BIGINT NOT NULL, received_amount BIGINT NOT NULL, refunded_amount BIGINT NOT NULL,
        transferred_amount BIGINT NOT NULL, status VARCHAR(24) NOT NULL,
        UNIQUE (tenant_id, lease_id, management_contract_id)
    """,
    "owner_settlements": """
        settlement_code VARCHAR(40) NOT NULL, management_contract_id BIGINT NOT NULL,
        settlement_month DATE NOT NULL, cutoff_date DATE NOT NULL, opening_available_balance BIGINT NOT NULL,
        collected_income BIGINT NOT NULL, management_fee BIGINT NOT NULL, approved_expenses BIGINT NOT NULL,
        adjustment_amount BIGINT NOT NULL, payable_amount BIGINT NOT NULL, closing_available_balance BIGINT NOT NULL,
        outstanding_expense_balance BIGINT NOT NULL, calculation_snapshot JSON NOT NULL,
        status VARCHAR(24) NOT NULL, submitted_by INT, approved_by INT, approved_at DATETIME(6),
        UNIQUE (tenant_id, settlement_code), INDEX (tenant_id, settlement_month, status)
    """,
    "settlement_lines": """
        settlement_id BIGINT NOT NULL, line_type VARCHAR(32) NOT NULL, unit_id BIGINT,
        source_type VARCHAR(40) NOT NULL, source_id BIGINT NOT NULL, description VARCHAR(255) NOT NULL,
        amount BIGINT NOT NULL, tax_amount BIGINT NOT NULL, source_month DATE,
        rule_snapshot JSON, adjustment_of_id BIGINT, INDEX (tenant_id, source_type, source_id)
    """,
    "owner_remittances": """
        remittance_code VARCHAR(40) NOT NULL, settlement_id BIGINT NOT NULL, payee_party_id BIGINT NOT NULL,
        destination_snapshot JSON NOT NULL, scheduled_amount BIGINT NOT NULL, actual_amount BIGINT,
        scheduled_date DATE NOT NULL, remitted_date DATE, simulation_reference VARCHAR(120),
        failure_reason TEXT, status VARCHAR(32) NOT NULL,
        successful_settlement_id BIGINT GENERATED ALWAYS AS
            (CASE WHEN status = 'SIMULATED_REMITTED' THEN settlement_id END) STORED,
        UNIQUE (tenant_id, remittance_code), UNIQUE (tenant_id, successful_settlement_id)
    """,
    "complaints": """
        complaint_code VARCHAR(40) NOT NULL, building_id BIGINT NOT NULL, unit_id BIGINT, reporter_party_id BIGINT,
        received_at DATETIME(6) NOT NULL, category VARCHAR(32) NOT NULL, urgency VARCHAR(24) NOT NULL,
        description TEXT NOT NULL, assigned_user_id INT NOT NULL, resolved_at DATETIME(6),
        resolution_summary TEXT, status VARCHAR(24) NOT NULL,
        statutory_class VARCHAR(24) NOT NULL DEFAULT 'UNCLASSIFIED',
        classification_note TEXT NULL, reporter_attribute VARCHAR(16) NULL,
        management_contract_id BIGINT NULL, occurred_at DATETIME(6) NULL,
        occurred_unknown TINYINT NOT NULL DEFAULT 0, classification_history JSON NULL,
        UNIQUE (tenant_id, complaint_code)
    """,
    "work_orders": """
        work_order_code VARCHAR(40) NOT NULL, building_id BIGINT NOT NULL, unit_id BIGINT,
        management_contract_id BIGINT, complaint_id BIGINT, received_date DATE NOT NULL,
        category VARCHAR(32) NOT NULL, urgency VARCHAR(24) NOT NULL, description TEXT NOT NULL,
        contractor_party_id BIGINT, cost_bearer VARCHAR(24), estimated_amount BIGINT,
        approved_amount BIGINT, actual_amount BIGINT, approved_by INT, scheduled_date DATE,
        completed_date DATE, inspected_date DATE, inspected_by INT, cost_confirmed_at DATETIME(6),
        assigned_user_id INT NOT NULL, status VARCHAR(24) NOT NULL, UNIQUE (tenant_id, work_order_code)
    """,
    "inspections": """
        building_id BIGINT NOT NULL, unit_id BIGINT, work_order_id BIGINT,
        inspection_type VARCHAR(32) NOT NULL, inspection_date DATE NOT NULL, inspected_by INT NOT NULL,
        result VARCHAR(32) NOT NULL, findings TEXT, next_inspection_date DATE
    """,
    "owner_accounts": """
        user_id INT NOT NULL UNIQUE, party_id BIGINT NOT NULL, UNIQUE (tenant_id, party_id)
    """,
    # ---- G1-02 frozen domain model (spec sumaiboard-g1-02 V1.0). Order matters:
    # a table may only reference tables declared earlier (FK creation order), and
    # reset deletes rows in reverse declaration order (children before parents).
    "branches": """
        branch_code VARCHAR(40) NOT NULL, branch_name VARCHAR(120) NOT NULL,
        address VARCHAR(500), phone VARCHAR(50), status VARCHAR(24) NOT NULL DEFAULT 'ACTIVE',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, branch_code)
    """,
    "migration_batches": """
        batch_code VARCHAR(60) NOT NULL, migration_kind VARCHAR(24) NOT NULL,
        source_description VARCHAR(255) NOT NULL, cutoff_date DATE NOT NULL,
        first_open_month DATE NOT NULL, status VARCHAR(16) NOT NULL DEFAULT 'DRAFT',
        validated_by INT, posted_by INT, reconciled_by INT, reversed_by INT,
        reversal_approval_ref VARCHAR(120), control_totals JSON NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, batch_code)
    """,
    "migration_batch_items": """
        batch_id BIGINT NOT NULL, source_system VARCHAR(60) NOT NULL,
        source_namespace VARCHAR(120) NOT NULL, source_record_key VARCHAR(160) NOT NULL,
        source_identity_key VARCHAR(400) NOT NULL, object_category VARCHAR(40) NOT NULL,
        source_payload_hash CHAR(64) NOT NULL, source_payload JSON,
        target_entity_type VARCHAR(40),
        target_entity_id BIGINT, source_amount BIGINT NOT NULL, posted_amount BIGINT,
        result VARCHAR(16) NOT NULL DEFAULT 'PENDING', failure_reason TEXT,
        item_role VARCHAR(16) NOT NULL DEFAULT 'ROOT', root_item_id BIGINT,
        correction_seq INT, correction_item_id BIGINT, follow_up_due DATE,
        follow_up_status VARCHAR(24),
        root_identity_key VARCHAR(400) GENERATED ALWAYS AS
            (CASE WHEN item_role = 'ROOT' THEN source_identity_key END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, root_identity_key),
        UNIQUE (tenant_id, root_item_id, correction_seq)
    """,
    "stored_files": """
        storage_key VARCHAR(200) NOT NULL, original_name VARCHAR(255) NOT NULL,
        mime_type VARCHAR(120) NOT NULL, size_bytes BIGINT NOT NULL, sha256 CHAR(64) NOT NULL,
        uploaded_by INT NOT NULL, status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, storage_key)
    """,
    "file_links": """
        file_id BIGINT NOT NULL, entity_type VARCHAR(32) NOT NULL, entity_id BIGINT NOT NULL,
        link_role VARCHAR(24) NOT NULL, visibility_class VARCHAR(16) NOT NULL DEFAULT 'INTERNAL',
        linked_by INT NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, file_id, entity_type, entity_id, link_role)
    """,
    "management_contract_amendments": """
        contract_id BIGINT NOT NULL, amendment_seq INT NOT NULL,
        change_type VARCHAR(32) NOT NULL, approval_status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
        effective_date DATE NOT NULL, before_snapshot JSON NOT NULL, after_snapshot JSON NOT NULL,
        reason TEXT NOT NULL, confirmed_by INT,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, contract_id, amendment_seq)
    """,
    "lease_amendments": """
        contract_id BIGINT NOT NULL, amendment_seq INT NOT NULL,
        change_type VARCHAR(32) NOT NULL, approval_status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
        effective_date DATE NOT NULL, before_snapshot JSON NOT NULL, after_snapshot JSON NOT NULL,
        reason TEXT NOT NULL, confirmed_by INT,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, contract_id, amendment_seq)
    """,
    "contract_terms_versions": """
        contract_id BIGINT NOT NULL, terms_version INT NOT NULL, terms_snapshot JSON NOT NULL,
        effective_from DATE NOT NULL, effective_to DATE, source_amendment_id BIGINT,
        supersedes_version_id BIGINT, version_status VARCHAR(16) NOT NULL DEFAULT 'EFFECTIVE',
        source VARCHAR(24) NOT NULL DEFAULT 'USER',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, contract_id, terms_version)
    """,
    "lease_terms_versions": """
        contract_id BIGINT NOT NULL, terms_version INT NOT NULL, terms_snapshot JSON NOT NULL,
        effective_from DATE NOT NULL, effective_to DATE, source_amendment_id BIGINT,
        supersedes_version_id BIGINT, version_status VARCHAR(16) NOT NULL DEFAULT 'EFFECTIVE',
        source VARCHAR(24) NOT NULL DEFAULT 'USER',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, contract_id, terms_version)
    """,
    "lease_parties": """
        lease_id BIGINT NOT NULL, party_id BIGINT NOT NULL, party_role VARCHAR(24) NOT NULL,
        is_primary BOOLEAN NOT NULL DEFAULT FALSE, valid_from DATE NOT NULL, valid_to DATE,
        notes TEXT, created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, lease_id, party_id, party_role, valid_from)
    """,
    "ownership_shares": """
        unit_id BIGINT NOT NULL, party_id BIGINT NOT NULL,
        share_numerator INT NOT NULL, share_denominator INT NOT NULL,
        valid_from DATE NOT NULL, valid_to DATE, acquisition_reason VARCHAR(32) NOT NULL,
        notes TEXT, created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, unit_id, valid_from)
    """,
    "management_fee_accruals": """
        management_contract_id BIGINT NOT NULL, period_month DATE NOT NULL,
        posted_month DATE NOT NULL, fee_item VARCHAR(40) NOT NULL DEFAULT 'MANAGEMENT_FEE',
        accrual_kind VARCHAR(16) NOT NULL, original_accrual_id BIGINT,
        basis_type VARCHAR(24) NOT NULL, basis_amount BIGINT NOT NULL, basis_detail JSON NOT NULL,
        contract_terms_version INT NOT NULL, fee_plan_id BIGINT NOT NULL,
        fee_plan_version INT NOT NULL, rate_snapshot DECIMAL(9,6) NOT NULL,
        tax_rate_snapshot DECIMAL(9,6) NOT NULL, tax_inclusive_snapshot BOOLEAN NOT NULL,
        included_charge_types_snapshot JSON NOT NULL, rounding_snapshot VARCHAR(24) NOT NULL,
        minimum_fee_snapshot BIGINT NOT NULL, accrued_amount BIGINT NOT NULL,
        tax_amount BIGINT NOT NULL, idempotency_key VARCHAR(120) NOT NULL, approved_by INT,
        status VARCHAR(24) NOT NULL DEFAULT 'ACCRUED', notes TEXT, migration_batch_id BIGINT,
        root_key VARCHAR(80) GENERATED ALWAYS AS
            (CASE WHEN accrual_kind = 'ORIGINAL'
             THEN CONCAT(management_contract_id, ':', LEFT(period_month, 7), ':', fee_item)
             END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key), UNIQUE (tenant_id, root_key),
        INDEX (tenant_id, management_contract_id, period_month)
    """,
    "management_fee_deductions": """
        root_accrual_id BIGINT NOT NULL, settlement_id BIGINT NOT NULL,
        settlement_line_id BIGINT NOT NULL, amount BIGINT NOT NULL, reversal_of_id BIGINT,
        idempotency_key VARCHAR(120) NOT NULL,
        effective_status VARCHAR(16) NOT NULL DEFAULT 'CANDIDATE',
        effective_key VARCHAR(80) GENERATED ALWAYS AS
            (CASE WHEN effective_status = 'EFFECTIVE' AND amount > 0
             THEN CONCAT(settlement_line_id, ':', root_accrual_id) END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key), UNIQUE (tenant_id, effective_key)
    """,
    "management_fee_dispositions": """
        root_accrual_id BIGINT NOT NULL, disposition_type VARCHAR(24) NOT NULL,
        amount BIGINT NOT NULL, accounting_month DATE NOT NULL, evidence_ref VARCHAR(255),
        submitted_by INT NOT NULL, approved_by INT, reason TEXT NOT NULL, reversal_of_id BIGINT,
        idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key)
    """,
    "management_fee_credits": """
        root_accrual_id BIGINT NOT NULL, amount BIGINT NOT NULL,
        occurred_accounting_month DATE NOT NULL, origin_settlement_id BIGINT,
        origin_deduction_id BIGINT, origin_disposition_id BIGINT,
        status VARCHAR(20) NOT NULL DEFAULT 'OPEN', settled_amount BIGINT NOT NULL DEFAULT 0,
        idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key)
    """,
    "management_fee_credit_movements": """
        credit_id BIGINT NOT NULL, movement_type VARCHAR(16) NOT NULL, amount BIGINT NOT NULL,
        source_kind VARCHAR(24) NOT NULL, source_id BIGINT NOT NULL, reversal_of_id BIGINT,
        accounting_month DATE NOT NULL, idempotency_key VARCHAR(120) NOT NULL,
        approval_ref VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key)
    """,
    "expense_items": """
        work_order_id BIGINT, source_type VARCHAR(32) NOT NULL, source_reference VARCHAR(120),
        management_contract_id BIGINT NOT NULL, unit_id BIGINT, description VARCHAR(255) NOT NULL,
        amount BIGINT NOT NULL, tax_amount BIGINT NOT NULL, incurred_month DATE, incurred_date DATE,
        confirmed_at DATETIME(6), confirmed_by INT, branch_terms_version_id BIGINT,
        status VARCHAR(24) NOT NULL DEFAULT 'CONFIRMED', cancellation_reason TEXT,
        migration_batch_id BIGINT, created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, management_contract_id, status)
    """,
    "expense_liabilities": """
        expense_item_id BIGINT NOT NULL, cost_bearer_type VARCHAR(24) NOT NULL,
        cost_bearer_party_id BIGINT, amount BIGINT NOT NULL, tax_amount BIGINT NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, expense_item_id)
    """,
    "expense_payments": """
        expense_item_id BIGINT NOT NULL, liability_id BIGINT, paid_date DATE NOT NULL,
        paid_amount BIGINT NOT NULL, payer_fund_source VARCHAR(24) NOT NULL,
        fund_account_id BIGINT, payee_party_id BIGINT NOT NULL, fund_ledger_entry_id BIGINT,
        entry_kind VARCHAR(24) NOT NULL DEFAULT 'ACTUAL', payment_group_id VARCHAR(80),
        historical_paid_amount BIGINT, opening_receivable_amount BIGINT, refund_kind VARCHAR(24),
        reversal_of_id BIGINT, withdrawal_refund_id BIGINT, t_quota_amount BIGINT,
        t_consumed_amount BIGINT, accounting_month DATE,
        bank_evidence_ref VARCHAR(120), idempotency_key VARCHAR(120) NOT NULL,
        migration_batch_id BIGINT, created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key)
    """,
    "liability_fulfillments": """
        liability_id BIGINT NOT NULL, fulfillment_type VARCHAR(28) NOT NULL,
        amount BIGINT NOT NULL, matched_amount BIGINT, pending_amount BIGINT,
        payment_id BIGINT,
        source_kind VARCHAR(28) NOT NULL, source_id BIGINT NOT NULL, reversal_of_id BIGINT,
        accounting_month DATE, idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key)
    """,
    "expense_reservations": """
        liability_id BIGINT NOT NULL, settlement_id BIGINT, settlement_line_id BIGINT,
        migration_item_id BIGINT, reserved_amount BIGINT NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, settlement_line_id), UNIQUE (tenant_id, migration_item_id),
        INDEX (tenant_id, liability_id)
    """,
    "expense_reservation_movements": """
        reservation_id BIGINT NOT NULL, movement_type VARCHAR(16) NOT NULL,
        amount BIGINT NOT NULL, payment_id BIGINT, release_basis_kind VARCHAR(32),
        release_basis_id BIGINT, reversal_of_id BIGINT, accounting_month DATE NOT NULL,
        idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key)
    """,
    "advance_refund_obligations": """
        liability_id BIGINT NOT NULL, origin_payment_id BIGINT NOT NULL, amount BIGINT NOT NULL,
        occurred_accounting_month DATE NOT NULL, settled_amount BIGINT NOT NULL DEFAULT 0,
        status VARCHAR(20) NOT NULL DEFAULT 'OPEN', idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key)
    """,
    "deposit_applications": """
        deposit_id BIGINT NOT NULL, application_path VARCHAR(16) NOT NULL,
        applied_to_kind VARCHAR(24) NOT NULL, applied_to_id BIGINT NOT NULL,
        amount BIGINT NOT NULL, allocation_id BIGINT, fund_conversion_entry_id BIGINT,
        external_evidence_ref VARCHAR(255), settlement_ref BIGINT, branch_terms_version_id BIGINT,
        accounting_month DATE, reversal_of_id BIGINT, idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key)
    """,
    "guarantee_contracts": """
        lease_id BIGINT NOT NULL, guarantor_party_id BIGINT NOT NULL, contract_number VARCHAR(60),
        coverage_scope JSON NOT NULL, coverage_limit_amount BIGINT,
        guarantee_fee_charge_type_id BIGINT, start_date DATE NOT NULL, end_date DATE,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, lease_id, status)
    """,
    "subrogation_claims": """
        guarantee_contract_id BIGINT NOT NULL, claim_month DATE NOT NULL,
        claimed_at DATETIME(6) NOT NULL, status VARCHAR(20) NOT NULL DEFAULT 'CLAIMED',
        resolved_at DATETIME(6), created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, guarantee_contract_id, claim_month)
    """,
    "subrogation_claim_lines": """
        claim_id BIGINT NOT NULL, charge_id BIGINT NOT NULL, claimed_amount BIGINT NOT NULL,
        rejected_amount BIGINT NOT NULL DEFAULT 0, cancelled_amount BIGINT NOT NULL DEFAULT 0,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, claim_id)
    """,
    "subrogation_allocations": """
        claim_line_id BIGINT NOT NULL, allocation_id BIGINT NOT NULL,
        allocated_amount BIGINT NOT NULL, accounting_month DATE NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, claim_line_id), INDEX (tenant_id, allocation_id)
    """,
    "subrogation_claim_line_results": """
        claim_line_id BIGINT NOT NULL, result_type VARCHAR(16) NOT NULL, amount BIGINT NOT NULL,
        evidence_ref VARCHAR(255) NOT NULL, reversal_of_id BIGINT, accounting_month DATE NOT NULL,
        idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key)
    """,
    "remittance_destinations": """
        payee_party_id BIGINT NOT NULL, destination_version INT NOT NULL,
        bank_code VARCHAR(4), branch_code VARCHAR(3), bank_account_type VARCHAR(16),
        bank_account_number VARCHAR(7), bank_account_holder VARCHAR(200), external_ref VARCHAR(120),
        status VARCHAR(20) NOT NULL DEFAULT 'PENDING_CONFIRMATION', confirmed_by INT,
        evidence_file_id BIGINT, effective_from DATE NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, payee_party_id, destination_version)
    """,
    "remittance_obligations": """
        settlement_id BIGINT NOT NULL, payee_destination_id BIGINT NOT NULL,
        destination_snapshot JSON NOT NULL, amount BIGINT NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'OPEN', debit_evidence_status VARCHAR(24),
        migration_batch_id BIGINT, created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, settlement_id), INDEX (tenant_id, status)
    """,
    "remittance_batches": """
        file_hash CHAR(64) NOT NULL, total_amount BIGINT NOT NULL, row_count INT NOT NULL,
        generated_at DATETIME(6) NOT NULL, created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, file_hash)
    """,
    "bank_evidences": """
        evidence_type VARCHAR(24) NOT NULL, external_reference VARCHAR(120),
        bank_account_ref VARCHAR(120), amount BIGINT, evidence_date DATE, file_id BIGINT,
        notes TEXT, created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, evidence_type)
    """,
    "remittance_attempts": """
        obligation_id BIGINT NOT NULL, attempt_seq INT NOT NULL, batch_id BIGINT,
        submitted_at DATETIME(6), result VARCHAR(16), evidence_id BIGINT, bank_debit_date DATE,
        accounting_month DATE, created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, obligation_id, attempt_seq)
    """,
    "contract_month_dispositions": """
        management_contract_id BIGINT NOT NULL, period_month DATE NOT NULL, revision INT NOT NULL,
        result VARCHAR(16) NOT NULL, reason TEXT, evidence_snapshot JSON NOT NULL,
        registered_by INT, confirmed_by INT, settlement_id BIGINT,
        status VARCHAR(16) NOT NULL DEFAULT 'REGISTERED',
        current_key VARCHAR(80) GENERATED ALWAYS AS
            (CASE WHEN status = 'CONFIRMED'
             THEN CONCAT(management_contract_id, ':', LEFT(period_month, 7)) END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, management_contract_id, period_month, revision),
        UNIQUE (tenant_id, current_key)
    """,
    # ---- G1-03 functional layer (spec sumaiboard-g1-03 V1.0, section 13.3 B).
    # New tables only; existing tables keep their meaning (spec 12.3 / G1-02
    # 15.4). bank_evidences already exists above (G1-02 section 9.5) and is
    # EXTENDED by migration v6, not redefined here.
    "bank_csv_profiles": """
        bank_code VARCHAR(4) NOT NULL, profile_name VARCHAR(120) NOT NULL,
        profile_version INT NOT NULL, encoding VARCHAR(16) NOT NULL,
        header_row_index INT NOT NULL DEFAULT 0, column_mapping JSON NOT NULL,
        date_format VARCHAR(32) NOT NULL, amount_sign_rule VARCHAR(24) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, bank_code, profile_name, profile_version)
    """,
    "utility_tariff_plans": """
        building_id BIGINT, meter_type VARCHAR(16) NOT NULL,
        charge_type_id BIGINT NOT NULL, basic_fee_amount BIGINT NOT NULL,
        unit_price DECIMAL(12,4) NOT NULL, tier_json JSON,
        rounding_rule VARCHAR(16) NOT NULL DEFAULT 'FLOOR',
        effective_from DATE, effective_to DATE,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, meter_type, status)
    """,
    "utility_meters": """
        meter_code VARCHAR(40) NOT NULL, unit_id BIGINT NOT NULL,
        meter_type VARCHAR(16) NOT NULL, serial_number VARCHAR(80),
        installed_from DATE, installed_to DATE,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, meter_code)
    """,
    "meter_readings": """
        meter_id BIGINT NOT NULL, lease_id BIGINT NOT NULL,
        meter_type VARCHAR(16) NOT NULL, reading_date DATE NOT NULL,
        service_month DATE NOT NULL,
        previous_value DECIMAL(12,3) NOT NULL, current_value DECIMAL(12,3) NOT NULL,
        tariff_plan_id BIGINT, tariff_snapshot JSON,
        usage_amount DECIMAL(12,3) NOT NULL, charge_amount BIGINT,
        charge_id BIGINT, reading_group_id VARCHAR(40) NOT NULL,
        billing_unit_key VARCHAR(80) NOT NULL, revision INT NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'DRAFT',
        idempotency_key VARCHAR(120) NOT NULL,
        current_key VARCHAR(120) GENERATED ALWAYS AS
            (CASE WHEN status NOT IN ('SUPERSEDED','CANCELLED')
             THEN CONCAT(billing_unit_key, '#', meter_id, '#', revision)
             END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key), UNIQUE (tenant_id, current_key),
        INDEX (tenant_id, service_month)
    """,
    "bank_statement_files": """
        fund_account_id BIGINT NOT NULL, profile_id BIGINT,
        profile_version INT, mapping_hash CHAR(64),
        file_id BIGINT NOT NULL, file_hash CHAR(64) NOT NULL,
        period_from DATE NOT NULL, period_to DATE NOT NULL,
        coverage_from DATE, coverage_to DATE, balance_as_of_date DATE,
        row_count INT NOT NULL, total_in_amount BIGINT NOT NULL,
        total_out_amount BIGINT NOT NULL, closing_balance BIGINT,
        status VARCHAR(20) NOT NULL DEFAULT 'UPLOADED',
        idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key),
        UNIQUE (tenant_id, fund_account_id, file_hash),
        INDEX (tenant_id, status)
    """,
    "bank_statement_lines": """
        statement_file_id BIGINT NOT NULL, row_seq INT NOT NULL,
        raw_content TEXT NOT NULL, raw_hash CHAR(64) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, statement_file_id, row_seq)
    """,
    "bank_statement_line_parses": """
        statement_line_id BIGINT NOT NULL, parse_revision INT NOT NULL,
        profile_id BIGINT, profile_version INT, mapping_hash CHAR(64),
        bank_transaction_ref VARCHAR(80),
        transaction_date DATE NOT NULL, value_date DATE,
        direction VARCHAR(8) NOT NULL, amount BIGINT NOT NULL,
        counterparty_name VARCHAR(200), description VARCHAR(400),
        balance_after BIGINT, row_hash CHAR(64) NOT NULL,
        parse_status VARCHAR(16) NOT NULL DEFAULT 'OK',
        classification VARCHAR(16), judged_by INT, judged_at DATETIME(6),
        judge_note VARCHAR(400), is_current TINYINT NOT NULL DEFAULT 1,
        current_key BIGINT GENERATED ALWAYS AS
            (CASE WHEN is_current = 1 THEN statement_line_id END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, statement_line_id, parse_revision),
        UNIQUE (tenant_id, current_key)
    """,
    "bank_transactions": """
        fund_account_id BIGINT NOT NULL, bank_transaction_ref VARCHAR(80),
        transaction_date DATE NOT NULL, value_date DATE,
        direction VARCHAR(8) NOT NULL, amount BIGINT NOT NULL,
        counterparty_name VARCHAR(200), description VARCHAR(400),
        dedup_status VARCHAR(24) NOT NULL DEFAULT 'CLEAN',
        nature_kind VARCHAR(24), nature_fact_ref VARCHAR(120),
        payment_id BIGINT, status VARCHAR(16) NOT NULL DEFAULT 'IMPORTED',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, fund_account_id, bank_transaction_ref),
        INDEX (tenant_id, status), INDEX (tenant_id, transaction_date)
    """,
    "bank_transaction_sources": """
        bank_transaction_id BIGINT NOT NULL, statement_line_id BIGINT NOT NULL,
        parse_id BIGINT NOT NULL, relation VARCHAR(24) NOT NULL,
        judged_by INT, judged_at DATETIME(6), judge_note VARCHAR(400),
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, statement_line_id),
        INDEX (tenant_id, bank_transaction_id)
    """,
    "payment_attributions": """
        payment_id BIGINT NOT NULL, attribution_seq INT NOT NULL,
        management_contract_id BIGINT,
        attributed_by INT NOT NULL, basis_kind VARCHAR(24) NOT NULL,
        basis_detail JSON NOT NULL, accounting_month DATE NOT NULL,
        occurred_at DATETIME(6) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'EFFECTIVE',
        supersedes_id BIGINT,
        current_key BIGINT GENERATED ALWAYS AS
            (CASE WHEN status = 'EFFECTIVE' THEN payment_id END) STORED,
        idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, payment_id, attribution_seq),
        UNIQUE (tenant_id, current_key), UNIQUE (tenant_id, idempotency_key)
    """,
    "bank_evidence_lines": """
        evidence_id BIGINT NOT NULL, line_seq INT NOT NULL,
        bank_reference VARCHAR(120), attempt_id BIGINT,
        result VARCHAR(16) NOT NULL, actual_amount BIGINT NOT NULL,
        bank_value_date DATE, accounting_month DATE,
        bank_fund_fact_ref VARCHAR(120),
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, evidence_id, line_seq)
    """,
    "fund_account_reconciliations": """
        fund_account_id BIGINT NOT NULL, period_month DATE NOT NULL,
        revision INT NOT NULL, statement_balance BIGINT,
        balance_method VARCHAR(24), balance_basis JSON,
        ledger_balance BIGINT NOT NULL, ledger_watermark JSON NOT NULL,
        bridge_items JSON NOT NULL, difference_amount BIGINT NOT NULL DEFAULT 0,
        status VARCHAR(16) NOT NULL DEFAULT 'DRAFT',
        confirmed_by INT, confirmed_at DATETIME(6),
        approved_by INT, approved_at DATETIME(6), approval_snapshot JSON,
        current_key VARCHAR(80) GENERATED ALWAYS AS
            (CASE WHEN status <> 'INVALIDATED'
             THEN CONCAT(fund_account_id, ':', LEFT(period_month, 7)) END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, fund_account_id, period_month, revision),
        UNIQUE (tenant_id, current_key)
    """,
    "advance_obligation_reductions": """
        obligation_id BIGINT NOT NULL, amount BIGINT NOT NULL,
        accounting_month DATE NOT NULL, source_kind VARCHAR(32) NOT NULL,
        source_id BIGINT NOT NULL, reason TEXT,
        idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key),
        INDEX (tenant_id, obligation_id)
    """,
    "management_fee_repayments": """
        credit_id BIGINT NOT NULL, amount BIGINT NOT NULL,
        fund_account_id BIGINT NOT NULL, status VARCHAR(20) NOT NULL DEFAULT 'INITIATED',
        initiated_by INT NOT NULL, approved_by INT, evidence_ref VARCHAR(255),
        fund_ledger_entry_id BIGINT, movement_id BIGINT,
        idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key),
        INDEX (tenant_id, credit_id, status)
    """,
    "remittance_differences": """
        obligation_id BIGINT NOT NULL, attempt_id BIGINT,
        amount BIGINT NOT NULL, kind VARCHAR(24) NOT NULL DEFAULT 'RETURN_SHORTFALL',
        status VARCHAR(16) NOT NULL DEFAULT 'OPEN',
        bearer VARCHAR(24), resolution_note TEXT, resolved_by INT,
        resolved_at DATETIME(6), evidence_ref VARCHAR(255),
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, obligation_id, status)
    """,
    "remittance_difference_dispositions": """
        difference_id BIGINT NOT NULL, obligation_id BIGINT NOT NULL,
        disposition_kind VARCHAR(32) NOT NULL, bearer VARCHAR(24) NOT NULL,
        amount BIGINT NOT NULL, evidence_file_id BIGINT,
        supplementary_settlement_id BIGINT, note TEXT,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, difference_id), INDEX (tenant_id, obligation_id)
    """,
    "g103_cutover_transitions": """
        domain VARCHAR(24) NOT NULL, scope_ref VARCHAR(80) NOT NULL DEFAULT 'global',
        from_state VARCHAR(16) NOT NULL, to_state VARCHAR(16) NOT NULL,
        reason TEXT, actor_id INT, first_month DATE,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, domain, scope_ref)
    """,
    "expense_payment_instructions": """
        instruction_code VARCHAR(40) NOT NULL, payee_party_id BIGINT NOT NULL,
        payer_fund_source VARCHAR(24) NOT NULL, fund_account_id BIGINT,
        scheduled_date DATE NOT NULL, total_amount BIGINT NOT NULL DEFAULT 0,
        status VARCHAR(20) NOT NULL DEFAULT 'DRAFT',
        submitted_by INT, submitted_at DATETIME(6),
        approved_by INT, approved_at DATETIME(6),
        rejected_reason TEXT, cancelled_by INT, cancelled_reason TEXT,
        payee_snapshot JSON NOT NULL, version_hash CHAR(64) NOT NULL,
        payment_group_id VARCHAR(80), idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, instruction_code), UNIQUE (tenant_id, idempotency_key)
    """,
    "expense_payment_instruction_lines": """
        instruction_id BIGINT NOT NULL, liability_id BIGINT NOT NULL,
        amount BIGINT NOT NULL, fund_source_kind VARCHAR(16) NOT NULL,
        reservation_id BIGINT, status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
        executed_amount BIGINT NOT NULL DEFAULT 0,
        source_allocation_id BIGINT, source_refund_id BIGINT,
        bank_evidence_ref VARCHAR(120), executed_at DATETIME(6),
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, instruction_id), INDEX (tenant_id, liability_id)
    """,
    "tenant_refund_records": """
        source_payment_id BIGINT NOT NULL, amount BIGINT NOT NULL,
        payee_snapshot JSON NOT NULL, approved_by INT,
        approved_at DATETIME(6), approval_snapshot JSON,
        evidence_ref VARCHAR(120), ledger_entry_id BIGINT,
        status VARCHAR(16) NOT NULL DEFAULT 'APPROVED',
        idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key),
        INDEX (tenant_id, source_payment_id)
    """,
    "fund_transfer_instructions": """
        instruction_code VARCHAR(40) NOT NULL,
        from_account_id BIGINT NOT NULL, to_account_id BIGINT NOT NULL,
        amount BIGINT NOT NULL, fund_category VARCHAR(32),
        management_contract_id BIGINT, reason VARCHAR(500) NOT NULL,
        business_ref VARCHAR(120), cross_nature TINYINT NOT NULL DEFAULT 0,
        status VARCHAR(20) NOT NULL DEFAULT 'INSTRUCTED',
        transaction_group_id VARCHAR(80) NOT NULL,
        confirmed_by INT, confirmed_at DATETIME(6),
        out_funds_date DATE, in_funds_date DATE,
        out_entry_id BIGINT, in_entry_id BIGINT,
        out_bank_transaction_id BIGINT, in_bank_transaction_id BIGINT,
        out_evidence_file_id BIGINT, in_evidence_file_id BIGINT,
        idempotency_key VARCHAR(120) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, instruction_code), UNIQUE (tenant_id, idempotency_key),
        UNIQUE (tenant_id, transaction_group_id),
        INDEX (tenant_id, status)
    """,
    "manual_fact_sources": """
        account_id BIGINT NOT NULL, direction VARCHAR(8) NOT NULL,
        amount BIGINT NOT NULL, funds_date DATE NOT NULL,
        fact_ref VARCHAR(200) NOT NULL, evidence_file_id BIGINT NOT NULL,
        registered_by INT NOT NULL, verified_by INT NULL,
        verified_at DATETIME(6) NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
        consumed_instruction_id BIGINT NULL, consumed_leg VARCHAR(8) NULL,
        INDEX (tenant_id, status), INDEX (tenant_id, account_id)
    """,
    # ---- G1-04 statutory document/book/complaint tables (migration v14) ----
    "doc_number_sequences": """
        fiscal_year INT NOT NULL, last_seq INT NOT NULL,
        UNIQUE (tenant_id, fiscal_year)
    """,
    "document_types": """
        document_type VARCHAR(48) NOT NULL, legal_class VARCHAR(32) NOT NULL,
        default_template_id BIGINT NULL, status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        UNIQUE (tenant_id, document_type)
    """,
    "document_templates": """
        document_type VARCHAR(48) NOT NULL, template_name VARCHAR(160) NOT NULL,
        description TEXT NULL, status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        default_version_id BIGINT NULL
    """,
    "document_template_versions": """
        template_id BIGINT NOT NULL, version_no INT NOT NULL,
        body_definition JSON NOT NULL, layout_file_id BIGINT NULL,
        content_hash CHAR(64) NOT NULL, legal_source_refs JSON NOT NULL,
        planned_from DATE NOT NULL, planned_to DATE NULL,
        actual_from DATE NULL, actual_to DATE NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'DRAFT',
        approved_by INT NULL, approved_at DATETIME(6) NULL,
        superseded_by_version_id BIGINT NULL, activated_at DATETIME(6) NULL,
        UNIQUE (tenant_id, template_id, version_no)
    """,
    "statutory_baselines": """
        legal_class VARCHAR(32) NOT NULL, law_source_ref VARCHAR(32) NOT NULL,
        items JSON NOT NULL, effective_from DATE NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        registered_by INT NOT NULL, confirmed_by INT NULL,
        UNIQUE (tenant_id, legal_class, version)
    """,
    "applicability_determinations": """
        contract_id BIGINT NOT NULL, duty_kind VARCHAR(24) NOT NULL,
        conclusion VARCHAR(24) NOT NULL, basis TEXT NOT NULL,
        determined_by INT NOT NULL, determined_at DATETIME(6) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE'
    """,
    "legal_confirmation_records": """
        lq_id VARCHAR(16) NOT NULL, status VARCHAR(16) NOT NULL,
        owner VARCHAR(120) NOT NULL, basis_ref TEXT NOT NULL,
        scope TEXT NOT NULL, decided_by INT NULL,
        decided_at DATETIME(6) NULL, history JSON NULL,
        UNIQUE (tenant_id, lq_id)
    """,
    "document_instances": """
        doc_number VARCHAR(32) NULL, document_type VARCHAR(48) NOT NULL,
        legal_class VARCHAR(32) NOT NULL, legal_applicability VARCHAR(24) NOT NULL,
        applicability_mode VARCHAR(8) NULL,
        intake_kind VARCHAR(24) NOT NULL DEFAULT 'NORMAL',
        template_version_id BIGINT NOT NULL, management_contract_id BIGINT NULL,
        lease_id BIGINT NULL,
        recipient_party_id BIGINT NOT NULL, subject_refs JSON NOT NULL,
        business_root_key VARCHAR(191) NOT NULL, revision_no INT NOT NULL DEFAULT 1,
        supersedes_instance_id BIGINT NULL, content_snapshot JSON NOT NULL,
        content_hash CHAR(64) NOT NULL, approval_hash CHAR(64) NULL,
        package_manifest JSON NULL, package_hash CHAR(64) NULL,
        source_fact_type VARCHAR(16) NULL, source_event_id VARCHAR(120) NULL,
        file_id BIGINT NULL, status VARCHAR(16) NOT NULL DEFAULT 'DRAFT',
        issued_by INT NULL, issued_at DATETIME(6) NULL,
        second_confirmer_id INT NULL, second_confirmed_at DATETIME(6) NULL,
        void_reason TEXT NULL, voided_by INT NULL, voided_at DATETIME(6) NULL,
        UNIQUE (tenant_id, doc_number),
        UNIQUE (tenant_id, business_root_key, revision_no),
        CONSTRAINT ck_di_subject_xor CHECK
            ((management_contract_id IS NOT NULL) + (lease_id IS NOT NULL) = 1)
    """,
    "document_deliveries": """
        instance_id BIGINT NOT NULL, attempt_no INT NOT NULL,
        method VARCHAR(24) NOT NULL, destination_snapshot JSON NOT NULL,
        package_hash CHAR(64) NOT NULL, consent_id BIGINT NULL,
        authorized_at DATETIME(6) NULL, method_type VARCHAR(24) NULL,
        record_format VARCHAR(64) NULL, qualification_check VARCHAR(24) NULL,
        initiated_by INT NOT NULL, initiated_at DATETIME(6) NOT NULL,
        channel VARCHAR(24) NOT NULL, execution_idempotency_key VARCHAR(120) NOT NULL,
        historical_copy_ref VARCHAR(120) NULL, legality_assessment VARCHAR(24) NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'INITIATED',
        UNIQUE (tenant_id, execution_idempotency_key),
        UNIQUE (tenant_id, instance_id, attempt_no)
    """,
    "delivery_events": """
        delivery_id BIGINT NOT NULL, event_type VARCHAR(32) NOT NULL,
        corrects_event_id BIGINT NULL, correction_effect VARCHAR(16) NULL,
        occurred_at DATETIME(6) NOT NULL, recorded_by INT NOT NULL,
        evidence_file_id BIGINT NULL, receipt_id BIGINT NULL, note TEXT NULL
    """,
    # ---- G1-04 RW-3 trusted fact carriers (migration v15) ----
    "delivery_execution_receipts": """
        delivery_id BIGINT NOT NULL, package_hash CHAR(64) NOT NULL,
        method VARCHAR(24) NOT NULL, destination_party_id BIGINT NOT NULL,
        destination_hash CHAR(64) NOT NULL, result VARCHAR(16) NOT NULL,
        executed_at DATETIME(6) NOT NULL, executor_id VARCHAR(64) NOT NULL,
        execution_reference VARCHAR(191) NOT NULL,
        UNIQUE (tenant_id, delivery_id)
    """,
    "manual_delivery_verifications": """
        delivery_id BIGINT NOT NULL, event_id BIGINT NOT NULL,
        package_hash CHAR(64) NOT NULL, method VARCHAR(24) NOT NULL,
        recipient_party_id BIGINT NOT NULL, evidence_file_id BIGINT NOT NULL,
        evidence_sha256 CHAR(64) NOT NULL, occurred_at DATETIME(6) NOT NULL,
        verified_by INT NOT NULL, verified_at DATETIME(6) NOT NULL,
        verification_result VARCHAR(16) NOT NULL
    """,
    # ---- G1-04 RW-6 M13 verification corrections (migration v18) ----
    "manual_verification_corrections": """
        delivery_id BIGINT NOT NULL, event_id BIGINT NOT NULL,
        original_verification_id BIGINT NOT NULL, correction_effect VARCHAR(16) NOT NULL,
        reason TEXT NOT NULL, evidence_file_id BIGINT NOT NULL,
        evidence_sha256 CHAR(64) NOT NULL, corrected_by INT NOT NULL,
        corrected_at DATETIME(6) NOT NULL,
        UNIQUE (tenant_id, original_verification_id)
    """,
    "manual_verification_correction_tasks": """
        correction_id BIGINT NOT NULL, delivery_id BIGINT NOT NULL,
        event_id BIGINT NOT NULL, instance_id BIGINT NOT NULL,
        task_kind VARCHAR(48) NOT NULL, status VARCHAR(16) NOT NULL DEFAULT 'OPEN',
        detail TEXT NULL,
        UNIQUE (tenant_id, correction_id)
    """,
    # ---- G1-04 RW-6 M20 legal confirmation intervals (migration v19) ----
    "legal_confirmation_versions": """
        lq_record_id BIGINT NOT NULL, lq_id VARCHAR(16) NOT NULL, version_no INT NOT NULL,
        status VARCHAR(16) NOT NULL, owner VARCHAR(120) NOT NULL, basis_ref TEXT NOT NULL,
        scope TEXT NOT NULL, decided_by INT NULL, decided_at DATETIME(6) NOT NULL,
        effective_from DATETIME(6) NULL, effective_to DATETIME(6) NULL,
        applicability VARCHAR(32) NOT NULL DEFAULT 'EFFECTIVE',
        UNIQUE (tenant_id, lq_id, version_no)
    """,
    "legal_confirmation_corrections": """
        lq_id VARCHAR(16) NOT NULL, correction_kind VARCHAR(32) NOT NULL,
        reason TEXT NOT NULL, evidence_file_id BIGINT NOT NULL, evidence_sha256 CHAR(64) NOT NULL,
        corrected_by INT NOT NULL, corrected_at DATETIME(6) NOT NULL,
        affected_from DATETIME(6) NULL, affected_to DATETIME(6) NULL
    """,
    "legal_confirmation_correction_tasks": """
        correction_id BIGINT NOT NULL, lq_id VARCHAR(16) NOT NULL,
        explanation_record_id BIGINT NOT NULL, instance_id BIGINT NOT NULL,
        task_kind VARCHAR(48) NOT NULL, status VARCHAR(16) NOT NULL DEFAULT 'OPEN',
        detail TEXT NULL,
        UNIQUE (tenant_id, correction_id, explanation_record_id)
    """,
    "legal_confirmation_historical_reviews": """
        lq_id VARCHAR(16) NOT NULL, explanation_record_id BIGINT NOT NULL,
        instance_id BIGINT NOT NULL, decision VARCHAR(24) NOT NULL,
        reason TEXT NOT NULL, evidence_file_id BIGINT NOT NULL, evidence_sha256 CHAR(64) NOT NULL,
        reviewed_by INT NOT NULL, reviewed_at DATETIME(6) NOT NULL,
        UNIQUE (tenant_id, explanation_record_id)
    """,
    # ---- G1-04 RW-4 required-set persistence (migration v16) ----
    "report_required_sets": """
        instance_id BIGINT NOT NULL, baseline_id BIGINT NULL,
        baseline_version INT NULL, required_items JSON NOT NULL,
        derived_items JSON NOT NULL, basis JSON NOT NULL,
        set_hash CHAR(64) NOT NULL,
        UNIQUE (tenant_id, instance_id)
    """,
    "electronic_consents": """
        party_id BIGINT NOT NULL, scope_type VARCHAR(16) NOT NULL,
        scope_types JSON NULL, method_types JSON NOT NULL,
        record_format VARCHAR(64) NOT NULL, presentation_snapshot JSON NOT NULL,
        acquisition_channel VARCHAR(16) NOT NULL, acquired_at DATETIME(6) NULL,
        consent_obtained_at DATETIME(6) NULL, system_activated_at DATETIME(6) NULL,
        acquired_by INT NOT NULL, confirmer_evidence TEXT NULL,
        evidence_file_id BIGINT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'PENDING_EVIDENCE',
        valid_from DATETIME(6) NULL, valid_to DATETIME(6) NULL,
        withdrawn_at DATETIME(6) NULL, withdrawal_channel VARCHAR(24) NULL,
        withdrawal_evidence_file_id BIGINT NULL
    """,
    "consent_grants": """
        consent_id BIGINT NOT NULL, document_type VARCHAR(48) NOT NULL,
        method_type VARCHAR(24) NOT NULL,
        grant_status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        grant_valid_from DATETIME(6) NOT NULL, grant_valid_to DATETIME(6) NULL,
        end_reason VARCHAR(24) NULL, superseded_by_grant_id BIGINT NULL
    """,
    "provision_blocks": """
        party_id BIGINT NOT NULL, scope JSON NOT NULL,
        received_at DATETIME(6) NOT NULL, recorded_at DATETIME(6) NOT NULL,
        source_note TEXT NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE_BLOCK',
        recorded_by INT NOT NULL
    """,
    "portal_grants": """
        instance_id BIGINT NOT NULL, party_id BIGINT NOT NULL,
        granted_at DATETIME(6) NOT NULL, revoked_at DATETIME(6) NULL,
        granted_by INT NOT NULL
    """,
    "explanation_records": """
        instance_id BIGINT NOT NULL, delivery_id BIGINT NULL,
        party_id BIGINT NOT NULL, explainer_user_id INT NOT NULL,
        method VARCHAR(16) NOT NULL, method_conditions JSON NULL,
        started_at DATETIME(6) NULL, ended_at DATETIME(6) NULL,
        outcome VARCHAR(16) NOT NULL,
        understanding_confirmed TINYINT NOT NULL DEFAULT 0,
        incomplete_reason TEXT NULL, continuation_of BIGINT NULL,
        recorded_by INT NOT NULL
    """,
    "explanation_exemptions": """
        party_id BIGINT NOT NULL, legal_basis VARCHAR(64) NOT NULL,
        qualification_evidence TEXT NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'PENDING_CONFIRMATION',
        end_kind VARCHAR(24) NULL, confirmed_by INT NULL,
        confirmed_at DATETIME(6) NULL, valid_from DATETIME(6) NULL,
        valid_to DATETIME(6) NULL, end_reason TEXT NULL,
        registered_by INT NOT NULL
    """,
    "conclusion_events": """
        contract_id BIGINT NOT NULL, event_kind VARCHAR(16) NOT NULL,
        fact_at DATETIME(6) NULL, fact_date DATE NULL,
        fact_precision VARCHAR(8) NOT NULL DEFAULT 'DATETIME',
        CONSTRAINT ck_conclusion_events_fact_precision
        CHECK ((fact_precision = 'DATETIME' AND fact_at IS NOT NULL AND fact_date IS NULL)
            OR (fact_precision = 'DATE' AND fact_date IS NOT NULL AND fact_at IS NULL)
            OR (fact_precision = 'UNKNOWN' AND fact_at IS NULL AND fact_date IS NULL)),
        terms_version_id BIGINT NULL, source VARCHAR(24) NOT NULL,
        source_ref VARCHAR(120) NULL, equivalence_evidence TEXT NULL,
        recorded_by INT NOT NULL,
        terms_version_key BIGINT GENERATED ALWAYS AS (COALESCE(terms_version_id, -1)) STORED,
        UNIQUE (tenant_id, contract_id, event_kind, fact_at, terms_version_id),
        UNIQUE KEY uq_conclusion_events_identity
            (tenant_id, contract_id, event_kind, fact_at, terms_version_key)
    """,
    "fiscal_years": """
        fiscal_year INT NOT NULL, start_date DATE NOT NULL,
        end_date DATE NOT NULL,
        UNIQUE (tenant_id, fiscal_year)
    """,
    "statutory_book_entries": """
        recorded_branch_id BIGINT NOT NULL, recorded_fiscal_year INT NOT NULL,
        origin_branch_id BIGINT NOT NULL, origin_fiscal_year INT NOT NULL,
        entry_kind VARCHAR(16) NOT NULL, management_contract_id BIGINT NOT NULL,
        owner_party_id BIGINT NOT NULL, statutory_items JSON NOT NULL,
        source_event_ref VARCHAR(191) NOT NULL, terms_version_id BIGINT NULL,
        corrects_entry_id BIGINT NULL, supplement_kind VARCHAR(16) NULL,
        correction_reason TEXT NULL, correction_event_ref VARCHAR(191) NULL,
        correction_seq INT NULL, original_fact_date DATE NULL,
        recorded_by INT NOT NULL,
        UNIQUE (tenant_id, source_event_ref, entry_kind),
        UNIQUE (tenant_id, correction_event_ref),
        UNIQUE (tenant_id, corrects_entry_id, correction_seq)
    """,
    "statutory_book_closures": """
        branch_id BIGINT NOT NULL, fiscal_year INT NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'PREPARED',
        prepared_by INT NOT NULL, prepared_at DATETIME(6) NOT NULL,
        closed_by INT NULL, closed_at DATETIME(6) NULL,
        closure_base_date DATE NOT NULL, original_set_hash CHAR(64) NULL,
        export_file_id BIGINT NULL, export_hash CHAR(64) NULL,
        entry_count INT NOT NULL DEFAULT 0, retention_until DATE NULL,
        UNIQUE (tenant_id, branch_id, fiscal_year)
    """,
    "closure_gap_dispositions": """
        closure_id BIGINT NULL, branch_id BIGINT NOT NULL,
        fiscal_year INT NOT NULL, fact_ref VARCHAR(191) NOT NULL,
        gap_reason TEXT NOT NULL, supplement_plan TEXT NULL,
        disposition_status VARCHAR(24) NOT NULL DEFAULT 'PENDING_SUPPLEMENT',
        supplement_entry_id BIGINT NULL, final_disposition_basis TEXT NULL,
        disposed_by INT NOT NULL
    """,
    "report_exemption_determinations": """
        contract_id BIGINT NOT NULL, determination VARCHAR(16) NOT NULL,
        basis_evidence TEXT NOT NULL, determined_by INT NOT NULL,
        determined_at DATETIME(6) NOT NULL, applicable_period VARCHAR(64) NULL,
        invalidated_at DATETIME(6) NULL, invalidation_reason TEXT NULL
    """,
    "complaint_actions": """
        complaint_id BIGINT NOT NULL, action_type VARCHAR(24) NOT NULL,
        occurred_at DATETIME(6) NULL,
        occurred_unknown TINYINT NOT NULL DEFAULT 0,
        actor INT NULL, summary TEXT NOT NULL,
        evidence_ref VARCHAR(191) NULL, corrects_action_id BIGINT NULL
    """,
    "complaint_attribution_history": """
        complaint_id BIGINT NOT NULL, from_contract_id BIGINT NULL,
        to_contract_id BIGINT NULL, effective_at DATETIME(6) NOT NULL,
        reason TEXT NOT NULL, changed_by INT NOT NULL
    """,
    "complaint_case_links": """
        case_id VARCHAR(64) NOT NULL, complaint_id BIGINT NOT NULL,
        management_contract_id BIGINT NOT NULL,
        UNIQUE (tenant_id, complaint_id, management_contract_id)
    """,
    "external_document_receipts": """
        subject_type VARCHAR(24) NOT NULL, subject_id BIGINT NOT NULL,
        instance_id BIGINT NULL, file_id BIGINT NOT NULL,
        returned_file_hash CHAR(64) NOT NULL,
        source_document_hash CHAR(64) NULL,
        service_name VARCHAR(120) NOT NULL,
        external_namespace VARCHAR(120) NOT NULL,
        external_reference VARCHAR(191) NOT NULL,
        verification_level VARCHAR(24) NOT NULL DEFAULT 'REGISTERED_ONLY',
        executive_confirmed_by INT NULL,
        executive_confirmed_at DATETIME(6) NULL,
        signed_at_external DATETIME(6) NULL, obtained_at DATETIME(6) NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        void_reason TEXT NULL, superseded_by_receipt_id BIGINT NULL,
        registered_by INT NOT NULL,
        UNIQUE (tenant_id, external_namespace, external_reference, returned_file_hash)
    """,
    # ---- G1-05 B1 public foundation (migration v20) ----
    "lifecycle_events": """
        subject_type VARCHAR(24) NOT NULL, subject_id BIGINT NOT NULL,
        event_kind VARCHAR(40) NOT NULL,
        fact_at DATETIME(6) NULL, fact_date DATE NULL,
        fact_precision VARCHAR(8) NOT NULL,
        source VARCHAR(24) NOT NULL, source_ref VARCHAR(120) NULL,
        request_key VARCHAR(160) NOT NULL, external_fact_key VARCHAR(160) NULL,
        agreement_at DATETIME(6) NULL, agreement_date DATE NULL,
        agreement_precision VARCHAR(8) NULL,
        agreeing_parties JSON NULL, agreement_evidence_ref VARCHAR(191) NULL,
        final_content_hash VARCHAR(64) NULL, terms_version_id BIGINT NULL,
        equivalence_evidence JSON NULL, payload JSON NOT NULL,
        evidence_file_id BIGINT NULL, supersedes_event_id BIGINT NULL,
        root_event_id BIGINT NOT NULL DEFAULT 0,
        confirmation_status VARCHAR(24) NOT NULL,
        confirmed_by INT NULL, confirmed_at DATETIME(6) NULL,
        confirmation_evidence_ref VARCHAR(160) NULL,
        recorded_by INT NULL, recorded_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        initiated_by INT NULL, duplicate_of_event_id BIGINT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, request_key),
        INDEX (tenant_id, root_event_id),
        INDEX (tenant_id, subject_type, subject_id),
        INDEX (tenant_id, external_fact_key),
        CHECK ((fact_precision = 'DATETIME' AND fact_at IS NOT NULL AND fact_date IS NULL)
            OR (fact_precision = 'DATE' AND fact_date IS NOT NULL AND fact_at IS NULL)
            OR (fact_precision = 'UNKNOWN' AND fact_at IS NULL AND fact_date IS NULL))
    """,
    "confirmation_history": """
        event_id BIGINT NOT NULL, from_status VARCHAR(24) NULL,
        to_status VARCHAR(24) NOT NULL, actor_id INT NULL,
        actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        evidence_ref VARCHAR(191) NULL, reason TEXT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, event_id)
    """,
    "event_evidence_links": """
        event_id BIGINT NOT NULL, evidence_kind VARCHAR(24) NOT NULL,
        evidence_ref VARCHAR(191) NULL, evidence_file_id BIGINT NULL,
        linked_by INT NULL, linked_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, event_id)
    """,
    "conclusion_links": """
        link_id BIGINT NOT NULL, link_seq INT NOT NULL,
        lifecycle_event_id BIGINT NOT NULL, conclusion_event_id BIGINT NULL,
        link_status VARCHAR(24) NOT NULL, link_detail TEXT NULL,
        resolved_at DATETIME(6) NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        root_lifecycle_key BIGINT GENERATED ALWAYS AS
            (CASE WHEN link_seq = 1 THEN lifecycle_event_id END) STORED,
        root_conclusion_key BIGINT GENERATED ALWAYS AS
            (CASE WHEN link_seq = 1 THEN conclusion_event_id END) STORED,
        UNIQUE (tenant_id, link_id, link_seq),
        UNIQUE (tenant_id, root_lifecycle_key),
        UNIQUE (tenant_id, root_conclusion_key),
        INDEX (tenant_id, lifecycle_event_id),
        INDEX (tenant_id, conclusion_event_id)
    """,
    "conclusion_current_mappings": """
        lifecycle_root_id BIGINT NOT NULL, source_lifecycle_event_id BIGINT NOT NULL,
        conclusion_event_id BIGINT NOT NULL, current_link_id BIGINT NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, lifecycle_root_id),
        UNIQUE (tenant_id, conclusion_event_id)
    """,
    "block_registry": """
        block_id BIGINT NOT NULL, target_type VARCHAR(24) NOT NULL,
        target_id BIGINT NOT NULL, block_reason VARCHAR(40) NULL,
        period_scope VARCHAR(120) NULL, is_blocked TINYINT(1) NOT NULL DEFAULT 0,
        basis_ref VARCHAR(191) NULL,
        set_by INT NULL, set_at DATETIME(6) NULL, set_reason TEXT NULL,
        released_by INT NULL, released_at DATETIME(6) NULL,
        release_reason_code VARCHAR(40) NULL, release_reason TEXT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, block_id),
        UNIQUE (tenant_id, target_type, target_id)
    """,
    "dependency_object_guards": """
        guard_id BIGINT NOT NULL, target_type VARCHAR(40) NOT NULL,
        target_id BIGINT NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, guard_id),
        UNIQUE (tenant_id, target_type, target_id)
    """,
    "fund_account_holds": """
        account_id BIGINT NOT NULL, fund_category VARCHAR(32) NOT NULL,
        amount BIGINT NOT NULL, status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        hold_key VARCHAR(120) NOT NULL, basis_ref VARCHAR(191) NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, hold_key),
        INDEX (tenant_id, account_id, status)
    """,
    "post_event_tasks": """
        source_event_id BIGINT NOT NULL, task_kind VARCHAR(40) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
        attempt_count INT NOT NULL DEFAULT 0, last_error TEXT NULL,
        resolved_at DATETIME(6) NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, source_event_id, task_kind),
        INDEX (tenant_id, status)
    """,
    "reconciliation_records": """
        recon_key VARCHAR(160) NOT NULL, subject_ref VARCHAR(120) NOT NULL,
        fact_ref VARCHAR(120) NULL, duty_kind VARCHAR(40) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'OPEN', detail TEXT NULL,
        first_detected_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
        last_checked_at DATETIME(6) NULL, responsible_user_id INT NULL,
        resolved_at DATETIME(6) NULL, resolution TEXT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, recon_key),
        INDEX (tenant_id, status)
    """,
    # ---- G1-05 B2 management-contract lifecycle (migration v21) ----
    "succession_mappings": """
        mapping_id BIGINT NOT NULL, contract_id BIGINT NOT NULL,
        predecessor_party_id BIGINT NOT NULL, successor_party_id BIGINT NULL,
        effective_from DATE NULL, effective_precision VARCHAR(8) NULL,
        rights_scope JSON NULL, basis_ref VARCHAR(191) NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'PENDING_SUCCESSOR',
        confirmed_by INT NULL, confirmed_at DATETIME(6) NULL,
        new_destination_id BIGINT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, mapping_id),
        UNIQUE (tenant_id, contract_id, predecessor_party_id, effective_from),
        INDEX (tenant_id, contract_id)
    """,
    "amendment_proposals": """
        proposal_id BIGINT NOT NULL, contract_id BIGINT NOT NULL,
        change_type VARCHAR(32) NOT NULL,
        before_snapshot JSON NOT NULL, after_snapshot JSON NOT NULL,
        reason TEXT NOT NULL, planned_effective_date DATE NOT NULL,
        proposal_status VARCHAR(24) NOT NULL DEFAULT 'DRAFT',
        reviewed_by INT NULL, reviewed_at DATETIME(6) NULL,
        amendment_id BIGINT NULL, agreement_event_id BIGINT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, proposal_id),
        INDEX (tenant_id, contract_id, planned_effective_date)
    """,
    "renewal_cases": """
        case_id BIGINT NOT NULL,
        subject_type VARCHAR(24) NOT NULL DEFAULT 'MANAGEMENT_CONTRACT',
        subject_id BIGINT NOT NULL, contract_id BIGINT NOT NULL,
        term_identity VARCHAR(191) NOT NULL,
        term_start DATE NOT NULL, term_end DATE NOT NULL,
        case_status VARCHAR(24) NOT NULL DEFAULT 'OPEN',
        superseded_by_case_id BIGINT NULL,
        escalated TINYINT(1) NOT NULL DEFAULT 0,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, case_id),
        UNIQUE (tenant_id, subject_type, term_identity),
        INDEX (tenant_id, contract_id)
    """,
    "notice_generations": """
        case_id BIGINT NOT NULL, generation_seq INT NOT NULL,
        generation_kind VARCHAR(24) NOT NULL, instance_ref VARCHAR(120) NULL,
        delivery_status VARCHAR(24) NULL,
        business_root_key VARCHAR(191) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, case_id, generation_seq),
        UNIQUE (tenant_id, business_root_key),
        INDEX (tenant_id, case_id)
    """,
    "owner_nonperiodic_receivables": """
        contract_id BIGINT NOT NULL, receivable_kind VARCHAR(32) NOT NULL,
        basis_terms_version_id BIGINT NOT NULL,
        basis_clause_ref VARCHAR(120) NOT NULL,
        amount BIGINT NOT NULL, amount_derivation JSON NOT NULL,
        debtor_party_id BIGINT NOT NULL,
        creditor VARCHAR(16) NOT NULL DEFAULT 'COMPANY',
        due_date DATE NULL, source_event_id BIGINT NOT NULL,
        idempotency_key VARCHAR(120) NOT NULL,
        status VARCHAR(20) NOT NULL DEFAULT 'ACCRUED',
        recovered_amount BIGINT NOT NULL DEFAULT 0,
        settlement_ref BIGINT NULL, basis_ref VARCHAR(191) NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key),
        INDEX (tenant_id, contract_id, status)
    """,
    "execution_blocks": """
        block_id BIGINT NOT NULL, obligation_id BIGINT NOT NULL,
        reason VARCHAR(40) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        basis_ref VARCHAR(191) NULL,
        set_by INT NULL, set_at DATETIME(6) NULL,
        released_by INT NULL, released_at DATETIME(6) NULL,
        release_reason TEXT NULL, successor_obligation_id BIGINT NULL,
        active_reason_key VARCHAR(80) GENERATED ALWAYS AS
            (CASE WHEN status = 'ACTIVE'
             THEN CONCAT(obligation_id, ':', reason) END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, block_id),
        UNIQUE (tenant_id, active_reason_key),
        INDEX (tenant_id, obligation_id, status)
    """,
    "reversal_records": """
        reversal_id BIGINT NOT NULL, reversal_of BIGINT NOT NULL,
        reversal_kind VARCHAR(40) NOT NULL, amount BIGINT NOT NULL,
        receivable_id BIGINT NULL, idempotency_key VARCHAR(160) NOT NULL,
        bank_evidence_ref VARCHAR(191) NULL, basis_ref VARCHAR(191) NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, reversal_id),
        UNIQUE (tenant_id, idempotency_key),
        INDEX (tenant_id, reversal_of)
    """,
    # ---- G1-05 B3 termination & settlement interface (migration v22) ----
    "termination_cases": """
        case_id BIGINT NOT NULL,
        termination_process_id BIGINT NULL,
        subject_type VARCHAR(24) NOT NULL, subject_id BIGINT NOT NULL,
        contract_id BIGINT NULL,
        case_status VARCHAR(24) NOT NULL DEFAULT 'OPEN',
        tracking_only TINYINT(1) NOT NULL DEFAULT 0,
        prior_case_id BIGINT NULL,
        reopen_count INT NOT NULL DEFAULT 0, reopen_history JSON NULL,
        legal_end_date DATE NULL, scheduled_end_date DATE NULL,
        actual_move_out_date DATE NULL,
        dispute_note TEXT NULL,
        active_process_key VARCHAR(80) GENERATED ALWAYS AS
            (CASE WHEN case_status <> 'CLOSED' AND tracking_only = 0
             THEN CONCAT(subject_type, ':', subject_id) END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, case_id),
        UNIQUE (tenant_id, active_process_key),
        INDEX (tenant_id, subject_type, subject_id),
        INDEX (tenant_id, contract_id),
        CONSTRAINT ck_term_cases_status CHECK
            (case_status IN ('OPEN','IN_PROGRESS','POST_TASKS','CLOSED')),
        CONSTRAINT ck_term_cases_subject CHECK
            (subject_type IN ('MANAGEMENT_CONTRACT','LEASE'))
    """,
    "termination_case_items": """
        case_id BIGINT NOT NULL, item_key VARCHAR(48) NOT NULL,
        owner_user_id INT NULL, due_date DATE NULL,
        applicability VARCHAR(16) NOT NULL DEFAULT 'UNKNOWN',
        basis_ref VARCHAR(191) NULL, unknown_reason TEXT NULL,
        next_check_date DATE NULL, completion_ref VARCHAR(191) NULL,
        item_status VARCHAR(24) NOT NULL DEFAULT 'OPEN',
        correction_history JSON NULL, transfer_id BIGINT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, case_id, item_key),
        INDEX (tenant_id, case_id, item_status),
        CONSTRAINT ck_term_items_applicability CHECK
            (applicability IN ('APPLICABLE','NOT_APPLICABLE','UNKNOWN')),
        CONSTRAINT ck_term_items_status CHECK
            (item_status IN ('OPEN','COMPLETED','TRANSFERRED'))
    """,
    "termination_candidates": """
        candidate_id BIGINT NOT NULL, transition_seq INT NOT NULL,
        case_id BIGINT NULL,
        subject_type VARCHAR(24) NOT NULL, subject_id BIGINT NOT NULL,
        event_id BIGINT NULL, candidate_kind VARCHAR(40) NOT NULL,
        qualification VARCHAR(24) NOT NULL,
        reason TEXT NULL, evidence_ref VARCHAR(191) NULL,
        confirmed_event_id BIGINT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, candidate_id, transition_seq),
        INDEX (tenant_id, subject_type, subject_id),
        CONSTRAINT ck_term_candidates_qualification CHECK
            (qualification IN ('CANDIDATE','CONFIRMED_EFFECTIVE','REJECTED'))
    """,
    "legal_determinations": """
        determination_id BIGINT NOT NULL,
        subject_type VARCHAR(24) NOT NULL, subject_id BIGINT NOT NULL,
        topic VARCHAR(48) NOT NULL,
        determination_status VARCHAR(24) NOT NULL DEFAULT 'PENDING',
        effective_date DATE NULL, evidence_ref VARCHAR(191) NULL,
        basis TEXT NULL, determined_by INT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, determination_id),
        INDEX (tenant_id, subject_type, subject_id, topic),
        CONSTRAINT ck_legal_det_status CHECK
            (determination_status IN ('PENDING','CONFIRMED_EFFECTIVE',
                                      'DISPUTED','REJECTED'))
    """,
    "responsibility_transfers": """
        transfer_id BIGINT NOT NULL, case_id BIGINT NOT NULL,
        item_key VARCHAR(48) NOT NULL, transfer_kind VARCHAR(48) NOT NULL,
        target_ref VARCHAR(191) NOT NULL, amount BIGINT NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'PENDING_ACCEPTANCE',
        accepted_by INT NULL, acceptance_ref VARCHAR(191) NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, transfer_id),
        INDEX (tenant_id, case_id),
        CONSTRAINT ck_resp_transfers_kind CHECK
            (transfer_kind IN ('DEPOSIT_SHORTFALL_COLLECTION',
                               'RESIDUAL_RECEIVABLE_COLLECTION')),
        CONSTRAINT ck_resp_transfers_status CHECK
            (status IN ('PENDING_ACCEPTANCE','ACCEPTED','REJECTED'))
    """,
    "identity_correction_records": """
        settlement_id BIGINT NOT NULL, correction_seq INT NOT NULL,
        new_end_event_id BIGINT NULL, new_end_event_head_id BIGINT NULL,
        chain_head_event_id BIGINT NULL,
        previous_kind VARCHAR(16) NULL, new_kind VARCHAR(16) NULL,
        basis TEXT NULL, approved_by INT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, settlement_id, correction_seq),
        INDEX (tenant_id, settlement_id)
    """,
    "owner_refund_executions": """
        execution_key VARCHAR(120) NOT NULL,
        source_payment_id BIGINT NOT NULL, seq INT NOT NULL,
        refundable_amount BIGINT NOT NULL, amount BIGINT NOT NULL,
        paid_amount BIGINT NOT NULL DEFAULT 0,
        liability_reduced BIGINT NOT NULL DEFAULT 0,
        status VARCHAR(24) NOT NULL DEFAULT 'REGISTERED',
        payer_party_id BIGINT NULL, payee_party_id BIGINT NULL,
        fund_account_id BIGINT NULL,
        bank_evidence_ref VARCHAR(191) NULL,
        basis_evidence_ref VARCHAR(191) NULL,
        attempt_key VARCHAR(160) NULL, attempt_count INT NOT NULL DEFAULT 0,
        attempt_evidence_refs TEXT NULL,
        approved_by INT NULL,
        active_obligation_key VARCHAR(80) GENERATED ALWAYS AS
            (CASE WHEN status IN ('REGISTERED','INSTRUCTED','UNKNOWN')
             THEN CONCAT('PAY:', source_payment_id) END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, execution_key),
        UNIQUE (tenant_id, attempt_key),
        UNIQUE (tenant_id, active_obligation_key),
        INDEX (tenant_id, source_payment_id, status),
        CONSTRAINT ck_owner_refund_status CHECK
            (status IN ('REGISTERED','INSTRUCTED','CONFIRMED',
                        'PARTIALLY_CONFIRMED','FAILED','UNKNOWN',
                        'REVERSED','PARTIALLY_REVERSED','CANCELLED')),
        CONSTRAINT ck_owner_refund_amounts CHECK
            (amount > 0 AND paid_amount >= 0 AND paid_amount <= amount
             AND liability_reduced >= 0)
    """,
    # ---- G1-05 B4 lease lifecycle (migration v23) ----
    "personal_guarantee_terms": """
        lease_id BIGINT NOT NULL, guarantor_party_id BIGINT NOT NULL,
        scope TEXT NULL, limit_amount BIGINT NULL,
        evidence_ref VARCHAR(191) NULL,
        valid_from DATE NOT NULL, valid_to DATE NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'ACTIVE',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, lease_id, guarantor_party_id, valid_from),
        INDEX (tenant_id, lease_id, status),
        CONSTRAINT ck_pgt_status CHECK
            (status IN ('ACTIVE','ENDED','CANCELLED')),
        CONSTRAINT ck_pgt_amount CHECK
            (limit_amount IS NULL OR limit_amount >= 0)
    """,
    "guarantee_fee_facts": """
        guarantee_contract_id BIGINT NOT NULL,
        fee_kind VARCHAR(16) NOT NULL, amount BIGINT NOT NULL,
        basis_evidence_ref VARCHAR(191) NULL,
        fee_notice VARCHAR(191) NULL,
        fee_notice_ref VARCHAR(191) NOT NULL,
        period_ref VARCHAR(80) NOT NULL,
        obligor_party_id BIGINT NOT NULL,
        creditor_party_id BIGINT NOT NULL,
        collector_party_id BIGINT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'CONFIRMED',
        evidence_status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
        confirmed_by INT NULL, charge_id BIGINT NULL,
        idempotency_key VARCHAR(191) NOT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, idempotency_key),
        INDEX (tenant_id, guarantee_contract_id, status),
        CONSTRAINT ck_gff_fee_kind CHECK (fee_kind IN ('INITIAL','RENEWAL')),
        CONSTRAINT ck_gff_status CHECK
            (status IN ('CONFIRMED','CANCELLED','CORRECTED')),
        CONSTRAINT ck_gff_evidence_status CHECK
            (evidence_status IN ('PENDING','CONFIRMED')),
        CONSTRAINT ck_gff_amount CHECK (amount > 0)
    """,
    "guarantee_fee_remittance_obligations": """
        obligation_key VARCHAR(191) NOT NULL,
        fee_fact_id BIGINT NOT NULL,
        creditor_party_id BIGINT NOT NULL,
        collected_amount BIGINT NOT NULL DEFAULT 0,
        fee_amount BIGINT NOT NULL DEFAULT 0,
        fee_converted TINYINT(1) NOT NULL DEFAULT 0,
        remitted_amount BIGINT NOT NULL DEFAULT 0,
        refunded_amount BIGINT NOT NULL DEFAULT 0,
        instructed_amount BIGINT NOT NULL DEFAULT 0,
        instruction_status VARCHAR(24) NULL,
        instruction_created_by INT NULL, instruction_approved_by INT NULL,
        attempt_key VARCHAR(191) NULL, attempt_count INT NOT NULL DEFAULT 0,
        bank_evidence_ref VARCHAR(191) NULL,
        execution_handover_id VARCHAR(191) NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'OPEN',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, obligation_key),
        UNIQUE (tenant_id, fee_fact_id),
        UNIQUE (tenant_id, attempt_key),
        UNIQUE (tenant_id, execution_handover_id),
        INDEX (tenant_id, status),
        CONSTRAINT ck_gfro_status CHECK
            (status IN ('OPEN','INSTRUCTED','UNKNOWN',
                        'PARTIALLY_REMITTED','REMITTED','CORRECTION')),
        CONSTRAINT ck_gfro_amounts CHECK
            (collected_amount >= 0 AND fee_amount >= 0
             AND remitted_amount >= 0 AND refunded_amount >= 0
             AND instructed_amount >= 0)
    """,
    "collection_detail": """
        fee_fact_id BIGINT NOT NULL, obligation_id BIGINT NULL,
        entry_kind VARCHAR(24) NOT NULL, amount BIGINT NOT NULL,
        signed_amount BIGINT NOT NULL,
        evidence_ref VARCHAR(191) NULL, basis_ref VARCHAR(191) NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        INDEX (tenant_id, obligation_id, entry_kind),
        INDEX (tenant_id, fee_fact_id),
        CONSTRAINT ck_collection_detail_kind CHECK
            (entry_kind IN ('RECEIPT','REMITTANCE_OUT','FEE_CONVERSION',
                            'REFUND','REVERSAL'))
    """,
# ---- G1-05 B5 move-out / deposit settlement (migration v24) ----
    "move_out_inspections": """
        lease_id BIGINT NOT NULL, termination_case_id BIGINT NULL,
        scheduled_at DATETIME(6) NULL, conducted_at DATETIME(6) NULL,
        attendees JSON NULL, checklist_result JSON NULL,
        key_return VARCHAR(40) NULL, tenant_confirmation VARCHAR(24) NULL,
        unavailable_reason VARCHAR(255) NULL,
        close_basis VARCHAR(40) NULL, dispute_id BIGINT NULL,
        evidence_ref VARCHAR(191) NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'PLANNED',
        record_hash CHAR(64) NULL,
        CONSTRAINT ck_moi_status CHECK
            (status IN ('PLANNED','CONDUCTED','CLOSED')),
        CONSTRAINT ck_moi_tenant_confirmation CHECK
            (tenant_confirmation IS NULL OR tenant_confirmation
             IN ('PRESENT','UNAVAILABLE')),
        INDEX (tenant_id, lease_id, status)
    """,
    "move_out_inspection_revisions": """
        inspection_id BIGINT NOT NULL, revision_seq INT NOT NULL,
        reason VARCHAR(255) NULL, evidence_ref VARCHAR(191) NULL,
        changed_fields JSON NOT NULL,
        prev_revision_hash CHAR(64) NULL,
        revision_hash CHAR(64) NOT NULL,
        UNIQUE (tenant_id, inspection_id, revision_seq)
    """,
    "open_items": """
        settlement_id BIGINT NOT NULL, item_kind VARCHAR(40) NOT NULL,
        description VARCHAR(255) NOT NULL,
        period_from DATE NULL, period_to DATE NULL,
        authorized_by INT NULL, planned_route VARCHAR(120) NULL,
        final_charge_id BIGINT NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'OPEN',
        completion_basis VARCHAR(40) NULL,
        completion_ref VARCHAR(191) NULL,
        CONSTRAINT ck_open_items_status CHECK
            (status IN ('OPEN','BILLED','COMPLETED')),
        CONSTRAINT ck_open_items_completion CHECK
            (status<>'COMPLETED' OR completion_basis
             IN ('RECOVERED','NOT_REQUIRED','TRANSFERRED')),
        INDEX (tenant_id, settlement_id, status)
    """,
    "deposit_settlements": """
        deposit_id BIGINT NOT NULL, lease_id BIGINT NOT NULL,
        management_contract_id BIGINT NULL,
        custodian_type VARCHAR(32) NOT NULL,
        status VARCHAR(32) NOT NULL DEFAULT 'DRAFT',
        document_instance_id BIGINT NULL, package_hash CHAR(64) NULL,
        refund_obligation_ref VARCHAR(120) NULL,
        confirmed_snapshot JSON NULL,
        actual_completed_at DATETIME(6) NULL,
        shortfall_amount BIGINT NOT NULL DEFAULT 0,
        idempotency_key VARCHAR(120) NOT NULL,
        UNIQUE (tenant_id, deposit_id),
        UNIQUE (tenant_id, idempotency_key),
        CONSTRAINT ck_ds_status CHECK
            (status IN ('DRAFT','CONFIRMED','SHORTFALL_DETERMINED',
                        'SHORTFALL_PRESENTED','SHORTFALL_TRACKING',
                        'SHORTFALL_RESOLVED','ZERO_COMPLETED','CLOSED'))
    """,
    "deposit_settlement_parts": """
        settlement_id BIGINT NOT NULL, settlement_part_seq INT NOT NULL,
        part_kind VARCHAR(24) NOT NULL, premise_kind VARCHAR(40) NULL,
        basis_ref VARCHAR(191) NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'DRAFT',
        amount_b BIGINT NULL, amount_d BIGINT NULL,
        amount_h BIGINT NULL, amount_r BIGINT NULL,
        amount_a BIGINT NULL, amount_q BIGINT NULL,
        confirmed_snapshot JSON NULL, snapshot_hash CHAR(64) NULL,
        idempotency_key VARCHAR(120) NOT NULL,
        drafted_by INT NULL, confirmed_by INT NULL,
        UNIQUE (tenant_id, settlement_id, settlement_part_seq),
        UNIQUE (tenant_id, idempotency_key),
        CONSTRAINT ck_dsp_kind CHECK
            (part_kind IN ('STANDARD','EARLY_RETURN')),
        CONSTRAINT ck_dsp_status CHECK
            (status IN ('DRAFT','CONFIRMED'))
    """,
    "deposit_settlement_lines": """
        settlement_id BIGINT NOT NULL, part_id BIGINT NOT NULL,
        revision_seq INT NOT NULL DEFAULT 0,
        target_kind VARCHAR(24) NOT NULL, target_id BIGINT NOT NULL,
        target_version_ref VARCHAR(120) NULL,
        original_unpaid_amount BIGINT NOT NULL,
        applied_amount BIGINT NOT NULL,
        remaining_amount BIGINT NOT NULL,
        application_id BIGINT NULL,
        occupancy_active TINYINT NOT NULL DEFAULT 1,
        UNIQUE (tenant_id, target_kind, target_id, part_id,
                revision_seq),
        CONSTRAINT ck_dsl_kind CHECK
            (target_kind IN ('CHARGE','EXPENSE_LIABILITY')),
        INDEX (tenant_id, part_id),
        INDEX (tenant_id, target_kind, target_id, occupancy_active)
    """,
    "deposit_settlement_part_revisions": """
        part_id BIGINT NOT NULL, revision_seq INT NOT NULL,
        reason VARCHAR(255) NULL, evidence_ref VARCHAR(191) NULL,
        prev_revision_hash CHAR(64) NULL,
        revision_hash CHAR(64) NULL,
        amount_b BIGINT NULL, amount_d BIGINT NULL,
        amount_h BIGINT NULL, amount_r BIGINT NULL,
        amount_a BIGINT NULL, amount_q BIGINT NULL,
        lines_snapshot JSON NULL,
        UNIQUE (tenant_id, part_id, revision_seq)
    """,
    "deposit_settlement_disputes": """
        settlement_id BIGINT NULL, settlement_line_id BIGINT NULL,
        target_kind VARCHAR(24) NOT NULL, target_id BIGINT NOT NULL,
        content TEXT NULL, disputed_amount BIGINT NOT NULL,
        agreed_amount BIGINT NOT NULL DEFAULT 0,
        reserved_amount BIGINT NOT NULL DEFAULT 0,
        reserve_basis_ref VARCHAR(191) NULL,
        evidence_ref VARCHAR(191) NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'OPEN',
        disputed_at DATETIME(6) NOT NULL,
        resolution_ref VARCHAR(191) NULL,
        CONSTRAINT ck_dsd_status CHECK
            (status IN ('OPEN','AGREED','ESCALATED','RESOLVED')),
        CONSTRAINT ck_dsd_amounts CHECK
            (disputed_amount>=0 AND agreed_amount>=0
             AND reserved_amount>=0),
        INDEX (tenant_id, target_kind, target_id, status)
    """,
    "deposit_refunds": """
        settlement_id BIGINT NOT NULL, part_id BIGINT NULL,
        revision_seq INT NULL, deposit_id BIGINT NOT NULL,
        amount BIGINT NOT NULL,
        settled_amount BIGINT NOT NULL DEFAULT 0,
        rights_holder_party_id BIGINT NULL,
        payee_snapshot JSON NOT NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'OPEN',
        custodian_type VARCHAR(32) NOT NULL,
        source_identity VARCHAR(120) NULL,
        bank_evidence_ref VARCHAR(191) NULL,
        drafted_by INT NULL, approved_by INT NULL,
        resubmit_count INT NOT NULL DEFAULT 0,
        conversion_group_id VARCHAR(80) NULL,
        UNIQUE (tenant_id, source_identity),
        UNIQUE (tenant_id, conversion_group_id),
        CONSTRAINT ck_dr_status CHECK
            (status IN ('OPEN','INSTRUCTED','CONFIRMED','FAILED',
                        'UNKNOWN','CANCELLED','PARTIALLY_SETTLED',
                        'EXTERNAL_CONFIRMED'))
    """,
    "deposit_refund_attempts": """
        deposit_refund_id BIGINT NOT NULL, attempt_seq INT NOT NULL,
        executor_attempt_ref VARCHAR(160) NULL,
        submitted_at DATETIME(6) NULL, channel VARCHAR(40) NULL,
        status VARCHAR(24) NOT NULL, amount BIGINT NULL,
        bank_evidence_ref VARCHAR(191) NULL,
        not_debited_evidence_ref VARCHAR(191) NULL,
        UNIQUE (tenant_id, deposit_refund_id, attempt_seq),
        UNIQUE (tenant_id, bank_evidence_ref),
        CONSTRAINT ck_dra_status CHECK
            (status IN ('SUBMITTED','CONFIRMED','FAILED','UNKNOWN',
                        'RETURNED'))
    """,
    "restoration_determinations": """
        expense_item_id BIGINT NOT NULL, area VARCHAR(120) NULL,
        cause_kind VARCHAR(40) NOT NULL, years_used INT NULL,
        repair_scope VARCHAR(255) NULL, basis TEXT NULL,
        evidence_ref VARCHAR(191) NULL,
        move_in_evidence_ref VARCHAR(191) NULL,
        attribution_status VARCHAR(24) NOT NULL DEFAULT 'DETERMINED',
        determined_by INT NULL, determined_at DATETIME(6) NULL,
        CONSTRAINT ck_rd_cause CHECK
            (cause_kind IN ('WEAR','NEGLIGENCE','OTHER')),
        CONSTRAINT ck_rd_attribution CHECK
            (attribution_status IN ('DETERMINED','UNDETERMINED')),
        INDEX (tenant_id, expense_item_id)
    """,
    "recovery_claims": """
        claim_id BIGINT NULL, settlement_part_id BIGINT NOT NULL,
        part_revision_seq INT NOT NULL DEFAULT 0,
        basis_kind VARCHAR(40) NOT NULL,
        basis_ref VARCHAR(191) NOT NULL,
        debtor_party_id BIGINT NOT NULL, debtor_snapshot JSON NULL,
        amount BIGINT NOT NULL,
        recovered_amount BIGINT NOT NULL DEFAULT 0,
        offset_amount BIGINT NOT NULL DEFAULT 0,
        source_fund_category VARCHAR(40) NOT NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'OPEN',
        idempotency_key VARCHAR(200) NOT NULL,
        writeoff_reason VARCHAR(255) NULL,
        UNIQUE (tenant_id, idempotency_key),
        UNIQUE (tenant_id, claim_id),
        CONSTRAINT ck_rc_status CHECK
            (status IN ('OPEN','SETTLED','WRITTEN_OFF')),
        CONSTRAINT ck_rc_basis CHECK
            (basis_kind IN ('AGREEMENT_EVENT','LEGAL_DETERMINATION'))
    """,

    # ---- G1-05 B6: dunning / operations / document enablement (v25) ----
    "dunning_cases": """
        lease_id BIGINT NULL, debtor_party_id BIGINT NOT NULL,
        debtor_snapshot JSON NOT NULL,
        creditor_party_id BIGINT NOT NULL,
        creditor_source VARCHAR(32) NOT NULL,
        legal_recovery_qualification VARCHAR(40) NOT NULL DEFAULT 'STANDARD',
        status VARCHAR(16) NOT NULL DEFAULT 'OPEN',
        total_unpaid BIGINT NOT NULL DEFAULT 0,
        stage VARCHAR(24) NULL,
        extraction_snapshot JSON NULL,
        closed_at DATETIME(6) NULL, closure_history JSON NULL,
        contact_hold_claim_ref VARCHAR(191) NULL,
        contact_hold_reason VARCHAR(255) NULL,
        contact_hold_until DATE NULL, contact_hold_set_by INT NULL,
        active_identity VARCHAR(191) GENERATED ALWAYS AS
            (CASE WHEN status = 'OPEN' THEN CONCAT(debtor_party_id, ':',
             creditor_party_id, ':', creditor_source, ':',
             legal_recovery_qualification, ':', lease_id) END) STORED,
        UNIQUE (tenant_id, active_identity),
        CONSTRAINT ck_dc_creditor_source CHECK
            (creditor_source IN ('ORIGINAL_LANDLORD','MANAGEMENT_COMPANY',
             'GUARANTEE_FEE_ORIGINAL','SUBROGATION_SUCCESSOR')),
        CONSTRAINT ck_dc_status CHECK (status IN ('OPEN','CLOSED')),
        INDEX (tenant_id, lease_id)
    """,
    "dunning_contacts": """
        case_id BIGINT NOT NULL, contact_seq INT NOT NULL,
        contact_kind VARCHAR(24) NOT NULL,
        contacted_at DATETIME(6) NULL, handler_user_id INT NULL,
        promise_amount BIGINT NULL, promise_date DATE NULL,
        charge_ids JSON NULL, note TEXT NULL,
        reason VARCHAR(255) NULL, supersedes_contact_id BIGINT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, case_id, contact_seq),
        CONSTRAINT ck_dct_kind CHECK
            (contact_kind IN ('CONTACT','PROMISE','PROMISE_CORRECTION',
             'PROMISE_WITHDRAWAL','CONTACT_HOLD','CONTACT_HOLD_RELEASE'))
    """,
    "dunning_promise_allocations": """
        contact_id BIGINT NOT NULL, charge_id BIGINT NOT NULL,
        allocation_seq INT NOT NULL DEFAULT 1,
        allocated_amount BIGINT NOT NULL,
        evidence_ref VARCHAR(191) NOT NULL,
        record_kind VARCHAR(16) NOT NULL DEFAULT 'ORIGINAL',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, contact_id, charge_id, allocation_seq),
        CONSTRAINT ck_dpa_kind CHECK
            (record_kind IN ('ORIGINAL','REDISTRIBUTION'))
    """,
    "inspection_plans": """
        plan_key VARCHAR(120) NOT NULL,
        target_type VARCHAR(16) NOT NULL, target_id BIGINT NOT NULL,
        inspection_kind VARCHAR(40) NOT NULL,
        interval_months INT NOT NULL, anchor_date DATE NOT NULL,
        lead_days INT NOT NULL DEFAULT 30,
        valid_from DATE NULL, valid_to DATE NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        deactivated_reason VARCHAR(255) NULL,
        deactivated_at DATETIME(6) NULL, next_due_cache DATE NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, plan_key),
        CONSTRAINT ck_ip_target CHECK (target_type IN ('BUILDING','UNIT')),
        CONSTRAINT ck_ip_status CHECK (status IN ('ACTIVE','DEACTIVATED')),
        CONSTRAINT ck_ip_interval CHECK (interval_months > 0),
        INDEX (tenant_id, target_type, target_id)
    """,
    "inspection_occurrences": """
        plan_id BIGINT NOT NULL, due_period_seq INT NOT NULL,
        due_date DATE NOT NULL, due_period VARCHAR(40) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
        completed_date DATE NULL, completed_by INT NULL,
        result VARCHAR(40) NULL, evidence_ref VARCHAR(191) NULL,
        correction_history JSON NULL,
        supersedes_occurrence_id BIGINT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, plan_id, due_period_seq),
        UNIQUE (tenant_id, plan_id, due_period),
        CONSTRAINT ck_io_status CHECK
            (status IN ('PENDING','COMPLETED','CORRECTED'))
    """,
    "inspection_reminder_deliveries": """
        plan_id BIGINT NOT NULL, occurrence_id BIGINT NULL,
        due_period_seq INT NOT NULL,
        recipient_user_id INT NULL, recipient_label VARCHAR(120) NULL,
        assignment_generation INT NOT NULL DEFAULT 1,
        status VARCHAR(16) NOT NULL DEFAULT 'SENT',
        reminder_kind VARCHAR(24) NOT NULL DEFAULT 'DUE',
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, plan_id, due_period_seq, recipient_user_id,
                assignment_generation, status),
        CONSTRAINT ck_ird_status CHECK (status IN ('SENT','SUPERSEDED')),
        CONSTRAINT ck_ird_kind CHECK
            (reminder_kind IN ('LEAD','DUE','OVERDUE'))
    """,
    "insurance_policies": """
        policy_key VARCHAR(120) NOT NULL,
        target_kind VARCHAR(16) NOT NULL,
        building_id BIGINT NULL, unit_id BIGINT NULL, lease_id BIGINT NULL,
        insurer VARCHAR(120) NOT NULL, policy_number VARCHAR(120) NOT NULL,
        insurance_kind VARCHAR(40) NOT NULL,
        policyholder_party_id BIGINT NULL,
        insured_subject VARCHAR(255) NULL,
        premium_amount BIGINT NULL, premium_expense_ref VARCHAR(191) NULL,
        start_date DATE NOT NULL, end_date DATE NOT NULL,
        evidence_ref VARCHAR(191) NULL,
        cancelled_on DATE NULL, lapse_reason VARCHAR(255) NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, insurer, policy_number),
        UNIQUE (tenant_id, policy_key),
        CONSTRAINT ck_ins_target CHECK
            ((building_id IS NOT NULL) + (unit_id IS NOT NULL)
             + (lease_id IS NOT NULL) = 1),
        CONSTRAINT ck_ins_target_kind CHECK
            (target_kind IN ('BUILDING','UNIT','LEASE')),
        CONSTRAINT ck_ins_dates CHECK (end_date >= start_date)
    """,
    "vacancy_listings": """
        unit_id BIGINT NOT NULL,
        listing_status VARCHAR(16) NOT NULL DEFAULT 'NOT_LISTED',
        asking_rent BIGINT NULL, available_from DATE NULL,
        reserved_until DATETIME(6) NULL, reserved_by INT NULL,
        reserve_reason VARCHAR(255) NULL,
        drawing_file_id BIGINT NULL, snapshot JSON NULL,
        snapshot_hash CHAR(64) NULL, snapshot_seq INT NOT NULL DEFAULT 0,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, unit_id),
        CONSTRAINT ck_vl_status CHECK
            (listing_status IN ('NOT_LISTED','LISTED','RESERVED','SUSPENDED'))
    """,
    "work_order_records": """
        expense_item_id BIGINT NOT NULL, order_seq INT NOT NULL,
        expense_category_code VARCHAR(32) NOT NULL,
        mirror_work_order_id BIGINT NULL,
        contractor_party_id BIGINT NULL,
        order_amount BIGINT NOT NULL, estimate_ref VARCHAR(191) NULL,
        ordered_date DATE NULL, period_from DATE NULL, period_to DATE NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'ORDERED',
        idempotency_key VARCHAR(160) NOT NULL,
        paid_amount BIGINT NOT NULL DEFAULT 0,
        approved_unpaid_amount BIGINT NOT NULL DEFAULT 0,
        inflight_amount BIGINT NOT NULL DEFAULT 0,
        payment_hold_reason VARCHAR(255) NULL,
        scope_units INT NOT NULL DEFAULT 10000,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, expense_item_id, order_seq),
        UNIQUE (tenant_id, idempotency_key),
        UNIQUE (tenant_id, mirror_work_order_id),
        CONSTRAINT ck_wor_status CHECK
            (status IN ('ORDERED','IN_PROGRESS','PARTIALLY_COMPLETED',
             'COMPLETED','ACCEPTANCE_FAILED','REWORK','CANCELLED')),
        CONSTRAINT ck_wor_category CHECK
            (expense_category_code IN ('REPAIR','RESTORATION',
             'EQUIPMENT_REPLACEMENT','OTHER_WORK'))
    """,
    "work_order_acceptances": """
        record_id BIGINT NOT NULL, acceptance_seq INT NOT NULL,
        scope_start_bp INT NOT NULL, scope_end_bp INT NOT NULL,
        result VARCHAR(16) NOT NULL, amount BIGINT NOT NULL,
        evidence_ref VARCHAR(191) NULL,
        accepted_by INT NULL, accepted_at DATETIME(6) NULL,
        record_kind VARCHAR(16) NOT NULL DEFAULT 'NORMAL',
        cancels_acceptance_seq INT NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, record_id, acceptance_seq),
        CONSTRAINT ck_woa_result CHECK (result IN ('PASSED','FAILED')),
        CONSTRAINT ck_woa_scope CHECK
            (scope_start_bp >= 0 AND scope_end_bp <= 10000
             AND scope_end_bp > scope_start_bp),
        CONSTRAINT ck_woa_kind CHECK
            (record_kind IN ('NORMAL','CORRECTION'))
    """,
    "work_order_changes": """
        record_id BIGINT NOT NULL, change_seq INT NOT NULL,
        change_kind VARCHAR(16) NOT NULL,
        before_ref JSON NULL, after_ref JSON NULL,
        confirmed_by INT NULL, reason VARCHAR(255) NULL,
        evidence_ref VARCHAR(191) NULL, fund_state_check JSON NULL,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, record_id, change_seq),
        CONSTRAINT ck_woc_kind CHECK (change_kind IN ('AMEND','CANCEL'))
    """,
    # G1-06 B1 (spec 1.2 / 1.3 / 2.1 / 2.2 / 2.5): import foundation.
    "onboarding_plans": """
        plan_code VARCHAR(32) NOT NULL, customer_name VARCHAR(200) NOT NULL,
        cutoff_date DATE NOT NULL, first_open_month DATE NOT NULL,
        required_scopes JSON NOT NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'DRAFT',
        approved_by INT NULL, approved_at DATETIME(6) NULL,
        UNIQUE (tenant_id, plan_code),
        CONSTRAINT ck_onboarding_plans_status CHECK
            (status IN ('DRAFT','IN_PROGRESS','READY_FOR_FIRST_MONTH',
                        'COMPLETED','SUSPENDED'))
    """,
    "job_executions": """
        execution_id VARCHAR(36) NOT NULL,
        job_kind VARCHAR(32) NOT NULL, job_ref VARCHAR(64) NOT NULL,
        idempotency_key VARCHAR(191) NOT NULL, attempt_no INT NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'QUEUED',
        progress_done BIGINT NOT NULL DEFAULT 0,
        progress_total BIGINT NOT NULL DEFAULT 0,
        started_at DATETIME(6) NULL, finished_at DATETIME(6) NULL,
        result_summary JSON NULL, error_detail TEXT NULL,
        posting_generation INT NULL, worker_connection_id BIGINT NULL,
        UNIQUE (tenant_id, execution_id),
        UNIQUE (tenant_id, idempotency_key, attempt_no),
        CONSTRAINT ck_job_executions_status CHECK
            (status IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','UNKNOWN'))
    """,
    "source_namespaces": """
        source_system VARCHAR(64) NOT NULL, name VARCHAR(64) NOT NULL,
        description TEXT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        registered_by INT NULL,
        UNIQUE (tenant_id, source_system, name),
        CONSTRAINT ck_source_namespaces_status CHECK
            (status IN ('ACTIVE','RETIRED'))
    """,
    "onboarding_import_jobs": """
        job_code VARCHAR(32) NOT NULL, plan_id BIGINT NOT NULL,
        track VARCHAR(16) NOT NULL,
        source_system VARCHAR(64) NOT NULL,
        source_namespace VARCHAR(64) NOT NULL,
        source_description TEXT NOT NULL,
        cutoff_date DATE NULL, first_open_month DATE NULL,
        template_code VARCHAR(32) NOT NULL, template_version INT NOT NULL,
        mapping_profile_id BIGINT NULL, mapping_version INT NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'RECEIVED',
        file_set JSON NOT NULL, declared_totals JSON NULL,
        approval_package_hash CHAR(64) NULL,
        posting_generation INT NOT NULL DEFAULT 1,
        origin_job_id BIGINT NULL,
        requested_by INT NULL, prechecked_by INT NULL,
        validated_by INT NULL, posted_by INT NULL,
        result_summary JSON NULL,
        UNIQUE (tenant_id, job_code),
        CONSTRAINT ck_oij_track CHECK (track IN ('MASTER','OPENING')),
        CONSTRAINT ck_oij_status CHECK
            (status IN ('RECEIVED','PARSING','PARSE_FAILED','VALIDATING',
                        'VALIDATION_DONE','DRY_RUNNING','DRY_RUN_DONE',
                        'DRY_RUN_FAILED','APPROVAL_PENDING','APPROVED',
                        'APPROVAL_EXPIRED','APPROVAL_REJECTED','POSTING',
                        'POSTED','POST_FAILED','POST_UNKNOWN','RECONCILING',
                        'RECONCILED','CLOSED','CANCELLED','REVERSED'))
    """,
    "import_staging_rows": """
        job_id BIGINT NOT NULL, file_seq INT NOT NULL,
        sheet_kind VARCHAR(32) NOT NULL, row_no INT NOT NULL,
        source_record_key VARCHAR(191) NOT NULL,
        object_category VARCHAR(32) NULL,
        raw_payload JSON NOT NULL, normalized_payload JSON NULL,
        payload_hash CHAR(64) NOT NULL,
        row_status VARCHAR(24) NOT NULL DEFAULT 'RECEIVED',
        disposition VARCHAR(24) NULL,
        candidate_flag BOOLEAN NOT NULL DEFAULT FALSE,
        superseded_by_row_id BIGINT NULL,
        target_entity_type VARCHAR(32) NULL, target_entity_id BIGINT NULL,
        error_refs JSON NULL,
        UNIQUE (tenant_id, job_id, file_seq, sheet_kind, row_no)
    """,
    "import_errors": """
        job_id BIGINT NOT NULL, staging_row_id BIGINT NULL,
        error_code VARCHAR(48) NOT NULL,
        severity VARCHAR(16) NOT NULL DEFAULT 'ERROR',
        message VARCHAR(500) NOT NULL, detail JSON NULL
    """,
    "master_source_registry": """
        source_identity_key VARCHAR(320) NOT NULL,
        target_entity_type VARCHAR(32) NOT NULL,
        target_entity_id BIGINT NOT NULL,
        initial_payload_hash CHAR(64) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        job_id BIGINT NOT NULL, registered_at DATETIME(6) NOT NULL,
        UNIQUE (tenant_id, source_identity_key),
        CONSTRAINT ck_msr_status CHECK (status IN ('ACTIVE','REVOKED'))
    """,
    "master_source_corrections": """
        root_registry_id BIGINT NOT NULL, correction_seq INT NOT NULL,
        kind VARCHAR(16) NOT NULL,
        before_payload_hash CHAR(64) NULL,
        after_payload_hash CHAR(64) NOT NULL,
        job_id BIGINT NOT NULL,
        UNIQUE (tenant_id, root_registry_id, correction_seq),
        CONSTRAINT ck_msc_kind CHECK (kind IN ('CORRECTION','RESTORE'))
    """,
    "posting_receipts": """
        job_id BIGINT NOT NULL, execution_id VARCHAR(36) NOT NULL,
        registered_count INT NOT NULL DEFAULT 0,
        idempotent_count INT NOT NULL DEFAULT 0,
        restored_count INT NOT NULL DEFAULT 0,
        total_count INT NOT NULL DEFAULT 0,
        control_totals JSON NULL, committed_at DATETIME(6) NOT NULL,
        UNIQUE (tenant_id, execution_id)
    """,
    "import_evidence_archive": """
        job_id BIGINT NOT NULL, file_seq INT NOT NULL,
        sheet_kind VARCHAR(32) NOT NULL, row_no INT NOT NULL,
        staging_row_id BIGINT NULL,
        raw_payload JSON NOT NULL, payload_hash CHAR(64) NOT NULL,
        target_entity_type VARCHAR(32) NULL, target_entity_id BIGINT NULL,
        disposition_record JSON NULL, archived_at DATETIME(6) NOT NULL,
        UNIQUE (tenant_id, job_id, file_seq, sheet_kind, row_no)
    """,
    # G1-06 B3 (spec 6.3 / M-032): migration obligation notes. The
    # note is the evidence / tracking layer only; the formal record
    # lives in the owning frozen domain and holds this note's id.
    "migration_obligation_notes": """
        target_type VARCHAR(24) NOT NULL, target_id BIGINT NOT NULL,
        obligation_type VARCHAR(48) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
        evidence_ref VARCHAR(255) NULL, due_date DATE NULL,
        assignee_user_id INT NULL,
        domain_record_type VARCHAR(32) NULL, domain_record_id BIGINT NULL,
        job_id BIGINT NOT NULL, staging_row_id BIGINT NULL,
        closed_at DATETIME(6) NULL,
        UNIQUE (tenant_id, staging_row_id),
        CONSTRAINT ck_mon_target CHECK
            (target_type IN ('MGMT_CONTRACT','LEASE')),
        CONSTRAINT ck_mon_status CHECK
            (status IN ('DONE','PENDING','UNKNOWN')),
        CONSTRAINT ck_mon_domain CHECK
            (domain_record_type IS NULL OR domain_record_type IN
             ('DOCUMENT_INSTANCE','RENEWAL_CASE','TERMINATION_CASE'))
    """,
    # G1-06 B4 (spec 7.4): the two-layer opening attribution model.
    # Layer 1 segments carry the attribution basis identity
    # (basis_type / basis_key, spec 21.3); layer 2 allocations bind a
    # segment to exactly one occupying object while ACTIVE (partial
    # uniqueness via generated keys, the management_fee_deductions
    # effective_key precedent).
    "opening_fund_segments": """
        fund_entry_id BIGINT NOT NULL, segment_key VARCHAR(255) NOT NULL,
        purpose VARCHAR(24) NOT NULL, contract_id BIGINT,
        amount BIGINT NOT NULL, status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        basis_type VARCHAR(32), basis_key VARCHAR(255),
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, fund_entry_id, segment_key),
        CONSTRAINT ck_ofs_purpose CHECK
            (purpose IN ('DEPOSIT','RESERVATION','REMITTANCE',
                         'UNALLOCATED_POOL','CONTRACT_FREE',
                         'UNIDENTIFIED','UNATTRIBUTED_FREE')),
        CONSTRAINT ck_ofs_status CHECK
            (status IN ('ACTIVE','RELEASED','CONVERTED')),
        CONSTRAINT ck_ofs_amount CHECK (amount > 0)
    """,
    "opening_allocations": """
        segment_id BIGINT NOT NULL,
        ref_object_type VARCHAR(24) NOT NULL, ref_object_id BIGINT NOT NULL,
        amount BIGINT NOT NULL, status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
        active_segment_key BIGINT GENERATED ALWAYS AS
            (CASE WHEN status = 'ACTIVE' THEN segment_id END) STORED,
        active_ref_key VARCHAR(120) GENERATED ALWAYS AS
            (CASE WHEN status = 'ACTIVE'
             THEN CONCAT(ref_object_type, ':', ref_object_id) END) STORED,
        created_actor_type VARCHAR(16) NOT NULL DEFAULT 'USER',
        UNIQUE (tenant_id, active_segment_key),
        UNIQUE (tenant_id, active_ref_key),
        CONSTRAINT ck_oa_ref_type CHECK
            (ref_object_type IN ('deposit','reservation','obligation',
                                 'payment')),
        CONSTRAINT ck_oa_status CHECK
            (status IN ('ACTIVE','RELEASED')),
        CONSTRAINT ck_oa_amount CHECK (amount > 0)
    """,
    # G1-06 B5 (spec 9.5 / 9.6, pre-ruling C-2): procedure completion
    # records. The generic REVERSED transition binds to a row here
    # instead of a caller-asserted flag; written in the same
    # transaction as the revocation / reversal procedure itself.
    "procedure_completion_records": """
        procedure_kind VARCHAR(32) NOT NULL,
        target_ref VARCHAR(191) NOT NULL,
        job_id BIGINT NULL, batch_id BIGINT NULL,
        performed_by INT NULL, completed_at DATETIME(6) NOT NULL,
        prerequisite_result JSON NULL,
        INDEX idx_pcr_lookup (tenant_id, procedure_kind, target_ref),
        CONSTRAINT ck_pcr_kind CHECK
            (procedure_kind IN ('REGISTRATION_REVOCATION',
                                'BATCH_REVERSAL'))
    """,
    "import_templates": """
        template_code VARCHAR(32) NOT NULL, template_version VARCHAR(32) NOT NULL,
        eligibility VARCHAR(16) NOT NULL DEFAULT 'ELIGIBLE',
        sheet_kinds JSON NULL, dictionary JSON NULL,
        description VARCHAR(255) NULL,
        UNIQUE (tenant_id, template_code, template_version),
        CONSTRAINT ck_import_templates_eligibility
            CHECK (eligibility IN ('ELIGIBLE','WITHDRAWN'))
    """,
}

RELATIONSHIPS = {
    "onboarding_import_jobs": {"plan_id": "onboarding_plans"},
    "import_staging_rows": {"job_id": "onboarding_import_jobs"},
    "import_errors": {"job_id": "onboarding_import_jobs"},
    "master_source_registry": {"job_id": "onboarding_import_jobs"},
    "master_source_corrections": {
        "root_registry_id": "master_source_registry",
        "job_id": "onboarding_import_jobs",
    },
    "posting_receipts": {"job_id": "onboarding_import_jobs"},
    "migration_obligation_notes": {
        "job_id": "onboarding_import_jobs",
        "staging_row_id": "import_staging_rows",
        "assignee_user_id": "users",
    },
    "import_evidence_archive": {"job_id": "onboarding_import_jobs"},

    "lifecycle_events": {"evidence_file_id": "stored_files"},
    "dunning_cases": {
        "lease_id": "leases", "debtor_party_id": "parties",
        "creditor_party_id": "parties",
    },
    "dunning_contacts": {"case_id": "dunning_cases"},
    "dunning_promise_allocations": {
        "contact_id": "dunning_contacts", "charge_id": "rent_charges",
    },
    "inspection_occurrences": {"plan_id": "inspection_plans"},
    "inspection_reminder_deliveries": {
        "plan_id": "inspection_plans",
        "occurrence_id": "inspection_occurrences",
    },
    "insurance_policies": {
        "building_id": "buildings", "unit_id": "units",
        "lease_id": "leases", "policyholder_party_id": "parties",
    },
    "vacancy_listings": {"unit_id": "units"},
    "work_order_records": {
        "expense_item_id": "expense_items",
        "contractor_party_id": "parties",
        "mirror_work_order_id": "work_orders",
    },
    "work_order_acceptances": {"record_id": "work_order_records"},
    "work_order_changes": {"record_id": "work_order_records"},
    "succession_mappings": {
        "contract_id": "management_contracts",
        "predecessor_party_id": "parties", "successor_party_id": "parties",
        "new_destination_id": "remittance_destinations",
    },
    "amendment_proposals": {
        "contract_id": "management_contracts",
        "amendment_id": "management_contract_amendments",
        "agreement_event_id": "lifecycle_events",
    },
    "renewal_cases": {
        "contract_id": "management_contracts",
        "superseded_by_case_id": "renewal_cases",
    },
    "notice_generations": {"case_id": "renewal_cases"},
    "owner_nonperiodic_receivables": {
        "contract_id": "management_contracts",
        "basis_terms_version_id": "contract_terms_versions",
        "debtor_party_id": "parties", "source_event_id": "lifecycle_events",
        "settlement_ref": "owner_settlements",
    },
    "execution_blocks": {
        "obligation_id": "remittance_obligations",
        "successor_obligation_id": "remittance_obligations",
    },
    "reversal_records": {"receivable_id": "owner_nonperiodic_receivables"},
    "termination_cases": {
        "contract_id": "management_contracts",
        "prior_case_id": "termination_cases",
    },
    "termination_case_items": {"case_id": "termination_cases"},
    "termination_candidates": {
        "case_id": "termination_cases", "event_id": "lifecycle_events",
        "confirmed_event_id": "lifecycle_events",
    },
    "responsibility_transfers": {"case_id": "termination_cases"},
    "identity_correction_records": {"settlement_id": "owner_settlements"},
    "owner_refund_executions": {
        "source_payment_id": "payments", "payer_party_id": "parties",
        "payee_party_id": "parties", "fund_account_id": "fund_accounts",
    },
    "personal_guarantee_terms": {
        "lease_id": "leases", "guarantor_party_id": "parties",
    },
    "guarantee_fee_facts": {
        "guarantee_contract_id": "guarantee_contracts",
        "obligor_party_id": "parties", "creditor_party_id": "parties",
        "collector_party_id": "parties", "charge_id": "rent_charges",
    },
    "guarantee_fee_remittance_obligations": {
        "fee_fact_id": "guarantee_fee_facts",
        "creditor_party_id": "parties",
    },
    "collection_detail": {
        "fee_fact_id": "guarantee_fee_facts",
        "obligation_id": "guarantee_fee_remittance_obligations",
    },
    "event_evidence_links": {"evidence_file_id": "stored_files"},
    "conclusion_current_mappings": {"conclusion_event_id": "conclusion_events"},
    "fund_account_holds": {"account_id": "fund_accounts"},
    "units": {"building_id": "buildings", "owner_party_id": "parties"},
    "parking_lots": {"building_id": "buildings"},
    "parking_contracts": {
        "parking_lot_id": "parking_lots", "tenant_party_id": "parties",
    },
    "management_contracts": {
        "owner_party_id": "parties", "principal_party_id": "parties", "payee_party_id": "parties",
        "assigned_user_id": "users", "fee_plan_id": "fee_plans",
    },
    "management_contract_units": {"management_contract_id": "management_contracts", "unit_id": "units"},
    "applications": {"unit_id": "units", "applicant_party_id": "parties", "assigned_user_id": "users"},
    "leases": {
        "application_id": "applications", "unit_id": "units",
        "tenant_party_id": "parties", "guarantor_party_id": "parties",
    },
    "rent_charges": {
        "lease_id": "leases", "parking_contract_id": "parking_contracts",
        "management_contract_id": "management_contracts", "charge_type_id": "charge_types",
    },
    "payments": {
        "payer_party_id": "parties", "fund_account_id": "fund_accounts",
        "management_contract_id": "management_contracts",
    },
    "payment_allocations": {
        "payment_id": "payments", "charge_id": "rent_charges", "allocated_by": "users",
        "reversal_of_id": "payment_allocations",
    },
    "fund_ledger_entries": {
        "fund_account_id": "fund_accounts", "management_contract_id": "management_contracts",
        "reversal_of_id": "fund_ledger_entries",
    },
    "deposits": {"lease_id": "leases", "management_contract_id": "management_contracts"},
    "owner_settlements": {
        "management_contract_id": "management_contracts", "submitted_by": "users", "approved_by": "users",
    },
    "settlement_lines": {"settlement_id": "owner_settlements", "unit_id": "units", "adjustment_of_id": "settlement_lines"},
    "owner_remittances": {"settlement_id": "owner_settlements", "payee_party_id": "parties"},
    "complaints": {
        "building_id": "buildings", "unit_id": "units", "reporter_party_id": "parties", "assigned_user_id": "users",
    },
    "work_orders": {
        "building_id": "buildings", "unit_id": "units", "management_contract_id": "management_contracts",
        "complaint_id": "complaints", "contractor_party_id": "parties", "approved_by": "users",
        "inspected_by": "users", "assigned_user_id": "users",
    },
    "inspections": {"building_id": "buildings", "unit_id": "units", "work_order_id": "work_orders", "inspected_by": "users"},
    "owner_accounts": {"user_id": "users", "party_id": "parties"},
    # G1-02 frozen model relationships (FK generation only; polymorphic source
    # references intentionally absent).
    "migration_batch_items": {
        "batch_id": "migration_batches", "root_item_id": "migration_batch_items",
        "correction_item_id": "migration_batch_items",
    },
    "stored_files": {"uploaded_by": "users"},
    "file_links": {"file_id": "stored_files", "linked_by": "users"},
    "management_contract_amendments": {"contract_id": "management_contracts", "confirmed_by": "users"},
    "lease_amendments": {"contract_id": "leases", "confirmed_by": "users"},
    "contract_terms_versions": {
        "contract_id": "management_contracts", "source_amendment_id": "management_contract_amendments",
        "supersedes_version_id": "contract_terms_versions",
    },
    "lease_terms_versions": {
        "contract_id": "leases", "source_amendment_id": "lease_amendments",
        "supersedes_version_id": "lease_terms_versions",
    },
    "lease_parties": {"lease_id": "leases", "party_id": "parties"},
    "ownership_shares": {"unit_id": "units", "party_id": "parties"},
    "management_fee_accruals": {
        "management_contract_id": "management_contracts",
        "original_accrual_id": "management_fee_accruals", "fee_plan_id": "fee_plans",
        "approved_by": "users",
    },
    "management_fee_deductions": {
        "root_accrual_id": "management_fee_accruals", "settlement_id": "owner_settlements",
        "settlement_line_id": "settlement_lines", "reversal_of_id": "management_fee_deductions",
    },
    "management_fee_dispositions": {
        "root_accrual_id": "management_fee_accruals", "submitted_by": "users",
        "approved_by": "users", "reversal_of_id": "management_fee_dispositions",
    },
    "management_fee_credits": {
        "root_accrual_id": "management_fee_accruals", "origin_settlement_id": "owner_settlements",
        "origin_deduction_id": "management_fee_deductions",
        "origin_disposition_id": "management_fee_dispositions",
    },
    "management_fee_credit_movements": {
        "credit_id": "management_fee_credits", "reversal_of_id": "management_fee_credit_movements",
    },
    "expense_items": {
        "work_order_id": "work_orders", "management_contract_id": "management_contracts",
        "unit_id": "units", "branch_terms_version_id": "contract_terms_versions",
        "confirmed_by": "users",
    },
    "expense_liabilities": {"expense_item_id": "expense_items", "cost_bearer_party_id": "parties"},
    "expense_payments": {
        "expense_item_id": "expense_items", "liability_id": "expense_liabilities",
        "payee_party_id": "parties", "fund_account_id": "fund_accounts",
        "fund_ledger_entry_id": "fund_ledger_entries", "reversal_of_id": "expense_payments",
        "withdrawal_refund_id": "expense_payments",
    },
    "liability_fulfillments": {
        "liability_id": "expense_liabilities", "reversal_of_id": "liability_fulfillments",
        "payment_id": "expense_payments",
    },
    "expense_reservations": {
        "liability_id": "expense_liabilities", "settlement_id": "owner_settlements",
        "settlement_line_id": "settlement_lines", "migration_item_id": "migration_batch_items",
    },
    "expense_reservation_movements": {
        "reservation_id": "expense_reservations", "payment_id": "expense_payments",
        "reversal_of_id": "expense_reservation_movements",
    },
    "advance_refund_obligations": {
        "liability_id": "expense_liabilities", "origin_payment_id": "expense_payments",
    },
    "deposit_applications": {
        "deposit_id": "deposits", "branch_terms_version_id": "contract_terms_versions",
        "fund_conversion_entry_id": "fund_ledger_entries", "reversal_of_id": "deposit_applications",
    },
    "guarantee_contracts": {
        "lease_id": "leases", "guarantor_party_id": "parties",
        "guarantee_fee_charge_type_id": "charge_types",
    },
    "subrogation_claims": {"guarantee_contract_id": "guarantee_contracts"},
    "subrogation_claim_lines": {"claim_id": "subrogation_claims", "charge_id": "rent_charges"},
    "subrogation_allocations": {
        "claim_line_id": "subrogation_claim_lines", "allocation_id": "payment_allocations",
    },
    "subrogation_claim_line_results": {
        "claim_line_id": "subrogation_claim_lines",
        "reversal_of_id": "subrogation_claim_line_results",
    },
    "remittance_destinations": {
        "payee_party_id": "parties", "confirmed_by": "users", "evidence_file_id": "stored_files",
    },
    "remittance_obligations": {
        "settlement_id": "owner_settlements", "payee_destination_id": "remittance_destinations",
    },
    "bank_evidences": {"file_id": "stored_files"},
    "remittance_attempts": {
        "obligation_id": "remittance_obligations", "batch_id": "remittance_batches",
        "evidence_id": "bank_evidences",
    },
    "contract_month_dispositions": {
        "management_contract_id": "management_contracts", "settlement_id": "owner_settlements",
        "registered_by": "users", "confirmed_by": "users",
    },
    # G1-03 functional layer relationships (FK generation only; user columns
    # follow the existing "users" convention).
    "bank_csv_profiles": {},
    "utility_tariff_plans": {
        "building_id": "buildings", "charge_type_id": "charge_types",
    },
    "utility_meters": {"unit_id": "units"},
    "meter_readings": {
        "meter_id": "utility_meters", "lease_id": "leases",
        "tariff_plan_id": "utility_tariff_plans", "charge_id": "rent_charges",
    },
    "bank_statement_files": {
        "fund_account_id": "fund_accounts", "profile_id": "bank_csv_profiles",
        "file_id": "stored_files",
    },
    "bank_statement_lines": {"statement_file_id": "bank_statement_files"},
    "bank_statement_line_parses": {
        "statement_line_id": "bank_statement_lines",
        "profile_id": "bank_csv_profiles", "judged_by": "users",
    },
    "bank_transactions": {
        "fund_account_id": "fund_accounts", "payment_id": "payments",
    },
    "bank_transaction_sources": {
        "bank_transaction_id": "bank_transactions",
        "statement_line_id": "bank_statement_lines",
        "parse_id": "bank_statement_line_parses", "judged_by": "users",
    },
    "payment_attributions": {
        "payment_id": "payments",
        "management_contract_id": "management_contracts",
        "attributed_by": "users", "supersedes_id": "payment_attributions",
    },
    "bank_evidence_lines": {
        "evidence_id": "bank_evidences", "attempt_id": "remittance_attempts",
    },
    "remittance_difference_dispositions": {
        "difference_id": "remittance_differences",
        "obligation_id": "remittance_obligations",
        "evidence_file_id": "stored_files",
        "supplementary_settlement_id": "owner_settlements",
    },
    "fund_account_reconciliations": {
        "fund_account_id": "fund_accounts", "confirmed_by": "users",
    },
    # G1-03 RW-6 (M-34): explicit entity references for the B3/B4 fact
    # tables. Fresh installs get these FKs from _create_table; existing
    # databases get them from migration v12 (same target set).
    "advance_obligation_reductions": {
        "obligation_id": "remittance_obligations",
    },
    "management_fee_repayments": {
        "credit_id": "management_fee_credits",
        "fund_account_id": "fund_accounts",
        "initiated_by": "users", "approved_by": "users",
        "fund_ledger_entry_id": "fund_ledger_entries",
        "movement_id": "management_fee_credit_movements",
    },
    "remittance_differences": {
        "obligation_id": "remittance_obligations",
        "attempt_id": "remittance_attempts", "resolved_by": "users",
    },
    "expense_payment_instructions": {
        "payee_party_id": "parties", "fund_account_id": "fund_accounts",
        "submitted_by": "users", "approved_by": "users", "cancelled_by": "users",
    },
    "expense_payment_instruction_lines": {
        "instruction_id": "expense_payment_instructions",
        "liability_id": "expense_liabilities",
        "reservation_id": "expense_reservations",
        "source_allocation_id": "payment_allocations",
        "source_refund_id": "expense_payments",
    },
    "tenant_refund_records": {
        "source_payment_id": "payments", "approved_by": "users",
        "ledger_entry_id": "fund_ledger_entries",
    },
    "fund_transfer_instructions": {
        "from_account_id": "fund_accounts", "to_account_id": "fund_accounts",
        "management_contract_id": "management_contracts",
        "confirmed_by": "users",
        "out_entry_id": "fund_ledger_entries", "in_entry_id": "fund_ledger_entries",
        "out_bank_transaction_id": "bank_transactions",
        "in_bank_transaction_id": "bank_transactions",
        "out_evidence_file_id": "stored_files", "in_evidence_file_id": "stored_files",
    },
    "manual_fact_sources": {
        "account_id": "fund_accounts", "evidence_file_id": "stored_files",
        "registered_by": "users", "verified_by": "users",
        "consumed_instruction_id": "fund_transfer_instructions",
    },
}


def _create_table(table, columns):
    keys = []
    for column, target in RELATIONSHIPS.get(table, {}).items():
        if target == "users":
            keys.append(f"FOREIGN KEY ({column}) REFERENCES users (id)")
        else:
            keys.append(f"FOREIGN KEY (tenant_id, {column}) REFERENCES {target} (tenant_id, id)")
    constraints = "".join(f",\n        {key}" for key in keys)
    return f"""CREATE TABLE IF NOT EXISTS {table} (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        tenant_id INT NOT NULL DEFAULT 1,
        created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
        updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
        created_by INT, updated_by INT, version INT NOT NULL DEFAULT 1,
        UNIQUE (tenant_id, id),
        {columns.strip()}{constraints}
    ) ENGINE=InnoDB;"""


RENTAL_SCHEMA = "\n".join(_create_table(table, columns) for table, columns in TABLE_DEFINITIONS.items())
RENTAL_RESET_TABLES = tuple(reversed(TABLE_DEFINITIONS))
SEED_COMPLETED_KEY = "rental_seed_completed"


# Reset recreates the tables at the current width and keeps schema history.
# CREATE IF NOT EXISTS also restores tables during reset and interrupted setup.
_RENTAL_V2_COLUMNS = {
    "parties": {"display_name": (200, "NOT NULL"), "name_kana": (200, "NULL"), "address": (500, "NULL")},
    "buildings": {"building_name": (200, "NOT NULL"), "address": (500, "NOT NULL")},
    "units": {"unit_number": (32, "NOT NULL"), "layout_type": (32, "NULL")},
    "management_contracts": {"previous_manager_name": (200, "NULL")},
    "payments": {"payer_name": (200, "NOT NULL")},
}


def widen_rental_columns(db):
    for table, columns in _RENTAL_V2_COLUMNS.items():
        widths = {
            row["COLUMN_NAME"]: row["CHARACTER_MAXIMUM_LENGTH"]
            for row in db.execute(
                """SELECT COLUMN_NAME, CHARACTER_MAXIMUM_LENGTH FROM information_schema.COLUMNS
                   WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""", (table,),
            )
        }
        changes = [
            f"MODIFY COLUMN `{column}` VARCHAR({width}) {nullable}"
            for column, (width, nullable) in columns.items() if widths[column] < width
        ]
        if changes:
            db.execute(f"ALTER TABLE `{table}` " + ", ".join(changes))


def _g102_column_exists(db, table, column):
    return db.execute(
        """SELECT 1 FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND COLUMN_NAME=?""",
        (table, column),
    ).fetchone() is not None


def _g102_index_exists(db, table, index):
    return db.execute(
        """SELECT 1 FROM information_schema.STATISTICS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND INDEX_NAME=?""",
        (table, index),
    ).fetchone() is not None


def _g102_add_column(db, table, column, definition):
    if not _g102_column_exists(db, table, column):
        db.execute(f"ALTER TABLE `{table}` ADD COLUMN {definition}")


def add_g102_columns(db):
    """G1-02 migration v3: additive columns, generated keys and uniques on
    pre-existing tables (spec 15.1/15.2). Idempotent and re-entrant: every
    change is guarded by information_schema so an interrupted run can resume.
    No column is dropped, renamed or redefined (spec 15.4)."""
    for column, definition in (
        ("representative_name", "representative_name VARCHAR(120) NULL"),
        ("invoice_registrant_number", "invoice_registrant_number VARCHAR(20) NULL"),
        ("remittance_account_holder", "remittance_account_holder VARCHAR(200) NULL"),
    ):
        _g102_add_column(db, "parties", column, definition)
    _g102_add_column(db, "management_contracts", "terms_version",
                     "terms_version INT NOT NULL DEFAULT 1")
    _g102_add_column(db, "management_contracts", "branch_id", "branch_id BIGINT NULL")
    _g102_add_column(db, "leases", "terms_version", "terms_version INT NOT NULL DEFAULT 1")
    _g102_add_column(db, "buildings", "branch_id", "branch_id BIGINT NULL")
    _g102_add_column(db, "units", "share_mode",
                     "share_mode VARCHAR(16) NOT NULL DEFAULT 'LEGACY_SINGLE'")
    for column, definition in (
        ("capabilities", "capabilities JSON NOT NULL DEFAULT (JSON_ARRAY())"),
        ("is_default_collect", "is_default_collect TINYINT NOT NULL DEFAULT 0"),
        ("is_default_payout", "is_default_payout TINYINT NOT NULL DEFAULT 0"),
        ("bank_code", "bank_code VARCHAR(4) NULL"),
        ("branch_code", "branch_code VARCHAR(3) NULL"),
        ("bank_account_type", "bank_account_type VARCHAR(16) NULL"),
        ("bank_account_number", "bank_account_number VARCHAR(7) NULL"),
        ("bank_account_holder", "bank_account_holder VARCHAR(200) NULL"),
    ):
        _g102_add_column(db, "fund_accounts", column, definition)
    # Spec 5.2 / M-46: default uniqueness is tenant x account_type x purpose,
    # implemented as a generated key that stays NULL for non-default rows.
    for key_column, flag, purpose in (
        ("default_collect_key", "is_default_collect", "COLLECT"),
        ("default_payout_key", "is_default_payout", "PAYOUT"),
    ):
        _g102_add_column(
            db, "fund_accounts", key_column,
            f"{key_column} VARCHAR(48) GENERATED ALWAYS AS "
            f"(CASE WHEN {flag} = 1 THEN CONCAT(account_type, ':{purpose}') END) STORED")
        if not _g102_index_exists(db, "fund_accounts", f"uq_fa_{purpose.lower()}"):
            db.execute(
                f"ALTER TABLE fund_accounts ADD UNIQUE KEY uq_fa_{purpose.lower()} "
                f"(tenant_id, {key_column})")
    _g102_add_column(db, "liability_fulfillments", "payment_id",
                     "payment_id BIGINT NULL")
    _g102_add_column(db, "deposits", "custodian_party_id", "custodian_party_id BIGINT NULL")
    _g102_add_column(db, "deposits", "applied_amount", "applied_amount BIGINT NOT NULL DEFAULT 0")
    _g102_add_column(db, "deposits", "migration_batch_id", "migration_batch_id BIGINT NULL")
    _g102_add_column(db, "payments", "source_type",
                     "source_type VARCHAR(16) NOT NULL DEFAULT 'NORMAL'")
    _g102_add_column(db, "payments", "migration_batch_id", "migration_batch_id BIGINT NULL")
    _g102_add_column(db, "fund_ledger_entries", "migration_batch_id",
                     "migration_batch_id BIGINT NULL")
    _g102_add_column(db, "rent_charges", "migration_batch_id", "migration_batch_id BIGINT NULL")
    for column, definition in (
        ("settlement_kind", "settlement_kind VARCHAR(16) NOT NULL DEFAULT 'REGULAR'"),
        ("branch_id_snapshot", "branch_id_snapshot BIGINT NULL"),
        ("branch_terms_version_id", "branch_terms_version_id BIGINT NULL"),
        ("migration_batch_id", "migration_batch_id BIGINT NULL"),
    ):
        _g102_add_column(db, "owner_settlements", column, definition)
    # Spec 9.3 / M-46: one effective periodic settlement per contract x month.
    # Scan first: a duplicate in legacy data must stop the migration loudly,
    # never be silently repaired (plan BP-05 / spec 15.2).
    duplicates = db.execute(
        """SELECT tenant_id, management_contract_id, LEFT(settlement_month, 7) AS ym,
                  COUNT(*) AS n
           FROM owner_settlements
           WHERE settlement_kind IN ('REGULAR','FINAL')
             AND status IN ('SUBMITTED','APPROVED','FINALIZED')
           GROUP BY tenant_id, management_contract_id, LEFT(settlement_month, 7)
           HAVING COUNT(*) > 1"""
    ).fetchall()
    if duplicates:
        raise RuntimeError(
            "G1-02 migration blocked: duplicate effective periodic settlements "
            f"for (contract, month): {[(row['management_contract_id'], row['ym']) for row in duplicates]}"
        )
    _g102_add_column(
        db, "owner_settlements", "active_month_key",
        "active_month_key VARCHAR(80) GENERATED ALWAYS AS "
        "(CASE WHEN settlement_kind IN ('REGULAR','FINAL') "
        "AND status IN ('SUBMITTED','APPROVED','FINALIZED') "
        "THEN CONCAT(management_contract_id, ':', LEFT(settlement_month, 7)) END) STORED")
    if not _g102_index_exists(db, "owner_settlements", "uq_os_active_month"):
        db.execute(
            "ALTER TABLE owner_settlements ADD UNIQUE KEY uq_os_active_month "
            "(tenant_id, active_month_key)")


def _g102_column_type(db, table, column):
    row = db.execute(
        """SELECT COLUMN_TYPE, IS_NULLABLE FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND COLUMN_NAME=?""",
        (table, column),
    ).fetchone()
    return row


def _g102_require_column(db, table, column, expected_type):
    row = _g102_column_type(db, table, column)
    if row is None:
        raise RuntimeError(f"G1-02 schema verify: missing column {table}.{column}")
    if row["COLUMN_TYPE"].lower() != expected_type.lower():
        raise RuntimeError(
            f"G1-02 schema verify: {table}.{column} type is "
            f"{row['COLUMN_TYPE']}, expected {expected_type}")


def _g102_require_unique_index(db, table, index, columns):
    rows = db.execute(
        """SELECT COLUMN_NAME, NON_UNIQUE, SEQ_IN_INDEX FROM information_schema.STATISTICS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND INDEX_NAME=?
           ORDER BY SEQ_IN_INDEX""",
        (table, index),
    ).fetchall()
    if not rows:
        raise RuntimeError(f"G1-02 schema verify: missing index {table}.{index}")
    if any(int(r["NON_UNIQUE"]) != 0 for r in rows):
        raise RuntimeError(f"G1-02 schema verify: {table}.{index} is not UNIQUE")
    actual = [r["COLUMN_NAME"] for r in rows]
    if actual != list(columns):
        raise RuntimeError(
            f"G1-02 schema verify: {table}.{index} columns {actual} != {list(columns)}")


_G102_EXPR_TOKEN = re.compile(r"""
    \s*(?:
    (?P<introducer>_[a-z0-9]+)(?P<qstr>\\?'(?:[^'\\]|\\.|'')*')
    | (?P<str>\\?'(?:[^'\\]|\\.|'')*')
    | (?P<num>[0-9]+(?:\.[0-9]+)?)
    | (?P<ident>`[^`]+`|[A-Za-z_][A-Za-z0-9_$]*)
    | (?P<op><>|!=|>=|<=|=|>|<|\+|-|\*|/|%|\(|\)|,)
    )""", re.VERBOSE)


def _g102_expr_tokens(expr):
    tokens = []
    pos = 0
    while pos < len(expr):
        match = _G102_EXPR_TOKEN.match(expr, pos)
        if match is None:
            if expr[pos].isspace():
                pos += 1
                continue
            raise RuntimeError(f"G1-02 schema verify: unparsable expression {expr!r}")
        pos = match.end()
        raw_str = match.group("qstr")
        if raw_str is None:
            raw_str = match.group("str")
        if raw_str is not None:
            body = raw_str.lstrip("\\")[1:-1]
            decoded = body.replace("\\'", "'").replace("''", "'").replace("\\\\", "\\")
            tokens.append(("STR", decoded))
        elif match.group("num") is not None:
            tokens.append(("NUM", match.group("num")))
        elif match.group("ident") is not None:
            tokens.append(("ID", match.group("ident").strip("`").lower()))
        else:
            tokens.append(("OP", match.group("op")))
    return tokens


class _G102ExprParser:
    """Recursive-descent parser for the closed set of CHECK / generation
    expressions used by G1-02. Produces a canonical AST in which operator
    precedence and parenthesisation are preserved semantically: removing
    parentheses from the text can never make two different expressions
    compare equal (M-24)."""

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else (None, None)

    def next(self):
        token = self.peek()
        self.pos += 1
        return token

    def expect_op(self, op):
        kind, value = self.next()
        if (kind, value) != ("OP", op):
            raise RuntimeError(f"expected {op}, got {value!r}")

    def at_keyword(self, word):
        kind, value = self.peek()
        return kind == "ID" and value == word

    def parse(self):
        node = self.parse_or()
        if self.pos != len(self.tokens):
            raise RuntimeError("trailing tokens in expression")
        return node

    def parse_or(self):
        node = self.parse_and()
        while self.at_keyword("or"):
            self.next()
            node = ("OR", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_not()
        while self.at_keyword("and"):
            self.next()
            node = ("AND", node, self.parse_not())
        return node

    def parse_not(self):
        if self.at_keyword("not"):
            self.next()
            return ("NOT", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self):
        node = self.parse_additive()
        kind, value = self.peek()
        if kind == "OP" and value in ("=", "<>", "!=", ">", "<", ">=", "<="):
            self.next()
            return ("CMP", value, node, self.parse_additive())
        if self.at_keyword("in"):
            self.next()
            self.expect_op("(")
            items = [self.parse_or()]
            while self.peek() == ("OP", ","):
                self.next()
                items.append(self.parse_or())
            self.expect_op(")")
            return ("IN", node, tuple(items))
        if self.at_keyword("is"):
            self.next()
            negated = False
            if self.at_keyword("not"):
                self.next()
                negated = True
            kind2, value2 = self.next()
            if not (kind2 == "ID" and value2 == "null"):
                raise RuntimeError("only IS [NOT] NULL is supported")
            return ("ISNULL", node, negated)
        return node

    def parse_additive(self):
        node = self.parse_term()
        while self.peek()[0] == "OP" and self.peek()[1] in ("+", "-"):
            op = self.next()[1]
            node = ("BIN", op, node, self.parse_term())
        return node

    def parse_term(self):
        node = self.parse_unary()
        while self.peek()[0] == "OP" and self.peek()[1] in ("*", "/", "%"):
            op = self.next()[1]
            node = ("BIN", op, node, self.parse_unary())
        return node

    def parse_unary(self):
        if self.peek() == ("OP", "-"):
            self.next()
            return ("NEG", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        kind, value = self.next()
        if kind in ("STR", "NUM"):
            return (kind, value)
        if (kind, value) == ("OP", "("):
            node = self.parse_or()
            self.expect_op(")")
            return node
        if kind == "ID":
            if value == "case":
                branches = []
                else_node = None
                while self.at_keyword("when"):
                    self.next()
                    condition = self.parse_or()
                    if not self.at_keyword("then"):
                        raise RuntimeError("CASE without THEN")
                    self.next()
                    branches.append((condition, self.parse_or()))
                if self.at_keyword("else"):
                    self.next()
                    else_node = self.parse_or()
                if not self.at_keyword("end"):
                    raise RuntimeError("CASE without END")
                self.next()
                return ("CASE", tuple(branches), else_node)
            if value == "null":
                return ("NULL",)
            if self.peek() == ("OP", "("):
                self.next()
                args = []
                if self.peek() != ("OP", ")"):
                    args.append(self.parse_or())
                    while self.peek() == ("OP", ","):
                        self.next()
                        args.append(self.parse_or())
                self.expect_op(")")
                return ("CALL", value, tuple(args))
            return ("COL", value)
        raise RuntimeError(f"unexpected token {(kind, value)!r}")


def _g102_normalize_expr(expr):
    """Canonical AST form of a SQL expression. Two expressions compare
    equal only when their parsed operator trees are identical, so the
    normalisation cannot erase a semantic difference (M-24); it only
    absorbs MySQL's re-rendering (backticks, charset introducers,
    whitespace, keyword case, redundant whole-expression parentheses)."""
    # information_schema renders string-literal delimiters escaped
    # (backslash-quote on BOTH ends); normalize that rendering artifact
    # before tokenizing. The closed expression set uses only simple
    # string constants, so this cannot merge distinct literals.
    expr = expr.replace("\\'", "'")
    return repr(_G102ExprParser(_g102_expr_tokens(expr)).parse())


def _g102_ensure_check(db, table, name, expression):
    row = db.execute(
        """SELECT cc.CHECK_CLAUSE, tc.ENFORCED
           FROM information_schema.CHECK_CONSTRAINTS cc
           JOIN information_schema.TABLE_CONSTRAINTS tc
             ON tc.CONSTRAINT_SCHEMA=cc.CONSTRAINT_SCHEMA
            AND tc.CONSTRAINT_NAME=cc.CONSTRAINT_NAME
           WHERE cc.CONSTRAINT_SCHEMA=DATABASE() AND cc.CONSTRAINT_NAME=?""",
        (name,),
    ).fetchone()
    if row is not None:
        if _g102_normalize_expr(row["CHECK_CLAUSE"]) != _g102_normalize_expr(expression):
            raise RuntimeError(
                f"G1-02 schema verify: CHECK {name} on {table} has clause "
                f"{row['CHECK_CLAUSE']!r}, expected {expression!r}")
        if (row.get("ENFORCED") or "YES") != "YES":
            raise RuntimeError(
                f"G1-02 schema verify: CHECK {name} on {table} is NOT ENFORCED")
        return
    db.execute(f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK ({expression})")


# Value-domain CHECKs for the G1-02 tables (spec M-34 register; the same
# expressions are declared in TABLE_DEFINITIONS for fresh installs).
G102_CHECK_CONSTRAINTS = (
    ("branches", "ck_g102_branches_status", "status IN ('ACTIVE','CLOSED')"),
    ("ownership_shares", "ck_g102_shares_num", "share_numerator > 0"),
    ("ownership_shares", "ck_g102_shares_den", "share_denominator > 0"),
    ("ownership_shares", "ck_g102_shares_period", "valid_to IS NULL OR valid_to > valid_from"),
    ("ownership_shares", "ck_g102_shares_reason",
     "acquisition_reason IN ('PURCHASE','INHERITANCE','GIFT','TRANSFER','INITIAL','OTHER')"),
    ("units", "ck_g102_units_share_mode", "share_mode IN ('LEGACY_SINGLE','EXPLICIT')"),
    ("contract_terms_versions", "ck_g102_ctv_status", "version_status IN ('EFFECTIVE','SUPERSEDED')"),
    ("lease_terms_versions", "ck_g102_ltv_status", "version_status IN ('EFFECTIVE','SUPERSEDED')"),
    ("management_contract_amendments", "ck_g102_mca_status",
     "approval_status IN ('PENDING','CONFIRMED','REJECTED','CANCELLED')"),
    ("lease_amendments", "ck_g102_la_status",
     "approval_status IN ('PENDING','CONFIRMED','REJECTED','CANCELLED')"),
    ("management_contract_amendments", "ck_g102_mca_type",
     "change_type IN ('FEE_TERMS','SCHEDULE_TERMS','CONTACT_TERMS','DESTINATION','UNITS','TERM','BRANCH','OTHER')"),
    ("lease_amendments", "ck_g102_la_type",
     "change_type IN ('FEE_TERMS','SCHEDULE_TERMS','CONTACT_TERMS','DESTINATION','UNITS','TERM','RENT_TERMS','BRANCH','OTHER')"),
    ("lease_parties", "ck_g102_lp_role",
     "party_role IN ('LESSEE','CO_OCCUPANT','GUARANTOR','EMERGENCY_CONTACT','CORPORATE_RESIDENT')"),
    ("migration_batches", "ck_g102_mb_status",
     "status IN ('DRAFT','VALIDATED','POSTED','RECONCILED','REVERSED')"),
    ("migration_batches", "ck_g102_mb_kind",
     "migration_kind IN ('INITIAL_ONBOARDING','OPENING_ADJUSTMENT')"),
    ("migration_batch_items", "ck_g102_mbi_role", "item_role IN ('ROOT','CORRECTION')"),
    ("migration_batch_items", "ck_g102_mbi_result",
     "result IN ('PENDING','POSTED','FAILED','REVERSED')"),
    ("migration_batch_items", "ck_g102_mbi_corr",
     "(item_role='ROOT' AND root_item_id IS NULL AND correction_seq IS NULL) OR "
     "(item_role='CORRECTION' AND root_item_id IS NOT NULL AND correction_seq > 0)"),
    ("stored_files", "ck_g102_sf_status", "status IN ('ACTIVE','DELETED')"),
    ("file_links", "ck_g102_fl_role",
     "link_role IN ('PHOTO','ESTIMATE','REPORT','EVIDENCE','OTHER')"),
    ("file_links", "ck_g102_fl_vis",
     "visibility_class IN ('INTERNAL','OWNER_VISIBLE','TENANT_VISIBLE')"),
    ("management_fee_accruals", "ck_g102_mfa_kind",
     "accrual_kind IN ('ORIGINAL','REVERSAL','DIFFERENCE')"),
    ("management_fee_accruals", "ck_g102_mfa_orig",
     "(accrual_kind='ORIGINAL' AND accrued_amount >= 0) OR accrual_kind<>'ORIGINAL'"),
    ("management_fee_deductions", "ck_g102_mfd_status",
     "effective_status IN ('CANDIDATE','EFFECTIVE')"),
    ("management_fee_accruals", "ck_g102_mfa_reversal_sign",
     "(accrual_kind<>'REVERSAL' OR accrued_amount < 0)"),
    ("management_fee_credit_movements", "ck_g102_mfcm_sign",
     "(movement_type IN ('OFFSET','REPAYMENT') AND amount > 0) OR "
     "(movement_type='REVERSAL' AND amount < 0)"),
    ("management_fee_dispositions", "ck_g102_mfdisp_type",
     "disposition_type IN ('EXTERNAL_RECOVERY','WRITE_OFF')"),
    ("management_fee_credits", "ck_g102_mfc_amount", "amount > 0"),
    ("management_fee_credits", "ck_g102_mfc_status",
     "status IN ('OPEN','PARTIALLY_SETTLED','SETTLED','REVERSED')"),
    ("management_fee_credits", "ck_g102_mfc_origin",
     "(origin_settlement_id IS NOT NULL AND origin_deduction_id IS NOT NULL AND origin_disposition_id IS NULL) "
     "OR (origin_disposition_id IS NOT NULL AND origin_settlement_id IS NULL AND origin_deduction_id IS NULL)"),
    ("management_fee_credit_movements", "ck_g102_mfcm_type",
     "movement_type IN ('OFFSET','REPAYMENT','REVERSAL')"),
    ("expense_items", "ck_g102_ei_status", "status IN ('CONFIRMED','CANCELLED')"),
    ("expense_liabilities", "ck_g102_el_bearer",
     "cost_bearer_type IN ('OWNER','COMPANY','TENANT','GUARANTOR')"),
    ("expense_payments", "ck_g102_ep_amount", "paid_amount > 0 OR reversal_of_id IS NOT NULL"),
    ("expense_reservations", "ck_g102_er_status",
     "status IN ('ACTIVE','EXHAUSTED','RELEASED')"),
    ("expense_reservation_movements", "ck_g102_erm_type",
     "movement_type IN ('CONSUME','RELEASE','REVERSAL')"),
    ("advance_refund_obligations", "ck_g102_aro_amount", "amount > 0"),
    ("deposit_applications", "ck_g102_da_path",
     "application_path IN ('COMPANY_HELD','OWNER_HELD')"),
    ("guarantee_contracts", "ck_g102_gc_status", "status IN ('ACTIVE','ENDED','CANCELLED')"),
    ("remittance_destinations", "ck_g102_rd_status",
     "status IN ('PENDING_CONFIRMATION','ACTIVE','RETIRED')"),
    ("remittance_obligations", "ck_g102_ro_status",
     "status IN ('OPEN','INSTRUCTED','CONFIRMED','FAILED','UNKNOWN','CANCELLED','SUCCESSION_REPLACED')"),
    ("contract_month_dispositions", "ck_g102_cmd_result", "result IN ('SETTLED','SKIPPED')"),
    ("contract_month_dispositions", "ck_g102_cmd_status",
     "status IN ('REGISTERED','CONFIRMED','INVALIDATED')"),
    ("fund_accounts", "ck_g102_fa_defaults",
     "is_default_collect IN (0,1) AND is_default_payout IN (0,1)"),
    # Section 15.1 sweep (M-34-R1): value domains declared in the frozen
    # spec but missing from the R1 constraint register.
    ("payments", "ck_g102_payments_source_type",
     "source_type IN ('NORMAL','OPENING')"),
    ("owner_settlements", "ck_g102_os_settlement_kind",
     "settlement_kind IN ('REGULAR','FINAL','SUPPLEMENTARY','OPENING')"),
    ("expense_payments", "ck_g102_ep_entry_kind",
     "entry_kind IN ('ACTUAL','OPENING_TAKEN_OVER')"),
    ("expense_payments", "ck_g102_ep_refund_kind",
     "refund_kind IS NULL OR refund_kind IN ('COST_REDUCTION','PAYMENT_WITHDRAWAL')"),
    ("fund_ledger_entries", "ck_g102_fle_direction", "direction IN ('IN','OUT')"),
    ("advance_refund_obligations", "ck_g102_aro_status",
     "status IN ('OPEN','PARTIALLY_SETTLED','SETTLED')"),
    ("expense_reservations", "ck_g102_er_amount", "reserved_amount >= 0"),
)


def _g102_require_unique_columns(db, table, columns):
    """Verify some UNIQUE index on `table` covers exactly `columns` in
    order, whatever its name (inline UNIQUEs get generated names)."""
    rows = db.execute(
        """SELECT INDEX_NAME, COLUMN_NAME, NON_UNIQUE, SEQ_IN_INDEX
           FROM information_schema.STATISTICS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? ORDER BY INDEX_NAME, SEQ_IN_INDEX""",
        (table,),
    ).fetchall()
    by_index = {}
    for row in rows:
        by_index.setdefault(row["INDEX_NAME"], []).append(row)
    for index, parts in by_index.items():
        if any(int(part["NON_UNIQUE"]) != 0 for part in parts):
            continue
        if [part["COLUMN_NAME"] for part in parts] == list(columns):
            return
    raise RuntimeError(
        f"G1-02 schema verify: no UNIQUE index on {table} over {list(columns)}")


# Every column added to a pre-existing table by the G1-02 migrations
# (v3 additive columns + the generated keys of v3/v5), with the frozen
# type, nullability and -- for generated columns -- generation expression.
# verify_and_extend_g102 reconciles ALL of them on every run (M-23-R1).
G102_ADDED_COLUMN_SPECS = (
    ("parties", "representative_name", "varchar(120)", "YES", None),
    ("parties", "invoice_registrant_number", "varchar(20)", "YES", None),
    ("parties", "remittance_account_holder", "varchar(200)", "YES", None),
    ("management_contracts", "terms_version", "int", "NO", None),
    ("management_contracts", "branch_id", "bigint", "YES", None),
    ("leases", "terms_version", "int", "NO", None),
    ("buildings", "branch_id", "bigint", "YES", None),
    ("units", "share_mode", "varchar(16)", "NO", None),
    ("fund_accounts", "capabilities", "json", "NO", None),
    ("fund_accounts", "is_default_collect", "tinyint", "NO", None),
    ("fund_accounts", "is_default_payout", "tinyint", "NO", None),
    ("fund_accounts", "bank_code", "varchar(4)", "YES", None),
    ("fund_accounts", "branch_code", "varchar(3)", "YES", None),
    ("fund_accounts", "bank_account_type", "varchar(16)", "YES", None),
    ("fund_accounts", "bank_account_number", "varchar(7)", "YES", None),
    ("fund_accounts", "bank_account_holder", "varchar(200)", "YES", None),
    ("fund_accounts", "default_collect_key", "varchar(48)", "YES",
     "CASE WHEN is_default_collect = 1 THEN CONCAT(account_type, ':COLLECT') END"),
    ("fund_accounts", "default_payout_key", "varchar(48)", "YES",
     "CASE WHEN is_default_payout = 1 THEN CONCAT(account_type, ':PAYOUT') END"),
    ("fund_accounts", "bank_identity_key", "varchar(64)", "YES",
     "CASE WHEN status<>'CLOSED' AND bank_code IS NOT NULL THEN "
     "CONCAT(bank_code, ':', branch_code, ':', bank_account_type, ':', "
     "bank_account_number) END"),
    ("deposits", "custodian_party_id", "bigint", "YES", None),
    ("deposits", "applied_amount", "bigint", "NO", None),
    ("deposits", "migration_batch_id", "bigint", "YES", None),
    ("payments", "source_type", "varchar(16)", "NO", None),
    ("payments", "migration_batch_id", "bigint", "YES", None),
    ("fund_ledger_entries", "migration_batch_id", "bigint", "YES", None),
    ("rent_charges", "migration_batch_id", "bigint", "YES", None),
        ("owner_settlements", "settlement_kind", "varchar(16)", "NO", None),
    ("liability_fulfillments", "payment_id", "bigint", "YES", None),
    ("owner_settlements", "branch_id_snapshot", "bigint", "YES", None),
    ("owner_settlements", "branch_terms_version_id", "bigint", "YES", None),
    ("owner_settlements", "migration_batch_id", "bigint", "YES", None),
    ("owner_settlements", "active_month_key", "varchar(80)", "YES",
     "CASE WHEN settlement_kind IN ('REGULAR','FINAL') AND status IN "
     "('SUBMITTED','APPROVED','FINALIZED') THEN "
     "CONCAT(management_contract_id, ':', LEFT(settlement_month, 7)) END"),
)

G102_GENERATED_COLUMN_SPECS = (
    ("migration_batch_items", "root_identity_key",
     "CASE WHEN item_role = 'ROOT' THEN source_identity_key END"),
    ("management_fee_accruals", "root_key",
     "CASE WHEN accrual_kind = 'ORIGINAL' THEN "
     "CONCAT(management_contract_id, ':', LEFT(period_month, 7), ':', fee_item) END"),
    ("management_fee_deductions", "effective_key",
     "CASE WHEN effective_status = 'EFFECTIVE' AND amount > 0 THEN "
     "CONCAT(settlement_line_id, ':', root_accrual_id) END"),
    ("contract_month_dispositions", "current_key",
     "CASE WHEN status = 'CONFIRMED' THEN "
     "CONCAT(management_contract_id, ':', LEFT(period_month, 7)) END"),
)


def _g102_require_generated_column(db, table, column, expected_expr):
    gen = db.execute(
        """SELECT GENERATION_EXPRESSION, EXTRA FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND COLUMN_NAME=?""",
        (table, column)).fetchone()
    if gen is None:
        raise RuntimeError(
            f"G1-02 schema verify: missing generated column {table}.{column}")
    if "STORED GENERATED" not in (gen["EXTRA"] or ""):
        raise RuntimeError(
            f"G1-02 schema verify: {table}.{column} is not a stored "
            "generated column")
    if _g102_normalize_expr(gen["GENERATION_EXPRESSION"] or "") != \
            _g102_normalize_expr(expected_expr):
        raise RuntimeError(
            f"G1-02 schema verify: {table}.{column} generation expression "
            f"is {gen['GENERATION_EXPRESSION']!r}, expected {expected_expr!r}")


def verify_and_extend_g102(db):
    """G1-02 migration v5 (rework R1-F): verify the v3/v4 schema objects are
    exactly the frozen ones (type / expression / uniqueness / column set),
    add the fund-account bank-identity unique key (M-08) and the value-domain
    CHECK constraints (M-34). Any mismatched residual schema aborts loudly
    instead of being treated as migrated (M-24). Idempotent: safe to re-run
    after an interruption at any point."""
    # generated key stays NULL for CLOSED / bank-less rows so historical
    # CLOSED duplicates remain legal, exactly as spec 5.2 allows. When the
    # column already exists its expression was verified above; when it is
    # absent, scan for duplicates first and refuse loudly (never repair).
    if not _g102_column_exists(db, "fund_accounts", "bank_identity_key"):
        duplicates = db.execute(
            """SELECT bank_code, branch_code, bank_account_type, bank_account_number,
                      COUNT(*) AS n FROM fund_accounts
               WHERE tenant_id=? AND status<>'CLOSED' AND bank_code IS NOT NULL
               GROUP BY bank_code, branch_code, bank_account_type, bank_account_number
               HAVING COUNT(*) > 1""",
            (TENANT_ID,),
        ).fetchall()
        if duplicates:
            raise RuntimeError(
                "G1-02 migration v5 blocked: duplicate active bank identities "
                f"{[(r['bank_code'], r['branch_code']) for r in duplicates]}")
        db.execute(
            "ALTER TABLE fund_accounts ADD COLUMN bank_identity_key VARCHAR(64) "
            "GENERATED ALWAYS AS (CASE WHEN status<>'CLOSED' AND bank_code IS NOT NULL "
            "THEN CONCAT(bank_code, ':', branch_code, ':', bank_account_type, ':', "
            "bank_account_number) END) STORED")
    if not _g102_index_exists(db, "fund_accounts", "uq_fa_bank_identity"):
        db.execute(
            "ALTER TABLE fund_accounts ADD UNIQUE KEY uq_fa_bank_identity "
            "(tenant_id, bank_identity_key)")
    _g102_require_unique_index(db, "fund_accounts", "uq_fa_bank_identity",
                               ("tenant_id", "bank_identity_key"))
    for table, name, expression in G102_CHECK_CONSTRAINTS:
        _g102_ensure_check(db, table, name, expression)


    # M-23-R1: the reconciliation covers EVERY column the G1-02 migrations
    # add to pre-existing tables (31 columns: type + nullability for all,
    # generation expression for the four generated keys) -- not a sample.
    for table, column, expected_type, expected_nullable, expected_expr in \
            G102_ADDED_COLUMN_SPECS:
        row = _g102_column_type(db, table, column)
        if row is None:
            raise RuntimeError(
                f"G1-02 schema verify: missing column {table}.{column}")
        if row["COLUMN_TYPE"].lower() != expected_type.lower():
            raise RuntimeError(
                f"G1-02 schema verify: {table}.{column} type is "
                f"{row['COLUMN_TYPE']}, expected {expected_type}")
        if row["IS_NULLABLE"] != expected_nullable:
            raise RuntimeError(
                f"G1-02 schema verify: {table}.{column} nullability is "
                f"{row['IS_NULLABLE']}, expected {expected_nullable}")
        if expected_expr is not None:
            gen = db.execute(
                """SELECT GENERATION_EXPRESSION, EXTRA FROM information_schema.COLUMNS
                   WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND COLUMN_NAME=?""",
                (table, column)).fetchone()
            if gen is None or "STORED GENERATED" not in (gen["EXTRA"] or ""):
                raise RuntimeError(
                    f"G1-02 schema verify: {table}.{column} is not a stored "
                    "generated column")
            if _g102_normalize_expr(gen["GENERATION_EXPRESSION"] or "") != \
                    _g102_normalize_expr(expected_expr):
                raise RuntimeError(
                    f"G1-02 schema verify: {table}.{column} generation "
                    f"expression is {gen['GENERATION_EXPRESSION']!r}, "
                    f"expected {expected_expr!r}")
    # Index structures for the two-layer migration identity and the
    # disposition current-row key (M-24: structure, not just existence).
    _g102_require_unique_columns(db, "migration_batch_items",
                                 ("tenant_id", "root_identity_key"))
    _g102_require_unique_columns(db, "migration_batch_items",
                                 ("tenant_id", "root_item_id", "correction_seq"))
    _g102_require_unique_columns(db, "contract_month_dispositions",
                                 ("tenant_id", "current_key"))
    _g102_require_unique_columns(db, "management_fee_deductions",
                                 ("tenant_id", "effective_key"))
    _g102_require_unique_index(db, "fund_accounts", "uq_fa_collect",
                               ("tenant_id", "default_collect_key"))
    _g102_require_unique_index(db, "fund_accounts", "uq_fa_payout",
                               ("tenant_id", "default_payout_key"))
    _g102_require_unique_index(db, "owner_settlements", "uq_os_active_month",
                               ("tenant_id", "active_month_key"))
    for _t, _c, _e in G102_GENERATED_COLUMN_SPECS:
        _g102_require_generated_column(db, _t, _c, _e)

def _g102_config_set(db, key, value):
    db.execute(
        """INSERT INTO system_configs (config_key,value_json,updated_at) VALUES (?,?,UTC_TIMESTAMP())
           ON DUPLICATE KEY UPDATE config_key=VALUES(config_key)""",
        (key, json.dumps(value)),
    )


def _g102_terms_snapshot_contract(db, contract):
    return {
        "contract_code": contract["contract_code"],
        "owner_party_id": contract["owner_party_id"],
        "principal_party_id": contract["principal_party_id"],
        "payee_party_id": contract["payee_party_id"],
        "start_date": contract["start_date"].isoformat() if contract["start_date"] else None,
        "end_date": contract["end_date"].isoformat() if contract["end_date"] else None,
        "fee_plan_id": contract["fee_plan_id"],
        "fee_plan_version": contract["fee_plan_version"],
        "fee_plan_snapshot": json.loads(contract["fee_plan_snapshot"])
        if isinstance(contract["fee_plan_snapshot"], str) else contract["fee_plan_snapshot"],
        "charge_rule_snapshot": json.loads(contract["charge_rule_snapshot"])
        if isinstance(contract["charge_rule_snapshot"], str) else contract["charge_rule_snapshot"],
        "settlement_cutoff_day": contract["settlement_cutoff_day"],
        "remittance_day": contract["remittance_day"],
        "deposit_custodian": contract["deposit_custodian"],
        "branch_id": contract.get("branch_id"),
    }


def _g102_terms_snapshot_lease(lease):
    return {
        "lease_code": lease["lease_code"],
        "unit_id": lease["unit_id"],
        "tenant_party_id": lease["tenant_party_id"],
        "guarantor_party_id": lease["guarantor_party_id"],
        "contract_type": lease["contract_type"],
        "start_date": lease["start_date"].isoformat() if lease["start_date"] else None,
        "scheduled_end_date": lease["scheduled_end_date"].isoformat()
        if lease["scheduled_end_date"] else None,
        "rent_amount": lease["rent_amount"],
        "common_fee_amount": lease["common_fee_amount"],
        "deposit_amount": lease["deposit_amount"],
        "key_money_amount": lease["key_money_amount"],
        "payment_due_day": lease["payment_due_day"],
        "proration_rule": lease["proration_rule"],
    }


# Spec 3.2: V1 exists only for contracts that were actually established
# (management: ACTIVE/ENDED; lease: signed at least once). DRAFT/CANCELLED
# records must never receive a V1 (M-19).
G102_V1_ELIGIBLE_STATUS = {
    "management": {"ACTIVE", "ENDED"},
    "lease": {"SIGNED", "OCCUPIED", "TERMINATION_PENDING", "ENDED"},
}


def g102_ensure_terms_v1(db, kind, row, *, actor_id=None, source="USER"):
    """Generate the V1 terms version for a contract/lease if missing (spec 3.2).
    kind is 'management' or 'lease'. Idempotent; returns the version row id,
    or None when the record is not establishment-eligible. The parent row is
    locked first so backfill, activation, signing and amendment confirmation
    all share one lock protocol (M-20)."""
    parent = "management_contracts" if kind == "management" else "leases"
    locked = db.execute(
        f"SELECT * FROM {parent} WHERE tenant_id=? AND id=? FOR UPDATE",
        (TENANT_ID, row["id"]),
    ).fetchone()
    if locked is not None:
        row = locked
    if row["status"] not in G102_V1_ELIGIBLE_STATUS[kind]:
        return None
    table = "contract_terms_versions" if kind == "management" else "lease_terms_versions"
    existing = db.execute(
        f"SELECT id FROM {table} WHERE tenant_id=? AND contract_id=? AND terms_version=1",
        (TENANT_ID, row["id"]),
    ).fetchone()
    if existing:
        return existing["id"]
    snapshot = (_g102_terms_snapshot_contract(db, row) if kind == "management"
                else _g102_terms_snapshot_lease(row))
    effective_from = row["start_date"]
    cursor = db.execute(
        f"""INSERT INTO {table}
            (tenant_id, contract_id, terms_version, terms_snapshot, effective_from,
             source, created_by, updated_by, created_actor_type)
            VALUES (?,?,?,?,?,?,?,?,?)""",
        (TENANT_ID, row["id"], 1, json.dumps(snapshot, ensure_ascii=False), effective_from,
         source, actor_id, actor_id, "MIGRATION" if source == "MIGRATION" else "USER"),
    )
    return cursor.lastrowid


def backfill_g102(db):
    """G1-02 migration v4 + seed-time backfill (idempotent, spec 15.1):
    MAIN branch, branch_id backfill, lease_parties from lease mirrors, V1 terms
    versions for existing contracts/leases, deposit custodian party, and the
    G1-02 config registrations (share gate + cutover points, spec 4.3/15.3)."""
    db.execute(
        """INSERT INTO branches (tenant_id, branch_code, branch_name, status, created_actor_type)
           SELECT ?, 'MAIN', '本店', 'ACTIVE', 'MIGRATION' FROM DUAL
           WHERE NOT EXISTS (SELECT 1 FROM branches WHERE tenant_id=? AND branch_code='MAIN')""",
        (TENANT_ID, TENANT_ID),
    )
    main_branch = db.execute(
        "SELECT id FROM branches WHERE tenant_id=? AND branch_code='MAIN'", (TENANT_ID,),
    ).fetchone()
    if main_branch:
        db.execute("UPDATE buildings SET branch_id=? WHERE tenant_id=? AND branch_id IS NULL",
                   (main_branch["id"], TENANT_ID))
        db.execute(
            "UPDATE management_contracts SET branch_id=? WHERE tenant_id=? AND branch_id IS NULL",
            (main_branch["id"], TENANT_ID))
    # Company self party for deposit custody (spec 8.1): registered once from
    # company_settings, idempotent on the party_code unique key.
    if not db.execute(
        "SELECT id FROM parties WHERE tenant_id=? AND party_code='SELF-COMPANY'", (TENANT_ID,),
    ).fetchone():
        company = db.execute("SELECT * FROM company_settings WHERE tenant_id=?", (TENANT_ID,)).fetchone()
        display_name = (company or {}).get("company_name") or "自社"
        db.execute(
            """INSERT INTO parties (tenant_id, party_code, party_type, display_name, status)
               VALUES (?, 'SELF-COMPANY', 'company', ?, 'ACTIVE')""",
            (TENANT_ID, display_name),
        )
    self_party = db.execute(
        "SELECT id FROM parties WHERE tenant_id=? AND party_code='SELF-COMPANY'", (TENANT_ID,),
    ).fetchone()
    if self_party:
        # M-21-R1: an existing SELF-COMPANY row is only trusted after its
        # subject type AND identity are verified -- never adopted merely
        # because the code matches. A wrong-subject row aborts the backfill
        # loudly instead of silently mis-attributing deposit custody.
        full = db.execute(
            "SELECT * FROM parties WHERE tenant_id=? AND id=?",
            (TENANT_ID, self_party["id"])).fetchone()
        company = db.execute(
            "SELECT * FROM company_settings WHERE tenant_id=?", (TENANT_ID,)).fetchone()
        expected_name = (company or {}).get("company_name")
        if full["party_type"] != "company" or full["status"] != "ACTIVE" or \
                (expected_name and full["display_name"] != expected_name):
            raise RuntimeError(
                "G1-02 backfill blocked: existing SELF-COMPANY party fails "
                f"identity verification (type={full['party_type']}, "
                f"status={full['status']}, name={full['display_name']!r}, "
                f"expected company name {expected_name!r})")
    if self_party:
        db.execute(
            """UPDATE deposits SET custodian_party_id=? WHERE tenant_id=?
               AND custodian_type IN ('COMPANY','MANAGER') AND custodian_party_id IS NULL""",
            (self_party["id"], TENANT_ID),
        )
    # OWNER-held deposits (spec 8.1): the custodian is the owner party of the
    # deposit's lease unit; rows whose owner cannot be determined stay NULL
    # (never guessed) and are visible as unbackfilled in the closing report.
    db.execute(
        """UPDATE deposits d
           JOIN leases l ON l.tenant_id=d.tenant_id AND l.id=d.lease_id
           JOIN units u ON u.tenant_id=l.tenant_id AND u.id=l.unit_id
           SET d.custodian_party_id=u.owner_party_id
           WHERE d.tenant_id=? AND d.custodian_type='OWNER'
             AND d.custodian_party_id IS NULL""",
        (TENANT_ID,),
    )
    # lease_parties from the two lease mirror columns (spec 2.4, M-25).
    for lease in db.execute("SELECT * FROM leases WHERE tenant_id=?", (TENANT_ID,)).fetchall():
        # Spec 2.4/M-25: the lease_parties period is the lease period itself
        # (start_date, and the move-out/end date for ended leases); only the
        # LESSEE is primary (guarantors are never primary).
        valid_from = lease["start_date"]
        valid_to = (lease["actual_move_out_date"] or lease["scheduled_end_date"]
                    if lease["status"] == "ENDED" else None)
        for party_id, role, primary in (
            (lease["tenant_party_id"], "LESSEE", 1),
            (lease["guarantor_party_id"], "GUARANTOR", 0),
        ):
            if party_id is None:
                continue
            if db.execute(
                """SELECT 1 FROM lease_parties WHERE tenant_id=? AND lease_id=? AND party_id=?
                   AND party_role=? AND valid_from=?""",
                (TENANT_ID, lease["id"], party_id, role, valid_from),
            ).fetchone():
                continue
            db.execute(
                """INSERT INTO lease_parties
                   (tenant_id, lease_id, party_id, party_role, is_primary, valid_from,
                    valid_to, created_actor_type)
                   VALUES (?,?,?,?,?,?,?,'MIGRATION')""",
                (TENANT_ID, lease["id"], party_id, role, primary, valid_from, valid_to),
            )
    for contract in db.execute(
        "SELECT * FROM management_contracts WHERE tenant_id=?", (TENANT_ID,),
    ).fetchall():
        g102_ensure_terms_v1(db, "management", contract, source="MIGRATION")
    for lease in db.execute("SELECT * FROM leases WHERE tenant_id=?", (TENANT_ID,)).fetchall():
        g102_ensure_terms_v1(db, "lease", lease, source="MIGRATION")
    # Config registrations: share settlement gate stays OFF for all of G1
    # (spec 4.3); cutover points are registered but unset (plan 1.3).
    _g102_config_set(db, "share_settlement_enabled", False)
    for domain in ("management_fee", "expenses", "remittance"):
        _g102_config_set(db, f"cutover:{domain}", None)


def g102_share_segments(db, unit_id, start, end, *, locking_reads=False):
    """Split [start, end) by ownership_shares boundaries for one unit and
    return [(seg_start, seg_end, {party_id: Fraction})] (spec 4.2).

    With locking_reads=True the share rows are read FOR UPDATE: a locking
    read always sees the latest committed facts, never the transaction's
    earlier consistent-read snapshot (M-06-R1 freshness proof)."""
    from fractions import Fraction

    rows = db.execute(
        """SELECT * FROM ownership_shares WHERE tenant_id=? AND unit_id=?
           AND valid_from < ? AND (valid_to IS NULL OR valid_to > ?) ORDER BY valid_from, id"""
        + (" FOR UPDATE" if locking_reads else ""),
        (TENANT_ID, unit_id, end, start),
    ).fetchall()
    if not rows:
        return []
    points = {start, end}
    for row in rows:
        points.add(max(row["valid_from"], start))
        points.add(min(row["valid_to"], end) if row["valid_to"] else end)
    ordered = sorted(points)
    segments = []
    for seg_start, seg_end in zip(ordered, ordered[1:]):
        holders = {}
        for row in rows:
            if row["valid_from"] <= seg_start and (row["valid_to"] is None or row["valid_to"] > seg_start):
                if row["share_denominator"] <= 0 or row["share_numerator"] <= 0:
                    holders[("__invalid__", row["id"])] = Fraction(0)
                    continue
                share = Fraction(row["share_numerator"], row["share_denominator"])
                holders[row["party_id"]] = holders.get(row["party_id"], Fraction(0)) + share
        segments.append((seg_start, seg_end, holders))
    return segments


def g102_share_gate_violation(db, unit_id, start, end, *, locking_reads=False):
    """Spec 4.3 hard gate (share_settlement_enabled=false for all of G1):
    returns a violation message when the unit has a shared period inside
    [start, end), or when an EXPLICIT unit lacks share coverage there
    (spec 4.2: never fall back to a 100% representative). None when clear."""
    unit = db.execute(
        "SELECT share_mode FROM units WHERE tenant_id=? AND id=?"
        + (" FOR UPDATE" if locking_reads else ""), (TENANT_ID, unit_id),
    ).fetchone()
    if unit is None:
        return "部屋が見つかりません"
    if unit["share_mode"] == "LEGACY_SINGLE":
        return None
    segments = g102_share_segments(db, unit_id, start, end,
                                   locking_reads=locking_reads)
    covered_until = start
    for seg_start, seg_end, holders in segments:
        if seg_start > covered_until:
            return "共有持分の有効期間に空白があります（代表者100%への自動フォールバックは禁止されています）"
        covered_until = max(covered_until, seg_end)
        # Spec 4.2/4.3, fail-closed per segment (M-05): every segment must
        # have a non-empty holder set, legal fractions, an exact total of 1
        # and (while the split engine is disabled) a single rights holder.
        if not holders:
            return "共有持分の有効期間に空白があります（代表者100%への自動フォールバックは禁止されています）"
        total = sum(holders.values())
        if total != 1:
            return f"持分の合計が1ではありません（{seg_start} 時点で {total}）"
        if len(holders) > 1:
            return "共有期間が存在するため処理できません（持分分账エンジン未启用：share_settlement_enabled=false）"
    if covered_until < end:
        return "共有持分の有効期間に空白があります（代表者100%への自動フォールバックは禁止されています）"
    return None


def g102_assert_share_gate(db, contract_id, start, end):
    """Raise HTTPException(422) when any unit assigned to the contract has a
    share-gate violation in [start, end) (spec 4.3 entry points)."""
    # Shared lock protocol (M-06-R1-R1): lock order is contract row ->
    # unit rows (id order) -> assignment rows, and the assignment set is
    # read only AFTER the locks are held (with locking reads), so the
    # judged set cannot change between judgement and commit. replace_shares
    # takes the same unit locks; activation locks the contract row in its
    # own transaction before calling this gate.
    db.execute(
        "SELECT id FROM management_contracts WHERE tenant_id=? AND id=? FOR UPDATE",
        (TENANT_ID, contract_id)).fetchone()
    # M-06-R1-R1-R1: the unit set itself is read with a LOCKING read --
    # a plain SELECT could serve the pre-lock snapshot in REPEATABLE
    # READ, so the judged set might differ from the locked set. The
    # assignment rows are locked here; the per-unit row locks and the
    # FOR UPDATE re-read below then judge exactly the locked set.
    unit_ids = db.execute(
        """SELECT DISTINCT unit_id FROM management_contract_units
           WHERE tenant_id=? AND management_contract_id=? FOR UPDATE""",
        (TENANT_ID, contract_id),
    ).fetchall()
    for unit_id in sorted({row["unit_id"] for row in unit_ids}):
        db.execute("SELECT id FROM units WHERE tenant_id=? AND id=? FOR UPDATE",
                   (TENANT_ID, unit_id))
    rows = db.execute(
        """SELECT unit_id, valid_from, valid_to FROM management_contract_units
           WHERE tenant_id=? AND management_contract_id=? FOR UPDATE""",
        (TENANT_ID, contract_id),
    ).fetchall()
    for row in rows:
        seg_start = max(start, row["valid_from"])
        seg_end = min(end, row["valid_to"]) if row["valid_to"] else end
        if seg_start >= seg_end:
            continue
        # M-06-R1: after the unit locks, all facts are re-read with
        # locking reads, so the verdict is computed on post-lock facts in
        # every isolation level (activation / generate / finalize /
        # replace all funnel through this protocol or the unit row lock).
        violation = g102_share_gate_violation(db, row["unit_id"], seg_start, seg_end,
                                              locking_reads=True)
        if violation:
            raise HTTPException(422, f"部屋 {row['unit_id']}: {violation}")


# ---------------------------------------------------------------------------
# G1-03 migration v6 (spec sumaiboard-g1-03 V1.0 sections 2/3/4/6/8/11/13.3).
# The sixteen functional-layer tables are declared in TABLE_DEFINITIONS and
# created by the RENTAL_SCHEMA executescript on every startup (fresh and
# upgrade paths converge); this migration adds ONLY the additive columns on
# pre-existing tables, guarded by information_schema exactly like v3/v5, so
# it is idempotent and re-entrant. No column is dropped, renamed or
# redefined, and the v5 gate verify_and_extend_g102 is untouched.
# ---------------------------------------------------------------------------
G103_NEW_TABLES = (
    "bank_csv_profiles", "utility_tariff_plans", "utility_meters",
    "meter_readings", "bank_statement_files", "bank_statement_lines",
    "bank_statement_line_parses", "bank_transactions",
    "bank_transaction_sources", "payment_attributions",
    "bank_evidence_lines", "fund_account_reconciliations",
    "expense_payment_instructions", "expense_payment_instruction_lines",
    "tenant_refund_records", "fund_transfer_instructions",
)

G103_ADDED_COLUMNS = (
    # section 13.3 B2 functional columns on pre-existing tables.
    ("remittance_attempts", "attempt_amount", "attempt_amount BIGINT NULL"),
    ("month_closes", "origin_period_status",
     "origin_period_status VARCHAR(16) NULL"),
    ("month_closes", "origin_scope_ref", "origin_scope_ref VARCHAR(120) NULL"),
    ("fund_accounts", "remitter_code", "remitter_code VARCHAR(10) NULL"),
    ("remittance_batches", "exposed_at", "exposed_at DATETIME(6) NULL"),
    ("remittance_batches", "exposed_by", "exposed_by INT NULL"),
    # bank_evidences exists since G1-02 (section 9.5 interface); G1-03
    # section 8.5 fixes its recording fields additively.
    ("bank_evidences", "recorded_by", "recorded_by INT NULL"),
    ("bank_evidences", "recorded_at", "recorded_at DATETIME(6) NULL"),
    ("bank_evidences", "summary", "summary JSON NULL"),
)


def add_g103_schema(db):
    """G1-03 migration v6: additive columns only (guarded, idempotent)."""
    for table, column, definition in G103_ADDED_COLUMNS:
        _g102_add_column(db, table, column, definition)



# ---------------------------------------------------------------------------
# G1-03 migration v7 (batch B3, sections 5/6/7 + carryover items 3/4):
# the independent non-cash obligation-reduction fact chain (carryover 3),
# the management-fee repayment workflow carrier (section 5.4), and the
# SUPPLEMENTARY settlement columns frozen in G1-02 section 9.2/9.3.
# Additive only, guarded and idempotent exactly like v6.
# ---------------------------------------------------------------------------
G103_B3_TABLES = ("advance_obligation_reductions", "management_fee_repayments")

G103_B3_COLUMNS = (
    ("owner_settlements", "original_settlement_id",
     "original_settlement_id BIGINT NULL"),
    ("owner_settlements", "supplementary_seq",
     "supplementary_seq INT NULL"),
    ("owner_settlements", "origin_period", "origin_period DATE NULL"),
    ("owner_settlements", "accounting_month", "accounting_month DATE NULL"),
)


def add_g103_b3_schema(db):
    """G1-03 migration v7: additive columns only (guarded, idempotent)."""
    for table, column, definition in G103_B3_COLUMNS:
        _g102_add_column(db, table, column, definition)


def verify_g103_b3_schema(db):
    """Startup gate for the v7 objects (same discipline as v6)."""
    missing = []
    for table in G103_B3_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,),
        ).fetchone()
        if row is None:
            missing.append(f"table {table}")
    for table, column, _definition in G103_B3_COLUMNS:
        if not _g102_column_exists(db, table, column):
            missing.append(f"column {table}.{column}")
    if missing:
        raise RuntimeError(
            "G1-03 migration v7 blocked: missing schema objects: "
            + ", ".join(missing))
    return True


# ---------------------------------------------------------------------------
# G1-03 migration v8 (batch B4, sections 8/9/10/11/12 + F carryovers):
# remittance execution columns (obligation account link + idempotency key,
# batch lifecycle), zeng name-kana columns, and the two B4 fact tables
# declared in TABLE_DEFINITIONS (remittance_differences,
# g103_cutover_transitions). Additive only, guarded and idempotent.
# ---------------------------------------------------------------------------
G103_B4_TABLES = ("remittance_differences", "g103_cutover_transitions")

G103_B4_COLUMNS = (
    ("remittance_obligations", "fund_account_id",
     "fund_account_id BIGINT NULL"),
    ("remittance_obligations", "idempotency_key",
     "idempotency_key VARCHAR(120) NULL"),
    ("remittance_obligations", "frozen_at", "frozen_at DATETIME(6) NULL"),
    ("remittance_batches", "batch_code", "batch_code VARCHAR(60) NULL"),
    ("remittance_batches", "fund_account_id",
     "fund_account_id BIGINT NULL"),
    ("remittance_batches", "file_id", "file_id BIGINT NULL"),
    ("remittance_batches", "generated_by", "generated_by INT NULL"),
    ("remittance_batches", "batch_status", "batch_status VARCHAR(24) NULL"),
    ("remittance_batches", "transfer_date", "transfer_date DATE NULL"),
    ("remittance_batches", "version_hash", "version_hash CHAR(64) NULL"),
    ("remittance_batches", "created_by_user", "created_by_user INT NULL"),
    ("remittance_batches", "approved_by", "approved_by INT NULL"),
    ("remittance_batches", "approved_at", "approved_at DATETIME(6) NULL"),
    ("remittance_batches", "submitted_at", "submitted_at DATETIME(6) NULL"),
    ("remittance_batches", "submitted_by", "submitted_by INT NULL"),
    ("remittance_attempts", "row_no", "row_no INT NULL"),
    ("fund_accounts", "bank_name_kana", "bank_name_kana VARCHAR(30) NULL"),
    ("fund_accounts", "branch_name_kana",
     "branch_name_kana VARCHAR(30) NULL"),
    ("fund_accounts", "remitter_name_kana",
     "remitter_name_kana VARCHAR(40) NULL"),
    ("remittance_destinations", "bank_name_kana",
     "bank_name_kana VARCHAR(30) NULL"),
    ("remittance_destinations", "branch_name_kana",
     "branch_name_kana VARCHAR(30) NULL"),
)


def add_g103_b4_schema(db):
    """G1-03 migration v8: additive columns only (guarded, idempotent)."""
    for table, column, definition in G103_B4_COLUMNS:
        _g102_add_column(db, table, column, definition)


def verify_g103_b4_schema(db):
    """Startup gate for the v8 objects (same discipline as v6/v7)."""
    missing = []
    for table in G103_B4_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,),
        ).fetchone()
        if row is None:
            missing.append(f"table {table}")
    for table, column, _definition in G103_B4_COLUMNS:
        if not _g102_column_exists(db, table, column):
            missing.append(f"column {table}.{column}")
    if missing:
        raise RuntimeError(
            "G1-03 migration v8 blocked: missing schema objects: "
            + ", ".join(missing))
    return True


# ---------------------------------------------------------------------------
# G1-03 migration v9 (rework RW-3, M-33): tenant refunds become a real
# two-step approval -- creation is a DRAFT with approved_by NULL, and the
# executive approval action records approved_at plus the binding
# approval_snapshot. Additive columns + one nullability relaxation,
# guarded and idempotent exactly like v6-v8.
# ---------------------------------------------------------------------------
G103_RW3_COLUMNS = (
    ("tenant_refund_records", "approved_at",
     "approved_at DATETIME(6) NULL"),
    ("tenant_refund_records", "approval_snapshot",
     "approval_snapshot JSON NULL"),
)


def add_g103_rw3_schema(db):
    """G1-03 migration v9: RW-3 refund approval columns."""
    for table, column, definition in G103_RW3_COLUMNS:
        _g102_add_column(db, table, column, definition)
    row = db.execute(
        """SELECT IS_NULLABLE FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE()
             AND TABLE_NAME='tenant_refund_records'
             AND COLUMN_NAME='approved_by'""").fetchone()
    if row is not None and row["IS_NULLABLE"] == "NO":
        db.execute(
            "ALTER TABLE tenant_refund_records "
            "MODIFY approved_by INT NULL")


def verify_g103_rw3_schema(db):
    """Startup gate for the v9 objects (same discipline as v6-v8)."""
    missing = []
    for table, column, _definition in G103_RW3_COLUMNS:
        if not _g102_column_exists(db, table, column):
            missing.append(f"column {table}.{column}")
    row = db.execute(
        """SELECT IS_NULLABLE FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE()
             AND TABLE_NAME='tenant_refund_records'
             AND COLUMN_NAME='approved_by'""").fetchone()
    if row is None or row["IS_NULLABLE"] != "YES":
        missing.append("column tenant_refund_records.approved_by "
                       "(nullable)")
    if missing:
        raise RuntimeError(
            "G1-03 migration v9 blocked: missing schema objects: "
            + ", ".join(missing))
    return True


# ---------------------------------------------------------------------------
# G1-03 migration v10 (rework RW-4, M-19 / M-40): reconciliations gain
# a real executive approval fact (approved_by / approved_at /
# approval_snapshot binding revision + watermark + bridge items), and
# expense_payments gains the bank evidence identity column that the
# M-40 anti-replay checks consume. Additive only, guarded and
# idempotent exactly like v6-v9.
# ---------------------------------------------------------------------------
G103_RW4_COLUMNS = (
    ("fund_account_reconciliations", "approved_by",
     "approved_by INT NULL"),
    ("fund_account_reconciliations", "approved_at",
     "approved_at DATETIME(6) NULL"),
    ("fund_account_reconciliations", "approval_snapshot",
     "approval_snapshot JSON NULL"),
    ("expense_payments", "bank_evidence_ref",
     "bank_evidence_ref VARCHAR(120) NULL"),
)


def add_g103_rw4_schema(db):
    """G1-03 migration v10: RW-4 approval / bank-evidence columns."""
    for table, column, definition in G103_RW4_COLUMNS:
        _g102_add_column(db, table, column, definition)


def verify_g103_rw4_schema(db):
    """Startup gate for the v10 objects (same discipline as v6-v9)."""
    missing = []
    for table, column, _definition in G103_RW4_COLUMNS:
        if not _g102_column_exists(db, table, column):
            missing.append(f"column {table}.{column}")
    if missing:
        raise RuntimeError(
            "G1-03 migration v10 blocked: missing schema objects: "
            + ", ".join(missing))
    return True


# ---------------------------------------------------------------------------
# G1-03 migration v11 (rework RW-5, M-11): billing_unit_key returns to the
# frozen E-04 granularity -- the billing-unit series identity derived from
# lease_id + meter_type + service_month (invariant across revisions);
# meter_id leaves the series identity and remains only the physical
# reading-fact identity. current_key therefore keys the current version
# per (series, meter, revision) so several meters of one billing unit
# can coexist, exactly as E-04's one-current-charge-per-billing-unit is
# enforced at the charge (source_reference) level by finalize.
# ---------------------------------------------------------------------------
def add_g103_rw5_schema(db):
    """G1-03 migration v11: RW-5 M-11 billing series identity and
    M-32 opening-item payload persistence."""
    _g102_add_column(db, "migration_batch_items", "source_payload",
                     "source_payload JSON NULL")
    db.execute(
        """UPDATE meter_readings
           SET billing_unit_key = LEFT(billing_unit_key,
               LENGTH(billing_unit_key)
               - LENGTH(SUBSTRING_INDEX(billing_unit_key, ':', -1)) - 1)
           WHERE (CHAR_LENGTH(billing_unit_key)
                  - CHAR_LENGTH(REPLACE(billing_unit_key, ':', ''))) = 3""")
    row = db.execute(
        """SELECT GENERATION_EXPRESSION FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='meter_readings'
             AND COLUMN_NAME='current_key'""").fetchone()
    expr = (row["GENERATION_EXPRESSION"] or "") if row else ""
    if "meter_id" not in expr:
        db.execute("ALTER TABLE meter_readings DROP COLUMN current_key")
        db.execute(
            """ALTER TABLE meter_readings ADD COLUMN
               current_key VARCHAR(120) GENERATED ALWAYS AS
               (CASE WHEN status NOT IN ('SUPERSEDED','CANCELLED')
                THEN CONCAT(billing_unit_key, '#', meter_id, '#', revision)
                END) STORED""")
        db.execute(
            """ALTER TABLE meter_readings
               ADD UNIQUE KEY uq_mr_current_key (tenant_id, current_key)""")


def verify_g103_rw5_schema(db):
    """Startup gate for the v11 objects (same discipline as v6-v10)."""
    row = db.execute(
        """SELECT GENERATION_EXPRESSION FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='meter_readings'
             AND COLUMN_NAME='current_key'""").fetchone()
    expr = (row["GENERATION_EXPRESSION"] or "") if row else ""
    if "meter_id" not in expr or "billing_unit_key" not in expr:
        raise RuntimeError(
            "G1-03 migration v11 blocked: meter_readings.current_key "
            "is not the RW-5 (series, meter, revision) expression")
    if not _g102_column_exists(db, "migration_batch_items",
                                "source_payload"):
        raise RuntimeError(
            "G1-03 migration v11 blocked: missing column "
            "migration_batch_items.source_payload")
    return True


# ---------------------------------------------------------------------------
# G1-03 migration v12 (rework RW-6, M-34): referential integrity for the
# B3/B4 financial fact tables. advance_obligation_reductions gains its
# obligation FK; management_fee_repayments gains explicit credit /
# account / ledger / movement references; remittance_differences gains
# obligation / attempt references; bank_transaction_sources gains the
# COMPOSITE guarantee that a source's parse belongs to the very raw line
# the source claims (parse.statement_line_id == source.statement_line_id),
# backed by a unique key on parses (tenant_id, statement_line_id, id).
# Guarded and idempotent exactly like v6-v11: an FK that already covers
# the same columns/target (e.g. created by _create_table on a fresh
# install) is detected and left alone.
# ---------------------------------------------------------------------------
G103_RW6_FKS = (
    ("advance_obligation_reductions", ("obligation_id",),
     "remittance_obligations", ("id",), "fk_rw6_aor_obligation"),
    ("management_fee_repayments", ("credit_id",),
     "management_fee_credits", ("id",), "fk_rw6_mfr_credit"),
    ("management_fee_repayments", ("fund_account_id",),
     "fund_accounts", ("id",), "fk_rw6_mfr_account"),
    ("management_fee_repayments", ("initiated_by",),
     "users", ("id",), "fk_rw6_mfr_initiated"),
    ("management_fee_repayments", ("approved_by",),
     "users", ("id",), "fk_rw6_mfr_approved"),
    ("management_fee_repayments", ("fund_ledger_entry_id",),
     "fund_ledger_entries", ("id",), "fk_rw6_mfr_ledger"),
    ("management_fee_repayments", ("movement_id",),
     "management_fee_credit_movements", ("id",), "fk_rw6_mfr_movement"),
    ("remittance_differences", ("obligation_id",),
     "remittance_obligations", ("id",), "fk_rw6_rd_obligation"),
    ("remittance_differences", ("attempt_id",),
     "remittance_attempts", ("id",), "fk_rw6_rd_attempt"),
    ("remittance_differences", ("resolved_by",),
     "users", ("id",), "fk_rw6_rd_resolved"),
    ("bank_transaction_sources", ("statement_line_id", "parse_id"),
     "bank_statement_line_parses", ("statement_line_id", "id"),
     "fk_rw6_bts_parse_line"),
)


def _g103_fk_covers(db, table, columns, ref_table):
    """True when some FK on `table` already covers exactly `columns`
    (in order) referencing `ref_table`. User references are single
    column without the tenant prefix; entity references carry it."""
    rows = db.execute(
        """SELECT CONSTRAINT_NAME, COLUMN_NAME, ORDINAL_POSITION
           FROM information_schema.KEY_COLUMN_USAGE
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?
             AND REFERENCED_TABLE_NAME=? ORDER BY CONSTRAINT_NAME,
             ORDINAL_POSITION""", (table, ref_table)).fetchall()
    by_constraint = {}
    for row in rows:
        by_constraint.setdefault(row["CONSTRAINT_NAME"], []).append(
            row["COLUMN_NAME"])
    wanted = list(columns)
    if ref_table != "users":
        wanted = ["tenant_id"] + wanted
    return any(cols == wanted for cols in by_constraint.values())


def _g103_index_exists(db, table, index_name):
    return db.execute(
        """SELECT 1 FROM information_schema.STATISTICS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?
             AND INDEX_NAME=? LIMIT 1""",
        (table, index_name)).fetchone() is not None


def add_g103_rw6_schema(db):
    """G1-03 migration v12: RW-6 M-34 referential integrity."""
    if not _g103_index_exists(db, "bank_statement_line_parses",
                               "uq_rw6_bslp_line_id"):
        db.execute(
            """ALTER TABLE bank_statement_line_parses
               ADD UNIQUE KEY uq_rw6_bslp_line_id
               (tenant_id, statement_line_id, id)""")
    for table, columns, ref_table, ref_columns, name in G103_RW6_FKS:
        if _g103_fk_covers(db, table, columns, ref_table):
            continue
        if ref_table == "users":
            local = ", ".join(f"`{c}`" for c in columns)
            remote = ", ".join(f"`{c}`" for c in ref_columns)
            db.execute(
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` "
                f"FOREIGN KEY ({local}) REFERENCES `{ref_table}` ({remote})")
        else:
            local = ", ".join(["`tenant_id`"] +
                              [f"`{c}`" for c in columns])
            remote = ", ".join(["`tenant_id`"] +
                               [f"`{c}`" for c in ref_columns])
            db.execute(
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` "
                f"FOREIGN KEY ({local}) REFERENCES `{ref_table}` ({remote})")


def verify_g103_rw6_schema(db):
    """Startup gate for the v12 objects (same discipline as v6-v11),
    including the RW-5 meter series identity cross-check (M-34 tail):
    meter_readings.current_key must remain the (series, meter,
    revision) expression over billing_unit_key."""
    missing = []
    for table, columns, ref_table, _rc, _n in G103_RW6_FKS:
        if not _g103_fk_covers(db, table, columns, ref_table):
            missing.append(f"fk {table}({','.join(columns)})->{ref_table}")
    if not _g103_index_exists(db, "bank_statement_line_parses",
                              "uq_rw6_bslp_line_id"):
        missing.append("unique key bank_statement_line_parses."
                       "uq_rw6_bslp_line_id")
    row = db.execute(
        """SELECT GENERATION_EXPRESSION FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='meter_readings'
             AND COLUMN_NAME='current_key'""").fetchone()
    expr = (row["GENERATION_EXPRESSION"] or "") if row else ""
    if not all(token in expr for token in
               ("billing_unit_key", "meter_id", "revision")):
        missing.append("meter_readings.current_key series expression")
    if missing:
        raise RuntimeError(
            "G1-03 migration v12 blocked: missing schema objects: "
            + ", ".join(missing))
    return True


G103_RW13_COLUMNS = (
    "id", "tenant_id", "created_at", "updated_at", "created_by", "updated_by",
    "version", "account_id", "direction", "amount", "funds_date", "fact_ref",
    "evidence_file_id", "registered_by", "verified_by", "verified_at",
    "status", "consumed_instruction_id", "consumed_leg",
)


def add_g103_rw13_schema(db):
    db.execute(_create_table("manual_fact_sources",
                             TABLE_DEFINITIONS["manual_fact_sources"]))


def verify_g103_rw13_schema(db):
    table = "manual_fact_sources"
    row = db.execute(
        """SELECT 1 FROM information_schema.TABLES
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
        (table,)).fetchone()
    missing = [f"table {table}"] if row is None else [
        f"column {table}.{column}" for column in G103_RW13_COLUMNS
        if not _g102_column_exists(db, table, column)
    ]
    if missing:
        raise RuntimeError(
            "G1-03 migration v13 blocked: missing schema objects: "
            + ", ".join(missing))
    return True


def verify_g103_schema(db):
    """G1-03 own startup verification (additive to the v5 gate): every
    functional-layer table and every v6 column must be present, otherwise
    startup refuses instead of serving a half-migrated schema. Idempotent;
    reconciles nothing, verifies only."""
    missing = []
    for table in G103_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,),
        ).fetchone()
        if row is None:
            missing.append(f"table {table}")
    for table, column, _definition in G103_ADDED_COLUMNS:
        if not _g102_column_exists(db, table, column):
            missing.append(f"column {table}.{column}")
    if missing:
        raise RuntimeError(
            "G1-03 migration v6 blocked: missing schema objects: "
            + ", ".join(missing))
    return True


_G104_BASE_COLUMNS = (
    "id", "tenant_id", "created_at", "updated_at",
    "created_by", "updated_by", "version",
)

G104_TABLE_COLUMNS = {
    "doc_number_sequences": _G104_BASE_COLUMNS + (
        "fiscal_year", "last_seq",
    ),
    "document_types": _G104_BASE_COLUMNS + (
        "document_type", "legal_class", "default_template_id", "status",
    ),
    "document_templates": _G104_BASE_COLUMNS + (
        "document_type", "template_name", "description",
        "status", "default_version_id",
    ),
    "document_template_versions": _G104_BASE_COLUMNS + (
        "template_id", "version_no", "body_definition", "layout_file_id",
        "content_hash", "legal_source_refs", "planned_from", "planned_to",
        "actual_from", "actual_to", "status", "approved_by", "approved_at",
        "superseded_by_version_id", "activated_at",
    ),
    "statutory_baselines": _G104_BASE_COLUMNS + (
        "legal_class", "law_source_ref", "items", "effective_from",
        "status", "registered_by", "confirmed_by",
    ),
    "applicability_determinations": _G104_BASE_COLUMNS + (
        "contract_id", "duty_kind", "conclusion", "basis",
        "determined_by", "determined_at", "status",
    ),
    "legal_confirmation_records": _G104_BASE_COLUMNS + (
        "lq_id", "status", "owner", "basis_ref", "scope",
        "decided_by", "decided_at", "history",
    ),
    "document_instances": _G104_BASE_COLUMNS + (
        "doc_number", "document_type", "legal_class", "legal_applicability",
        "applicability_mode", "intake_kind", "template_version_id",
        "management_contract_id", "lease_id", "recipient_party_id",
        "subject_refs",
        "business_root_key", "revision_no", "supersedes_instance_id",
        "content_snapshot", "content_hash", "approval_hash",
        "package_manifest", "package_hash", "source_fact_type",
        "source_event_id", "file_id", "status", "issued_by", "issued_at",
        "second_confirmer_id", "second_confirmed_at",
        "void_reason", "voided_by", "voided_at",
    ),
    "document_deliveries": _G104_BASE_COLUMNS + (
        "instance_id", "attempt_no", "method", "destination_snapshot",
        "package_hash", "consent_id", "authorized_at", "method_type",
        "record_format", "qualification_check", "initiated_by",
        "initiated_at", "channel", "execution_idempotency_key",
        "historical_copy_ref", "legality_assessment", "status",
    ),
    "delivery_events": _G104_BASE_COLUMNS + (
        "delivery_id", "event_type", "corrects_event_id",
        "correction_effect", "occurred_at", "recorded_by",
        "evidence_file_id", "receipt_id", "note",
    ),
    "electronic_consents": _G104_BASE_COLUMNS + (
        "party_id", "scope_type", "scope_types", "method_types",
        "record_format", "presentation_snapshot", "acquisition_channel",
        "acquired_at", "consent_obtained_at", "system_activated_at",
        "acquired_by", "confirmer_evidence", "evidence_file_id", "status",
        "valid_from", "valid_to", "withdrawn_at", "withdrawal_channel",
        "withdrawal_evidence_file_id",
    ),
    "consent_grants": _G104_BASE_COLUMNS + (
        "consent_id", "document_type", "method_type", "grant_status",
        "grant_valid_from", "grant_valid_to", "end_reason",
        "superseded_by_grant_id",
    ),
    "provision_blocks": _G104_BASE_COLUMNS + (
        "party_id", "scope", "received_at", "recorded_at",
        "source_note", "status", "recorded_by",
    ),
    "portal_grants": _G104_BASE_COLUMNS + (
        "instance_id", "party_id", "granted_at", "revoked_at", "granted_by",
    ),
    "explanation_records": _G104_BASE_COLUMNS + (
        "instance_id", "delivery_id", "party_id", "explainer_user_id",
        "method", "method_conditions", "started_at", "ended_at", "outcome",
        "understanding_confirmed", "incomplete_reason", "continuation_of",
        "recorded_by",
    ),
    "explanation_exemptions": _G104_BASE_COLUMNS + (
        "party_id", "legal_basis", "qualification_evidence", "status",
        "end_kind", "confirmed_by", "confirmed_at", "valid_from", "valid_to",
        "end_reason", "registered_by",
    ),
    "conclusion_events": _G104_BASE_COLUMNS + (
        "contract_id", "event_kind", "fact_at", "fact_date", "fact_precision",
        "terms_version_id", "source", "source_ref",
        "equivalence_evidence", "recorded_by",
    ),
    "fiscal_years": _G104_BASE_COLUMNS + (
        "fiscal_year", "start_date", "end_date",
    ),
    "statutory_book_entries": _G104_BASE_COLUMNS + (
        "recorded_branch_id", "recorded_fiscal_year",
        "origin_branch_id", "origin_fiscal_year", "entry_kind",
        "management_contract_id", "owner_party_id", "statutory_items",
        "source_event_ref", "terms_version_id", "corrects_entry_id",
        "supplement_kind", "correction_reason", "correction_event_ref",
        "correction_seq", "original_fact_date", "recorded_by",
    ),
    "statutory_book_closures": _G104_BASE_COLUMNS + (
        "branch_id", "fiscal_year", "status", "prepared_by", "prepared_at",
        "closed_by", "closed_at", "closure_base_date", "original_set_hash",
        "export_file_id", "export_hash", "entry_count", "retention_until",
    ),
    "closure_gap_dispositions": _G104_BASE_COLUMNS + (
        "closure_id", "branch_id", "fiscal_year", "fact_ref", "gap_reason",
        "supplement_plan", "disposition_status", "supplement_entry_id",
        "final_disposition_basis", "disposed_by",
    ),
    "report_exemption_determinations": _G104_BASE_COLUMNS + (
        "contract_id", "determination", "basis_evidence", "determined_by",
        "determined_at", "applicable_period", "invalidated_at",
        "invalidation_reason",
    ),
    "complaint_actions": _G104_BASE_COLUMNS + (
        "complaint_id", "action_type", "occurred_at", "occurred_unknown",
        "actor", "summary", "evidence_ref", "corrects_action_id",
    ),
    "complaint_attribution_history": _G104_BASE_COLUMNS + (
        "complaint_id", "from_contract_id", "to_contract_id",
        "effective_at", "reason", "changed_by",
    ),
    "complaint_case_links": _G104_BASE_COLUMNS + (
        "case_id", "complaint_id", "management_contract_id",
    ),
    "external_document_receipts": _G104_BASE_COLUMNS + (
        "subject_type", "subject_id", "instance_id", "file_id",
        "returned_file_hash", "source_document_hash", "service_name",
        "external_namespace", "external_reference", "verification_level",
        "executive_confirmed_by", "executive_confirmed_at",
        "signed_at_external", "obtained_at", "status", "void_reason",
        "superseded_by_receipt_id", "registered_by",
    ),
}

G104_NEW_TABLES = tuple(G104_TABLE_COLUMNS)

G104_ADDED_COLUMNS = (
    ("company_settings", "management_license_authority",
     "management_license_authority VARCHAR(120) NULL"),
    ("company_settings", "management_license_number",
     "management_license_number VARCHAR(32) NULL"),
    ("company_settings", "management_license_date",
     "management_license_date DATE NULL"),
    ("complaints", "statutory_class",
     "statutory_class VARCHAR(24) NOT NULL DEFAULT 'UNCLASSIFIED'"),
    ("complaints", "classification_note",
     "classification_note TEXT NULL"),
    ("complaints", "reporter_attribute",
     "reporter_attribute VARCHAR(16) NULL"),
    ("complaints", "management_contract_id",
     "management_contract_id BIGINT NULL"),
    ("complaints", "occurred_at",
     "occurred_at DATETIME(6) NULL"),
    ("complaints", "occurred_unknown",
     "occurred_unknown TINYINT NOT NULL DEFAULT 0"),
    ("complaints", "classification_history",
     "classification_history JSON NULL"),
)


def add_g104_schema(db):
    """G1-04 migration v14: statutory document, statutory book, complaint
    extension tables, and additive columns on company_settings/complaints."""
    for table in G104_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    for table, column, definition in G104_ADDED_COLUMNS:
        _g102_add_column(db, table, column, definition)


def _g104_require_unique(db, table, columns):
    rows = db.execute(
        """SELECT INDEX_NAME, COLUMN_NAME, NON_UNIQUE, SEQ_IN_INDEX, SUB_PART
           FROM information_schema.STATISTICS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?
           ORDER BY INDEX_NAME, SEQ_IN_INDEX""",
        (table,),
    ).fetchall()
    indexes = {}
    for row in rows:
        if int(row["NON_UNIQUE"]) == 0:
            indexes.setdefault(row["INDEX_NAME"], []).append(
                (row["COLUMN_NAME"], row["SUB_PART"]))
    if [(column, None) for column in columns] not in indexes.values():
        raise RuntimeError(f"G1-04 schema verify: missing UNIQUE {table}{columns}")


def _g104_require_column_exact(db, table, column, expected_column_type, expected_nullable):
    row = _g102_column_type(db, table, column)
    if row is None:
        raise RuntimeError(f"G1-04 schema verify: missing column {table}.{column}")
    if (row["COLUMN_TYPE"].lower() != expected_column_type.lower()
            or row["IS_NULLABLE"] != expected_nullable):
        raise RuntimeError(
            f"G1-04 schema verify: {table}.{column} has type "
            f"{row['COLUMN_TYPE']} and IS_NULLABLE={row['IS_NULLABLE']}, "
            f"expected {expected_column_type} and IS_NULLABLE={expected_nullable}")


def _g104_require_engine(db, table):
    row = db.execute(
        """SELECT ENGINE FROM information_schema.TABLES
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
        (table,),
    ).fetchone()
    if row is None or row["ENGINE"] != "InnoDB":
        actual = row["ENGINE"] if row is not None else None
        raise RuntimeError(
            f"G1-04 schema verify: {table} engine is {actual}, expected InnoDB")


_G104_UNIQUE_KEYS = (
    ("doc_number_sequences", ("tenant_id", "fiscal_year")),
    ("document_types", ("tenant_id", "document_type")),
    ("document_template_versions", ("tenant_id", "template_id", "version_no")),
    ("statutory_baselines", ("tenant_id", "legal_class", "version")),
    ("legal_confirmation_records", ("tenant_id", "lq_id")),
    ("document_instances", ("tenant_id", "doc_number")),
    ("document_instances", ("tenant_id", "business_root_key", "revision_no")),
    ("document_deliveries", ("tenant_id", "execution_idempotency_key")),
    ("document_deliveries", ("tenant_id", "instance_id", "attempt_no")),
    ("fiscal_years", ("tenant_id", "fiscal_year")),
    ("statutory_book_entries", ("tenant_id", "source_event_ref", "entry_kind")),
    ("statutory_book_entries", ("tenant_id", "correction_event_ref")),
    ("statutory_book_entries", ("tenant_id", "corrects_entry_id", "correction_seq")),
    ("statutory_book_closures", ("tenant_id", "branch_id", "fiscal_year")),
    ("complaint_case_links", ("tenant_id", "complaint_id", "management_contract_id")),
    ("external_document_receipts",
     ("tenant_id", "external_namespace", "external_reference", "returned_file_hash")),
)

_G104_EXACT_COLUMNS = (
    ("document_template_versions", "content_hash", "char(64)", "NO"),
    ("document_template_versions", "body_definition", "json", "NO"),
    ("document_instances", "content_snapshot", "json", "NO"),
    ("document_instances", "content_hash", "char(64)", "NO"),
    ("document_instances", "issued_at", "datetime(6)", "YES"),
    ("document_deliveries", "package_hash", "char(64)", "NO"),
    ("document_deliveries", "initiated_at", "datetime(6)", "NO"),
    ("delivery_events", "occurred_at", "datetime(6)", "YES"),
    ("conclusion_events", "fact_at", "datetime(6)", "YES"),
    ("conclusion_events", "fact_date", "date", "YES"),
    ("statutory_baselines", "items", "json", "NO"),
    ("statutory_book_entries", "statutory_items", "json", "NO"),
    ("statutory_book_closures", "prepared_at", "datetime(6)", "NO"),
    ("statutory_book_closures", "original_set_hash", "char(64)", "YES"),
    ("external_document_receipts", "returned_file_hash", "char(64)", "NO"),
    ("document_template_versions", "legal_source_refs", "json", "NO"),
    ("document_instances", "approval_hash", "char(64)", "YES"),
    ("document_instances", "package_hash", "char(64)", "YES"),
    ("document_instances", "package_manifest", "json", "YES"),
    ("document_deliveries", "authorized_at", "datetime(6)", "YES"),
    ("document_deliveries", "destination_snapshot", "json", "NO"),
    ("statutory_book_closures", "export_hash", "char(64)", "YES"),
    ("statutory_book_closures", "closed_at", "datetime(6)", "YES"),
    ("external_document_receipts", "source_document_hash", "char(64)", "YES"),
)


def verify_g104_schema(db):
    """Startup gate for the G1-04 v14 objects (same discipline as v6-v13)."""
    missing = []
    for table in G104_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
            continue
        for column in G104_TABLE_COLUMNS[table]:
            if not _g102_column_exists(db, table, column):
                missing.append(f"column {table}.{column}")
    for table, column, _definition in G104_ADDED_COLUMNS:
        if not _g102_column_exists(db, table, column):
            missing.append(f"column {table}.{column}")
    if missing:
        raise RuntimeError(
            "G1-04 migration v14 blocked: missing schema objects: "
            + ", ".join(missing))
    for table in G104_NEW_TABLES:
        _g104_require_engine(db, table)
    for table, columns in _G104_UNIQUE_KEYS:
        _g104_require_unique(db, table, columns)
    for column_spec in _G104_EXACT_COLUMNS:
        _g104_require_column_exact(db, *column_spec)
    return True


G104_RW3_TABLE_COLUMNS = {
    "delivery_execution_receipts": _G104_BASE_COLUMNS + (
        "delivery_id", "package_hash", "method", "destination_party_id",
        "destination_hash", "result", "executed_at", "executor_id",
        "execution_reference",
    ),
    "manual_delivery_verifications": _G104_BASE_COLUMNS + (
        "delivery_id", "event_id", "package_hash", "method",
        "recipient_party_id", "evidence_file_id", "evidence_sha256",
        "occurred_at", "verified_by", "verified_at", "verification_result",
    ),
}

G104_RW3_NEW_TABLES = tuple(G104_RW3_TABLE_COLUMNS)

G104_RW3_ADDED_COLUMNS = (
    ("delivery_events", "receipt_id", "receipt_id BIGINT NULL"),
)


def add_g104_rw3_schema(db):
    """G1-04 RW-3 migration v15: trusted execution receipts and manual
    delivery verification records (spec supplement 20261207, items 1/4).
    Additive only; idempotent via CREATE IF NOT EXISTS / column guards."""
    for table in G104_RW3_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    for table, column, definition in G104_RW3_ADDED_COLUMNS:
        _g102_add_column(db, table, column, definition)


def verify_g104_rw3_schema(db):
    """Startup gate for the G1-04 RW-3 v15 objects."""
    missing = []
    for table in G104_RW3_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
            continue
        for column in G104_RW3_TABLE_COLUMNS[table]:
            if not _g102_column_exists(db, table, column):
                missing.append(f"column {table}.{column}")
    for table, column, _definition in G104_RW3_ADDED_COLUMNS:
        if not _g102_column_exists(db, table, column):
            missing.append(f"column {table}.{column}")
    if missing:
        raise RuntimeError(
            "G1-04 RW-3 migration v15 blocked: missing schema objects: "
            + ", ".join(missing))
    for table in G104_RW3_NEW_TABLES:
        _g104_require_engine(db, table)
    _g104_require_unique(db, "delivery_execution_receipts", ("tenant_id", "delivery_id"))
    for column_spec in (
        ("delivery_execution_receipts", "package_hash", "char(64)", "NO"),
        ("delivery_execution_receipts", "destination_hash", "char(64)", "NO"),
        ("delivery_execution_receipts", "executed_at", "datetime(6)", "NO"),
        ("manual_delivery_verifications", "evidence_sha256", "char(64)", "NO"),
        ("manual_delivery_verifications", "occurred_at", "datetime(6)", "YES"),
        ("manual_delivery_verifications", "package_hash", "char(64)", "NO"),
        ("manual_delivery_verifications", "verified_at", "datetime(6)", "NO"),
    ):
        _g104_require_column_exact(db, *column_spec)
    return True


G104_RW4_TABLE_COLUMNS = {
    "report_required_sets": _G104_BASE_COLUMNS + (
        "instance_id", "baseline_id", "baseline_version",
        "required_items", "derived_items", "basis", "set_hash",
    ),
}

G104_RW4_NEW_TABLES = tuple(G104_RW4_TABLE_COLUMNS)


def add_g104_rw4_schema(db):
    """G1-04 RW-4 migration v16: independent immutable persistence for
    the report required set (RW4-M03 scheme 2). Additive only;
    idempotent via CREATE IF NOT EXISTS."""
    for table in G104_RW4_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))


def verify_g104_rw4_schema(db):
    """Startup gate for the G1-04 RW-4 v16 objects."""
    missing = []
    for table in G104_RW4_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
            continue
        for column in G104_RW4_TABLE_COLUMNS[table]:
            if not _g102_column_exists(db, table, column):
                missing.append(f"column {table}.{column}")
    if missing:
        raise RuntimeError(
            "G1-04 RW-4 migration v16 blocked: missing schema objects: "
            + ", ".join(missing))
    for table in G104_RW4_NEW_TABLES:
        _g104_require_engine(db, table)
    _g104_require_unique(db, "report_required_sets", ("tenant_id", "instance_id"))
    _g104_require_column_exact(db, "report_required_sets", "set_hash", "char(64)", "NO")
    _g104_require_column_exact(db, "report_required_sets", "required_items", "json", "NO")
    _g104_require_column_exact(db, "report_required_sets", "derived_items", "json", "NO")
    _g104_require_column_exact(db, "report_required_sets", "basis", "json", "NO")
    return True


def add_g104_rw6_schema(db):
    """G1-04 RW-6 migration v17: enforce conclusion identity for NULL terms."""
    if not _g102_column_exists(db, "conclusion_events", "terms_version_key"):
        db.execute(
            """ALTER TABLE conclusion_events ADD COLUMN terms_version_key BIGINT
               GENERATED ALWAYS AS (COALESCE(terms_version_id, -1)) STORED"""
        )
    if not _g102_index_exists(db, "conclusion_events", "uq_conclusion_events_identity"):
        db.execute(
            """ALTER TABLE conclusion_events ADD UNIQUE KEY uq_conclusion_events_identity
               (tenant_id, contract_id, event_kind, fact_at, terms_version_key)"""
        )


def verify_g104_rw6_schema(db):
    """Startup gate for the G1-04 RW-6 v17 conclusion identity."""
    prefix = "G1-04 RW-6 migration v17 blocked: "
    row = db.execute(
        """SELECT COLUMN_TYPE, GENERATION_EXPRESSION, EXTRA FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND COLUMN_NAME=?""",
        ("conclusion_events", "terms_version_key"),
    ).fetchone()
    if row is None:
        raise RuntimeError(prefix + "missing column conclusion_events.terms_version_key")
    expression = re.sub(r"`|\s+", "", row["GENERATION_EXPRESSION"] or "").lower()
    expression = expression.replace("-(1)", "-1")
    if (expression != "coalesce(terms_version_id,-1)"
            or row["COLUMN_TYPE"].lower() != "bigint"
            or "STORED GENERATED" not in row["EXTRA"]):
        raise RuntimeError(prefix + "unexpected generation for conclusion_events.terms_version_key")
    try:
        _g104_require_unique(
            db, "conclusion_events",
            ("tenant_id", "contract_id", "event_kind", "fact_at", "terms_version_key"),
        )
        _g104_require_engine(db, "conclusion_events")
    except RuntimeError as error:
        raise RuntimeError(prefix + str(error)) from error
    return True


G104_RW6_M13_TABLE_COLUMNS = {
    "manual_verification_corrections": _G104_BASE_COLUMNS + (
        "delivery_id", "event_id", "original_verification_id", "correction_effect",
        "reason", "evidence_file_id", "evidence_sha256", "corrected_by", "corrected_at",
    ),
    "manual_verification_correction_tasks": _G104_BASE_COLUMNS + (
        "correction_id", "delivery_id", "event_id", "instance_id",
        "task_kind", "status", "detail",
    ),
}

G104_RW6_M13_NEW_TABLES = tuple(G104_RW6_M13_TABLE_COLUMNS)


def add_g104_rw6_m13_schema(db):
    """G1-04 RW-6 M13 migration v18: append-only verification corrections."""
    for table in G104_RW6_M13_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))


def verify_g104_rw6_m13_schema(db):
    """Startup gate for the G1-04 RW-6 M13 v18 objects."""
    prefix = "G1-04 RW-6 M13 migration v18 blocked: "
    missing = []
    for table in G104_RW6_M13_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
            continue
        for column in G104_RW6_M13_TABLE_COLUMNS[table]:
            if not _g102_column_exists(db, table, column):
                missing.append(f"column {table}.{column}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: " + ", ".join(missing))
    try:
        for table in G104_RW6_M13_NEW_TABLES:
            _g104_require_engine(db, table)
        _g104_require_unique(
            db, "manual_verification_corrections", ("tenant_id", "original_verification_id"),
        )
        _g104_require_unique(
            db, "manual_verification_correction_tasks", ("tenant_id", "correction_id"),
        )
        _g104_require_column_exact(
            db, "manual_verification_corrections", "evidence_sha256", "char(64)", "NO",
        )
        _g104_require_column_exact(
            db, "manual_verification_corrections", "corrected_at", "datetime(6)", "NO",
        )
    except RuntimeError as error:
        raise RuntimeError(prefix + str(error)) from error
    return True


G104_RW6_M20_TABLE_COLUMNS = {
    "legal_confirmation_versions": _G104_BASE_COLUMNS + (
        "lq_record_id", "lq_id", "version_no", "status", "owner", "basis_ref", "scope",
        "decided_by", "decided_at", "effective_from", "effective_to", "applicability",
    ),
    "legal_confirmation_corrections": _G104_BASE_COLUMNS + (
        "lq_id", "correction_kind", "reason", "evidence_file_id", "evidence_sha256",
        "corrected_by", "corrected_at", "affected_from", "affected_to",
    ),
    "legal_confirmation_correction_tasks": _G104_BASE_COLUMNS + (
        "correction_id", "lq_id", "explanation_record_id", "instance_id", "task_kind",
        "status", "detail",
    ),
    "legal_confirmation_historical_reviews": _G104_BASE_COLUMNS + (
        "lq_id", "explanation_record_id", "instance_id", "decision", "reason",
        "evidence_file_id", "evidence_sha256", "reviewed_by", "reviewed_at",
    ),
}

G104_RW6_M20_NEW_TABLES = tuple(G104_RW6_M20_TABLE_COLUMNS)


def add_g104_rw6_m20_schema(db):
    """G1-04 RW-6 M20 migration v19: preserve stock decisions without effective dates."""
    for table in G104_RW6_M20_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    db.execute("""
        INSERT INTO legal_confirmation_versions (
            tenant_id, lq_record_id, lq_id, version_no, status, owner, basis_ref, scope,
            decided_by, decided_at, effective_from, effective_to, applicability
        )
        SELECT r.tenant_id, r.id, r.lq_id, 1, r.status, r.owner, r.basis_ref, r.scope,
               r.decided_by, COALESCE(r.decided_at, r.created_at), NULL, NULL,
               'HISTORICAL_UNCONFIRMED'
        FROM legal_confirmation_records r
        WHERE NOT EXISTS (
            SELECT 1 FROM legal_confirmation_versions v
            WHERE v.tenant_id=r.tenant_id AND v.lq_id=r.lq_id
        )
    """)


def verify_g104_rw6_m20_schema(db):
    """Startup gate for the G1-04 RW-6 M20 v19 objects."""
    prefix = "G1-04 RW-6 M20 migration v19 blocked: "
    missing = []
    for table in G104_RW6_M20_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
            continue
        for column in G104_RW6_M20_TABLE_COLUMNS[table]:
            if not _g102_column_exists(db, table, column):
                missing.append(f"column {table}.{column}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: " + ", ".join(missing))
    try:
        for table in G104_RW6_M20_NEW_TABLES:
            _g104_require_engine(db, table)
        _g104_require_unique(
            db, "legal_confirmation_versions", ("tenant_id", "lq_id", "version_no"),
        )
        _g104_require_unique(
            db, "legal_confirmation_correction_tasks",
            ("tenant_id", "correction_id", "explanation_record_id"),
        )
        _g104_require_unique(
            db, "legal_confirmation_historical_reviews", ("tenant_id", "explanation_record_id"),
        )
        for table, time_column in (
            ("legal_confirmation_corrections", "corrected_at"),
            ("legal_confirmation_historical_reviews", "reviewed_at"),
        ):
            _g104_require_column_exact(db, table, "evidence_sha256", "char(64)", "NO")
            _g104_require_column_exact(db, table, time_column, "datetime(6)", "NO")
        _g104_require_column_exact(
            db, "legal_confirmation_versions", "effective_from", "datetime(6)", "YES",
        )
    except RuntimeError as error:
        raise RuntimeError(prefix + str(error)) from error
    return True


def reconcile_g104_stage2a_schema(db):
    # Idempotent additive columns on existing entities, also needed on upgraded databases.
    for table, column, definition, sql_type in (
        ("electronic_consents", "supersedes_consent_id", "BIGINT NULL", "bigint"),
        ("stored_files", "g104_generation_fact", "JSON NULL", "json"),
    ):
        _g102_add_column(db, table, column, f"{column} {definition}")
        _g104_require_column_exact(db, table, column, sql_type, "YES")
    db.execute(
        """UPDATE statutory_baselines SET status='PENDING'
           WHERE tenant_id=? AND status='ACTIVE'
             AND (confirmed_by IS NULL OR confirmed_by=registered_by)""",
        (TENANT_ID,),
    )


def reconcile_g104_stage2b_schema(db):
    _g102_add_column(db, "explanation_exemptions", "entrustor_category",
                     "entrustor_category INT NULL")
    _g104_require_column_exact(db, "explanation_exemptions", "entrustor_category",
                               "int", "YES")


def reconcile_g104_stage2c_schema(db):
    # Store DATE facts independently of precise timestamps. Legacy exact
    # timestamps and legacy request history are left as recorded.
    for table in ("delivery_events", "manual_delivery_verifications"):
        column = _g102_column_type(db, table, "occurred_at")
        if column is not None and column["IS_NULLABLE"] == "NO":
            _g104_require_column_exact(db, table, "occurred_at", "datetime(6)", "NO")
            db.execute(f"ALTER TABLE {table} MODIFY COLUMN occurred_at DATETIME(6) NULL")

    for table, column, sql_type in (
        ("delivery_events", "occurred_on", "date"),
        ("manual_delivery_verifications", "occurred_on", "date"),
        ("explanation_records", "ended_on", "date"),
        ("explanation_records", "materials_content_hash", "char(64)"),
        ("explanation_records", "materials_evidence_file_id", "bigint"),
        ("explanation_records", "materials_package_hash", "char(64)"),
        ("provision_blocks", "ended_at", "datetime(6)"),
        ("consent_grants", "withdrawal_request_hash", "char(64)"),
        ("document_deliveries", "request_hash", "char(64)"),
        ("document_deliveries", "manual_occurred_at", "datetime(6)"),
        ("document_deliveries", "manual_occurred_on", "date"),
    ):
        _g102_add_column(db, table, column, f"{column} {sql_type} NULL")
        _g104_require_column_exact(db, table, column, sql_type, "YES")


G105_B1_NEW_TABLES = (
    "lifecycle_events", "confirmation_history", "event_evidence_links",
    "conclusion_links", "conclusion_current_mappings", "block_registry",
    "dependency_object_guards", "fund_account_holds", "post_event_tasks",
    "reconciliation_records",
)

G105_B1_TABLE_COLUMNS = {
    "lifecycle_events": (
        "subject_type", "subject_id", "event_kind", "fact_at", "fact_date",
        "fact_precision", "source", "source_ref", "request_key",
        "external_fact_key", "agreement_at", "agreement_date",
        "agreement_precision", "agreeing_parties", "agreement_evidence_ref",
        "final_content_hash", "terms_version_id", "equivalence_evidence",
        "payload", "evidence_file_id", "supersedes_event_id",
        "root_event_id", "confirmation_status", "confirmed_by",
        "confirmed_at", "confirmation_evidence_ref", "recorded_by",
        "recorded_actor_type", "initiated_by", "duplicate_of_event_id",
    ),
    "confirmation_history": (
        "event_id", "from_status", "to_status", "actor_id", "actor_type",
        "evidence_ref", "reason",
    ),
    "event_evidence_links": (
        "event_id", "evidence_kind", "evidence_ref", "evidence_file_id",
        "linked_by", "linked_actor_type",
    ),
    "conclusion_links": (
        "link_id", "link_seq", "lifecycle_event_id", "conclusion_event_id",
        "link_status", "link_detail", "resolved_at",
    ),
    "conclusion_current_mappings": (
        "lifecycle_root_id", "source_lifecycle_event_id",
        "conclusion_event_id", "current_link_id",
    ),
    "block_registry": (
        "block_id", "target_type", "target_id", "block_reason",
        "period_scope", "is_blocked", "basis_ref", "set_by", "set_at",
        "set_reason", "released_by", "released_at", "release_reason_code",
        "release_reason",
    ),
    "dependency_object_guards": ("guard_id", "target_type", "target_id"),
    "fund_account_holds": (
        "account_id", "fund_category", "amount", "status", "hold_key",
        "basis_ref",
    ),
    "post_event_tasks": (
        "source_event_id", "task_kind", "status", "attempt_count",
        "last_error", "resolved_at",
    ),
    "reconciliation_records": (
        "recon_key", "subject_ref", "fact_ref", "duty_kind", "status",
        "detail", "first_detected_at", "last_checked_at",
        "responsible_user_id", "resolved_at", "resolution",
    ),
}


def _g105_check_exists(db, table, constraint):
    return db.execute(
        """SELECT 1 FROM information_schema.TABLE_CONSTRAINTS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND CONSTRAINT_NAME=?""",
        (table, constraint)).fetchone() is not None


def add_g105_b1_schema(db):
    """G1-05 B1 migration v20: public foundation tables + PATCH-04-09
    conclusion_events three-column precision form + fund_accounts
    balance column (the existing G1-02 fund_accounts master is reused;
    its balance lives on the account row and changes only inside fund
    operation transactions at the PATCH-03-09 lock position)."""
    for table in G105_B1_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    _g102_add_column(db, "fund_accounts", "balance_amount",
                     "balance_amount BIGINT NOT NULL DEFAULT 0")
    # PATCH-04-09: fact_date column, backfill, strict mutual exclusion.
    _g102_add_column(db, "conclusion_events", "fact_date", "fact_date DATE NULL")
    # Existing DATE-precision rows stored the day in fact_at (midnight);
    # move the day into fact_date and clear fact_at (never promote a
    # DATE fact to a midnight DATETIME in the other direction either).
    db.execute(
        """UPDATE conclusion_events
           SET fact_date = DATE(fact_at), fact_at = NULL
           WHERE fact_precision = 'DATE' AND fact_at IS NOT NULL""")
    column = _g102_column_type(db, "conclusion_events", "fact_at")
    if column is not None and column["IS_NULLABLE"] == "NO":
        db.execute(
            "ALTER TABLE conclusion_events MODIFY COLUMN fact_at DATETIME(6) NULL")
    for row in db.execute(
            """SELECT tc.CONSTRAINT_NAME AS name
               FROM information_schema.TABLE_CONSTRAINTS tc
               JOIN information_schema.CHECK_CONSTRAINTS cc
                 ON cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA
                AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
               WHERE tc.CONSTRAINT_SCHEMA = DATABASE()
                 AND tc.TABLE_NAME = 'conclusion_events'
                 AND tc.CONSTRAINT_TYPE = 'CHECK'
                 AND INSTR(cc.CHECK_CLAUSE, 'fact_precision') > 0
                 AND tc.CONSTRAINT_NAME <>
                     'ck_conclusion_events_fact_precision'""").fetchall():
        db.execute(
            f"ALTER TABLE conclusion_events DROP CHECK `{row['name']}`")
    if not _g105_check_exists(db, "conclusion_events",
                               "ck_conclusion_events_fact_precision"):
        db.execute(
            """ALTER TABLE conclusion_events
               ADD CONSTRAINT ck_conclusion_events_fact_precision
               CHECK ((fact_precision = 'DATETIME' AND fact_at IS NOT NULL AND fact_date IS NULL)
                   OR (fact_precision = 'DATE' AND fact_date IS NOT NULL AND fact_at IS NULL)
                   OR (fact_precision = 'UNKNOWN' AND fact_at IS NULL AND fact_date IS NULL))""")


def verify_g105_b1_schema(db):
    """Startup gate for the G1-05 B1 v20 objects."""
    prefix = "G1-05 B1 migration v20 blocked: "
    missing = []
    for table in G105_B1_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
            continue
        for column in G105_B1_TABLE_COLUMNS[table]:
            if not _g102_column_exists(db, table, column):
                missing.append(f"column {table}.{column}")
    if not _g102_column_exists(db, "fund_accounts", "balance_amount"):
        missing.append("column fund_accounts.balance_amount")
    if not _g102_column_exists(db, "conclusion_events", "fact_date"):
        missing.append("column conclusion_events.fact_date")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: " + ", ".join(missing))
    _g104_require_column_exact(db, "conclusion_events", "fact_at",
                               "datetime(6)", "YES")
    _g104_require_column_exact(db, "conclusion_events", "fact_date",
                               "date", "YES")
    _g104_require_column_exact(db, "fund_accounts", "balance_amount",
                               "bigint", "NO")
    if not _g105_check_exists(db, "conclusion_events",
                              "ck_conclusion_events_fact_precision"):
        raise RuntimeError(prefix + "missing CHECK ck_conclusion_events_fact_precision")
    if not _g105_check_exists(db, "lifecycle_events",
                              "ck_lifecycle_events_fact_precision"):
        # Fresh tables carry the CHECK from TABLE_DEFINITIONS under the
        # auto-generated name; accept any CHECK constraint on the table.
        checks = db.execute(
            """SELECT COUNT(*) AS n FROM information_schema.TABLE_CONSTRAINTS
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='lifecycle_events'
                 AND CONSTRAINT_TYPE='CHECK'""").fetchone()
        if not checks or int(checks["n"]) < 1:
            raise RuntimeError(prefix + "lifecycle_events precision CHECK missing")
    for table, cols in (
        ("block_registry", ("tenant_id", "target_type", "target_id")),
        ("dependency_object_guards", ("tenant_id", "target_type", "target_id")),
        ("conclusion_current_mappings", ("tenant_id", "lifecycle_root_id")),
        ("conclusion_current_mappings", ("tenant_id", "conclusion_event_id")),
        ("lifecycle_events", ("tenant_id", "request_key")),
        ("conclusion_links", ("tenant_id", "link_id", "link_seq")),
        ("post_event_tasks", ("tenant_id", "source_event_id", "task_kind")),
        ("reconciliation_records", ("tenant_id", "recon_key")),
        ("fund_account_holds", ("tenant_id", "hold_key")),
    ):
        _g104_require_unique(db, table, cols)
    return True


G105_B2_NEW_TABLES = (
    "succession_mappings", "amendment_proposals", "renewal_cases",
    "notice_generations", "owner_nonperiodic_receivables",
    "execution_blocks", "reversal_records",
)

# Exact column specs (name, COLUMN_TYPE, IS_NULLABLE) for the v21 verify
# gate: the B1 verify blind spot (existence only) is not repeated here
# (acceptance 9.5-2 / T-2 lesson).
G105_B2_COLUMN_SPECS = (
    ("succession_mappings", "mapping_id", "bigint", "NO"),
    ("succession_mappings", "contract_id", "bigint", "NO"),
    ("succession_mappings", "predecessor_party_id", "bigint", "NO"),
    ("succession_mappings", "successor_party_id", "bigint", "YES"),
    ("succession_mappings", "effective_from", "date", "YES"),
    ("succession_mappings", "effective_precision", "varchar(8)", "YES"),
    ("succession_mappings", "rights_scope", "json", "YES"),
    ("succession_mappings", "basis_ref", "varchar(191)", "YES"),
    ("succession_mappings", "status", "varchar(24)", "NO"),
    ("succession_mappings", "confirmed_by", "int", "YES"),
    ("succession_mappings", "confirmed_at", "datetime(6)", "YES"),
    ("succession_mappings", "new_destination_id", "bigint", "YES"),
    ("amendment_proposals", "proposal_id", "bigint", "NO"),
    ("amendment_proposals", "contract_id", "bigint", "NO"),
    ("amendment_proposals", "change_type", "varchar(32)", "NO"),
    ("amendment_proposals", "before_snapshot", "json", "NO"),
    ("amendment_proposals", "after_snapshot", "json", "NO"),
    ("amendment_proposals", "reason", "text", "NO"),
    ("amendment_proposals", "planned_effective_date", "date", "NO"),
    ("amendment_proposals", "proposal_status", "varchar(24)", "NO"),
    ("amendment_proposals", "reviewed_by", "int", "YES"),
    ("amendment_proposals", "reviewed_at", "datetime(6)", "YES"),
    ("amendment_proposals", "amendment_id", "bigint", "YES"),
    ("amendment_proposals", "agreement_event_id", "bigint", "YES"),
    ("renewal_cases", "case_id", "bigint", "NO"),
    ("renewal_cases", "subject_type", "varchar(24)", "NO"),
    ("renewal_cases", "subject_id", "bigint", "NO"),
    ("renewal_cases", "contract_id", "bigint", "NO"),
    ("renewal_cases", "term_identity", "varchar(191)", "NO"),
    ("renewal_cases", "term_start", "date", "NO"),
    ("renewal_cases", "term_end", "date", "NO"),
    ("renewal_cases", "case_status", "varchar(24)", "NO"),
    ("renewal_cases", "superseded_by_case_id", "bigint", "YES"),
    ("renewal_cases", "escalated", "tinyint(1)", "NO"),
    ("notice_generations", "case_id", "bigint", "NO"),
    ("notice_generations", "generation_seq", "int", "NO"),
    ("notice_generations", "generation_kind", "varchar(24)", "NO"),
    ("notice_generations", "instance_ref", "varchar(120)", "YES"),
    ("notice_generations", "delivery_status", "varchar(24)", "YES"),
    ("notice_generations", "business_root_key", "varchar(191)", "NO"),
    ("owner_nonperiodic_receivables", "contract_id", "bigint", "NO"),
    ("owner_nonperiodic_receivables", "receivable_kind", "varchar(32)", "NO"),
    ("owner_nonperiodic_receivables", "basis_terms_version_id", "bigint", "NO"),
    ("owner_nonperiodic_receivables", "basis_clause_ref", "varchar(120)", "NO"),
    ("owner_nonperiodic_receivables", "amount", "bigint", "NO"),
    ("owner_nonperiodic_receivables", "amount_derivation", "json", "NO"),
    ("owner_nonperiodic_receivables", "debtor_party_id", "bigint", "NO"),
    ("owner_nonperiodic_receivables", "creditor", "varchar(16)", "NO"),
    ("owner_nonperiodic_receivables", "due_date", "date", "YES"),
    ("owner_nonperiodic_receivables", "source_event_id", "bigint", "NO"),
    ("owner_nonperiodic_receivables", "idempotency_key", "varchar(120)", "NO"),
    ("owner_nonperiodic_receivables", "status", "varchar(20)", "NO"),
    ("owner_nonperiodic_receivables", "recovered_amount", "bigint", "NO"),
    ("owner_nonperiodic_receivables", "settlement_ref", "bigint", "YES"),
    ("owner_nonperiodic_receivables", "basis_ref", "varchar(191)", "YES"),
    ("execution_blocks", "block_id", "bigint", "NO"),
    ("execution_blocks", "obligation_id", "bigint", "NO"),
    ("execution_blocks", "reason", "varchar(40)", "NO"),
    ("execution_blocks", "status", "varchar(16)", "NO"),
    ("execution_blocks", "basis_ref", "varchar(191)", "YES"),
    ("execution_blocks", "set_by", "int", "YES"),
    ("execution_blocks", "set_at", "datetime(6)", "YES"),
    ("execution_blocks", "released_by", "int", "YES"),
    ("execution_blocks", "released_at", "datetime(6)", "YES"),
    ("execution_blocks", "release_reason", "text", "YES"),
    ("execution_blocks", "successor_obligation_id", "bigint", "YES"),
    ("reversal_records", "reversal_id", "bigint", "NO"),
    ("reversal_records", "reversal_of", "bigint", "NO"),
    ("reversal_records", "reversal_kind", "varchar(40)", "NO"),
    ("reversal_records", "amount", "bigint", "NO"),
    ("reversal_records", "receivable_id", "bigint", "YES"),
    ("reversal_records", "idempotency_key", "varchar(160)", "NO"),
    ("reversal_records", "bank_evidence_ref", "varchar(191)", "YES"),
    ("reversal_records", "basis_ref", "varchar(191)", "YES"),
)

G105_AGREEMENT_CHECK = (
    "(agreement_precision IS NULL AND agreement_at IS NULL "
    "AND agreement_date IS NULL) "
    "OR (agreement_precision = 'DATETIME' AND agreement_at IS NOT NULL "
    "AND agreement_date IS NULL) "
    "OR (agreement_precision = 'DATE' AND agreement_date IS NOT NULL "
    "AND agreement_at IS NULL) "
    "OR (agreement_precision = 'UNKNOWN' AND agreement_at IS NULL "
    "AND agreement_date IS NULL)")


def _g105_agreement_violation_count(db):
    return int(db.execute(
        """SELECT COUNT(*) AS n FROM lifecycle_events
           WHERE NOT (""" + G105_AGREEMENT_CHECK + ")").fetchone()["n"])


def g105_version_blocked(db, version_id):
    """G1-05 spec 3.4 layer-1 consumption check: a terms version under
    VERSION_UNDER_REVIEW (block_registry) must not be consumed by the
    02 calculation or 03 settlement/remittance derivation entries.
    Returns the blocking guard row, or None."""
    return db.execute(
        """SELECT * FROM block_registry WHERE tenant_id=?
           AND target_type='VERSION' AND target_id=? AND is_blocked=1""",
        (TENANT_ID, version_id)).fetchone()


def g105_active_execution_blocks(db, obligation_id):
    """G1-05 PATCH-03-02 (M-2 wiring): every ACTIVE execution_blocks
    row for one remittance obligation, in id order (possibly empty).
    Consumed by the g103 remittance entrances -- batch draft
    (INSTRUCT), file generation / first file delivery / submit
    registration (EXECUTE) and resend (RESUBMIT) refuse while any row
    is ACTIVE; result registration (RESULT_PROCESS) only discloses
    them, because an already-occurred bank result is recorded as a
    fact and is never blocked (PATCH-03-08)."""
    return db.execute(
        """SELECT * FROM execution_blocks WHERE tenant_id=?
           AND obligation_id=? AND status='ACTIVE' ORDER BY id""",
        (TENANT_ID, obligation_id)).fetchall()

def g105_lock_block_guard(db, target_type, target_id):
    """PATCH-02-06 / 03-08 / 04-04 shared serialisation point, usable
    from every domain module: ensure the permanent block_registry guard
    row exists, then lock it (SELECT FOR UPDATE) inside the caller's
    submitting transaction and return it. Guard rows are never
    deleted; absence of a block is is_blocked=0 on the locked row."""
    row = db.execute(
        """SELECT * FROM block_registry WHERE tenant_id=?
           AND target_type=? AND target_id=?""",
        (TENANT_ID, target_type, target_id)).fetchone()
    if row is None:
        db.execute(
            """INSERT INTO block_registry
               (tenant_id, block_id, target_type, target_id, is_blocked,
                created_by, updated_by)
               VALUES (?, 0, ?, ?, 0, NULL, NULL)""",
            (TENANT_ID, target_type, target_id))
        row_id = db.execute(
            "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]
        db.execute(
            "UPDATE block_registry SET block_id=? "
            "WHERE tenant_id=? AND id=?", (row_id, TENANT_ID, row_id))
    return db.execute(
        """SELECT * FROM block_registry WHERE tenant_id=?
           AND target_type=? AND target_id=? FOR UPDATE""",
        (TENANT_ID, target_type, target_id)).fetchone()


def g105_blocked_targets(db, targets):
    """Lock every guard row for ``targets`` ((target_type, target_id)
    pairs, de-duplicated and sorted for a fixed lock order) and return
    the list of currently blocked guard rows. Callers at a submission
    point refuse while the list is non-empty; callers registering an
    already-occurred result never call this (PATCH-03-08)."""
    blocked = []
    for target_type, target_id in sorted(set(targets)):
        guard = g105_lock_block_guard(db, target_type, int(target_id))
        if guard["is_blocked"]:
            blocked.append(guard)
    return blocked


def add_g105_b2_schema(db):
    """G1-05 B2 migration v21: seven lifecycle tables (spec 18.4),
    T-3 agreement-triple named CHECK on lifecycle_events (pre-checked:
    any pre-existing violating row blocks the migration loudly, the
    count is the evidence), PATCH-03-02 SUCCESSION_REPLACED added to
    the remittance_obligations status domain (existing rows keep their
    meaning), and the successor-obligation predecessor link."""
    for table in G105_B2_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    _g102_add_column(db, "remittance_obligations",
                     "predecessor_obligation_id",
                     "predecessor_obligation_id BIGINT NULL")
    # SUCCESSION_REPLACED is 18 characters; the status column was
    # VARCHAR(16) and would truncate/reject the new terminal status.
    _ro_status = db.execute(
        """SELECT COLUMN_TYPE FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE()
             AND TABLE_NAME='remittance_obligations'
             AND COLUMN_NAME='status'""").fetchone()
    if _ro_status is not None and _ro_status["COLUMN_TYPE"] == "varchar(16)":
        db.execute(
            "ALTER TABLE remittance_obligations MODIFY COLUMN "
            "status VARCHAR(24) NOT NULL DEFAULT 'OPEN'")
    if not _g102_index_exists(db, "remittance_obligations",
                              "uq_ro_predecessor"):
        db.execute(
            "ALTER TABLE remittance_obligations ADD UNIQUE KEY "
            "uq_ro_predecessor (tenant_id, predecessor_obligation_id)")
    # T-3: evidence first -- count agreement-triple violations BEFORE
    # adding the CHECK; a non-zero count blocks the migration.
    violations = _g105_agreement_violation_count(db)
    if violations:
        raise RuntimeError(
            "G1-05 B2 migration v21 blocked: lifecycle_events has "
            f"{violations} row(s) violating the agreement precision "
            "mutual-exclusion rule; the named CHECK "
            "ck_lifecycle_events_agreement_precision is not added")
    if not _g105_check_exists(db, "lifecycle_events",
                              "ck_lifecycle_events_agreement_precision"):
        db.execute(
            "ALTER TABLE lifecycle_events ADD CONSTRAINT "
            "ck_lifecycle_events_agreement_precision CHECK ("
            + G105_AGREEMENT_CHECK + ")")
    # PATCH-03-02: widen the obligation status domain in place (same
    # constraint name; the G102 register entry carries the same clause).
    row = db.execute(
        """SELECT cc.CHECK_CLAUSE AS clause_text
           FROM information_schema.CHECK_CONSTRAINTS cc
           JOIN information_schema.TABLE_CONSTRAINTS tc
             ON tc.CONSTRAINT_SCHEMA = cc.CONSTRAINT_SCHEMA
            AND tc.CONSTRAINT_NAME = cc.CONSTRAINT_NAME
           WHERE cc.CONSTRAINT_SCHEMA = DATABASE()
             AND tc.TABLE_NAME = 'remittance_obligations'
             AND tc.CONSTRAINT_NAME = 'ck_g102_ro_status'""").fetchone()
    if row is not None and "SUCCESSION_REPLACED" not in (
            row["clause_text"] or ""):
        db.execute(
            "ALTER TABLE remittance_obligations "
            "DROP CHECK ck_g102_ro_status")
        db.execute(
            "ALTER TABLE remittance_obligations ADD CONSTRAINT "
            "ck_g102_ro_status CHECK (status IN ('OPEN','INSTRUCTED',"
            "'CONFIRMED','FAILED','UNKNOWN','CANCELLED',"
            "'SUCCESSION_REPLACED'))")
    elif row is None:
        db.execute(
            "ALTER TABLE remittance_obligations ADD CONSTRAINT "
            "ck_g102_ro_status CHECK (status IN ('OPEN','INSTRUCTED',"
            "'CONFIRMED','FAILED','UNKNOWN','CANCELLED',"
            "'SUCCESSION_REPLACED'))")


def verify_g105_b2_schema(db):
    """Startup gate for the G1-05 B2 v21 objects (type/nullability and
    UNIQUE level, per acceptance 9.5-2)."""
    prefix = "G1-05 B2 migration v21 blocked: "
    missing = []
    for table in G105_B2_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G105_B2_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type, nullable)
    _g104_require_column_exact(db, "remittance_obligations", "status",
                               "varchar(24)", "NO")
    if not _g102_column_exists(db, "remittance_obligations",
                                "predecessor_obligation_id"):
        raise RuntimeError(prefix + "missing column "
                           "remittance_obligations.predecessor_obligation_id")
    _g102_require_unique_index(db, "remittance_obligations",
                               "uq_ro_predecessor",
                               ("tenant_id", "predecessor_obligation_id"))
    for table, cols in (
        ("succession_mappings", ("tenant_id", "mapping_id")),
        ("succession_mappings",
         ("tenant_id", "contract_id", "predecessor_party_id", "effective_from")),
        ("amendment_proposals", ("tenant_id", "proposal_id")),
        ("renewal_cases", ("tenant_id", "case_id")),
        ("renewal_cases", ("tenant_id", "subject_type", "term_identity")),
        ("notice_generations", ("tenant_id", "case_id", "generation_seq")),
        ("notice_generations", ("tenant_id", "business_root_key")),
        ("owner_nonperiodic_receivables", ("tenant_id", "idempotency_key")),
        ("execution_blocks", ("tenant_id", "block_id")),
        ("reversal_records", ("tenant_id", "reversal_id")),
        ("reversal_records", ("tenant_id", "idempotency_key")),
    ):
        _g104_require_unique(db, table, cols)
    if not _g105_check_exists(db, "lifecycle_events",
                              "ck_lifecycle_events_agreement_precision"):
        raise RuntimeError(
            prefix + "missing CHECK ck_lifecycle_events_agreement_precision")
    if _g105_agreement_violation_count(db):
        raise RuntimeError(
            prefix + "lifecycle_events agreement-triple violations exist")
    row = db.execute(
        """SELECT cc.CHECK_CLAUSE AS clause_text
           FROM information_schema.CHECK_CONSTRAINTS cc
           JOIN information_schema.TABLE_CONSTRAINTS tc
             ON tc.CONSTRAINT_SCHEMA = cc.CONSTRAINT_SCHEMA
            AND tc.CONSTRAINT_NAME = cc.CONSTRAINT_NAME
           WHERE cc.CONSTRAINT_SCHEMA = DATABASE()
             AND tc.TABLE_NAME = 'remittance_obligations'
             AND tc.CONSTRAINT_NAME = 'ck_g102_ro_status'""").fetchone()
    if row is None or "SUCCESSION_REPLACED" not in (row["clause_text"] or ""):
        raise RuntimeError(
            prefix + "remittance_obligations status CHECK does not "
            "include SUCCESSION_REPLACED (PATCH-03-02)")
    return True


G105_B3_NEW_TABLES = (
    "termination_cases", "termination_case_items",
    "termination_candidates", "legal_determinations",
    "responsibility_transfers", "identity_correction_records",
    "owner_refund_executions",
)

# Exact column specs (name, COLUMN_TYPE, IS_NULLABLE) for the v22
# verify gate -- business-key UNIQUEs and named CHECKs are verified
# too (T-2 lesson: the B1 existence-only blind spot is not repeated).
G105_B3_COLUMN_SPECS = (
    ("termination_cases", "case_id", "bigint", "NO"),
    ("termination_cases", "termination_process_id", "bigint", "YES"),
    ("termination_cases", "subject_type", "varchar(24)", "NO"),
    ("termination_cases", "subject_id", "bigint", "NO"),
    ("termination_cases", "contract_id", "bigint", "YES"),
    ("termination_cases", "case_status", "varchar(24)", "NO"),
    ("termination_cases", "tracking_only", "tinyint(1)", "NO"),
    ("termination_cases", "prior_case_id", "bigint", "YES"),
    ("termination_cases", "reopen_count", "int", "NO"),
    ("termination_cases", "legal_end_date", "date", "YES"),
    ("termination_cases", "scheduled_end_date", "date", "YES"),
    ("termination_cases", "actual_move_out_date", "date", "YES"),
    ("termination_case_items", "case_id", "bigint", "NO"),
    ("termination_case_items", "item_key", "varchar(48)", "NO"),
    ("termination_case_items", "applicability", "varchar(16)", "NO"),
    ("termination_case_items", "basis_ref", "varchar(191)", "YES"),
    ("termination_case_items", "item_status", "varchar(24)", "NO"),
    ("termination_candidates", "candidate_id", "bigint", "NO"),
    ("termination_candidates", "transition_seq", "int", "NO"),
    ("termination_candidates", "qualification", "varchar(24)", "NO"),
    ("termination_candidates", "event_id", "bigint", "YES"),
    ("legal_determinations", "determination_id", "bigint", "NO"),
    ("legal_determinations", "topic", "varchar(48)", "NO"),
    ("legal_determinations", "determination_status", "varchar(24)", "NO"),
    ("legal_determinations", "evidence_ref", "varchar(191)", "YES"),
    ("legal_determinations", "effective_date", "date", "YES"),
    ("responsibility_transfers", "transfer_id", "bigint", "NO"),
    ("responsibility_transfers", "case_id", "bigint", "NO"),
    ("responsibility_transfers", "item_key", "varchar(48)", "NO"),
    ("responsibility_transfers", "transfer_kind", "varchar(48)", "NO"),
    ("responsibility_transfers", "target_ref", "varchar(191)", "NO"),
    ("responsibility_transfers", "status", "varchar(24)", "NO"),
    ("identity_correction_records", "settlement_id", "bigint", "NO"),
    ("identity_correction_records", "correction_seq", "int", "NO"),
    ("identity_correction_records", "new_end_event_id", "bigint", "YES"),
    ("identity_correction_records", "chain_head_event_id", "bigint", "YES"),
    ("owner_refund_executions", "execution_key", "varchar(120)", "NO"),
    ("owner_refund_executions", "source_payment_id", "bigint", "NO"),
    ("owner_refund_executions", "seq", "int", "NO"),
    ("owner_refund_executions", "refundable_amount", "bigint", "NO"),
    ("owner_refund_executions", "amount", "bigint", "NO"),
    ("owner_refund_executions", "paid_amount", "bigint", "NO"),
    ("owner_refund_executions", "status", "varchar(24)", "NO"),
    ("owner_refund_executions", "bank_evidence_ref", "varchar(191)", "YES"),
    ("owner_refund_executions", "basis_evidence_ref", "varchar(191)", "YES"),
    ("owner_refund_executions", "attempt_key", "varchar(160)", "YES"),
    ("owner_refund_executions", "attempt_evidence_refs", "text", "YES"),
)

G105_B3_NAMED_CHECKS = (
    ("termination_cases", "ck_term_cases_status"),
    ("termination_cases", "ck_term_cases_subject"),
    ("termination_case_items", "ck_term_items_applicability"),
    ("termination_case_items", "ck_term_items_status"),
    ("termination_candidates", "ck_term_candidates_qualification"),
    ("legal_determinations", "ck_legal_det_status"),
    ("responsibility_transfers", "ck_resp_transfers_kind"),
    ("responsibility_transfers", "ck_resp_transfers_status"),
    ("owner_refund_executions", "ck_owner_refund_status"),
    ("owner_refund_executions", "ck_owner_refund_amounts"),
)

G105_B3_UNIQUES = (
    ("termination_cases", ("tenant_id", "case_id")),
    ("termination_cases", ("tenant_id", "active_process_key")),
    ("termination_case_items", ("tenant_id", "case_id", "item_key")),
    ("termination_candidates", ("tenant_id", "candidate_id", "transition_seq")),
    ("legal_determinations", ("tenant_id", "determination_id")),
    ("responsibility_transfers", ("tenant_id", "transfer_id")),
    ("identity_correction_records",
     ("tenant_id", "settlement_id", "correction_seq")),
    ("owner_refund_executions", ("tenant_id", "execution_key")),
    ("owner_refund_executions", ("tenant_id", "attempt_key")),
    ("owner_refund_executions", ("tenant_id", "active_obligation_key")),
)


G105_B4_NEW_TABLES = (
    "personal_guarantee_terms", "guarantee_fee_facts",
    "guarantee_fee_remittance_obligations", "collection_detail",
)

# PATCH-02-03 responsibility snapshot columns on rent_charges (existing
# rows keep NULL; the snapshot becomes mandatory only for charges
# created after v23 through a snapshot-carrying entrance).
G105_B4_CHARGE_SNAPSHOT_COLUMNS = (
    ("debtor_party_id", "debtor_party_id BIGINT NULL"),
    ("debtor_lease_party_id", "debtor_lease_party_id BIGINT NULL"),
    ("creditor_party_id", "creditor_party_id BIGINT NULL"),
    ("creditor_source", "creditor_source VARCHAR(32) NULL"),
    ("snapshot_terms_version_id", "snapshot_terms_version_id BIGINT NULL"),
    ("snapshot_corrections", "snapshot_corrections JSON NULL"),
)

# PATCH-02-01 / PATCH-02-07 version-source columns on
# lease_terms_versions (existing rows keep NULL).
G105_B4_VERSION_SOURCE_COLUMNS = (
    ("source_kind", "source_kind VARCHAR(32) NULL"),
    ("legal_source_ref", "legal_source_ref BIGINT NULL"),
    ("generation_path", "generation_path VARCHAR(24) NULL"),
    ("reopening_authorization_ref",
     "reopening_authorization_ref VARCHAR(191) NULL"),
)

G105_B4_COLUMN_SPECS = (
    ("personal_guarantee_terms", "lease_id", "bigint", "NO"),
    ("personal_guarantee_terms", "guarantor_party_id", "bigint", "NO"),
    ("personal_guarantee_terms", "evidence_ref", "varchar(191)", "YES"),
    ("personal_guarantee_terms", "valid_from", "date", "NO"),
    ("personal_guarantee_terms", "status", "varchar(24)", "NO"),
    ("guarantee_fee_facts", "guarantee_contract_id", "bigint", "NO"),
    ("guarantee_fee_facts", "fee_kind", "varchar(16)", "NO"),
    ("guarantee_fee_facts", "amount", "bigint", "NO"),
    ("guarantee_fee_facts", "basis_evidence_ref", "varchar(191)", "YES"),
    ("guarantee_fee_facts", "fee_notice", "varchar(191)", "YES"),
    ("guarantee_fee_facts", "fee_notice_ref", "varchar(191)", "NO"),
    ("guarantee_fee_facts", "period_ref", "varchar(80)", "NO"),
    ("guarantee_fee_facts", "obligor_party_id", "bigint", "NO"),
    ("guarantee_fee_facts", "creditor_party_id", "bigint", "NO"),
    ("guarantee_fee_facts", "collector_party_id", "bigint", "YES"),
    ("guarantee_fee_facts", "status", "varchar(16)", "NO"),
    ("guarantee_fee_facts", "evidence_status", "varchar(16)", "NO"),
    ("guarantee_fee_facts", "charge_id", "bigint", "YES"),
    ("guarantee_fee_facts", "idempotency_key", "varchar(191)", "NO"),
    ("guarantee_fee_remittance_obligations", "obligation_key",
     "varchar(191)", "NO"),
    ("guarantee_fee_remittance_obligations", "fee_fact_id", "bigint", "NO"),
    ("guarantee_fee_remittance_obligations", "creditor_party_id",
     "bigint", "NO"),
    ("guarantee_fee_remittance_obligations", "collected_amount",
     "bigint", "NO"),
    ("guarantee_fee_remittance_obligations", "fee_amount", "bigint", "NO"),
    ("guarantee_fee_remittance_obligations", "fee_converted",
     "tinyint(1)", "NO"),
    ("guarantee_fee_remittance_obligations", "remitted_amount",
     "bigint", "NO"),
    ("guarantee_fee_remittance_obligations", "instructed_amount",
     "bigint", "NO"),
    ("guarantee_fee_remittance_obligations", "attempt_key",
     "varchar(191)", "YES"),
    ("guarantee_fee_remittance_obligations", "execution_handover_id",
     "varchar(191)", "YES"),
    ("guarantee_fee_remittance_obligations", "status", "varchar(24)", "NO"),
    ("collection_detail", "fee_fact_id", "bigint", "NO"),
    ("collection_detail", "obligation_id", "bigint", "YES"),
    ("collection_detail", "entry_kind", "varchar(24)", "NO"),
    ("collection_detail", "amount", "bigint", "NO"),
    ("collection_detail", "signed_amount", "bigint", "NO"),
    ("collection_detail", "basis_ref", "varchar(191)", "YES"),
    ("rent_charges", "debtor_party_id", "bigint", "YES"),
    ("rent_charges", "debtor_lease_party_id", "bigint", "YES"),
    ("rent_charges", "creditor_party_id", "bigint", "YES"),
    ("rent_charges", "creditor_source", "varchar(32)", "YES"),
    ("rent_charges", "snapshot_terms_version_id", "bigint", "YES"),
    ("lease_terms_versions", "source_kind", "varchar(32)", "YES"),
    ("lease_terms_versions", "legal_source_ref", "bigint", "YES"),
    ("lease_terms_versions", "generation_path", "varchar(24)", "YES"),
    ("lease_terms_versions", "reopening_authorization_ref",
     "varchar(191)", "YES"),
    ("legal_determinations", "details", "json", "YES"),
    ("guarantee_contracts", "successor_of_id", "bigint", "YES"),
)

G105_B4_NAMED_CHECKS = (
    ("personal_guarantee_terms", "ck_pgt_status"),
    ("personal_guarantee_terms", "ck_pgt_amount"),
    ("guarantee_fee_facts", "ck_gff_fee_kind"),
    ("guarantee_fee_facts", "ck_gff_status"),
    ("guarantee_fee_facts", "ck_gff_evidence_status"),
    ("guarantee_fee_facts", "ck_gff_amount"),
    ("guarantee_fee_remittance_obligations", "ck_gfro_status"),
    ("guarantee_fee_remittance_obligations", "ck_gfro_amounts"),
    ("collection_detail", "ck_collection_detail_kind"),
    ("rent_charges", "ck_rent_charges_creditor_source"),
)

G105_B4_UNIQUES = (
    ("personal_guarantee_terms",
     ("tenant_id", "lease_id", "guarantor_party_id", "valid_from")),
    ("guarantee_fee_facts", ("tenant_id", "idempotency_key")),
    ("guarantee_fee_remittance_obligations",
     ("tenant_id", "obligation_key")),
    ("guarantee_fee_remittance_obligations", ("tenant_id", "fee_fact_id")),
    ("guarantee_fee_remittance_obligations", ("tenant_id", "attempt_key")),
    ("guarantee_fee_remittance_obligations",
     ("tenant_id", "execution_handover_id")),
)


def add_g105_b4_schema(db):
    """G1-05 B4 migration v23: four lease-lifecycle tables (spec 18.4),
    the PATCH-02-03 responsibility snapshot columns on rent_charges,
    the PATCH-02-01/02-07 version-source columns on
    lease_terms_versions, the B4 details carrier on
    legal_determinations, the successor link on guarantee_contracts,
    the creditor_source value-domain CHECK, and the PATCH-02-05 /
    CF-05-10 charge-type registrations (USAGE_DAMAGES, GUARANTEE_FEE).
    Existing rows keep NULL on every added column."""
    for table in G105_B4_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    for column, definition in G105_B4_CHARGE_SNAPSHOT_COLUMNS:
        _g102_add_column(db, "rent_charges", column, definition)
    for column, definition in G105_B4_VERSION_SOURCE_COLUMNS:
        _g102_add_column(db, "lease_terms_versions", column, definition)
    _g102_add_column(db, "legal_determinations", "details",
                     "details JSON NULL")
    _g102_add_column(db, "guarantee_contracts", "successor_of_id",
                     "successor_of_id BIGINT NULL")
    if not _g105_check_exists(db, "rent_charges",
                              "ck_rent_charges_creditor_source"):
        db.execute(
            "ALTER TABLE rent_charges ADD CONSTRAINT "
            "ck_rent_charges_creditor_source CHECK (creditor_source IS "
            "NULL OR creditor_source IN ('ORIGINAL_LANDLORD',"
            "'MANAGEMENT_COMPANY','GUARANTEE_FEE_ORIGINAL',"
            "'SUBROGATION_SUCCESSOR'))")
    ensure_g105_b4_charge_types(db)


# Spec charge-type dictionary (FIX-D, F-X2-5): the E09 initial fee
# items with their default beneficiary / tax / flag attributes --
# the same attribute set the sample seed (seed_rental) registers --
# plus the two formally registered additions USAGE_DAMAGES
# (PATCH-02-05) and GUARANTEE_FEE (CF-05-10).  Tuple shape:
# (charge_code, charge_name, beneficiary_type, tax_category,
#  refundable, recurring, settlement_eligible).
SPEC_CHARGE_TYPES = (
    ("RENT", "家賃", "OWNER", "EXEMPT", 0, 1, 1),
    ("COMMON_FEE", "共益費", "OWNER", "EXEMPT", 0, 1, 1),
    ("KEY_MONEY", "礼金", "OWNER", "EXEMPT", 0, 0, 1),
    ("DEPOSIT", "敷金", "CUSTODY", "OUT_OF_SCOPE", 1, 0, 0),
    ("RENEWAL", "更新料", "OWNER", "EXEMPT", 0, 0, 1),
    ("RENEWAL_ADMIN", "更新事務手数料", "COMPANY", "TAXABLE", 0, 0, 0),
    ("BROKERAGE", "仲介手数料", "COMPANY", "TAXABLE", 0, 0, 0),
    ("MANAGEMENT", "管理料", "COMPANY", "TAXABLE", 0, 0, 0),
    ("REPAIR", "修繕費", "COST_BEARER", "TAXABLE", 0, 0, 1),
    ("USAGE_DAMAGES", "占有使用料", "OWNER", "EXEMPT", 0, 0, 1),
    ("GUARANTEE_FEE", "保証料", "COMPANY", "EXEMPT", 0, 0, 1),
)

CHARGE_TYPE_BENEFICIARIES = ("OWNER", "COMPANY", "CUSTODY",
                             "COST_BEARER")
CHARGE_TYPE_TAX_CATEGORIES = ("EXEMPT", "TAXABLE", "OUT_OF_SCOPE")


def ensure_g105_b4_charge_types(db):
    """Charge-type registration (PATCH-02-05 fee value domain +
    CF-05-10 GUARANTEE_FEE + FIX-D spec dictionary): master rows per
    tenant; idempotent (INSERT IGNORE on UNIQUE(tenant_id,
    charge_code) -- an existing row is never rewritten).  Runs at
    migration v23 AND from the every-boot startup gate, because at
    migration time the tenants master / charge-type seed rows do
    not exist yet (demo seeding runs afterwards)."""
    tenants = db.execute(
        """SELECT id AS tenant_id FROM tenants
           UNION SELECT DISTINCT tenant_id FROM charge_types"""
    ).fetchall()
    for row in tenants:
        tenant_id = row["tenant_id"] if isinstance(row, dict) \
            else row[0]
        for code, name, beneficiary, tax, refundable, recurring, \
                eligible in SPEC_CHARGE_TYPES:
            db.execute(
                """INSERT IGNORE INTO charge_types
                   (tenant_id, charge_code, charge_name,
                    beneficiary_type, tax_category, refundable,
                    recurring, settlement_eligible, status,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE',
                           UTC_TIMESTAMP(6), UTC_TIMESTAMP(6))""",
                (tenant_id, code, name, beneficiary, tax, refundable,
                 recurring, eligible))



def verify_g105_b4_schema(db):
    """Startup gate for the G1-05 B4 v23 objects: exact column types,
    business-key UNIQUEs and named CHECKs are all verified (T-2)."""
    prefix = "G1-05 B4 migration v23 blocked: "
    missing = []
    for table in G105_B4_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G105_B4_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type, nullable)
    for table, cols in G105_B4_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G105_B4_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    return True


def add_g105_b3_schema(db):
    """G1-05 B3 migration v22: seven termination / settlement-interface
    tables (spec 18.4) plus the PATCH-03-07 four snapshot fields on
    owner_settlements (existing rows keep NULL and their meaning; the
    fields become mandatory only for FINAL settlements generated
    through the PATCH-03-07 entrance) and the PATCH-04-04 handover
    identity column on remittance_batches."""
    for table in G105_B3_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    for column, definition in (
        ("end_event_id", "end_event_id BIGINT NULL"),
        ("end_event_head_id", "end_event_head_id BIGINT NULL"),
        ("effective_end_date", "effective_end_date DATE NULL"),
        ("terms_version_id", "terms_version_id BIGINT NULL"),
    ):
        _g102_add_column(db, "owner_settlements", column, definition)
    _g102_add_column(db, "remittance_batches", "execution_handover_id",
                     "execution_handover_id VARCHAR(120) NULL")
    if not _g102_index_exists(db, "remittance_batches",
                              "uq_rb_handover"):
        db.execute(
            "ALTER TABLE remittance_batches ADD UNIQUE KEY "
            "uq_rb_handover (tenant_id, execution_handover_id)")


def verify_g105_b3_schema(db):
    """Startup gate for the G1-05 B3 v22 objects: exact column types,
    business-key UNIQUEs and named CHECKs are all verified (T-2)."""
    prefix = "G1-05 B3 migration v22 blocked: "
    missing = []
    for table in G105_B3_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G105_B3_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type, nullable)
    for column in ("end_event_id", "end_event_head_id",
                   "effective_end_date", "terms_version_id"):
        if not _g102_column_exists(db, "owner_settlements", column):
            raise RuntimeError(prefix + f"missing column "
                               f"owner_settlements.{column}")
    if not _g102_column_exists(db, "remittance_batches",
                               "execution_handover_id"):
        raise RuntimeError(prefix + "missing column "
                           "remittance_batches.execution_handover_id")
    for table, cols in G105_B3_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G105_B3_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    return True

G105_B5_NEW_TABLES = (
    "move_out_inspections", "move_out_inspection_revisions",
    "open_items", "deposit_settlements", "deposit_settlement_lines",
    "deposit_settlement_parts", "deposit_settlement_part_revisions",
    "deposit_settlement_disputes", "deposit_refunds",
    "deposit_refund_attempts", "restoration_determinations",
    "recovery_claims",
)

# Exact column specs (name, COLUMN_TYPE, IS_NULLABLE) for the v24
# verify gate -- business-key UNIQUEs and named CHECKs are verified
# too (T-2 lesson). deposit_refunds is the section 9.4 / 18.4
# refund-obligation table: it does not exist in the baseline (only a
# snapshot dict key of that name exists in this module), so v24
# creates it together with the eleven tables of acceptance 14.6-2.
G105_B5_COLUMN_SPECS = (
    ("move_out_inspections", "lease_id", "bigint", "NO"),
    ("move_out_inspections", "termination_case_id", "bigint", "YES"),
    ("move_out_inspections", "tenant_confirmation", "varchar(24)",
     "YES"),
    ("move_out_inspections", "record_hash", "char(64)", "YES"),
    ("move_out_inspection_revisions", "inspection_id", "bigint",
     "NO"),
    ("move_out_inspection_revisions", "revision_seq", "int", "NO"),
    ("move_out_inspection_revisions", "changed_fields", "json", "NO"),
    ("open_items", "settlement_id", "bigint", "NO"),
    ("open_items", "completion_basis", "varchar(40)", "YES"),
    ("deposit_settlements", "deposit_id", "bigint", "NO"),
    ("deposit_settlements", "custodian_type", "varchar(32)", "NO"),
    ("deposit_settlements", "idempotency_key", "varchar(120)", "NO"),
    ("deposit_settlement_parts", "settlement_part_seq", "int", "NO"),
    ("deposit_settlement_parts", "part_kind", "varchar(24)", "NO"),
    ("deposit_settlement_parts", "snapshot_hash", "char(64)", "YES"),
    ("deposit_settlement_lines", "part_id", "bigint", "NO"),
    ("deposit_settlement_lines", "revision_seq", "int", "NO"),
    ("deposit_settlement_lines", "occupancy_active", "tinyint", "NO"),
    ("deposit_settlement_part_revisions", "part_id", "bigint", "NO"),
    ("deposit_settlement_part_revisions", "revision_seq", "int",
     "NO"),
    ("deposit_settlement_disputes", "settlement_line_id", "bigint",
     "YES"),
    ("deposit_settlement_disputes", "disputed_amount", "bigint",
     "NO"),
    ("deposit_refunds", "settlement_id", "bigint", "NO"),
    ("deposit_refunds", "amount", "bigint", "NO"),
    ("deposit_refunds", "payee_snapshot", "json", "NO"),
    ("deposit_refunds", "source_identity", "varchar(120)", "YES"),
    ("deposit_refund_attempts", "deposit_refund_id", "bigint", "NO"),
    ("deposit_refund_attempts", "attempt_seq", "int", "NO"),
    ("deposit_refund_attempts", "executor_attempt_ref",
     "varchar(160)", "YES"),
    ("restoration_determinations", "expense_item_id", "bigint",
     "NO"),
    ("restoration_determinations", "attribution_status",
     "varchar(24)", "NO"),
    ("recovery_claims", "claim_id", "bigint", "YES"),
    ("recovery_claims", "settlement_part_id", "bigint", "NO"),
    ("recovery_claims", "basis_ref", "varchar(191)", "NO"),
    ("recovery_claims", "idempotency_key", "varchar(200)", "NO"),
    ("rent_charges", "source_liability_id", "bigint", "YES"),
    ("expense_liabilities", "converted_charge_id", "bigint", "YES"),
)

G105_B5_NAMED_CHECKS = (
    ("move_out_inspections", "ck_moi_status"),
    ("move_out_inspections", "ck_moi_tenant_confirmation"),
    ("open_items", "ck_open_items_status"),
    ("open_items", "ck_open_items_completion"),
    ("deposit_settlements", "ck_ds_status"),
    ("deposit_settlement_parts", "ck_dsp_kind"),
    ("deposit_settlement_parts", "ck_dsp_status"),
    ("deposit_settlement_lines", "ck_dsl_kind"),
    ("deposit_settlement_disputes", "ck_dsd_status"),
    ("deposit_settlement_disputes", "ck_dsd_amounts"),
    ("deposit_refunds", "ck_dr_status"),
    ("deposit_refund_attempts", "ck_dra_status"),
    ("restoration_determinations", "ck_rd_cause"),
    ("restoration_determinations", "ck_rd_attribution"),
    ("recovery_claims", "ck_rc_status"),
    ("recovery_claims", "ck_rc_basis"),
)

G105_B5_UNIQUES = (
    ("move_out_inspection_revisions",
     ("tenant_id", "inspection_id", "revision_seq")),
    ("deposit_settlements", ("tenant_id", "deposit_id")),
    ("deposit_settlements", ("tenant_id", "idempotency_key")),
    ("deposit_settlement_parts",
     ("tenant_id", "settlement_id", "settlement_part_seq")),
    ("deposit_settlement_parts", ("tenant_id", "idempotency_key")),
    ("deposit_settlement_lines",
     ("tenant_id", "target_kind", "target_id", "part_id",
      "revision_seq")),
    ("deposit_settlement_part_revisions",
     ("tenant_id", "part_id", "revision_seq")),
    ("deposit_refunds", ("tenant_id", "source_identity")),
    ("deposit_refunds", ("tenant_id", "conversion_group_id")),
    ("deposit_refund_attempts",
     ("tenant_id", "deposit_refund_id", "attempt_seq")),
    ("deposit_refund_attempts", ("tenant_id", "bank_evidence_ref")),
    ("recovery_claims", ("tenant_id", "idempotency_key")),
    ("recovery_claims", ("tenant_id", "claim_id")),
    ("rent_charges", ("tenant_id", "source_liability_id")),
    ("expense_liabilities", ("tenant_id", "converted_charge_id")),
)


def _g105_b5_unique_exists(db, table, index_name):
    return db.execute(
        """SELECT 1 FROM information_schema.STATISTICS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?
             AND INDEX_NAME=?""",
        (table, index_name)).fetchone() is not None


def add_g105_b5_schema(db):
    """G1-05 B5 migration v24: the twelve move-out / deposit
    settlement tables (spec 9.2-9.7, 18.4) plus the PATCH-02-02
    conversion fields on rent_charges / expense_liabilities (NULLable,
    unique when set; every existing row keeps NULL)."""
    for table in G105_B5_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    _g102_add_column(db, "rent_charges", "source_liability_id",
                     "source_liability_id BIGINT NULL")
    _g102_add_column(db, "expense_liabilities", "converted_charge_id",
                     "converted_charge_id BIGINT NULL")
    if not _g105_b5_unique_exists(db, "rent_charges",
                                  "uq_rent_charges_source_liability"):
        db.execute(
            "ALTER TABLE rent_charges ADD UNIQUE KEY "
            "uq_rent_charges_source_liability "
            "(tenant_id, source_liability_id)")
    if not _g105_b5_unique_exists(
            db, "expense_liabilities",
            "uq_expense_liabilities_converted_charge"):
        db.execute(
            "ALTER TABLE expense_liabilities ADD UNIQUE KEY "
            "uq_expense_liabilities_converted_charge "
            "(tenant_id, converted_charge_id)")


def verify_g105_b5_schema(db):
    """Startup gate for the G1-05 B5 v24 objects: exact column types,
    business-key UNIQUEs and named CHECKs are all verified (T-2)."""
    prefix = "G1-05 B5 migration v24 blocked: "
    missing = []
    for table in G105_B5_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G105_B5_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G105_B5_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G105_B5_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    return True



G105_B6_NEW_TABLES = (
    "dunning_cases", "dunning_contacts", "dunning_promise_allocations",
    "inspection_plans", "inspection_occurrences",
    "inspection_reminder_deliveries", "insurance_policies",
    "vacancy_listings", "work_order_records", "work_order_acceptances",
    "work_order_changes",
)

G105_B6_EXTRA_COLUMNS = {
    "deposit_refunds": [
        ("resubmit_draft_by", "resubmit_draft_by BIGINT NULL"),
        ("resubmit_draft_evidence",
         "resubmit_draft_evidence VARCHAR(255) NULL"),
        ("resubmit_draft_at", "resubmit_draft_at DATETIME NULL"),
        ("resubmit_draft_decision",
         "resubmit_draft_decision VARCHAR(191) NULL"),
    ],
    "deposit_refund_attempts": [
        ("pending_result", "pending_result VARCHAR(32) NULL"),
        ("pending_amount", "pending_amount BIGINT NULL"),
        ("pending_evidence", "pending_evidence VARCHAR(255) NULL"),
        ("verified_by", "verified_by BIGINT NULL"),
    ],
    "inspection_occurrences": [
        ("correction_history", "correction_history JSON NULL"),
    ],
}


G105_B6_COLUMN_SPECS = (
    ("dunning_cases", "debtor_party_id", "bigint", "NO"),
    ("dunning_cases", "creditor_source", "varchar(32)", "NO"),
    ("dunning_cases", "active_identity", "varchar(191)", "YES"),
    ("dunning_contacts", "case_id", "bigint", "NO"),
    ("dunning_promise_allocations", "evidence_ref", "varchar(191)", "NO"),
    ("inspection_plans", "anchor_date", "date", "NO"),
    ("inspection_occurrences", "due_period", "varchar(40)", "NO"),
    ("inspection_occurrences", "evidence_ref", "varchar(191)", "YES"),
    ("inspection_reminder_deliveries", "assignment_generation", "int", "NO"),
    ("insurance_policies", "insurer", "varchar(120)", "NO"),
    ("insurance_policies", "policy_number", "varchar(120)", "NO"),
    ("insurance_policies", "evidence_ref", "varchar(191)", "YES"),
    ("vacancy_listings", "unit_id", "bigint", "NO"),
    ("vacancy_listings", "drawing_file_id", "bigint", "YES"),
    ("work_order_records", "expense_item_id", "bigint", "NO"),
    ("work_order_records", "order_seq", "int", "NO"),
    ("work_order_records", "mirror_work_order_id", "bigint", "YES"),
    ("work_order_acceptances", "evidence_ref", "varchar(191)", "YES"),
    ("work_order_changes", "evidence_ref", "varchar(191)", "YES"),
    ("document_instances", "lease_id", "bigint", "YES"),
    ("document_instances", "management_contract_id", "bigint", "YES"),
    ("deposit_refunds", "resubmit_draft_by", "bigint", "YES"),
    ("deposit_refunds", "resubmit_draft_evidence", "varchar(255)",
     "YES"),
    ("deposit_refunds", "resubmit_draft_at", "datetime", "YES"),
    ("deposit_refunds", "resubmit_draft_decision", "varchar(191)",
     "YES"),
    ("deposit_refund_attempts", "pending_result", "varchar(32)", "YES"),
    ("deposit_refund_attempts", "pending_amount", "bigint", "YES"),
    ("deposit_refund_attempts", "pending_evidence", "varchar(255)",
     "YES"),
    ("deposit_refund_attempts", "verified_by", "bigint", "YES"),
    ("inspection_occurrences", "correction_history", "json", "YES"),
)

G105_B6_NAMED_CHECKS = (
    ("dunning_cases", "ck_dc_creditor_source"),
    ("dunning_cases", "ck_dc_status"),
    ("dunning_contacts", "ck_dct_kind"),
    ("dunning_promise_allocations", "ck_dpa_kind"),
    ("inspection_plans", "ck_ip_target"),
    ("inspection_plans", "ck_ip_status"),
    ("inspection_plans", "ck_ip_interval"),
    ("inspection_occurrences", "ck_io_status"),
    ("inspection_reminder_deliveries", "ck_ird_status"),
    ("inspection_reminder_deliveries", "ck_ird_kind"),
    ("insurance_policies", "ck_ins_target"),
    ("insurance_policies", "ck_ins_target_kind"),
    ("insurance_policies", "ck_ins_dates"),
    ("vacancy_listings", "ck_vl_status"),
    ("work_order_records", "ck_wor_status"),
    ("work_order_records", "ck_wor_category"),
    ("work_order_acceptances", "ck_woa_result"),
    ("work_order_acceptances", "ck_woa_scope"),
    ("work_order_acceptances", "ck_woa_kind"),
    ("work_order_changes", "ck_woc_kind"),
    ("document_instances", "ck_di_subject_xor"),
)

G105_B6_UNIQUES = (
    ("dunning_cases", ("tenant_id", "active_identity")),
    ("dunning_contacts", ("tenant_id", "case_id", "contact_seq")),
    ("dunning_promise_allocations",
     ("tenant_id", "contact_id", "charge_id", "allocation_seq")),
    ("inspection_plans", ("tenant_id", "plan_key")),
    ("inspection_occurrences", ("tenant_id", "plan_id", "due_period_seq")),
    ("inspection_occurrences", ("tenant_id", "plan_id", "due_period")),
    ("inspection_reminder_deliveries",
     ("tenant_id", "plan_id", "due_period_seq", "recipient_user_id",
      "assignment_generation", "status")),
    ("insurance_policies", ("tenant_id", "insurer", "policy_number")),
    ("vacancy_listings", ("tenant_id", "unit_id")),
    ("work_order_records", ("tenant_id", "expense_item_id", "order_seq")),
    ("work_order_records", ("tenant_id", "idempotency_key")),
    ("work_order_records", ("tenant_id", "mirror_work_order_id")),
    ("work_order_acceptances",
     ("tenant_id", "record_id", "acceptance_seq")),
    ("work_order_changes", ("tenant_id", "record_id", "change_seq")),
)


def _g105_b6_extra_columns(db) -> None:
    for table, columns in G105_B6_EXTRA_COLUMNS.items():
        for _name, ddl in columns:
            _g102_add_column(db, table, _name, ddl)


def add_g105_b6_schema(db):
    """G1-05 B6 migration v25: the eleven dunning / operations tables
    (spec 12 / 13.1-13.4, 18.4) plus the PATCH-04-01 document subject
    dichotomy on document_instances (lease_id added, management
    contract id relaxed to NULLable, XOR CHECK; existing rows all carry
    a management contract and keep it)."""
    for table in G105_B6_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    _g105_b6_extra_columns(db)
    _g102_add_column(db, "document_instances", "lease_id",
                     "lease_id BIGINT NULL")
    column = _g102_column_type(db, "document_instances",
                               "management_contract_id")
    if column is not None and column["IS_NULLABLE"] == "NO":
        db.execute(
            "ALTER TABLE document_instances MODIFY COLUMN "
            "management_contract_id BIGINT NULL")
    if not _g105_check_exists(db, "document_instances",
                              "ck_di_subject_xor"):
        db.execute(
            "ALTER TABLE document_instances ADD CONSTRAINT "
            "ck_di_subject_xor CHECK ((management_contract_id "
            "IS NOT NULL) + (lease_id IS NOT NULL) = 1)")


def verify_g105_b6_schema(db):
    """Startup gate for the G1-05 B6 v25 objects: exact column types,
    business-key UNIQUEs and named CHECKs are all verified (T-2)."""
    prefix = "G1-05 B6 migration v25 blocked: "
    missing = []
    for table in G105_B6_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G105_B6_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G105_B6_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G105_B6_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    return True



G105_FINAL_COLUMN_SPECS = (
    ("termination_candidates", "candidate_end_date", "date", "YES"),
    ("post_event_tasks", "payload_json", "text", "YES"),
    ("identity_correction_records", "status", "varchar(24)", "NO"),
    ("identity_correction_records", "confirmed_by", "int", "YES"),
    ("identity_correction_records", "confirmed_at", "datetime(6)", "YES"),
)

G105_FINAL_UNIQUES = (
    ("termination_candidates",
     ("tenant_id", "candidate_id", "transition_seq")),
    ("identity_correction_records",
     ("tenant_id", "settlement_id", "correction_seq")),
    ("post_event_tasks", ("tenant_id", "source_event_id", "task_kind")),
)


def add_g105_final_schema(db):
    """G1-05 FINAL migration v26 (additive only, no new tables):
    termination_candidates.candidate_end_date (spec 6.2 three-date
    separation, F-B3-O8), post_event_tasks.payload_json (the renewal
    fee task payload carrier, F-B4-5; last_error returns to error-only
    duty) and the identity_correction_records two-stage columns
    (status / confirmed_by / confirmed_at, F-B3-O1). Existing
    identity-correction rows read as CONFIRMED through the column
    default, so their meaning is unchanged."""
    _g102_add_column(db, "termination_candidates", "candidate_end_date",
                     "candidate_end_date DATE NULL")
    _g102_add_column(db, "post_event_tasks", "payload_json",
                     "payload_json TEXT NULL")
    _g102_add_column(db, "identity_correction_records", "status",
                     "status VARCHAR(24) NOT NULL DEFAULT 'CONFIRMED'")
    _g102_add_column(db, "identity_correction_records", "confirmed_by",
                     "confirmed_by INT NULL")
    _g102_add_column(db, "identity_correction_records", "confirmed_at",
                     "confirmed_at DATETIME(6) NULL")
    if not _g105_check_exists(db, "identity_correction_records",
                              "ck_identity_correction_status"):
        db.execute(
            "ALTER TABLE identity_correction_records ADD CONSTRAINT "
            "ck_identity_correction_status CHECK (status IN "
            "('DRAFT','CONFIRMED'))")


def verify_g105_final_schema(db):
    """Startup gate for the G1-05 FINAL v26 columns: exact column
    types/nullability, the business-key UNIQUEs of the touched tables
    and the named status CHECK are all verified (T-2 discipline)."""
    prefix = "G1-05 FINAL migration v26 blocked: "
    for table, column, col_type, nullable in G105_FINAL_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type, nullable)
    for table, cols in G105_FINAL_UNIQUES:
        _g104_require_unique(db, table, cols)
    if not _g105_check_exists(db, "identity_correction_records",
                              "ck_identity_correction_status"):
        raise RuntimeError(prefix + "missing CHECK "
                           "ck_identity_correction_status on "
                           "identity_correction_records")
    return True



G106_B1_NEW_TABLES = (
    "onboarding_plans", "job_executions", "source_namespaces",
    "onboarding_import_jobs", "import_staging_rows", "import_errors",
    "master_source_registry", "master_source_corrections",
    "posting_receipts", "import_evidence_archive",
)

G106_B1_COLUMN_SPECS = (
    ("onboarding_plans", "plan_code", "varchar(32)", "NO"),
    ("onboarding_plans", "customer_name", "varchar(200)", "NO"),
    ("onboarding_plans", "cutoff_date", "date", "NO"),
    ("onboarding_plans", "first_open_month", "date", "NO"),
    ("onboarding_plans", "required_scopes", "json", "NO"),
    ("onboarding_plans", "status", "varchar(24)", "NO"),
    ("onboarding_plans", "approved_by", "int", "YES"),
    ("onboarding_plans", "approved_at", "datetime(6)", "YES"),
    ("job_executions", "execution_id", "varchar(36)", "NO"),
    ("job_executions", "job_kind", "varchar(32)", "NO"),
    ("job_executions", "job_ref", "varchar(64)", "NO"),
    ("job_executions", "idempotency_key", "varchar(191)", "NO"),
    ("job_executions", "attempt_no", "int", "NO"),
    ("job_executions", "status", "varchar(16)", "NO"),
    ("job_executions", "progress_done", "bigint", "NO"),
    ("job_executions", "progress_total", "bigint", "NO"),
    ("job_executions", "started_at", "datetime(6)", "YES"),
    ("job_executions", "finished_at", "datetime(6)", "YES"),
    ("job_executions", "result_summary", "json", "YES"),
    ("job_executions", "error_detail", "text", "YES"),
    ("job_executions", "posting_generation", "int", "YES"),
    ("job_executions", "worker_connection_id", "bigint", "YES"),
    ("source_namespaces", "source_system", "varchar(64)", "NO"),
    ("source_namespaces", "name", "varchar(64)", "NO"),
    ("source_namespaces", "description", "text", "YES"),
    ("source_namespaces", "status", "varchar(16)", "NO"),
    ("source_namespaces", "registered_by", "int", "YES"),
    ("onboarding_import_jobs", "job_code", "varchar(32)", "NO"),
    ("onboarding_import_jobs", "plan_id", "bigint", "NO"),
    ("onboarding_import_jobs", "track", "varchar(16)", "NO"),
    ("onboarding_import_jobs", "source_system", "varchar(64)", "NO"),
    ("onboarding_import_jobs", "source_namespace", "varchar(64)", "NO"),
    ("onboarding_import_jobs", "source_description", "text", "NO"),
    ("onboarding_import_jobs", "cutoff_date", "date", "YES"),
    ("onboarding_import_jobs", "first_open_month", "date", "YES"),
    ("onboarding_import_jobs", "template_code", "varchar(32)", "NO"),
    ("onboarding_import_jobs", "template_version", "int", "NO"),
    ("onboarding_import_jobs", "mapping_profile_id", "bigint", "YES"),
    ("onboarding_import_jobs", "mapping_version", "int", "YES"),
    ("onboarding_import_jobs", "status", "varchar(24)", "NO"),
    ("onboarding_import_jobs", "file_set", "json", "NO"),
    ("onboarding_import_jobs", "declared_totals", "json", "YES"),
    ("onboarding_import_jobs", "approval_package_hash", "char(64)", "YES"),
    ("onboarding_import_jobs", "posting_generation", "int", "NO"),
    ("onboarding_import_jobs", "origin_job_id", "bigint", "YES"),
    ("onboarding_import_jobs", "requested_by", "int", "YES"),
    ("onboarding_import_jobs", "prechecked_by", "int", "YES"),
    ("onboarding_import_jobs", "validated_by", "int", "YES"),
    ("onboarding_import_jobs", "posted_by", "int", "YES"),
    ("onboarding_import_jobs", "result_summary", "json", "YES"),
    ("import_staging_rows", "job_id", "bigint", "NO"),
    ("import_staging_rows", "file_seq", "int", "NO"),
    ("import_staging_rows", "sheet_kind", "varchar(32)", "NO"),
    ("import_staging_rows", "row_no", "int", "NO"),
    ("import_staging_rows", "source_record_key", "varchar(191)", "NO"),
    ("import_staging_rows", "object_category", "varchar(32)", "YES"),
    ("import_staging_rows", "raw_payload", "json", "NO"),
    ("import_staging_rows", "normalized_payload", "json", "YES"),
    ("import_staging_rows", "payload_hash", "char(64)", "NO"),
    ("import_staging_rows", "row_status", "varchar(24)", "NO"),
    ("import_staging_rows", "disposition", "varchar(24)", "YES"),
    ("import_staging_rows", "candidate_flag", "tinyint(1)", "NO"),
    ("import_staging_rows", "superseded_by_row_id", "bigint", "YES"),
    ("import_staging_rows", "target_entity_type", "varchar(32)", "YES"),
    ("import_staging_rows", "target_entity_id", "bigint", "YES"),
    ("import_staging_rows", "error_refs", "json", "YES"),
    ("import_errors", "job_id", "bigint", "NO"),
    ("import_errors", "staging_row_id", "bigint", "YES"),
    ("import_errors", "error_code", "varchar(48)", "NO"),
    ("import_errors", "severity", "varchar(16)", "NO"),
    ("import_errors", "message", "varchar(500)", "NO"),
    ("import_errors", "detail", "json", "YES"),
    ("master_source_registry", "source_identity_key", "varchar(320)", "NO"),
    ("master_source_registry", "target_entity_type", "varchar(32)", "NO"),
    ("master_source_registry", "target_entity_id", "bigint", "NO"),
    ("master_source_registry", "initial_payload_hash", "char(64)", "NO"),
    ("master_source_registry", "status", "varchar(16)", "NO"),
    ("master_source_registry", "job_id", "bigint", "NO"),
    ("master_source_registry", "registered_at", "datetime(6)", "NO"),
    ("master_source_corrections", "root_registry_id", "bigint", "NO"),
    ("master_source_corrections", "correction_seq", "int", "NO"),
    ("master_source_corrections", "kind", "varchar(16)", "NO"),
    ("master_source_corrections", "before_payload_hash", "char(64)", "YES"),
    ("master_source_corrections", "after_payload_hash", "char(64)", "NO"),
    ("master_source_corrections", "job_id", "bigint", "NO"),
    ("posting_receipts", "job_id", "bigint", "NO"),
    ("posting_receipts", "execution_id", "varchar(36)", "NO"),
    ("posting_receipts", "registered_count", "int", "NO"),
    ("posting_receipts", "idempotent_count", "int", "NO"),
    ("posting_receipts", "restored_count", "int", "NO"),
    ("posting_receipts", "total_count", "int", "NO"),
    ("posting_receipts", "control_totals", "json", "YES"),
    ("posting_receipts", "committed_at", "datetime(6)", "NO"),
    ("import_evidence_archive", "job_id", "bigint", "NO"),
    ("import_evidence_archive", "file_seq", "int", "NO"),
    ("import_evidence_archive", "sheet_kind", "varchar(32)", "NO"),
    ("import_evidence_archive", "row_no", "int", "NO"),
    ("import_evidence_archive", "staging_row_id", "bigint", "YES"),
    ("import_evidence_archive", "raw_payload", "json", "NO"),
    ("import_evidence_archive", "payload_hash", "char(64)", "NO"),
    ("import_evidence_archive", "target_entity_type", "varchar(32)", "YES"),
    ("import_evidence_archive", "target_entity_id", "bigint", "YES"),
    ("import_evidence_archive", "disposition_record", "json", "YES"),
    ("import_evidence_archive", "archived_at", "datetime(6)", "NO"),
)

G106_B1_UNIQUES = (
    ("onboarding_plans", ("tenant_id", "plan_code")),
    ("job_executions", ("tenant_id", "execution_id")),
    ("job_executions", ("tenant_id", "idempotency_key", "attempt_no")),
    ("source_namespaces", ("tenant_id", "source_system", "name")),
    ("onboarding_import_jobs", ("tenant_id", "job_code")),
    ("import_staging_rows",
     ("tenant_id", "job_id", "file_seq", "sheet_kind", "row_no")),
    ("master_source_registry", ("tenant_id", "source_identity_key")),
    ("master_source_corrections",
     ("tenant_id", "root_registry_id", "correction_seq")),
    ("posting_receipts", ("tenant_id", "execution_id")),
    ("import_evidence_archive",
     ("tenant_id", "job_id", "file_seq", "sheet_kind", "row_no")),
)

G106_B1_NAMED_CHECKS = (
    ("onboarding_plans", "ck_onboarding_plans_status"),
    ("job_executions", "ck_job_executions_status"),
    ("source_namespaces", "ck_source_namespaces_status"),
    ("onboarding_import_jobs", "ck_oij_track"),
    ("onboarding_import_jobs", "ck_oij_status"),
    ("master_source_registry", "ck_msr_status"),
    ("master_source_corrections", "ck_msc_kind"),
)


def add_g106_b1_schema(db):
    """G1-06 B1 migration v27: the ten import-foundation tables
    (onboarding plans, the job_executions attempt model, onboarding
    import jobs + staging rows + errors, source namespaces, the
    permanent master source registry + corrections, posting receipts
    and the evidence archive). Additive only; the legacy import_jobs
    table and the migration_batches/items OPENING root registry are
    untouched."""
    for table in G106_B1_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))


def verify_g106_b1_schema(db):
    """Startup gate for the G1-06 B1 v27 objects: exact column types,
    business-key UNIQUEs and named CHECKs are all verified (T-2)."""
    prefix = "G1-06 B1 migration v27 blocked: "
    missing = []
    for table in G106_B1_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G106_B1_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G106_B1_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G106_B1_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    return True


G106_B2_NEW_TABLES = (
    "import_templates", "mapping_profiles",
)

G106_B2_COLUMN_SPECS = (
    ("import_templates", "template_code", "varchar(32)", "NO"),
    ("import_templates", "template_version", "varchar(32)", "NO"),
    ("import_templates", "eligibility", "varchar(16)", "NO"),
    ("import_templates", "sheet_kinds", "json", "YES"),
    ("import_templates", "dictionary", "json", "YES"),
    ("import_templates", "description", "varchar(255)", "YES"),
    ("mapping_profiles", "profile_code", "varchar(32)", "NO"),
    ("mapping_profiles", "template_code", "varchar(32)", "NO"),
    ("mapping_profiles", "template_version", "varchar(32)", "NO"),
    ("mapping_profiles", "mapping", "json", "NO"),
    ("mapping_profiles", "version", "int", "NO"),
    ("mapping_profiles", "status", "varchar(16)", "NO"),
    ("parties", "representative_name", "varchar(120)", "YES"),
    ("parties", "invoice_registrant_number", "varchar(20)", "YES"),
    ("parties", "remittance_account_holder", "varchar(200)", "YES"),
    ("buildings", "branch_id", "bigint", "YES"),
)

G106_B2_UNIQUES = (
    ("import_templates", ("tenant_id", "template_code", "template_version")),
    ("mapping_profiles", ("tenant_id", "profile_code", "version")),
)

G106_B2_NAMED_CHECKS = (
    ("import_templates", "ck_import_templates_eligibility"),
    ("mapping_profiles", "ck_mapping_profiles_status"),
)


MAPPING_PROFILES_DDL = """
CREATE TABLE IF NOT EXISTS mapping_profiles (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT, updated_by INT,
    UNIQUE (tenant_id, id),
    profile_code VARCHAR(32) NOT NULL,
    template_code VARCHAR(32) NOT NULL,
    template_version VARCHAR(32) NOT NULL,
    mapping JSON NOT NULL, version INT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
    UNIQUE (tenant_id, profile_code, version),
    CONSTRAINT ck_mapping_profiles_status
        CHECK (status IN ('ACTIVE','SUPERSEDED'))
) ENGINE=InnoDB;
"""


def add_g106_b2_schema(db):
    """G1-06 B2 migration v28: import_templates + mapping_profiles
    (spec 3.1 / 3.2), the frozen section 2.2 party supplement columns
    and buildings.branch_id (frozen section 13 supplement). The party
    columns and buildings.branch_id were in fact already added by the
    G1-02 v3 additive pass, so those steps are guarded no-ops on any
    database that ran v3; the buildings.branch_id backfill (the MAIN
    branch row's id, where a MAIN branch exists) is new in v28.
    Additive only."""
    for table in G106_B2_NEW_TABLES:
        if table == "mapping_profiles":
            # The business column "version" (the profile version)
            # collides with the standard optimistic-locking column
            # that _create_table always adds, so this table is
            # created with an explicit definition that carries the
            # standard columns minus the locking column.
            db.execute(MAPPING_PROFILES_DDL)
        else:
            db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    for column, definition in (
        ("representative_name", "representative_name VARCHAR(120) NULL"),
        ("invoice_registrant_number",
         "invoice_registrant_number VARCHAR(20) NULL"),
        ("remittance_account_holder",
         "remittance_account_holder VARCHAR(200) NULL"),
    ):
        _g102_add_column(db, "parties", column, definition)
    _g102_add_column(db, "buildings", "branch_id", "branch_id BIGINT NULL")
    db.execute(
        """UPDATE buildings b
           SET b.branch_id = (
               SELECT br.id FROM branches br
               WHERE br.tenant_id = b.tenant_id
                 AND br.branch_code = 'MAIN')
           WHERE b.branch_id IS NULL""")


def verify_g106_b2_schema(db):
    """Startup gate for the G1-06 B2 v28 objects (same discipline as
    the B1 gate: exact column types, business-key UNIQUEs, named
    CHECKs)."""
    prefix = "G1-06 B2 migration v28 blocked: "
    missing = []
    for table in G106_B2_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G106_B2_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G106_B2_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G106_B2_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    return True


G106_B3_NEW_TABLES = (
    "migration_obligation_notes",
)

G106_B3_COLUMN_SPECS = (
    ("migration_obligation_notes", "target_type", "varchar(24)", "NO"),
    ("migration_obligation_notes", "target_id", "bigint", "NO"),
    ("migration_obligation_notes", "obligation_type", "varchar(48)", "NO"),
    ("migration_obligation_notes", "status", "varchar(16)", "NO"),
    ("migration_obligation_notes", "evidence_ref", "varchar(255)", "YES"),
    ("migration_obligation_notes", "due_date", "date", "YES"),
    ("migration_obligation_notes", "assignee_user_id", "int", "YES"),
    ("migration_obligation_notes", "domain_record_type", "varchar(32)", "YES"),
    ("migration_obligation_notes", "domain_record_id", "bigint", "YES"),
    ("migration_obligation_notes", "job_id", "bigint", "NO"),
    ("migration_obligation_notes", "staging_row_id", "bigint", "YES"),
    ("migration_obligation_notes", "closed_at", "datetime(6)", "YES"),
    ("management_contracts", "remittance_destination_id", "bigint", "YES"),
    ("document_instances", "migration_obligation_note_id", "bigint", "YES"),
    ("renewal_cases", "migration_obligation_note_id", "bigint", "YES"),
    ("termination_cases", "migration_obligation_note_id", "bigint", "YES"),
)

G106_B3_UNIQUES = (
    ("migration_obligation_notes", ("tenant_id", "staging_row_id")),
)

G106_B3_NAMED_CHECKS = (
    ("migration_obligation_notes", "ck_mon_target"),
    ("migration_obligation_notes", "ck_mon_status"),
    ("migration_obligation_notes", "ck_mon_domain"),
)


def add_g106_b3_schema(db):
    """G1-06 B3 migration v29: migration_obligation_notes (spec 6.3
    / M-032), the management_contracts remittance destination
    reference column (coordinator pre-ruling 1: guarded add, existing
    rows stay NULL) and the M-032 carry-over key column on the three
    domain record tables (pre-ruling 2). Additive only."""
    for table in G106_B3_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    _g102_add_column(db, "management_contracts",
                     "remittance_destination_id",
                     "remittance_destination_id BIGINT NULL")
    for table in ("document_instances", "renewal_cases",
                  "termination_cases"):
        _g102_add_column(db, table, "migration_obligation_note_id",
                         "migration_obligation_note_id BIGINT NULL")


def verify_g106_b3_schema(db):
    """Startup gate for the G1-06 B3 v29 objects (same discipline as
    the B1 / B2 gates)."""
    prefix = "G1-06 B3 migration v29 blocked: "
    missing = []
    for table in G106_B3_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G106_B3_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G106_B3_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G106_B3_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    return True



G106_B4_NEW_TABLES = (
    "opening_fund_segments", "opening_allocations",
)

G106_B4_COLUMN_SPECS = (
    ("opening_fund_segments", "fund_entry_id", "bigint", "NO"),
    ("opening_fund_segments", "segment_key", "varchar(255)", "NO"),
    ("opening_fund_segments", "purpose", "varchar(24)", "NO"),
    ("opening_fund_segments", "contract_id", "bigint", "YES"),
    ("opening_fund_segments", "amount", "bigint", "NO"),
    ("opening_fund_segments", "status", "varchar(16)", "NO"),
    ("opening_fund_segments", "basis_type", "varchar(32)", "YES"),
    ("opening_fund_segments", "basis_key", "varchar(255)", "YES"),
    ("opening_allocations", "segment_id", "bigint", "NO"),
    ("opening_allocations", "ref_object_type", "varchar(24)", "NO"),
    ("opening_allocations", "ref_object_id", "bigint", "NO"),
    ("opening_allocations", "amount", "bigint", "NO"),
    ("opening_allocations", "status", "varchar(16)", "NO"),
    ("opening_allocations", "active_segment_key", "bigint", "YES"),
    ("opening_allocations", "active_ref_key", "varchar(120)", "YES"),
    ("fund_accounts", "migration_cutoff_date", "date", "YES"),
    ("fund_accounts", "migration_cutoff_batch_id", "bigint", "YES"),
    ("migration_batch_items", "evidence_file_id", "bigint", "YES"),
    ("onboarding_import_jobs", "completeness_declaration", "json", "YES"),
    ("expense_items", "opening_source_key", "varchar(160)", "YES"),
)

G106_B4_UNIQUES = (
    ("opening_fund_segments", ("tenant_id", "fund_entry_id", "segment_key")),
    ("opening_allocations", ("tenant_id", "active_segment_key")),
    ("opening_allocations", ("tenant_id", "active_ref_key")),
    ("expense_items", ("tenant_id", "opening_source_key")),
)

G106_B4_NAMED_CHECKS = (
    ("opening_fund_segments", "ck_ofs_purpose"),
    ("opening_fund_segments", "ck_ofs_status"),
    ("opening_fund_segments", "ck_ofs_amount"),
    ("opening_allocations", "ck_oa_ref_type"),
    ("opening_allocations", "ck_oa_status"),
    ("opening_allocations", "ck_oa_amount"),
)


def add_g106_b4_schema(db):
    """G1-06 B4 migration v30: the section 7.4 two-layer opening
    attribution tables (opening_fund_segments / opening_allocations),
    the per-account migration cutoff columns on fund_accounts
    (section 7.2 / INV-A), the item-level evidence reference on
    migration_batch_items (section 21.3), the completeness
    declaration column on onboarding_import_jobs (section 7.6) and
    the cross-batch opening expense identity on expense_items
    (coordinator pre-ruling 8: F5 uniqueness and the F7/F8 mutual
    exclusion enforced by the database). Additive only."""
    for table in G106_B4_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))
    _g102_add_column(db, "fund_accounts", "migration_cutoff_date",
                     "migration_cutoff_date DATE NULL")
    _g102_add_column(db, "fund_accounts", "migration_cutoff_batch_id",
                     "migration_cutoff_batch_id BIGINT NULL")
    _g102_add_column(db, "migration_batch_items", "evidence_file_id",
                     "evidence_file_id BIGINT NULL")
    _g102_add_column(db, "onboarding_import_jobs",
                     "completeness_declaration",
                     "completeness_declaration JSON NULL")
    _g102_add_column(
        db, "expense_items", "opening_source_key",
        "opening_source_key VARCHAR(160) GENERATED ALWAYS AS "
        "(CASE WHEN source_type IN ('OPENING_ADVANCE','OPENING_REPAIR') "
        "THEN CONCAT(source_type, ':', source_reference) END) STORED")
    if not _g102_index_exists(db, "expense_items", "uq_ei_opening_source"):
        db.execute(
            "ALTER TABLE expense_items ADD UNIQUE KEY "
            "uq_ei_opening_source (tenant_id, opening_source_key)")


def verify_g106_b4_schema(db):
    """Startup gate for the G1-06 B4 v30 objects (same discipline as
    the B1 / B2 / B3 gates)."""
    prefix = "G1-06 B4 migration v30 blocked: "
    missing = []
    for table in G106_B4_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G106_B4_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G106_B4_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G106_B4_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    return True


G106_B5_NEW_TABLES = (
    "import_dry_run_reports", "import_control_snapshots",
    "procedure_completion_records", "import_reconciliation_reports",
)

# The three B5 report / snapshot tables carry a business "version"
# column (per-job sequence), which collides with the standard
# optimistic-locking column _create_table always adds; they are
# therefore created from explicit definitions carrying the standard
# columns minus the locking column (the mapping_profiles precedent).
IMPORT_DRY_RUN_REPORTS_DDL = """
CREATE TABLE IF NOT EXISTS import_dry_run_reports (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT, updated_by INT,
    UNIQUE (tenant_id, id),
    job_id BIGINT NOT NULL, version INT NOT NULL,
    report_hash CHAR(64) NOT NULL, report_file_id BIGINT NULL,
    summary JSON NULL,
    UNIQUE (tenant_id, job_id, version)
) ENGINE=InnoDB;
"""

IMPORT_CONTROL_SNAPSHOTS_DDL = """
CREATE TABLE IF NOT EXISTS import_control_snapshots (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT, updated_by INT,
    UNIQUE (tenant_id, id),
    job_id BIGINT NOT NULL, batch_id BIGINT NULL,
    snapshot_kind VARCHAR(24) NOT NULL, version INT NOT NULL,
    computed_at DATETIME(6) NOT NULL,
    basis JSON NULL, amounts JSON NULL,
    snapshot_hash CHAR(64) NOT NULL,
    UNIQUE (tenant_id, job_id, snapshot_kind, version),
    CONSTRAINT ck_ics_kind
        CHECK (snapshot_kind IN ('DECLARED','VALIDATED','POSTED'))
) ENGINE=InnoDB;
"""

IMPORT_RECONCILIATION_REPORTS_DDL = """
CREATE TABLE IF NOT EXISTS import_reconciliation_reports (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT, updated_by INT,
    UNIQUE (tenant_id, id),
    job_id BIGINT NOT NULL, batch_id BIGINT NULL,
    version INT NOT NULL,
    fact_version JSON NULL, fact_version_hash CHAR(64) NOT NULL,
    report_hash CHAR(64) NOT NULL, report_file_id BIGINT NULL,
    result JSON NULL, confirmed_by INT NULL,
    confirmed_at DATETIME(6) NULL,
    UNIQUE (tenant_id, job_id, version)
) ENGINE=InnoDB;
"""

G106_B5_CUSTOM_DDLS = (
    IMPORT_DRY_RUN_REPORTS_DDL, IMPORT_CONTROL_SNAPSHOTS_DDL,
    IMPORT_RECONCILIATION_REPORTS_DDL,
)

G106_B5_REVOCATION_TABLES = (
    "buildings", "units", "parties", "management_contracts", "leases",
)

G106_B5_COLUMN_SPECS = (
    ("import_staging_rows", "disposition_by", "int", "YES"),
    ("import_staging_rows", "disposition_at", "datetime(6)", "YES"),
    ("import_staging_rows", "disposition_note", "text", "YES"),
    ("import_staging_rows", "disposition_target_codes", "json", "YES"),
    ("import_dry_run_reports", "job_id", "bigint", "NO"),
    ("import_dry_run_reports", "version", "int", "NO"),
    ("import_dry_run_reports", "report_hash", "char(64)", "NO"),
    ("import_dry_run_reports", "report_file_id", "bigint", "YES"),
    ("import_dry_run_reports", "summary", "json", "YES"),
    ("import_control_snapshots", "job_id", "bigint", "NO"),
    ("import_control_snapshots", "batch_id", "bigint", "YES"),
    ("import_control_snapshots", "snapshot_kind", "varchar(24)", "NO"),
    ("import_control_snapshots", "version", "int", "NO"),
    ("import_control_snapshots", "computed_at", "datetime(6)", "NO"),
    ("import_control_snapshots", "basis", "json", "YES"),
    ("import_control_snapshots", "amounts", "json", "YES"),
    ("import_control_snapshots", "snapshot_hash", "char(64)", "NO"),
    ("procedure_completion_records", "procedure_kind",
     "varchar(32)", "NO"),
    ("procedure_completion_records", "target_ref", "varchar(191)",
     "NO"),
    ("procedure_completion_records", "job_id", "bigint", "YES"),
    ("procedure_completion_records", "batch_id", "bigint", "YES"),
    ("procedure_completion_records", "performed_by", "int", "YES"),
    ("procedure_completion_records", "completed_at",
     "datetime(6)", "NO"),
    ("procedure_completion_records", "prerequisite_result",
     "json", "YES"),
    ("import_reconciliation_reports", "job_id", "bigint", "NO"),
    ("import_reconciliation_reports", "batch_id", "bigint", "YES"),
    ("import_reconciliation_reports", "version", "int", "NO"),
    ("import_reconciliation_reports", "fact_version", "json", "YES"),
    ("import_reconciliation_reports", "fact_version_hash",
     "char(64)", "NO"),
    ("import_reconciliation_reports", "report_hash", "char(64)",
     "NO"),
    ("import_reconciliation_reports", "report_file_id", "bigint",
     "YES"),
    ("import_reconciliation_reports", "result", "json", "YES"),
    ("import_reconciliation_reports", "confirmed_by", "int", "YES"),
    ("import_reconciliation_reports", "confirmed_at",
     "datetime(6)", "YES"),
) + tuple(
    (table, column, col_type, "YES")
    for table in G106_B5_REVOCATION_TABLES
    for column, col_type in (
        ("registration_revoked_at", "datetime(6)"),
        ("registration_revoked_by", "int"),
        ("registration_revoked_reason", "varchar(255)")))

G106_B5_UNIQUES = (
    ("import_dry_run_reports", ("tenant_id", "job_id", "version")),
    ("import_control_snapshots",
     ("tenant_id", "job_id", "snapshot_kind", "version")),
    ("import_reconciliation_reports",
     ("tenant_id", "job_id", "version")),
)

G106_B5_NAMED_CHECKS = (
    ("import_control_snapshots", "ck_ics_kind"),
    ("procedure_completion_records", "ck_pcr_kind"),
)



# ---- G1-06 B6 (spec section 11) migration v32 objects -----------------
# Module A owns this migration for the whole batch (build brief
# section 3.1): five new tables plus the three takeover watermark
# columns on migration_batches (used by module B). Purely additive,
# guarded; the generated-column partial-uniqueness pattern follows the
# opening_allocations precedent.

G106_B6_NEW_TABLES = (
    "operation_cases", "parallel_runs", "parallel_run_decisions",
    "parallel_run_results", "takeover_absorbed_identities",
)

OPERATION_CASES_DDL = """
CREATE TABLE IF NOT EXISTS operation_cases (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT, updated_by INT, version INT NOT NULL DEFAULT 1,
    case_code VARCHAR(32) NOT NULL,
    case_type VARCHAR(32) NOT NULL,
    ref_object_type VARCHAR(64) NOT NULL,
    ref_object_id BIGINT NOT NULL,
    owner_user_id INT NOT NULL,
    due_date DATE NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'OPEN',
    closure_basis TEXT NULL,
    go_live_impact VARCHAR(16) NOT NULL,
    customer_confirmation JSON NULL,
    UNIQUE (tenant_id, case_code),
    CONSTRAINT ck_oc_status CHECK
        (status IN ('OPEN', 'IN_PROGRESS', 'RESOLVED', 'ESCALATED')),
    CONSTRAINT ck_oc_impact CHECK
        (go_live_impact IN ('BLOCKING', 'NON_BLOCKING')),
    CONSTRAINT ck_oc_type CHECK
        (case_type IN ('UNRESOLVED_FOLLOWUP', 'REVERSAL_BLOCKED',
                       'POST_UNKNOWN', 'QUALIFICATION_SUSPENDED',
                       'ANCHOR_FAILURE', 'MIGRATION_OBLIGATION', 'OTHER'))
) ENGINE=InnoDB;
"""

PARALLEL_RUNS_DDL = """
CREATE TABLE IF NOT EXISTS parallel_runs (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT, updated_by INT, version INT NOT NULL DEFAULT 1,
    plan_id BIGINT NOT NULL,
    target_month VARCHAR(7) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'PLANNED',
    comparison_summary JSON NULL,
    diff_items JSON NULL,
    decision VARCHAR(16) NULL,
    decided_by INT NULL,
    decided_at DATETIME(6) NULL,
    cutover_effective_date DATE NULL,
    holds_execution_right TINYINT NOT NULL DEFAULT 0,
    exec_right_key VARCHAR(64) GENERATED ALWAYS AS
        (CASE WHEN holds_execution_right=1
              THEN CONCAT(tenant_id, ':', plan_id) END) STORED,
    UNIQUE (exec_right_key),
    CONSTRAINT ck_pr_status CHECK
        (status IN ('PLANNED', 'RUNNING', 'COMPARED', 'DECIDED'))
) ENGINE=InnoDB;
"""

PARALLEL_RUN_DECISIONS_DDL = """
CREATE TABLE IF NOT EXISTS parallel_run_decisions (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT,
    parallel_run_id BIGINT NOT NULL,
    decision VARCHAR(16) NOT NULL,
    decided_by INT NOT NULL,
    decided_at DATETIME(6) NOT NULL,
    effective_date DATE NULL,
    boundary_value DATETIME(6) NULL,
    reconciliation_hash VARCHAR(64) NULL,
    qualification_snapshot JSON NULL,
    comparison_ref JSON NULL,
    note TEXT NULL
) ENGINE=InnoDB;
"""

PARALLEL_RUN_RESULTS_DDL = """
CREATE TABLE IF NOT EXISTS parallel_run_results (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT,
    parallel_run_id BIGINT NOT NULL,
    target_month VARCHAR(7) NOT NULL,
    calc_kind VARCHAR(32) NOT NULL,
    input_snapshot_ref JSON NULL,
    result_json JSON NOT NULL
) ENGINE=InnoDB;
"""

TAKEOVER_ABSORBED_IDENTITIES_DDL = """
CREATE TABLE IF NOT EXISTS takeover_absorbed_identities (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT, updated_by INT, version INT NOT NULL DEFAULT 1,
    batch_id BIGINT NOT NULL,
    identity_kind VARCHAR(24) NOT NULL,
    identity_key VARCHAR(191) NOT NULL,
    source_ref VARCHAR(191) NULL,
    absorbed_amount BIGINT NOT NULL DEFAULT 0,
    status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
    active_key VARCHAR(255) GENERATED ALWAYS AS
        (CASE WHEN status='ACTIVE'
              THEN CONCAT(tenant_id, ':', identity_kind, ':',
                          identity_key) END) STORED,
    UNIQUE (active_key),
    CONSTRAINT ck_tai_status CHECK (status IN ('ACTIVE', 'RELEASED', 'HELD'))
) ENGINE=InnoDB;
"""

G106_B6_CUSTOM_DDLS = (
    OPERATION_CASES_DDL, PARALLEL_RUNS_DDL, PARALLEL_RUN_DECISIONS_DDL,
    PARALLEL_RUN_RESULTS_DDL, TAKEOVER_ABSORBED_IDENTITIES_DDL,
)

G106_B6_COLUMN_SPECS = (
    ("operation_cases", "case_code", "varchar(32)", "NO"),
    ("operation_cases", "case_type", "varchar(32)", "NO"),
    ("operation_cases", "ref_object_type", "varchar(64)", "NO"),
    ("operation_cases", "ref_object_id", "bigint", "NO"),
    ("operation_cases", "owner_user_id", "int", "NO"),
    ("operation_cases", "due_date", "date", "YES"),
    ("operation_cases", "status", "varchar(16)", "NO"),
    ("operation_cases", "closure_basis", "text", "YES"),
    ("operation_cases", "go_live_impact", "varchar(16)", "NO"),
    ("operation_cases", "customer_confirmation", "json", "YES"),
    ("parallel_runs", "plan_id", "bigint", "NO"),
    ("parallel_runs", "target_month", "varchar(7)", "NO"),
    ("parallel_runs", "status", "varchar(16)", "NO"),
    ("parallel_runs", "comparison_summary", "json", "YES"),
    ("parallel_runs", "diff_items", "json", "YES"),
    ("parallel_runs", "decision", "varchar(16)", "YES"),
    ("parallel_runs", "decided_by", "int", "YES"),
    ("parallel_runs", "decided_at", "datetime(6)", "YES"),
    ("parallel_runs", "cutover_effective_date", "date", "YES"),
    ("parallel_runs", "holds_execution_right", "tinyint", "NO"),
    ("parallel_runs", "exec_right_key", "varchar(64)", "YES"),
    ("parallel_run_decisions", "parallel_run_id", "bigint", "NO"),
    ("parallel_run_decisions", "decision", "varchar(16)", "NO"),
    ("parallel_run_decisions", "decided_by", "int", "NO"),
    ("parallel_run_decisions", "decided_at", "datetime(6)", "NO"),
    ("parallel_run_decisions", "effective_date", "date", "YES"),
    ("parallel_run_decisions", "boundary_value", "datetime(6)", "YES"),
    ("parallel_run_decisions", "reconciliation_hash", "varchar(64)",
     "YES"),
    ("parallel_run_decisions", "qualification_snapshot", "json", "YES"),
    ("parallel_run_decisions", "comparison_ref", "json", "YES"),
    ("parallel_run_decisions", "note", "text", "YES"),
    ("parallel_run_results", "parallel_run_id", "bigint", "NO"),
    ("parallel_run_results", "target_month", "varchar(7)", "NO"),
    ("parallel_run_results", "calc_kind", "varchar(32)", "NO"),
    ("parallel_run_results", "input_snapshot_ref", "json", "YES"),
    ("parallel_run_results", "result_json", "json", "NO"),
    ("takeover_absorbed_identities", "batch_id", "bigint", "NO"),
    ("takeover_absorbed_identities", "identity_kind", "varchar(24)",
     "NO"),
    ("takeover_absorbed_identities", "identity_key", "varchar(191)",
     "NO"),
    ("takeover_absorbed_identities", "source_ref", "varchar(191)",
     "YES"),
    ("takeover_absorbed_identities", "absorbed_amount", "bigint", "NO"),
    ("takeover_absorbed_identities", "status", "varchar(16)", "NO"),
    ("takeover_absorbed_identities", "active_key", "varchar(255)",
     "YES"),
    ("migration_batches", "takeover_boundary_at", "datetime(6)", "YES"),
    ("migration_batches", "takeover_identity_digest", "varchar(64)",
     "YES"),
    ("migration_batches", "takeover_absorbed_total", "bigint", "YES"),
)

G106_B6_UNIQUES = (
    ("operation_cases", ("tenant_id", "case_code")),
    ("parallel_runs", ("exec_right_key",)),
    ("takeover_absorbed_identities", ("active_key",)),
)

G106_B6_NAMED_CHECKS = (
    ("operation_cases", "ck_oc_status"),
    ("operation_cases", "ck_oc_impact"),
    ("operation_cases", "ck_oc_type"),
    ("parallel_runs", "ck_pr_status"),
    ("takeover_absorbed_identities", "ck_tai_status"),
)


def add_g106_b6_schema(db):
    """G1-06 B6 migration v32 (module A ownership, build brief
    section 3.1): operation_cases (spec 11.4), the parallel-run tables
    (spec 11.3, module B surface), the absorbed-identity registry
    (B6-C-7) and the takeover watermark columns on migration_batches
    (module B). Additive only, guarded, no backfill."""
    for ddl in G106_B6_CUSTOM_DDLS:
        db.execute(ddl)
    for column, definition in (
        ("takeover_boundary_at", "takeover_boundary_at DATETIME(6) NULL"),
        ("takeover_identity_digest",
         "takeover_identity_digest VARCHAR(64) NULL"),
        ("takeover_absorbed_total",
         "takeover_absorbed_total BIGINT NULL"),
    ):
        _g102_add_column(db, "migration_batches", column, definition)


def verify_g106_b6_schema(db):
    """Startup gate for the G1-06 B6 v32 objects."""
    prefix = "G1-06 B6 migration v32 blocked: "
    missing = []
    for table in G106_B6_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G106_B6_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G106_B6_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G106_B6_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    return True


# ---- G1-06 B7 (spec section 12) migration v33 objects ----------------
# Module A owns this migration for the whole batch (build brief
# section 3.1): account_mapping_rules (12.3), journal_lines (12.2),
# journal_export_batches (12.4) and opening_accounting_scopes
# (12.5 / 21.3 M-120). Purely additive, guarded.

G106_B7_NEW_TABLES = (
    "account_mapping_rules", "journal_lines", "journal_export_batches",
    "opening_accounting_scopes",
)

ACCOUNT_MAPPING_RULES_DDL = """
CREATE TABLE IF NOT EXISTS account_mapping_rules (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT NOT NULL, updated_by INT,
    rule_code VARCHAR(32) NOT NULL,
    version INT NOT NULL DEFAULT 1,
    source_kind VARCHAR(32) NOT NULL,
    fund_category VARCHAR(32) NULL,
    applies_to_all_fund_categories TINYINT NOT NULL DEFAULT 0,
    debit_account_code VARCHAR(16) NOT NULL,
    debit_account_name VARCHAR(120) NOT NULL,
    debit_sub_name VARCHAR(120) NULL,
    credit_account_code VARCHAR(16) NOT NULL,
    credit_account_name VARCHAR(120) NOT NULL,
    credit_sub_name VARCHAR(120) NULL,
    tax_category VARCHAR(32) NULL,
    debit_tax_category VARCHAR(32) NULL,
    credit_tax_category VARCHAR(32) NULL,
    summary_template VARCHAR(200) NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
    effective_from DATE NOT NULL,
    effective_to DATE NULL,
    UNIQUE (tenant_id, rule_code, version),
    CONSTRAINT ck_amr_status CHECK (status IN ('ACTIVE', 'INACTIVE'))
) ENGINE=InnoDB;
"""

JOURNAL_LINES_DDL = """
CREATE TABLE IF NOT EXISTS journal_lines (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT NOT NULL,
    canonical_fact_key VARCHAR(191) NOT NULL,
    fact_key VARCHAR(191) NOT NULL,
    source_entity VARCHAR(64) NOT NULL,
    source_id BIGINT NOT NULL,
    presentation_kind VARCHAR(32) NOT NULL,
    source_kind VARCHAR(32) NOT NULL,
    correction_seq INT NOT NULL DEFAULT 0,
    correction_event_key VARCHAR(191) NULL,
    rule_id BIGINT NOT NULL,
    rule_version INT NOT NULL,
    journal_date DATE NOT NULL,
    debit_account_code VARCHAR(16) NOT NULL,
    debit_account_name VARCHAR(120) NOT NULL,
    debit_sub_name VARCHAR(120) NULL,
    debit_tax_category VARCHAR(32) NULL,
    debit_tax_amount BIGINT NULL,
    credit_account_code VARCHAR(16) NOT NULL,
    credit_account_name VARCHAR(120) NOT NULL,
    credit_sub_name VARCHAR(120) NULL,
    credit_tax_category VARCHAR(32) NULL,
    credit_tax_amount BIGINT NULL,
    amount BIGINT NOT NULL,
    summary VARCHAR(200) NULL,
    export_batch_id BIGINT NULL,
    reversal_of_line_id BIGINT NULL,
    UNIQUE (tenant_id, canonical_fact_key),
    UNIQUE (tenant_id, fact_key, correction_event_key),
    KEY idx_jl_batch (tenant_id, export_batch_id),
    KEY idx_jl_kind_date (tenant_id, source_kind, journal_date)
) ENGINE=InnoDB;
"""

JOURNAL_EXPORT_BATCHES_DDL = """
CREATE TABLE IF NOT EXISTS journal_export_batches (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    created_by INT, updated_by INT, version INT NOT NULL DEFAULT 1,
    batch_code VARCHAR(32) NOT NULL,
    mode VARCHAR(16) NOT NULL DEFAULT 'NORMAL',
    period_month VARCHAR(7) NULL,
    format VARCHAR(16) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'DRAFT',
    total_debit BIGINT NOT NULL DEFAULT 0,
    total_credit BIGINT NOT NULL DEFAULT 0,
    coverage_json JSON NULL,
    exclusions_json JSON NULL,
    file_id BIGINT NULL,
    scope_identity VARCHAR(64) NULL,
    generated_by INT NOT NULL,
    confirmed_by INT NULL,
    confirmed_at DATETIME(6) NULL,
    UNIQUE (tenant_id, batch_code),
    CONSTRAINT ck_jeb_status CHECK
        (status IN ('DRAFT', 'CONFIRMED', 'EXPORTED', 'SUPERSEDED',
                    'FAILED')),
    CONSTRAINT ck_jeb_mode CHECK (mode IN ('NORMAL', 'OPENING'))
) ENGINE=InnoDB;
"""

OPENING_ACCOUNTING_SCOPES_DDL = """
CREATE TABLE IF NOT EXISTS opening_accounting_scopes (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id INT NOT NULL DEFAULT 1,
    updated_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    updated_by INT NOT NULL,
    scope_identity VARCHAR(64) NOT NULL,
    object_key VARCHAR(191) NOT NULL,
    entered_flag TINYINT NOT NULL DEFAULT 0,
    evidence_file_id BIGINT NULL,
    version INT NOT NULL DEFAULT 1,
    UNIQUE (scope_identity, object_key)
) ENGINE=InnoDB;
"""

G106_B7_CUSTOM_DDLS = (
    ACCOUNT_MAPPING_RULES_DDL, JOURNAL_LINES_DDL,
    JOURNAL_EXPORT_BATCHES_DDL, OPENING_ACCOUNTING_SCOPES_DDL,
)

G106_B7_COLUMN_SPECS = (
    ("account_mapping_rules", "rule_code", "varchar(32)", "NO"),
    ("account_mapping_rules", "version", "int", "NO"),
    ("account_mapping_rules", "source_kind", "varchar(32)", "NO"),
    ("account_mapping_rules", "fund_category", "varchar(32)", "YES"),
    ("account_mapping_rules", "applies_to_all_fund_categories",
     "tinyint", "NO"),
    ("account_mapping_rules", "debit_account_code", "varchar(16)", "NO"),
    ("account_mapping_rules", "debit_account_name", "varchar(120)", "NO"),
    ("account_mapping_rules", "debit_sub_name", "varchar(120)", "YES"),
    ("account_mapping_rules", "credit_account_code", "varchar(16)", "NO"),
    ("account_mapping_rules", "credit_account_name", "varchar(120)",
     "NO"),
    ("account_mapping_rules", "credit_sub_name", "varchar(120)", "YES"),
    ("account_mapping_rules", "tax_category", "varchar(32)", "YES"),
    ("account_mapping_rules", "debit_tax_category", "varchar(32)", "YES"),
    ("account_mapping_rules", "credit_tax_category", "varchar(32)",
     "YES"),
    ("account_mapping_rules", "summary_template", "varchar(200)", "YES"),
    ("account_mapping_rules", "status", "varchar(16)", "NO"),
    ("account_mapping_rules", "effective_from", "date", "NO"),
    ("account_mapping_rules", "effective_to", "date", "YES"),
    ("account_mapping_rules", "created_by", "int", "NO"),
    ("journal_lines", "canonical_fact_key", "varchar(191)", "NO"),
    ("journal_lines", "fact_key", "varchar(191)", "NO"),
    ("journal_lines", "source_entity", "varchar(64)", "NO"),
    ("journal_lines", "source_id", "bigint", "NO"),
    ("journal_lines", "presentation_kind", "varchar(32)", "NO"),
    ("journal_lines", "source_kind", "varchar(32)", "NO"),
    ("journal_lines", "correction_seq", "int", "NO"),
    ("journal_lines", "correction_event_key", "varchar(191)", "YES"),
    ("journal_lines", "rule_id", "bigint", "NO"),
    ("journal_lines", "rule_version", "int", "NO"),
    ("journal_lines", "journal_date", "date", "NO"),
    ("journal_lines", "debit_account_code", "varchar(16)", "NO"),
    ("journal_lines", "debit_account_name", "varchar(120)", "NO"),
    ("journal_lines", "debit_sub_name", "varchar(120)", "YES"),
    ("journal_lines", "debit_tax_category", "varchar(32)", "YES"),
    ("journal_lines", "debit_tax_amount", "bigint", "YES"),
    ("journal_lines", "credit_account_code", "varchar(16)", "NO"),
    ("journal_lines", "credit_account_name", "varchar(120)", "NO"),
    ("journal_lines", "credit_sub_name", "varchar(120)", "YES"),
    ("journal_lines", "credit_tax_category", "varchar(32)", "YES"),
    ("journal_lines", "credit_tax_amount", "bigint", "YES"),
    ("journal_lines", "amount", "bigint", "NO"),
    ("journal_lines", "summary", "varchar(200)", "YES"),
    ("journal_lines", "export_batch_id", "bigint", "YES"),
    ("journal_lines", "reversal_of_line_id", "bigint", "YES"),
    ("journal_lines", "created_by", "int", "NO"),
    ("journal_export_batches", "batch_code", "varchar(32)", "NO"),
    ("journal_export_batches", "mode", "varchar(16)", "NO"),
    ("journal_export_batches", "period_month", "varchar(7)", "YES"),
    ("journal_export_batches", "format", "varchar(16)", "NO"),
    ("journal_export_batches", "status", "varchar(16)", "NO"),
    ("journal_export_batches", "total_debit", "bigint", "NO"),
    ("journal_export_batches", "total_credit", "bigint", "NO"),
    ("journal_export_batches", "coverage_json", "json", "YES"),
    ("journal_export_batches", "exclusions_json", "json", "YES"),
    ("journal_export_batches", "file_id", "bigint", "YES"),
    ("journal_export_batches", "scope_identity", "varchar(64)", "YES"),
    ("journal_export_batches", "generated_by", "int", "NO"),
    ("journal_export_batches", "confirmed_by", "int", "YES"),
    ("journal_export_batches", "confirmed_at", "datetime(6)", "YES"),
    ("opening_accounting_scopes", "tenant_id", "int", "NO"),
    ("opening_accounting_scopes", "scope_identity", "varchar(64)", "NO"),
    ("opening_accounting_scopes", "object_key", "varchar(191)", "NO"),
    ("opening_accounting_scopes", "entered_flag", "tinyint", "NO"),
    ("opening_accounting_scopes", "evidence_file_id", "bigint", "YES"),
    ("opening_accounting_scopes", "version", "int", "NO"),
    ("opening_accounting_scopes", "updated_by", "int", "NO"),
    ("opening_accounting_scopes", "updated_at", "datetime(6)", "NO"),
)

G106_B7_UNIQUES = (
    ("account_mapping_rules", ("tenant_id", "rule_code", "version")),
    ("journal_lines", ("tenant_id", "canonical_fact_key")),
    ("journal_lines", ("tenant_id", "fact_key", "correction_event_key")),
    ("journal_export_batches", ("tenant_id", "batch_code")),
    ("opening_accounting_scopes", ("scope_identity", "object_key")),
)

G106_B7_NAMED_CHECKS = (
    ("account_mapping_rules", "ck_amr_status"),
    ("journal_export_batches", "ck_jeb_status"),
    ("journal_export_batches", "ck_jeb_mode"),
)


def add_g106_b7_schema(db):
    """G1-06 B7 migration v33 (module A ownership, build brief
    section 3.1): the four section 12 tables. Additive only, guarded,
    no backfill."""
    for ddl in G106_B7_CUSTOM_DDLS:
        db.execute(ddl)


def verify_g106_b7_schema(db):
    """Startup gate for the G1-06 B7 v33 objects."""
    prefix = "G1-06 B7 migration v33 blocked: "
    missing = []
    for table in G106_B7_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G106_B7_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G106_B7_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G106_B7_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    return True




# ---- G1-06 B8 (spec section 14) migration v34 objects ----------------
# Module A owns this migration for the whole batch (build brief
# section 3): portal_enablement (14, with the B8-C-2 row-kind form:
# ENABLEMENT / INVITATION / BINDING rows in one table),
# data_classification_registry (15.1), export_packages (15.3),
# support_tickets / support_ticket_replies (16.2), incident_notices
# (16.3), audit_anchors / anchor_triggers (17). Purely additive,
# guarded. The DDL below is the build brief section 3 canonical text.

G106_B8_NEW_TABLES = (
    "portal_enablement", "data_classification_registry",
    "export_packages", "support_tickets", "support_ticket_replies",
    "incident_notices", "audit_anchors", "anchor_triggers",
)

PORTAL_ENABLEMENT_DDL = """
CREATE TABLE IF NOT EXISTS portal_enablement (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  row_kind VARCHAR(24) NOT NULL,
  enablement_key INT NULL,
  decision VARCHAR(16) NULL,
  decided_by INT NULL,
  decided_at DATETIME NULL,
  checklist JSON NULL,
  evidence_file_id INT NULL,
  premise_digests JSON NULL,
  suspension_reason VARCHAR(300) NULL,
  party_id INT NULL,
  contract_id INT NULL,
  credential_hash CHAR(64) NULL,
  invitation_status VARCHAR(16) NULL,
  issued_by INT NULL,
  issued_at DATETIME NULL,
  expires_at DATETIME NULL,
  previous_invitation_id BIGINT NULL,
  active_key VARCHAR(80) NULL,
  bound_user_id INT NULL,
  invitation_id BIGINT NULL,
  binding_status VARCHAR(16) NULL,
  bound_at DATETIME NULL,
  version INT NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_portal_enablement_row (enablement_key),
  UNIQUE KEY uq_portal_invitation_active (tenant_id, party_id, active_key),
  INDEX idx_portal_party (tenant_id, party_id, row_kind)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

DATA_CLASSIFICATION_REGISTRY_DDL = """
CREATE TABLE IF NOT EXISTS data_classification_registry (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  table_name VARCHAR(120) NOT NULL,
  classification VARCHAR(24) NOT NULL,
  excluded_fields JSON NULL,
  basis VARCHAR(500) NOT NULL,
  registered_by INT NOT NULL,
  approved_by INT NULL,
  status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
  version INT NOT NULL,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_classification_version (tenant_id, table_name, version),
  INDEX idx_classification_table (tenant_id, table_name, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

EXPORT_PACKAGES_DDL = """
CREATE TABLE IF NOT EXISTS export_packages (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  package_code VARCHAR(32) NOT NULL,
  requested_by INT NOT NULL,
  approved_by INT NULL,
  reason VARCHAR(500) NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'REQUESTED',
  designated_downloader_id INT NULL,
  manifest_file_id INT NULL,
  archive_file_id INT NULL,
  snapshot_at DATETIME NULL,
  pinned_file_ids JSON NULL,
  expires_at DATETIME NULL,
  delivered_by INT NULL,
  delivered_at DATETIME NULL,
  execution_key VARCHAR(200) NULL,
  version INT NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_export_package_code (tenant_id, package_code),
  INDEX idx_export_status (tenant_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

SUPPORT_TICKETS_DDL = """
CREATE TABLE IF NOT EXISTS support_tickets (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  ticket_code VARCHAR(32) NOT NULL,
  category VARCHAR(24) NOT NULL,
  title VARCHAR(200) NOT NULL,
  body TEXT NOT NULL,
  related_refs JSON NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'OPEN',
  assignee INT NULL,
  customer_visibility VARCHAR(16) NOT NULL DEFAULT 'ALL',
  internal_note TEXT NULL,
  created_by INT NOT NULL,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_ticket_code (tenant_id, ticket_code),
  INDEX idx_ticket_status (tenant_id, status, assignee)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

SUPPORT_TICKET_REPLIES_DDL = """
CREATE TABLE IF NOT EXISTS support_ticket_replies (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  ticket_id BIGINT NOT NULL,
  speaker_user_id INT NOT NULL,
  speaker_role VARCHAR(40) NOT NULL,
  body TEXT NOT NULL,
  attachment_file_id INT NULL,
  created_at DATETIME NOT NULL,
  INDEX idx_reply_ticket (ticket_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

INCIDENT_NOTICES_DDL = """
CREATE TABLE IF NOT EXISTS incident_notices (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  notice_key VARCHAR(64) NOT NULL,
  title VARCHAR(200) NOT NULL,
  body TEXT NOT NULL,
  severity VARCHAR(16) NOT NULL,
  status VARCHAR(16) NOT NULL,
  effective_from DATETIME NULL,
  effective_to DATETIME NULL,
  visible_scope VARCHAR(24) NOT NULL,
  visible_tenants JSON NULL,
  source VARCHAR(16) NOT NULL,
  signature VARCHAR(512) NULL,
  supersedes_id BIGINT NULL,
  created_by INT NULL,
  created_at DATETIME NOT NULL,
  INDEX idx_notice_key (tenant_id, notice_key, id),
  INDEX idx_notice_display (tenant_id, source, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

AUDIT_ANCHORS_DDL = """
CREATE TABLE IF NOT EXISTS audit_anchors (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  chain_id VARCHAR(120) NOT NULL,
  anchor_request_id VARCHAR(120) NOT NULL,
  last_event_seq BIGINT NOT NULL,
  chain_head_hash CHAR(64) NOT NULL,
  snapshot_at DATETIME NOT NULL,
  anchored_at DATETIME NULL,
  environment_id VARCHAR(120) NOT NULL,
  anchor_storage_ref VARCHAR(300) NULL,
  trigger_kind VARCHAR(24) NOT NULL,
  status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
  failure_reason TEXT NULL,
  attempt_no INT NOT NULL DEFAULT 1,
  next_retry_at DATETIME NULL,
  channel VARCHAR(64) NOT NULL DEFAULT 'main',
  version INT NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_anchor_request (tenant_id, anchor_request_id),
  INDEX idx_anchor_chain (tenant_id, chain_id, last_event_seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

ANCHOR_TRIGGERS_DDL = """
CREATE TABLE IF NOT EXISTS anchor_triggers (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  trigger_kind VARCHAR(24) NOT NULL,
  target_ref VARCHAR(300) NULL,
  idempotency_key VARCHAR(200) NOT NULL,
  process_status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
  result_summary JSON NULL,
  created_at DATETIME NOT NULL,
  processed_at DATETIME NULL,
  UNIQUE KEY uq_anchor_trigger_key (tenant_id, idempotency_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

G106_B8_CUSTOM_DDLS = (
    PORTAL_ENABLEMENT_DDL, DATA_CLASSIFICATION_REGISTRY_DDL,
    EXPORT_PACKAGES_DDL, SUPPORT_TICKETS_DDL, SUPPORT_TICKET_REPLIES_DDL,
    INCIDENT_NOTICES_DDL, AUDIT_ANCHORS_DDL, ANCHOR_TRIGGERS_DDL,
)

G106_B8_COLUMN_SPECS = (
    ("portal_enablement", "tenant_id", "int", "NO"),
    ("portal_enablement", "row_kind", "varchar(24)", "NO"),
    ("portal_enablement", "enablement_key", "int", "YES"),
    ("portal_enablement", "decision", "varchar(16)", "YES"),
    ("portal_enablement", "decided_by", "int", "YES"),
    ("portal_enablement", "decided_at", "datetime", "YES"),
    ("portal_enablement", "checklist", "json", "YES"),
    ("portal_enablement", "evidence_file_id", "int", "YES"),
    ("portal_enablement", "premise_digests", "json", "YES"),
    ("portal_enablement", "suspension_reason", "varchar(300)", "YES"),
    ("portal_enablement", "party_id", "int", "YES"),
    ("portal_enablement", "contract_id", "int", "YES"),
    ("portal_enablement", "credential_hash", "char(64)", "YES"),
    ("portal_enablement", "invitation_status", "varchar(16)", "YES"),
    ("portal_enablement", "issued_by", "int", "YES"),
    ("portal_enablement", "issued_at", "datetime", "YES"),
    ("portal_enablement", "expires_at", "datetime", "YES"),
    ("portal_enablement", "previous_invitation_id", "bigint", "YES"),
    ("portal_enablement", "active_key", "varchar(80)", "YES"),
    ("portal_enablement", "bound_user_id", "int", "YES"),
    ("portal_enablement", "invitation_id", "bigint", "YES"),
    ("portal_enablement", "binding_status", "varchar(16)", "YES"),
    ("portal_enablement", "bound_at", "datetime", "YES"),
    ("portal_enablement", "version", "int", "NO"),
    ("portal_enablement", "created_at", "datetime", "NO"),
    ("portal_enablement", "updated_at", "datetime", "NO"),
    ("data_classification_registry", "tenant_id", "int", "NO"),
    ("data_classification_registry", "table_name", "varchar(120)", "NO"),
    ("data_classification_registry", "classification", "varchar(24)",
     "NO"),
    ("data_classification_registry", "excluded_fields", "json", "YES"),
    ("data_classification_registry", "basis", "varchar(500)", "NO"),
    ("data_classification_registry", "registered_by", "int", "NO"),
    ("data_classification_registry", "approved_by", "int", "YES"),
    ("data_classification_registry", "status", "varchar(20)", "NO"),
    ("data_classification_registry", "version", "int", "NO"),
    ("data_classification_registry", "created_at", "datetime", "NO"),
    ("data_classification_registry", "updated_at", "datetime", "NO"),
    ("export_packages", "tenant_id", "int", "NO"),
    ("export_packages", "package_code", "varchar(32)", "NO"),
    ("export_packages", "requested_by", "int", "NO"),
    ("export_packages", "approved_by", "int", "YES"),
    ("export_packages", "reason", "varchar(500)", "NO"),
    ("export_packages", "status", "varchar(16)", "NO"),
    ("export_packages", "designated_downloader_id", "int", "YES"),
    ("export_packages", "manifest_file_id", "int", "YES"),
    ("export_packages", "archive_file_id", "int", "YES"),
    ("export_packages", "snapshot_at", "datetime", "YES"),
    ("export_packages", "pinned_file_ids", "json", "YES"),
    ("export_packages", "expires_at", "datetime", "YES"),
    ("export_packages", "delivered_by", "int", "YES"),
    ("export_packages", "delivered_at", "datetime", "YES"),
    ("export_packages", "execution_key", "varchar(200)", "YES"),
    ("export_packages", "version", "int", "NO"),
    ("export_packages", "created_at", "datetime", "NO"),
    ("export_packages", "updated_at", "datetime", "NO"),
    ("support_tickets", "tenant_id", "int", "NO"),
    ("support_tickets", "ticket_code", "varchar(32)", "NO"),
    ("support_tickets", "category", "varchar(24)", "NO"),
    ("support_tickets", "title", "varchar(200)", "NO"),
    ("support_tickets", "body", "text", "NO"),
    ("support_tickets", "related_refs", "json", "YES"),
    ("support_tickets", "status", "varchar(16)", "NO"),
    ("support_tickets", "assignee", "int", "YES"),
    ("support_tickets", "customer_visibility", "varchar(16)", "NO"),
    ("support_tickets", "internal_note", "text", "YES"),
    ("support_tickets", "created_by", "int", "NO"),
    ("support_tickets", "created_at", "datetime", "NO"),
    ("support_tickets", "updated_at", "datetime", "NO"),
    ("support_ticket_replies", "tenant_id", "int", "NO"),
    ("support_ticket_replies", "ticket_id", "bigint", "NO"),
    ("support_ticket_replies", "speaker_user_id", "int", "NO"),
    ("support_ticket_replies", "speaker_role", "varchar(40)", "NO"),
    ("support_ticket_replies", "body", "text", "NO"),
    ("support_ticket_replies", "attachment_file_id", "int", "YES"),
    ("support_ticket_replies", "created_at", "datetime", "NO"),
    ("incident_notices", "tenant_id", "int", "NO"),
    ("incident_notices", "notice_key", "varchar(64)", "NO"),
    ("incident_notices", "title", "varchar(200)", "NO"),
    ("incident_notices", "body", "text", "NO"),
    ("incident_notices", "severity", "varchar(16)", "NO"),
    ("incident_notices", "status", "varchar(16)", "NO"),
    ("incident_notices", "effective_from", "datetime", "YES"),
    ("incident_notices", "effective_to", "datetime", "YES"),
    ("incident_notices", "visible_scope", "varchar(24)", "NO"),
    ("incident_notices", "visible_tenants", "json", "YES"),
    ("incident_notices", "source", "varchar(16)", "NO"),
    ("incident_notices", "signature", "varchar(512)", "YES"),
    ("incident_notices", "supersedes_id", "bigint", "YES"),
    ("incident_notices", "created_by", "int", "YES"),
    ("incident_notices", "created_at", "datetime", "NO"),
    ("audit_anchors", "tenant_id", "int", "NO"),
    ("audit_anchors", "chain_id", "varchar(120)", "NO"),
    ("audit_anchors", "anchor_request_id", "varchar(120)", "NO"),
    ("audit_anchors", "last_event_seq", "bigint", "NO"),
    ("audit_anchors", "chain_head_hash", "char(64)", "NO"),
    ("audit_anchors", "snapshot_at", "datetime", "NO"),
    ("audit_anchors", "anchored_at", "datetime", "YES"),
    ("audit_anchors", "environment_id", "varchar(120)", "NO"),
    ("audit_anchors", "anchor_storage_ref", "varchar(300)", "YES"),
    ("audit_anchors", "trigger_kind", "varchar(24)", "NO"),
    ("audit_anchors", "status", "varchar(20)", "NO"),
    ("audit_anchors", "failure_reason", "text", "YES"),
    ("audit_anchors", "attempt_no", "int", "NO"),
    ("audit_anchors", "next_retry_at", "datetime", "YES"),
    ("audit_anchors", "channel", "varchar(64)", "NO"),
    ("audit_anchors", "version", "int", "NO"),
    ("audit_anchors", "created_at", "datetime", "NO"),
    ("audit_anchors", "updated_at", "datetime", "NO"),
    ("anchor_triggers", "tenant_id", "int", "NO"),
    ("anchor_triggers", "trigger_kind", "varchar(24)", "NO"),
    ("anchor_triggers", "target_ref", "varchar(300)", "YES"),
    ("anchor_triggers", "idempotency_key", "varchar(200)", "NO"),
    ("anchor_triggers", "process_status", "varchar(16)", "NO"),
    ("anchor_triggers", "result_summary", "json", "YES"),
    ("anchor_triggers", "created_at", "datetime", "NO"),
    ("anchor_triggers", "processed_at", "datetime", "YES"),
)

G106_B8_UNIQUES = (
    ("portal_enablement", ("enablement_key",)),
    ("portal_enablement", ("tenant_id", "party_id", "active_key")),
    ("data_classification_registry",
     ("tenant_id", "table_name", "version")),
    ("export_packages", ("tenant_id", "package_code")),
    ("support_tickets", ("tenant_id", "ticket_code")),
    ("audit_anchors", ("tenant_id", "anchor_request_id")),
    ("anchor_triggers", ("tenant_id", "idempotency_key")),
)

G106_B8_INDEXES = (
    ("portal_enablement", "idx_portal_party"),
    ("data_classification_registry", "idx_classification_table"),
    ("export_packages", "idx_export_status"),
    ("support_tickets", "idx_ticket_status"),
    ("support_ticket_replies", "idx_reply_ticket"),
    ("incident_notices", "idx_notice_key"),
    ("incident_notices", "idx_notice_display"),
    ("audit_anchors", "idx_anchor_chain"),
)


def add_g106_b8_schema(db):
    """G1-06 B8 migration v34 (module A ownership, build brief
    section 3): the eight section 14-17 tables. Additive only,
    guarded, no backfill."""
    for ddl in G106_B8_CUSTOM_DDLS:
        db.execute(ddl)


def verify_g106_b8_schema(db):
    """Startup gate for the G1-06 B8 v34 objects."""
    prefix = "G1-06 B8 migration v34 blocked: "
    missing = []
    for table in G106_B8_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G106_B8_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G106_B8_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, index_name in G106_B8_INDEXES:
        if not _g102_index_exists(db, table, index_name):
            raise RuntimeError(prefix + f"missing INDEX {index_name} "
                               f"on {table}")
    return True


# ---- G1-06 B9 migration v35 -------------------------------------------
# Purely additive: onboarding_plans.completion_report_file_id, the
# section 21.2 FILE_ID reference for the onboarding completion report
# (B9-C-10 partial activation; acceptance record 15.4). The type
# follows the existing FILE_ID columns that reference stored_files
# (file_links.file_id, migration_batch_items.evidence_file_id):
# BIGINT, nullable, no backfill -- existing rows start NULL.

G106_B9_COLUMN_SPECS = (
    ("onboarding_plans", "completion_report_file_id", "bigint", "YES"),
)


def add_g106_b9_schema(db):
    """G1-06 B9 migration v35: the completion_report_file_id column
    on onboarding_plans (spec 21.2). Additive only, guarded."""
    _g102_add_column(db, "onboarding_plans",
                     "completion_report_file_id",
                     "completion_report_file_id BIGINT NULL")


def verify_g106_b9_schema(db):
    """Startup gate for the G1-06 B9 v35 objects."""
    prefix = "G1-06 B9 migration v35 blocked: "
    for table, column, col_type, nullable in G106_B9_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    return True


def add_g106_b5_schema(db):
    """G1-06 B5 migration v31 (module A ownership, build brief
    section 3): the disposition record columns on import_staging_rows
    (pre-ruling C-5), the dry-run report metadata table (C-6), the
    control-snapshot table (C-7), the procedure completion records
    (C-2), the reconciliation report table (spec 10.3) and the
    registration-revocation fields on the five master entity tables
    (spec 9.5 / INV-L; the physical table names buildings / units /
    parties / management_contracts / leases were confirmed against
    TABLE_DEFINITIONS by module A's own survey -- road 3's survey
    had not arrived when v31 was fixed, see the module A report).
    Additive only, guarded, no backfill: existing rows start NULL."""
    for ddl in G106_B5_CUSTOM_DDLS:
        db.execute(ddl)
    db.execute(_create_table(
        "procedure_completion_records",
        TABLE_DEFINITIONS["procedure_completion_records"]))
    for column, definition in (
        ("disposition_by", "disposition_by INT NULL"),
        ("disposition_at", "disposition_at DATETIME(6) NULL"),
        ("disposition_note", "disposition_note TEXT NULL"),
        ("disposition_target_codes",
         "disposition_target_codes JSON NULL"),
    ):
        _g102_add_column(db, "import_staging_rows", column, definition)
    for table in G106_B5_REVOCATION_TABLES:
        _g102_add_column(db, table, "registration_revoked_at",
                         "registration_revoked_at DATETIME(6) NULL")
        _g102_add_column(db, table, "registration_revoked_by",
                         "registration_revoked_by INT NULL")
        _g102_add_column(db, table, "registration_revoked_reason",
                         "registration_revoked_reason VARCHAR(255) NULL")


def verify_g106_b5_schema(db):
    """Startup gate for the G1-06 B5 v31 objects (same discipline as
    the B1-B4 gates)."""
    prefix = "G1-06 B5 migration v31 blocked: "
    missing = []
    for table in G106_B5_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G106_B5_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G106_B5_UNIQUES:
        _g104_require_unique(db, table, cols)
    for table, check_name in G106_B5_NAMED_CHECKS:
        if not _g105_check_exists(db, table, check_name):
            raise RuntimeError(prefix + f"missing CHECK {check_name} "
                               f"on {table}")
    if not _g102_index_exists(db, "procedure_completion_records",
                              "idx_pcr_lookup"):
        raise RuntimeError(prefix + "missing INDEX idx_pcr_lookup "
                           "on procedure_completion_records")
    return True


# ---- G1-07 FIX-C migration v36 -----------------------------------------
# F-X2-4: the parking entities of G1-07 spec 3.2 / M-015 -- the lot
# master (parking_lots) and parking contracts (parking_contracts) --
# did not exist in the product at all (259 tables, zero parking
# tables/columns). Purely additive: two new tables created from
# TABLE_DEFINITIONS (the same _create_table shape every other master
# entity uses, revocation columns included from birth, cf. the B5
# v31 revocation-column precedent). No existing table is altered.

G107_FIXC_NEW_TABLES = ("parking_lots", "parking_contracts")

G107_FIXC_COLUMN_SPECS = (
    ("parking_lots", "lot_code", "varchar(40)", "NO"),
    ("parking_lots", "building_id", "bigint", "NO"),
    ("parking_lots", "monthly_rent", "bigint", "NO"),
    ("parking_lots", "status", "varchar(24)", "NO"),
    ("parking_contracts", "contract_code", "varchar(40)", "NO"),
    ("parking_contracts", "parking_lot_id", "bigint", "NO"),
    ("parking_contracts", "tenant_party_id", "bigint", "NO"),
    ("parking_contracts", "start_date", "date", "NO"),
    ("parking_contracts", "end_date", "date", "YES"),
    ("parking_contracts", "monthly_rent", "bigint", "NO"),
    ("parking_contracts", "status", "varchar(24)", "NO"),
)

G107_FIXC_UNIQUES = (
    ("parking_lots", ("tenant_id", "lot_code")),
    ("parking_contracts", ("tenant_id", "contract_code")),
)


def add_g107_fixc_schema(db):
    """G1-07 FIX-C migration v36: parking_lots + parking_contracts
    (spec 3.2 / M-015). Additive only, guarded (CREATE TABLE IF NOT
    EXISTS via _create_table)."""
    for table in G107_FIXC_NEW_TABLES:
        db.execute(_create_table(table, TABLE_DEFINITIONS[table]))


def verify_g107_fixc_schema(db):
    """Startup gate for the G1-07 FIX-C v36 objects."""
    prefix = "G1-07 FIX-C migration v36 blocked: "
    missing = []
    for table in G107_FIXC_NEW_TABLES:
        row = db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone()
        if row is None:
            missing.append(f"table {table}")
    if missing:
        raise RuntimeError(prefix + "missing schema objects: "
                           + ", ".join(missing))
    for table, column, col_type, nullable in G107_FIXC_COLUMN_SPECS:
        _g104_require_column_exact(db, table, column, col_type,
                                   nullable)
    for table, cols in G107_FIXC_UNIQUES:
        _g104_require_unique(db, table, cols)
    return True


# G1-07 FIX-I migration v37 (F-R5-02): the parking dimension of
# rent_charges. A parking charge is a rent_charges row whose subject is a
# parking contract instead of a lease: parking_contract_id is added,
# lease_id becomes nullable, and CHECK ck_g107_fixi_charge_subject pins
# the subject to exactly one of the two. Additive / relaxing only; no
# existing row is rewritten (every existing row has lease_id NOT NULL,
# so the CHECK holds for all of them).

G107_FIXI_CHECK_NAME = "ck_g107_fixi_charge_subject"
G107_FIXI_CHECK_EXPR = "(lease_id IS NOT NULL) + (parking_contract_id IS NOT NULL) = 1"
G107_FIXI_UNIQUE_NAME = "uq_g107_fixi_parking_recurring"
G107_FIXI_INDEX_NAME = "idx_g107_fixi_parking"


def _g107_fixi_index_with_columns(db, columns, *, unique):
    """True when rent_charges already carries an index over exactly
    these columns (under any name -- a fresh build gets the objects
    from TABLE_DEFINITIONS under MySQL's auto names, an upgraded build
    gets them from this migration under the G107_FIXI names; creating a
    second copy of the same index is avoided either way)."""
    rows = db.execute(
        """SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME, SEQ_IN_INDEX
           FROM information_schema.STATISTICS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='rent_charges'
           ORDER BY INDEX_NAME, SEQ_IN_INDEX""",
    ).fetchall()
    indexes = {}
    for row in rows:
        entry = indexes.setdefault(row["INDEX_NAME"],
                                   [int(row["NON_UNIQUE"]), []])
        entry[1].append(row["COLUMN_NAME"])
    return any(cols == list(columns) and (not unique or non_unique == 0)
               for non_unique, cols in indexes.values())


def add_g107_fixi_schema(db):
    """G1-07 FIX-I migration v37. Idempotent and re-entrant: every step
    is guarded by information_schema so an interrupted run can resume."""
    _g102_add_column(db, "rent_charges", "parking_contract_id",
                     "parking_contract_id BIGINT NULL")
    lease_col = _g102_column_type(db, "rent_charges", "lease_id")
    if lease_col is not None and lease_col["IS_NULLABLE"] != "YES":
        db.execute("ALTER TABLE rent_charges MODIFY COLUMN lease_id BIGINT NULL")
    if not _g107_fixi_index_with_columns(
            db, ("tenant_id", "parking_contract_id", "charge_type_id",
                 "recurring_month"), unique=True):
        db.execute(
            f"ALTER TABLE rent_charges ADD UNIQUE KEY {G107_FIXI_UNIQUE_NAME} "
            "(tenant_id, parking_contract_id, charge_type_id, recurring_month)")
    if not _g107_fixi_index_with_columns(
            db, ("tenant_id", "parking_contract_id"), unique=False):
        db.execute(
            f"ALTER TABLE rent_charges ADD INDEX {G107_FIXI_INDEX_NAME} "
            "(tenant_id, parking_contract_id)")
    _g102_ensure_check(db, "rent_charges", G107_FIXI_CHECK_NAME,
                       G107_FIXI_CHECK_EXPR)


def verify_g107_fixi_schema(db):
    """Startup gate for the G1-07 FIX-I v37 objects (same discipline as
    the FIX-C verify gate): column specs, the parking UNIQUE and the
    subject CHECK (in place and ENFORCED) are verified on every startup."""
    prefix = "G1-07 FIX-I migration v37 blocked: "
    _g104_require_column_exact(db, "rent_charges", "parking_contract_id",
                               "bigint", "YES")
    _g104_require_column_exact(db, "rent_charges", "lease_id",
                               "bigint", "YES")
    _g104_require_unique(db, "rent_charges",
                         ("tenant_id", "parking_contract_id",
                          "charge_type_id", "recurring_month"))
    row = db.execute(
        """SELECT cc.CHECK_CLAUSE, tc.ENFORCED
           FROM information_schema.CHECK_CONSTRAINTS cc
           JOIN information_schema.TABLE_CONSTRAINTS tc
             ON tc.CONSTRAINT_SCHEMA=cc.CONSTRAINT_SCHEMA
            AND tc.CONSTRAINT_NAME=cc.CONSTRAINT_NAME
           WHERE cc.CONSTRAINT_SCHEMA=DATABASE() AND cc.CONSTRAINT_NAME=?""",
        (G107_FIXI_CHECK_NAME,),
    ).fetchone()
    if row is None:
        raise RuntimeError(prefix + f"missing CHECK {G107_FIXI_CHECK_NAME}")
    if _g102_normalize_expr(row["CHECK_CLAUSE"]) != \
            _g102_normalize_expr(G107_FIXI_CHECK_EXPR):
        raise RuntimeError(
            prefix + f"CHECK {G107_FIXI_CHECK_NAME} has clause "
            f"{row['CHECK_CLAUSE']!r}, expected {G107_FIXI_CHECK_EXPR!r}")
    if (row.get("ENFORCED") or "YES") != "YES":
        raise RuntimeError(
            prefix + f"CHECK {G107_FIXI_CHECK_NAME} is NOT ENFORCED")
    return True


def ensure_rental_schema(db):
    db.executescript(RENTAL_SCHEMA)
    db.execute(
        """CREATE TABLE IF NOT EXISTS rental_schema_migrations (
            version INT PRIMARY KEY, applied_at DATETIME NOT NULL
        ) ENGINE=InnoDB"""
    )
    applied = {row["version"] for row in db.execute("SELECT version FROM rental_schema_migrations")}
    for version, migrate in ((1, None), (2, widen_rental_columns),
                             (3, add_g102_columns), (4, backfill_g102),
                             (5, verify_and_extend_g102),
                             (6, add_g103_schema),
                             (7, add_g103_b3_schema),
                             (8, add_g103_b4_schema),
                             (9, add_g103_rw3_schema),
                             (10, add_g103_rw4_schema),
                             (11, add_g103_rw5_schema),
                             (12, add_g103_rw6_schema),
                             (13, add_g103_rw13_schema),
                             (14, add_g104_schema),
                             (15, add_g104_rw3_schema),
                             (16, add_g104_rw4_schema),
                             (17, add_g104_rw6_schema),
                             (18, add_g104_rw6_m13_schema),
                             (19, add_g104_rw6_m20_schema),
                             (20, add_g105_b1_schema),
                             (21, add_g105_b2_schema),
                             (22, add_g105_b3_schema),
                             (23, add_g105_b4_schema),
                             (24, add_g105_b5_schema),
                             (25, add_g105_b6_schema),
                             (26, add_g105_final_schema),
                             (27, add_g106_b1_schema),
                             (28, add_g106_b2_schema),
                             (29, add_g106_b3_schema),
                             (30, add_g106_b4_schema),
                             (31, add_g106_b5_schema),
                             (32, add_g106_b6_schema),
                             (33, add_g106_b7_schema),
                             (34, add_g106_b8_schema),
                             (35, add_g106_b9_schema),
                             (36, add_g107_fixc_schema),
                             (37, add_g107_fixi_schema)):
        if version in applied:
            continue
        if migrate:
            migrate(db)
        db.execute("INSERT INTO rental_schema_migrations VALUES (?, UTC_TIMESTAMP())", (version,))
    # M-24-R1-R1-R1: the v5 schema verification is a STARTUP GATE, not a
    # one-off migration step. It is idempotent by design ("reconciles on
    # every run"), so run it on every startup: a CHECK demoted to NOT
    # ENFORCED or a tampered generated-column expression after migration
    # must refuse startup, not silently serve. (Previously the gate only
    # ran inside the migrations table, so a post-migration tamper was
    # never detected and the refusal test could pass spuriously.)
    verify_and_extend_g102(db)
    # G1-03: same startup-gate discipline for the v6 objects (own verifier,
    # additive only; the v5 gate above is not modified).
    verify_g103_schema(db)
    verify_g103_b3_schema(db)
    verify_g103_b4_schema(db)
    verify_g105_b5_schema(db)
    verify_g105_b6_schema(db)
    verify_g103_rw3_schema(db)
    verify_g103_rw4_schema(db)
    verify_g103_rw5_schema(db)
    verify_g103_rw6_schema(db)
    verify_g103_rw13_schema(db)
    reconcile_g104_stage2c_schema(db)
    verify_g104_schema(db)
    verify_g104_rw3_schema(db)
    verify_g104_rw4_schema(db)
    verify_g104_rw6_schema(db)
    verify_g104_rw6_m13_schema(db)
    verify_g104_rw6_m20_schema(db)
    verify_g105_b1_schema(db)
    verify_g105_b2_schema(db)
    verify_g105_b3_schema(db)
    verify_g105_b4_schema(db)
    verify_g105_final_schema(db)
    verify_g106_b1_schema(db)
    verify_g106_b2_schema(db)
    verify_g106_b3_schema(db)
    verify_g106_b4_schema(db)
    verify_g106_b5_schema(db)
    verify_g106_b6_schema(db)
    verify_g106_b7_schema(db)
    verify_g106_b8_schema(db)
    verify_g106_b9_schema(db)
    verify_g107_fixc_schema(db)
    verify_g107_fixi_schema(db)
    ensure_g105_b4_charge_types(db)
    reconcile_g104_stage2a_schema(db)
    reconcile_g104_stage2b_schema(db)


def check_rental_reset_scope(db, *, existing_tables=None):
    for table in RENTAL_RESET_TABLES:
        if existing_tables is not None and table not in existing_tables:
            continue
        if db.execute(f"SELECT 1 FROM {table} WHERE tenant_id <> ? LIMIT 1", (TENANT_ID,)).fetchone():
            raise HTTPException(409, "サンプル以外の賃貸管理データがあるためリセットできません")


def _month_shift(month, offset):
    year, month_index = divmod(month.year * 12 + month.month - 1 + offset, 12)
    return date(year, month_index + 1, 1)


def seed_rental(db):
    # Lock an existing baseline row until the surrounding transaction commits.
    # This serializes startup seed attempts even when the rental tables are empty.
    staff = db.execute(
        """SELECT id FROM users WHERE role IN ('advisor', 'executive', 'administrator')
           ORDER BY id LIMIT 1 FOR UPDATE"""
    ).fetchone()
    if db.execute(
        "SELECT value_json FROM system_configs WHERE config_key=? FOR UPDATE", (SEED_COMPLETED_KEY,),
    ).fetchone():
        return
    if not staff:
        raise RuntimeError("Rental sample seeding requires a baseline staff account")
    for table in RENTAL_RESET_TABLES:
        # Clear nullable self-references before deleting rows in foreign-key order.
        for column, target in RELATIONSHIPS.get(table, {}).items():
            if target == table:
                db.execute(f"UPDATE {table} SET {column}=NULL WHERE tenant_id=? AND {column} IS NOT NULL",
                           (TENANT_ID,))
        db.execute(f"DELETE FROM {table} WHERE tenant_id=?", (TENANT_ID,))
    staff_id = staff["id"]
    month = datetime.now(JST).date().replace(day=1)
    history = [_month_shift(month, offset) for offset in range(-12, 0)]
    start = history[0]
    stamp = datetime.combine(month, datetime.min.time())
    rng = random.Random(20261126)

    def insert(table, **fields):
        values = dict(tenant_id=TENANT_ID, created_at=stamp, updated_at=stamp, **fields)
        columns = ", ".join(values)
        placeholders = ", ".join("?" for _ in values)
        return db.execute(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", tuple(values.values())).lastrowid

    def party(code, name, kind="individual"):
        return insert("parties", party_code=code, party_type=kind, display_name=name, status="ACTIVE")

    owners = [party(f"OWN-{letter}", f"サンプルオーナー{letter}") for letter in "ABCDEFGHIJKL"]
    for letter, party_id in zip("AB", owners):
        code = f"OW-{letter}"
        name = f"サンプルオーナー{letter}"
        db.execute(
            """INSERT INTO users (name, role, employee_code, public_id, display_name, must_change_password)
               VALUES (?, 'owner', ?, ?, ?, 0)
               ON DUPLICATE KEY UPDATE id=id""",
            (name, code, str(uuid.uuid5(uuid.NAMESPACE_URL, f"sumaiboard:sample:{code}")), name),
        )
        account = db.execute("SELECT id, role FROM users WHERE employee_code=?", (code,)).fetchone()
        if not account or account["role"] != "owner":
            raise RuntimeError(f"Sample owner employee code is already in use: {code}")
        insert("owner_accounts", user_id=account["id"], party_id=party_id)

    contractors = [party(f"VENDOR-{n}", f"サンプル修繕事業者{n}", "company") for n in range(1, 4)]
    guarantor = party("GUARANTOR-1", "サンプル保証事業者", "company")
    charge_rules = {}
    for code, name, beneficiary, tax, refundable, recurring, eligible in (
        ("RENT", "家賃", "OWNER", "EXEMPT", False, True, True),
        ("COMMON_FEE", "共益費", "OWNER", "EXEMPT", False, True, True),
        ("KEY_MONEY", "礼金", "OWNER", "EXEMPT", False, False, True),
        ("DEPOSIT", "敷金", "CUSTODY", "OUT_OF_SCOPE", True, False, False),
        ("RENEWAL", "更新料", "OWNER", "EXEMPT", False, False, True),
        ("RENEWAL_ADMIN", "更新事務手数料", "COMPANY", "TAXABLE", False, False, False),
        ("BROKERAGE", "仲介手数料", "COMPANY", "TAXABLE", False, False, False),
        ("MANAGEMENT", "管理料", "COMPANY", "TAXABLE", False, False, False),
        ("REPAIR", "修繕費", "COST_BEARER", "TAXABLE", False, False, True),
    ):
        rule = dict(beneficiary_type=beneficiary, tax_category=tax, refundable=refundable,
                    recurring=recurring, settlement_eligible=eligible)
        charge_id = insert("charge_types", charge_code=code, charge_name=name, status="ACTIVE", **rule)
        charge_rules[code] = dict(id=charge_id, **rule)

    plans = []
    for letter, rate, vacancy_exempt in (("A", "0.050000", False), ("B", "0.033000", True)):
        rule = dict(plan_code=f"PLAN-{letter}", plan_name=f"サンプルプラン{letter}", plan_version=1,
                    rate=rate, calculation_basis="CASH_COLLECTED", tax_inclusive=True, tax_rate="0.100000",
                    vacancy_exempt=vacancy_exempt, rounding_rule="FLOOR", minimum_fee=0)
        included = ["RENT", "COMMON_FEE"]
        plan_id = insert("fee_plans", **rule, included_charge_types=json.dumps(included),
                         effective_from=start, status="ACTIVE")
        plans.append((plan_id, json.dumps(dict(rule, included_charge_types=included))))

    escrow_id = insert("fund_accounts", account_code="ESCROW", account_name="預り金口座",
                       account_type="OWNER_FUNDS", is_simulated=True, status="ACTIVE")
    insert("fund_accounts", account_code="COMPANY", account_name="自社資金口座",
           account_type="COMPANY_FUNDS", is_simulated=True, status="ACTIVE")

    def ledger(code, contract_id, category, amount, posted, source_type, source_id, group):
        insert("fund_ledger_entries", entry_code=code, transaction_group_id=group,
               fund_account_id=escrow_id, management_contract_id=contract_id, fund_category=category,
               entry_type="RECEIPT", direction="IN", amount=amount, posting_date=posted,
               accounting_month=posted.replace(day=1), source_type=source_type, source_id=source_id)

    vacant = []
    occupied = []
    building_sizes = [5, 5, 8, 6, 8] + [12] * 3 + [11] * 12
    vacancy_buildings = {2, *range(3, 21)}
    for building_number, size in enumerate(building_sizes, start=1):
        if building_number <= 2:
            owner_index = 0
        elif building_number == 3:
            owner_index = 1
        else:
            owner_index = 2 + (building_number - 4) % 10
        owner = owners[owner_index]
        building_id = insert("buildings", building_code=f"BLD-{building_number:02}",
                             building_name=f"サンプル物件 {building_number:02}",
                             address=f"サンプル市見本町 {building_number} 番地（架空）",
                             building_type="APARTMENT", management_start_date=start, status="ACTIVE")
        plan_id, snapshot = plans[owner_index % 2]
        for room in range(1, size + 1):
            code = f"{building_number:02}-{100 + room}"
            fixture = code == "01-101"
            is_vacant = (building_number in vacancy_buildings and room == size) or (
                building_number == 20 and room == size - 1
            )
            rent = 80000 if fixture else rng.randrange(55, 131) * 1000
            common_fee = 5000 if fixture else rng.randrange(3, 9) * 1000
            unit_id = insert("units", building_id=building_id, unit_number=str(100 + room),
                             owner_party_id=owner, floor_number=1, advertised_rent=rent,
                             advertised_common_fee=common_fee, management_status="MANAGED",
                             occupancy_status="VACANT" if is_vacant else "OCCUPIED")
            contract_fields = dict(
                owner_party_id=owner, principal_party_id=owner, payee_party_id=owner,
                acquisition_channel="MANAGEMENT_TRANSFER", assigned_user_id=staff_id, fee_plan_id=plan_id,
                fee_plan_version=1, fee_plan_snapshot=snapshot, charge_rule_snapshot=json.dumps(charge_rules),
                settlement_cutoff_day=31, remittance_day=15, deposit_custodian="COMPANY",
            )
            contract_start = month if fixture else start
            historical_contract = None
            if fixture:
                historical_end = month - timedelta(days=1)
                historical_contract = insert(
                    "management_contracts", contract_code=f"MC-{code}-HISTORY", accepted_date=start,
                    start_date=start, end_date=historical_end, status="ENDED", **contract_fields,
                )
                insert("management_contract_units", management_contract_id=historical_contract,
                       unit_id=unit_id, valid_from=start, valid_to=historical_end)
            contract_id = insert(
                "management_contracts", contract_code=f"MC-{code}", accepted_date=contract_start,
                start_date=contract_start, status="ACTIVE", **contract_fields,
            )
            insert("management_contract_units", management_contract_id=contract_id,
                   unit_id=unit_id, valid_from=contract_start)
            if is_vacant:
                vacant.append((unit_id, rent, common_fee))
                continue

            tenant = party(f"TEN-{code}", f"サンプル入居者 {code}")
            occupied.append((building_id, unit_id, contract_id, tenant))
            application_id = None
            if fixture:
                application_id = insert(
                    "applications", application_code="APP-F03", unit_id=unit_id, applicant_party_id=tenant,
                    application_date=start, application_channel="SAMPLE", desired_move_in_date=start,
                    proposed_rent=rent, proposed_common_fee=common_fee, screening_result="APPROVED",
                    external_procedure_status="RECORDED_SAMPLE", assigned_user_id=staff_id, status="CONTRACTED",
                )
            lease_id = insert(
                "leases", lease_code=f"LEASE-{code}", application_id=application_id, unit_id=unit_id,
                tenant_party_id=tenant, guarantor_party_id=guarantor, contract_type="STANDARD",
                signed_date=start, start_date=start, actual_move_in_date=start, rent_amount=rent,
                common_fee_amount=common_fee, deposit_amount=rent, key_money_amount=0,
                payment_due_day=1, proration_rule="ACTUAL_DAYS_FLOOR",
                external_signature_status="RECORDED_SAMPLE", status="OCCUPIED",
            )
            deposit_id = insert(
                "deposits", lease_id=lease_id, management_contract_id=contract_id, custodian_type="COMPANY",
                agreed_amount=rent, received_amount=rent, refunded_amount=0, transferred_amount=0, status="HELD",
            )
            ledger(f"D-{code}", contract_id, "DEPOSIT", rent, month if fixture else start,
                   "deposit", deposit_id, f"D-{code}")

            for service_month in [*history, month]:
                billing_contract = historical_contract if fixture and service_month < month else contract_id
                suffix = f"{code}-{service_month:%Y%m}"
                paid = (fixture and service_month == month) or rng.random() < 0.93
                payment_id = None
                if paid:
                    payment_id = insert(
                        "payments", payment_code=f"P-{suffix}", received_date=service_month,
                        amount=rent + common_fee, payer_name=f"サンプル入居者 {code}", payer_party_id=tenant,
                        payment_source="TENANT", fund_account_id=escrow_id, management_contract_id=billing_contract,
                        idempotency_key=f"SEED-P-{suffix}", status="ALLOCATED",
                    )
                for charge, amount in (("RENT", rent), ("COMMON_FEE", common_fee)):
                    rule = charge_rules[charge]
                    reference = f"{charge}-{suffix}"
                    charge_id = insert(
                        "rent_charges", charge_code=reference, lease_id=lease_id, management_contract_id=billing_contract,
                        charge_type_id=rule["id"], service_month=service_month, service_from=service_month,
                        service_to=_month_shift(service_month, 1) - timedelta(days=1),
                        due_date=service_month, amount=amount, tax_category=rule["tax_category"], tax_amount=0,
                        beneficiary_snapshot=json.dumps(dict(beneficiary_type="OWNER", owner_party_id=owner)),
                        source_type="MONTHLY_RECURRING", source_reference=reference,
                        status="PAID" if paid else "UNPAID",
                    )
                    if payment_id is not None:
                        allocation_id = insert(
                            "payment_allocations", payment_id=payment_id, charge_id=charge_id,
                            allocation_date=service_month, amount=amount, allocated_by=staff_id,
                            idempotency_key=f"SEED-A-{reference}",
                        )
                        ledger(reference, billing_contract, "OWNER_RENT" if charge == "RENT" else "OWNER_OTHER",
                               amount, service_month, "payment_allocation", allocation_id, f"P-{suffix}")

    payment_id = insert("payments", payment_code="P-UNIDENTIFIED", received_date=month, amount=20000,
                        payer_name="サンプル未確認入金", payment_source="OTHER", fund_account_id=escrow_id,
                        idempotency_key="SEED-UNIDENTIFIED", status="UNALLOCATED")
    ledger("P-UNIDENTIFIED", None, "UNIDENTIFIED", 20000, month, "payment", payment_id, "P-UNIDENTIFIED")

    for index, status in enumerate(("RECEIVED", "SCREENING", "APPROVED"), start=1):
        unit_id, rent, common_fee = vacant[index - 1]
        db.execute("UPDATE units SET occupancy_status=? WHERE tenant_id=? AND id=?",
                   ("CONTRACTING" if status == "APPROVED" else "APPLYING", TENANT_ID, unit_id))
        applicant_id = party(f"APP-PARTY-{index}", f"サンプル申込者 {index}")
        insert("applications", application_code=f"APP-{index:02}", unit_id=unit_id,
               applicant_party_id=applicant_id, application_date=month, application_channel="SAMPLE",
               desired_move_in_date=_month_shift(month, 1), proposed_rent=rent, proposed_common_fee=common_fee,
               screening_result="APPROVED" if status == "APPROVED" else "PENDING",
               external_procedure_status="NOT_STARTED_SAMPLE", assigned_user_id=staff_id, status=status)

    # 25 complaints, 15 work orders (including F03), and six inspections.
    for index in range(25):
        building_id, unit_id, _, tenant = occupied[index * 7]
        received = datetime.combine(history[index % 12], datetime.min.time())
        closed = index % 3 == 2
        insert("complaints", complaint_code=f"CMP-{index + 1:02}", building_id=building_id,
               unit_id=unit_id, reporter_party_id=tenant, received_at=received, category="NOISE",
               urgency="URGENT" if index % 5 == 0 else "NORMAL", description="サンプル騒音相談",
               assigned_user_id=staff_id, resolved_at=received if closed else None,
               resolution_summary="サンプル対応済み" if closed else None,
               status=("OPEN", "IN_PROGRESS", "CLOSED")[index % 3])

    for index in range(15):
        building_id, unit_id, contract_id, _ = occupied[index * 11]
        received = month if index == 0 else history[(index - 1) % 12]
        inspected = index < 6
        if index == 0:
            status = "COST_CONFIRMED"
        else:
            status = "INSPECTED" if inspected else ("RECEIVED", "ESTIMATED", "APPROVED")[index % 3]
        amount = 12000 if index == 0 else rng.randrange(8, 30) * 1000
        approved = inspected or status == "APPROVED"
        work_order_id = insert(
            "work_orders", work_order_code="WO-F03" if index == 0 else f"WO-{index:02}",
            building_id=building_id, unit_id=unit_id, management_contract_id=contract_id,
            received_date=received, category="EQUIPMENT", urgency="NORMAL",
            description="サンプル設備修繕", contractor_party_id=contractors[index % 3], cost_bearer="OWNER",
            estimated_amount=amount if status != "RECEIVED" else None,
            approved_amount=amount if approved else None, approved_by=staff_id if approved else None,
            actual_amount=amount if inspected else None, scheduled_date=received if inspected else None,
            completed_date=received if inspected else None, inspected_date=received if inspected else None,
            inspected_by=staff_id if inspected else None,
            cost_confirmed_at=stamp if index == 0 else None, assigned_user_id=staff_id, status=status,
        )
        if inspected:
            insert("inspections", building_id=building_id, unit_id=unit_id, work_order_id=work_order_id,
                   inspection_type="REPAIR_ACCEPTANCE", inspection_date=received, inspected_by=staff_id, result="PASS")

    db.execute(
        """INSERT INTO system_configs (config_key,value_json,updated_at) VALUES (?,?,UTC_TIMESTAMP())
           ON DUPLICATE KEY UPDATE value_json=VALUES(value_json),updated_at=VALUES(updated_at)""",
        (SEED_COMPLETED_KEY, "1"),
    )
    # G1-02 backfill for freshly seeded data (idempotent; spec 15.1).
    backfill_g102(db)


def rental_summary(db, today):
    month = today.replace(day=1)
    occupancy = db.execute(
        """SELECT COUNT(*) AS managed_units,
                  COALESCE(SUM(EXISTS (
                      SELECT 1 FROM leases l
                      WHERE l.tenant_id=u.tenant_id AND l.unit_id=u.id
                        AND l.status IN ('OCCUPIED', 'TERMINATION_PENDING', 'ENDED')
                        AND l.actual_move_in_date <= ?
                        AND (l.actual_move_out_date IS NULL OR l.actual_move_out_date > ?)
                  )), 0) AS occupied_units
           FROM units u
           WHERE u.tenant_id=? AND EXISTS (
               SELECT 1 FROM management_contract_units cu
               JOIN management_contracts mc ON mc.tenant_id=cu.tenant_id AND mc.id=cu.management_contract_id
               WHERE cu.tenant_id=u.tenant_id AND cu.unit_id=u.id
                 AND cu.valid_from <= ? AND (cu.valid_to IS NULL OR cu.valid_to >= ?)
                 AND mc.start_date <= ? AND (mc.end_date IS NULL OR mc.end_date >= ?)
                 AND mc.status IN ('ACTIVE','ENDED')
           )""",
        (today, today, TENANT_ID, today, today, today, today),
    ).fetchone()
    charges = db.execute(
        """SELECT
               COALESCE(SUM(total.amount),0) AS billed_amount,
               COALESCE(SUM(total.allocated),0) AS allocated_amount,
               COALESCE(SUM(total.amount - total.allocated),0) AS outstanding_amount,
               COUNT(CASE WHEN total.amount > total.allocated THEN 1 END) AS outstanding_charge_count
           FROM (
               SELECT c.id, c.amount, COALESCE(SUM(
                   CASE WHEN a.reversal_of_id IS NULL THEN a.amount ELSE -ABS(a.amount) END
               ), 0) AS allocated
               FROM rent_charges c
               LEFT JOIN payment_allocations a ON a.tenant_id=c.tenant_id AND a.charge_id=c.id
                   AND a.allocation_date <= ?
               WHERE c.tenant_id=? AND c.service_month=? AND c.status <> 'CANCELLED'
               GROUP BY c.id, c.amount
           ) total""",
        (today, TENANT_ID, month),
    ).fetchone()
    counts = db.execute(
        """SELECT
            (SELECT COUNT(*) FROM buildings WHERE tenant_id=?) AS building_count,
            (SELECT COUNT(*) FROM units WHERE tenant_id=?) AS unit_count,
            (SELECT COUNT(*) FROM payments WHERE tenant_id=? AND received_date <= ?
                AND status IN ('UNALLOCATED', 'PARTIALLY_ALLOCATED')) AS unallocated_payment_count,
            (SELECT COUNT(*) FROM complaints WHERE tenant_id=? AND urgency='URGENT'
                AND status IN ('OPEN', 'IN_PROGRESS')) AS urgent_complaint_count,
            (SELECT COUNT(*) FROM work_orders WHERE tenant_id=? AND urgency='URGENT'
                AND status IN ('RECEIVED', 'ESTIMATED', 'APPROVED', 'ARRANGED')) AS urgent_work_order_count,
            (SELECT COUNT(*) FROM owner_settlements WHERE tenant_id=? AND status='SUBMITTED')
                AS pending_settlement_approval_count""",
        (TENANT_ID, TENANT_ID, TENANT_ID, today, TENANT_ID, TENANT_ID, TENANT_ID),
    ).fetchone()
    managed = int(occupancy["managed_units"])
    occupied = int(occupancy["occupied_units"])
    return {
        **counts, **{key: int(value) for key, value in charges.items()},
        "service_month": month, "managed_unit_count": managed, "occupied_unit_count": occupied,
        "occupancy_rate": occupied / managed if managed else 0,
    }


router = APIRouter(prefix="/api/rental")



def derive_charge_rule_snapshot(db, tenant_id):
    """FIX-J (F-R5-03): the one derivation of the per-charge-code rule
    form of charge_rule_snapshot, shared by plan_snapshots (normal
    contract creation), the g106 migration synthesis in
    domain_g106.build_contract_snapshots (WS-A) and the WS-B
    recomposition maintenance endpoint. Semantics are exactly the
    historical plan_snapshots derivation: every ACTIVE charge_types
    row of the tenant in id order becomes
    {charge_code: {id, beneficiary_type, tax_category, refundable,
    recurring, settlement_eligible}} and the BROKERAGE entry alone
    gains settlement_deduction_allowed=False. The fee plan's
    included_charge_types never filters this derivation."""
    rules = db.execute(
        """SELECT id, charge_code, beneficiary_type, tax_category, refundable, recurring, settlement_eligible
           FROM charge_types WHERE tenant_id=? AND status='ACTIVE' ORDER BY id""",
        (tenant_id,),
    ).fetchall()
    charge_rules = {}
    for rule in rules:
        charge_rules[rule["charge_code"]] = {
            "id": rule["id"],
            "beneficiary_type": rule["beneficiary_type"],
            "tax_category": rule["tax_category"],
            "refundable": bool(rule["refundable"]),
            "recurring": bool(rule["recurring"]),
            "settlement_eligible": bool(rule["settlement_eligible"]),
        }
    if "BROKERAGE" in charge_rules:
        charge_rules["BROKERAGE"]["settlement_deduction_allowed"] = False
    return charge_rules


def register_rental_routes(app, connect, require_actor, audit):
    def require_staff(actor=Depends(require_actor)):
        if actor.account_role not in {
            "executive", "administrator", "hq_staff", "store_manager", "advisor", "finance",
        }:
            raise HTTPException(403, "賃貸管理業務へのアクセス権限がありません")
        return actor

    @router.get("/summary", dependencies=[Depends(require_staff)])
    def summary():
        with connect() as db:
            return rental_summary(db, datetime.now(JST).date())

    def require_owner(response: Response, actor=Depends(require_actor)):
        if actor.account_role != "owner":
            raise HTTPException(403, "オーナーマイページへのアクセス権限がありません")
        with connect() as db:
            account = db.execute(
                """SELECT oa.party_id FROM owner_accounts oa
                   JOIN parties p ON p.tenant_id=oa.tenant_id AND p.id=oa.party_id
                   WHERE oa.tenant_id=? AND oa.user_id=?""", (TENANT_ID, actor.user_id),
            ).fetchone()
        if not account:
            raise HTTPException(403, "オーナーマイページへのアクセス権限がありません")
        response.headers["Cache-Control"] = "private, no-store"
        return account["party_id"]

    owner_settlement_scope = """
        FROM owner_settlements s JOIN management_contracts c
          ON c.tenant_id=s.tenant_id AND c.id=s.management_contract_id
        WHERE s.tenant_id=? AND c.owner_party_id=? AND s.status='FINALIZED'
    """
    owner_settlement_fields = """
        s.id, s.settlement_code, s.settlement_month, s.status, c.contract_code, s.management_contract_id,
        s.collected_income, s.management_fee, s.approved_expenses, s.adjustment_amount,
        s.payable_amount, s.opening_available_balance, s.closing_available_balance,
        s.outstanding_expense_balance
    """
    owner_remittance_scope = """
        FROM owner_remittances r
        JOIN owner_settlements s ON s.tenant_id=r.tenant_id AND s.id=r.settlement_id
        JOIN management_contracts c ON c.tenant_id=s.tenant_id AND c.id=s.management_contract_id
        WHERE s.tenant_id=? AND c.owner_party_id=? AND s.status='FINALIZED'
    """

    @router.get("/owner/summary")
    def owner_summary(owner_id=Depends(require_owner)):
        today = datetime.now(JST).date()
        month = today.replace(day=1)
        next_month = _month_shift(month, 1)
        year = today.replace(month=1, day=1)
        with connect() as db:
            occupancy = db.execute(
                """SELECT COUNT(*) AS managed_unit_count, COALESCE(SUM(EXISTS (
                       SELECT 1 FROM leases l WHERE l.tenant_id=u.tenant_id AND l.unit_id=u.id
                       AND l.status IN ('OCCUPIED','TERMINATION_PENDING','ENDED')
                       AND l.actual_move_in_date<=?
                       AND (l.actual_move_out_date IS NULL OR l.actual_move_out_date>?)
                   )),0) AS occupied_unit_count
                   FROM units u WHERE u.tenant_id=? AND u.owner_party_id=? AND EXISTS (
                       SELECT 1 FROM management_contract_units cu
                       JOIN management_contracts c ON c.tenant_id=cu.tenant_id AND c.id=cu.management_contract_id
                       WHERE cu.tenant_id=u.tenant_id AND cu.unit_id=u.id AND c.owner_party_id=u.owner_party_id
                       AND c.status IN ('ACTIVE','ENDED')
                       AND cu.valid_from<=? AND (cu.valid_to IS NULL OR cu.valid_to>=?)
                       AND c.start_date<=? AND (c.end_date IS NULL OR c.end_date>=?)
                   )""", (today, today, TENANT_ID, owner_id, today, today, today, today),
            ).fetchone()
            latest_actual = db.execute(
                f"""SELECT r.settlement_id, r.actual_amount, r.remitted_date {owner_remittance_scope}
                    AND r.status='SIMULATED_REMITTED' AND r.remitted_date>=? AND r.remitted_date<=?
                    ORDER BY r.remitted_date DESC, r.id DESC LIMIT 1""",
                (TENANT_ID, owner_id, month, today),
            ).fetchone()
            latest_schedule = db.execute(
                f"""SELECT r.settlement_id, r.scheduled_amount, r.scheduled_date {owner_remittance_scope}
                    AND r.status='SCHEDULED' AND r.scheduled_date>=? AND r.scheduled_date<?
                    AND NOT EXISTS (
                        SELECT 1 FROM owner_settlements next_settlement
                        WHERE next_settlement.tenant_id=s.tenant_id
                          AND next_settlement.management_contract_id=s.management_contract_id
                          AND next_settlement.status='FINALIZED'
                          AND CAST(JSON_UNQUOTE(JSON_EXTRACT(next_settlement.calculation_snapshot,
                              '$.carry_in.settlement_id')) AS DECIMAL(20,0))=s.id
                    )
                    ORDER BY r.scheduled_date DESC, r.id DESC LIMIT 1""",
                (TENANT_ID, owner_id, month, next_month),
            ).fetchone()
            annual = db.execute(
                f"""SELECT COALESCE(SUM(r.actual_amount),0) AS amount {owner_remittance_scope}
                    AND r.status='SIMULATED_REMITTED' AND r.remitted_date>=? AND r.remitted_date<=?""",
                (TENANT_ID, owner_id, year, today),
            ).fetchone()["amount"]
            cumulative = db.execute(
                f"""SELECT COALESCE(SUM(s.collected_income-s.management_fee-s.approved_expenses-s.adjustment_amount),0) AS amount
                    {owner_settlement_scope}""", (TENANT_ID, owner_id),
            ).fetchone()["amount"]
        managed = int(occupancy["managed_unit_count"])
        occupied = int(occupancy["occupied_unit_count"])
        return {
            "month": month, "remittance_label": "模擬送金",
            "latest_actual_remittance": latest_actual, "latest_scheduled_remittance": latest_schedule,
            "annual_remitted_amount": int(annual),
            "cumulative_balance": int(cumulative), "cumulative_balance_label": "管理範囲内の累積収支",
            "cumulative_balance_note": "融資・税金・減価償却は含みません。",
            "managed_unit_count": managed, "occupied_unit_count": occupied,
            "occupancy_rate": occupied / managed if managed else 0,
        }

    @router.get("/owner/properties")
    def owner_properties(history: bool = False, limit: int = Query(50, ge=1, le=100),
                         offset: int = Query(0, ge=0), owner_id=Depends(require_owner)):
        today = datetime.now(JST).date()
        with connect() as db:
            if history:
                return db.execute(
                    """SELECT cu.id, b.id AS building_id, b.building_name, u.id AS unit_id, u.unit_number,
                              c.contract_code, GREATEST(cu.valid_from,c.start_date) AS valid_from,
                              CASE WHEN cu.valid_to IS NULL THEN c.end_date
                                   WHEN c.end_date IS NULL THEN cu.valid_to
                                   ELSE LEAST(cu.valid_to,c.end_date) END AS valid_to
                       FROM management_contracts c
                       JOIN management_contract_units cu ON cu.tenant_id=c.tenant_id AND cu.management_contract_id=c.id
                       JOIN units u ON u.tenant_id=cu.tenant_id AND u.id=cu.unit_id
                       JOIN buildings b ON b.tenant_id=u.tenant_id AND b.id=u.building_id
                       WHERE c.tenant_id=? AND c.owner_party_id=? AND c.status IN ('ACTIVE','ENDED')
                         AND GREATEST(cu.valid_from,c.start_date)<=?
                         AND (cu.valid_to IS NULL OR cu.valid_to>=GREATEST(cu.valid_from,c.start_date))
                         AND (c.end_date IS NULL OR c.end_date>=GREATEST(cu.valid_from,c.start_date))
                         AND (u.owner_party_id<>c.owner_party_id OR cu.valid_to<? OR c.end_date<?)
                       ORDER BY b.id,u.id,valid_from DESC,cu.id DESC LIMIT ? OFFSET ?""",
                    (TENANT_ID, owner_id, today, today, today, limit, offset),
                ).fetchall()
            return db.execute(
                """SELECT u.id, b.id AS building_id, b.building_name, u.unit_number, u.occupancy_status,
                          (SELECT l.rent_amount FROM leases l
                           WHERE l.tenant_id=u.tenant_id AND l.unit_id=u.id
                             AND l.status IN ('SIGNED','OCCUPIED','TERMINATION_PENDING','ENDED')
                             AND l.start_date<=? AND (l.actual_move_out_date IS NULL OR l.actual_move_out_date>?)
                             AND ((l.status IN ('OCCUPIED','TERMINATION_PENDING','ENDED') AND l.actual_move_in_date<=?)
                                  OR (l.status='SIGNED' AND (l.scheduled_end_date IS NULL OR l.scheduled_end_date>=?)))
                           ORDER BY l.start_date DESC,l.id DESC LIMIT 1) AS rent_amount
                   FROM units u JOIN buildings b ON b.tenant_id=u.tenant_id AND b.id=u.building_id
                   WHERE u.tenant_id=? AND u.owner_party_id=?
                   ORDER BY b.id,u.unit_number,u.id LIMIT ? OFFSET ?""",
                (today, today, today, today, TENANT_ID, owner_id, limit, offset),
            ).fetchall()

    def owner_settlement_carry(db, row):
        # The successor lookup stays within the same tenant and management contract.
        row["carry_out"] = settlement_carry_out(db, row)
        del row["management_contract_id"]
        return row

    @router.get("/owner/settlements")
    def owner_settlements(limit: int = Query(50, ge=1, le=100),
                          offset: int = Query(0, ge=0), owner_id=Depends(require_owner)):
        with connect() as db:
            rows = db.execute(
                f"""SELECT {owner_settlement_fields} {owner_settlement_scope}
                    ORDER BY s.settlement_month DESC,s.id DESC LIMIT ? OFFSET ?""",
                (TENANT_ID, owner_id, limit, offset),
            ).fetchall()

            return [owner_settlement_carry(db, row) for row in rows]

    @router.get("/owner/settlements/{settlement_id}")
    def owner_settlement(settlement_id: int, owner_id=Depends(require_owner)):
        with connect() as db:
            row = db.execute(
                f"SELECT {owner_settlement_fields} {owner_settlement_scope} AND s.id=?",
                (TENANT_ID, owner_id, settlement_id),
            ).fetchone()
            if not row:
                # The status of another owner's settlement is never disclosed.
                foreign = db.execute(
                    """SELECT 1 FROM owner_settlements s JOIN management_contracts c
                         ON c.tenant_id=s.tenant_id AND c.id=s.management_contract_id
                       WHERE s.tenant_id=? AND s.id=? AND c.owner_party_id<>?""",
                    (TENANT_ID, settlement_id, owner_id),
                ).fetchone()
                if foreign:
                    raise HTTPException(403, "この精算へのアクセス権限がありません")
                raise HTTPException(404, "確定済みの精算が見つかりません")
            row["lines"] = db.execute(
                f"""SELECT l.id,l.line_type,CASE WHEN l.line_type<>'ADJUSTMENT' THEN l.description END AS description,
                           l.amount,l.tax_amount,l.source_month
                    FROM settlement_lines l JOIN (
                        SELECT s.tenant_id,s.id {owner_settlement_scope} AND s.id=?
                    ) published ON published.tenant_id=l.tenant_id AND published.id=l.settlement_id
                    ORDER BY l.id""", (TENANT_ID, owner_id, settlement_id),
            ).fetchall()
            owner_settlement_carry(db, row)
            row["remittances"] = db.execute(
                f"""SELECT r.id,r.status,r.scheduled_amount,r.actual_amount,r.scheduled_date,r.remitted_date,r.failure_reason
                    {owner_remittance_scope} AND s.id=? ORDER BY r.id""", (TENANT_ID, owner_id, settlement_id),
            ).fetchall()
            for remittance in row["remittances"]:
                remittance["carried_forward"] = remittance_carried_forward(row, remittance)
                del remittance["failure_reason"]
            row["remittance_label"] = "模擬送金"
            return row

    @router.get("/owner/repairs")
    def owner_repairs(limit: int = Query(50, ge=1, le=100),
                      offset: int = Query(0, ge=0), owner_id=Depends(require_owner)):
        with connect() as db:
            return db.execute(
                """SELECT w.id,w.work_order_code,w.category,w.status,w.cost_bearer,w.estimated_amount,
                          w.approved_amount,w.actual_amount,w.completed_date,b.building_name,u.unit_number
                   FROM work_orders w
                   JOIN management_contracts c ON c.tenant_id=w.tenant_id AND c.id=w.management_contract_id
                   JOIN units u ON u.tenant_id=w.tenant_id AND u.id=w.unit_id AND u.building_id=w.building_id
                   JOIN buildings b ON b.tenant_id=u.tenant_id AND b.id=u.building_id
                   WHERE w.tenant_id=? AND c.owner_party_id=?
                   ORDER BY w.received_date DESC,w.id DESC LIMIT ? OFFSET ?""",
                (TENANT_ID, owner_id, limit, offset),
            ).fetchall()

    snapshot_fields = (
        "plan_code", "plan_version", "rate", "calculation_basis", "tax_inclusive",
        "tax_rate", "vacancy_exempt", "rounding_rule", "minimum_fee", "included_charge_types",
    )
    json_fields = {"included_charge_types", "fee_plan_snapshot", "charge_rule_snapshot", "beneficiary_snapshot",
                   "calculation_snapshot", "rule_snapshot", "destination_snapshot"}
    boolean_fields = {"tax_inclusive", "vacancy_exempt", "refundable", "recurring", "settlement_eligible"}
    occupancy_states = ("VACANT", "APPLYING", "CONTRACTING", "OCCUPIED", "TERMINATION_PENDING")
    choices = {
        "party_type": ("individual", "company"),
        "calculation_basis": ("CASH_COLLECTED", "CONTRACT_RENT"),
        "rounding_rule": ("FLOOR",),
        "acquisition_channel": ("OWN_SALE", "OTHER_PURCHASE", "INHERITANCE", "MANAGEMENT_TRANSFER", "OTHER"),
        "deposit_custodian": ("COMPANY", "OWNER", "OTHER"),
        "proration_rule": ("ACTUAL_DAYS_FLOOR",),
        "screening_result": ("PENDING", "APPROVED", "REJECTED"),
    }
    choices["cost_bearer"] = ("OWNER", "COMPANY", "TENANT")
    choices["payment_source"] = ("TENANT", "GUARANTOR_COMPANY", "OTHER")
    for field in ("external_signature_status", "external_procedure_status"):
        choices[field] = ("NOT_STARTED_SAMPLE", "IN_PROGRESS_SAMPLE", "RECORDED_SAMPLE")

    # Editable fields are explicit. Column metadata keeps validation within the existing schema bounds.
    editable = {
        "parties": "party_type display_name name_kana postal_code address phone email contact_person remittance_destination_ref notes",
        "buildings": "building_code building_name postal_code address building_type structure_type construction_month floor_count management_start_date status notes",
        "units": "building_id unit_number owner_party_id floor_number floor_area layout_type advertised_rent advertised_common_fee notes",
        "fee_plans": "plan_code plan_name rate calculation_basis included_charge_types tax_inclusive tax_rate vacancy_exempt rounding_rule minimum_fee effective_from effective_to",
        "management_contracts": "contract_code owner_party_id principal_party_id payee_party_id acquisition_channel accepted_date acquired_date start_date end_date previous_manager_name assigned_user_id remittance_day deposit_custodian notes",
        "management_contract_units": "unit_id valid_from valid_to",
        "applications": "application_code unit_id applicant_party_id application_date application_channel desired_move_in_date proposed_rent proposed_common_fee external_procedure_status external_reference assigned_user_id notes",
        "leases": "lease_code unit_id tenant_party_id guarantor_party_id contract_type start_date scheduled_end_date rent_amount common_fee_amount deposit_amount key_money_amount payment_due_day proration_rule external_signature_status",
    }
    columns = {
        table: {match[1]: (match[2], match[3], match[4], bool(match[5]))
                for match in re.finditer(
                    r"(\w+) (BIGINT|INT|TINYINT|DATETIME|DATE|VARCHAR|TEXT|DECIMAL|BOOLEAN|JSON)"
                    r"(?:\((\d+)(?:,(\d+))?\))?( NOT NULL)?(?=,|\s*$)", TABLE_DEFINITIONS[table], re.M)}
        for table in (*editable, "charge_types", "rent_charges", "payments", "payment_allocations",
                      "work_orders", "complaints", "inspections", "owner_settlements",
                      "settlement_lines", "owner_remittances")
    }
    columns["leases"]["cancellation_reason"] = columns["leases"]["termination_reason"]
    columns["reasons"] = {"reason": ("TEXT", None, None, True)}
    columns["deposit_event"] = {
        "amount": columns["payments"]["amount"],
        "received_date": columns["payments"]["received_date"],
        "refunded_date": columns["payments"]["received_date"],
        "payer_name": columns["payments"]["payer_name"],
        **columns["reasons"],
    }
    amount_fields = {
        "advertised_rent", "advertised_common_fee", "minimum_fee", "proposed_rent",
        "proposed_common_fee", "rent_amount", "common_fee_amount", "deposit_amount", "key_money_amount",
        "estimated_amount", "approved_amount", "actual_amount",
    }
    defaults = {
        "buildings": {"status": "ACTIVE"},
        "fee_plans": {"calculation_basis": "CASH_COLLECTED", "rounding_rule": "FLOOR"},
        "applications": {"external_procedure_status": "NOT_STARTED_SAMPLE"},
        "leases": {"proration_rule": "ACTUAL_DAYS_FLOOR", "external_signature_status": "NOT_STARTED_SAMPLE"},
    }

    def invalid(message):
        raise HTTPException(422, message)

    def conflict(message):
        raise HTTPException(409, message)

    def fields(table, payload, allowed, *, create=False):
        unknown = payload.keys() - set(allowed)
        if unknown:
            invalid(f"指定・変更できない項目です（{', '.join(sorted(unknown))}）")
        values = {}
        for key in allowed:
            kind, precision, scale, required = columns[table][key]
            if key not in payload:
                if create and required:
                    invalid(f"必須項目を入力してください（{key}）")
                continue
            value = payload[key]
            if value is None and not required:
                values[key] = None
                continue
            valid = True
            if kind in {"BIGINT", "INT", "TINYINT"}:
                bits = {"BIGINT": 64, "INT": 32, "TINYINT": 8}[kind]
                valid = type(value) is int and -(2 ** (bits - 1)) <= value < 2 ** (bits - 1)
                if valid and (key.endswith("_id") or key in amount_fields):
                    valid = value >= (1 if key.endswith("_id") else 0)
                if valid and key in {"payment_due_day", "remittance_day"}:
                    valid = 1 <= value <= 31
                if valid and key in {"plan_version", "floor_count"}:
                    valid = value >= 1
            elif kind in {"VARCHAR", "TEXT"}:
                valid = isinstance(value, str) and len(value) <= int(precision or 16000)
                if valid:
                    value = value.strip()
                    valid = bool(value) or not required
            elif kind == "BOOLEAN":
                valid = type(value) is bool
            elif kind == "DATE":
                try:
                    valid = isinstance(value, str) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value))
                    if valid:
                        value = date.fromisoformat(value)
                        valid = value.year >= 1000
                except ValueError:
                    valid = False
            elif kind == "DATETIME":
                try:
                    valid = isinstance(value, str) and bool(re.fullmatch(
                        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?", value,
                    ))
                    if valid:
                        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
                        value = value.replace(tzinfo=value.tzinfo or JST).astimezone(timezone.utc).replace(tzinfo=None)
                        valid = value.year >= 1000
                except (ValueError, OverflowError):
                    valid = False
            elif kind == "DECIMAL":
                try:
                    value = Decimal(str(value))
                    valid = (value.is_finite() and 0 <= value < 10 ** (int(precision) - int(scale))
                             and value == round(value, int(scale))
                             and (key == "floor_area" or value <= 1))
                except (InvalidOperation, ValueError, OverflowError):
                    valid = False
            elif kind == "JSON":
                valid = (isinstance(value, list) and 0 < len(value) <= 100
                         and all(isinstance(code, str) and len(code) <= 40 for code in value)
                         and len(value) == len(set(value)))
                if valid:
                    value = json.dumps(value)
            if not valid or (key in choices and value not in choices[key]):
                if key == "calculation_basis":
                    invalid("計算基準には CASH_COLLECTED または CONTRACT_RENT を指定してください")
                invalid(f"入力値が正しくありません（{key}）")
            if table == "buildings" and key == "status" and value not in {"ACTIVE", "INACTIVE"}:
                invalid("建物の状態が正しくありません")
            values[key] = value
        return values

    def decode(row):
        for key in row.keys() & json_fields:
            if isinstance(row[key], (str, bytes)):
                row[key] = json.loads(row[key])
        for key in row.keys() & boolean_fields:
            row[key] = bool(row[key])
        return row

    def get(db, table, row_id, *, lock=False):
        suffix = " FOR UPDATE" if lock else ""
        if table == "users":
            # Platform identities are global. Only active staff can be assigned rental work.
            row = db.execute(
                "SELECT id FROM users WHERE id=? AND account_status='ACTIVE' AND role IN "
                "('executive','administrator','hq_staff','store_manager','advisor','finance')",
                (row_id,),
            ).fetchone()
        else:
            row = db.execute(
                f"SELECT * FROM {table} WHERE tenant_id=? AND id=?{suffix}", (TENANT_ID, row_id),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "指定されたデータが見つかりません")
        return row

    def validate_refs(db, table, values):
        for key, target in RELATIONSHIPS.get(table, {}).items():
            if values.get(key) is not None:
                get(db, target, values[key])

    def require_active_parties(db, table, values):
        ids = {values[key] for key, target in RELATIONSHIPS[table].items()
               if target == "parties" and values.get(key) is not None}
        for party_id in sorted(ids):
            if get(db, "parties", party_id, lock=True)["status"] != "ACTIVE":
                invalid("有効な関係者を指定してください")

    def check_party_inactivation(db, party_id):
        references = (
            ("management_contracts", "status='ACTIVE'",
             ("owner_party_id", "principal_party_id", "payee_party_id"), "有効な管理契約"),
            ("leases", "status NOT IN ('ENDED','CANCELLED')", ("tenant_party_id", "guarantor_party_id"), "未終了の賃貸借契約"),
            ("applications", "status NOT IN ('CONTRACTED','REJECTED','WITHDRAWN')", ("applicant_party_id",), "未完了の入居申込"),
        )
        for table, status, columns, label in references:
            parties = " OR ".join(f"{column}=?" for column in columns)
            if db.execute(f"SELECT 1 FROM {table} WHERE tenant_id=? AND {status} AND ({parties}) LIMIT 1",
                          (TENANT_ID, *([party_id] * len(columns)))).fetchone():
                invalid(f"{label}に関連する関係者は無効化できません")

    def insert(db, actor, table, values):
        values = dict(values, tenant_id=TENANT_ID, created_by=actor.user_id, updated_by=actor.user_id)
        placeholders = ", ".join("?" for _ in values)
        return db.execute(
            f"INSERT INTO {table} ({', '.join(values)}) VALUES ({placeholders})", tuple(values.values()),
        ).lastrowid

    def update(db, actor, table, row, values):
        if not values:
            return
        assignments = ", ".join(f"{key}=?" for key in values)
        result = db.execute(
            f"""UPDATE {table} SET {assignments}, updated_by=?, updated_at=UTC_TIMESTAMP(6),
                version=version+1 WHERE tenant_id=? AND id=? AND version=?""",
            (*values.values(), actor.user_id, TENANT_ID, row["id"], row["version"]),
        )
        if result.rowcount != 1:
            conflict("他の操作で更新されました。最新のデータを読み込んでください")

    def check_version(payload, row):
        version = payload.pop("version", None)
        if type(version) is not int or version < 1:
            invalid("更新には version が必要です")
        if version != row["version"]:
            conflict("他の操作で更新されました。最新のデータを読み込んでください")

    def ordered_dates(values, first, last):
        if values.get(first) is not None and values.get(last) is not None and values[first] > values[last]:
            invalid(f"終了日は開始日以降にしてください（{first}, {last}）")

    def overlaps(start, end, other_start, other_end):
        return (end is None or other_start <= end) and (other_end is None or start <= other_end)

    def unit_locks(db, ids):
        for unit_id in sorted(set(ids)):
            get(db, "units", unit_id, lock=True)

    def assignments(db, contract_id):
        return db.execute(
            """SELECT cu.*, u.unit_number, u.building_id, b.building_name
               FROM management_contract_units cu
               JOIN units u ON u.tenant_id=cu.tenant_id AND u.id=cu.unit_id
               JOIN buildings b ON b.tenant_id=u.tenant_id AND b.id=u.building_id
               WHERE cu.tenant_id=? AND cu.management_contract_id=? ORDER BY cu.valid_from, cu.id""",
            (TENANT_ID, contract_id),
        ).fetchall()

    def assignment_has_period(row):
        # A removed assignment that never took effect has an empty period.
        return row.get("valid_to") is None or row["valid_from"] <= row["valid_to"]

    def check_assignments(db, contract, rows):
        checked = {}
        for row in rows:
            if not assignment_has_period(row):
                continue
            start, end = row["valid_from"], row.get("valid_to")
            if start < contract["start_date"] or (
                contract.get("end_date") and (start > contract["end_date"] or (end and end > contract["end_date"]))
            ):
                invalid("部屋の割当期間は管理契約期間内にしてください")
            unit_id = row["unit_id"]
            if unit_id not in checked:
                existing = db.execute(
                    """SELECT cu.valid_from, cu.valid_to, mc.end_date FROM management_contract_units cu
                       JOIN management_contracts mc ON mc.tenant_id=cu.tenant_id AND mc.id=cu.management_contract_id
                       WHERE cu.tenant_id=? AND cu.unit_id=? AND mc.id<>?
                         AND mc.status IN ('ACTIVE','ENDED')""",
                    (TENANT_ID, unit_id, contract.get("id", 0)),
                ).fetchall()
                checked[unit_id] = []
                for item in existing:
                    # Ending a contract caps its effective periods without rewriting closed rows.
                    ends = [end for end in (item["valid_to"], item["end_date"]) if end is not None]
                    first, last = item["valid_from"], min(ends, default=None)
                    if last is None or first <= last:
                        checked[unit_id].append((first, last))
            effective_end = end or contract.get("end_date")
            if any(overlaps(start, effective_end, old_start, old_end) for old_start, old_end in checked[unit_id]):
                conflict("同じ部屋の管理契約の有効期間が重複しています")
            checked[unit_id].append((start, effective_end))

    def assignment_key(row):
        return row["unit_id"], row["valid_from"]

    def close_assignments(rows, cutoff, *, draft=False):
        closed = []
        for row in rows:
            if not draft and row["valid_to"] is not None:
                closed.append(row)
                continue
            last = min(cutoff, row.get("valid_to") or cutoff)
            if draft:
                last = min(last, row["valid_from"] - timedelta(days=1))
            closed.append(dict(row, valid_to=last))
        return closed

    def save_assignments(db, actor, row_id, rows, previous, *, draft=False):
        old = {assignment_key(row): row for row in previous}
        for row in rows:
            values = {key: row.get(key) for key in ("unit_id", "valid_from", "valid_to")}
            prior = old.get(assignment_key(row))
            if prior is None:
                assignment_id = insert(db, actor, "management_contract_units", dict(values, management_contract_id=row_id))
                audit(db, actor.user_id, "rental.assignment.created", "management_contract_unit", assignment_id, f"管理契約 {row_id}")
            elif prior["valid_to"] != values["valid_to"]:
                if not draft and prior["valid_to"] is not None:
                    conflict("終了済みの部屋割当は変更できません。新しい開始日で割り当ててください")
                update(db, actor, "management_contract_units", prior, {"valid_to": values["valid_to"]})
                audit(db, actor.user_id, "rental.assignment.updated", "management_contract_unit", prior["id"], f"管理契約 {row_id}")

    def refresh_management(db, actor, unit_ids, today):
        for unit_id in sorted(set(unit_ids)):
            unit = get(db, "units", unit_id)
            active = db.execute(
                """SELECT 1 FROM management_contract_units cu
                   JOIN management_contracts mc ON mc.tenant_id=cu.tenant_id AND mc.id=cu.management_contract_id
                   WHERE cu.tenant_id=? AND cu.unit_id=? AND mc.status IN ('ACTIVE','ENDED')
                     AND cu.valid_from<=? AND (cu.valid_to IS NULL OR cu.valid_to>=?)
                     AND mc.start_date<=? AND (mc.end_date IS NULL OR mc.end_date>=?) LIMIT 1""",
                (TENANT_ID, unit_id, today, today, today, today),
            ).fetchone()
            status = "MANAGED" if active else "UNMANAGED"
            if unit["management_status"] != status:
                update(db, actor, "units", unit, {"management_status": status})

    def plan_snapshots(db, plan_id, start):
        plan = decode(get(db, "fee_plans", plan_id, lock=True))
        if plan["status"] != "ACTIVE":
            invalid("有効な管理料プランを選んでください")
        if start < plan["effective_from"] or (plan["effective_to"] and start > plan["effective_to"]):
            invalid("管理契約の開始日が管理料プランの適用期間外です")
        snapshot = {key: str(plan[key]) if isinstance(plan[key], Decimal) else plan[key] for key in snapshot_fields}
        charge_rules = derive_charge_rule_snapshot(db, TENANT_ID)
        return {
            "fee_plan_id": plan_id, "fee_plan_version": plan["plan_version"],
            "fee_plan_snapshot": json.dumps(snapshot),
            "charge_rule_snapshot": json.dumps(charge_rules),
        }

    def validate_business(db, table, values):
        if table == "fee_plans":
            ordered_dates(values, "effective_from", "effective_to")
            if "included_charge_types" in values:
                codes = json.loads(values["included_charge_types"])
                existing = db.execute("SELECT charge_code FROM charge_types WHERE tenant_id=?", (TENANT_ID,)).fetchall()
                if not set(codes) <= {row["charge_code"] for row in existing}:
                    invalid("存在しない対象費目が指定されています")
        if table == "management_contracts":
            ordered_dates(values, "start_date", "end_date")
        if table == "leases":
            for first, last in (
                ("start_date", "scheduled_end_date"), ("signed_date", "actual_move_in_date"),
                ("actual_move_in_date", "scheduled_end_date"), ("start_date", "actual_move_out_date"),
                ("actual_move_in_date", "actual_move_out_date"),
                ("actual_move_in_date", "termination_notice_date"),
                ("termination_notice_date", "scheduled_move_out_date"),
                ("termination_notice_date", "actual_move_out_date"),
            ):
                ordered_dates(values, first, last)

    def check_lease_period(db, lease):
        rows = db.execute(
            """SELECT start_date, scheduled_end_date, status, actual_move_in_date, actual_move_out_date
               FROM leases WHERE tenant_id=? AND unit_id=? AND id<>?
                 AND status IN ('SIGNED','OCCUPIED','TERMINATION_PENDING','ENDED')""",
            (TENANT_ID, lease["unit_id"], lease.get("id", 0)),
        ).fetchall()
        for other in rows:
            other_start, other_end = other["start_date"], other["scheduled_end_date"]
            if other["status"] != "SIGNED":
                other_end = other["actual_move_out_date"]
                if other["status"] == "ENDED" or other_end is not None:
                    other_start = other["actual_move_in_date"] or other_start
            if overlaps(lease["start_date"], lease.get("scheduled_end_date"), other_start, other_end):
                conflict("同じ部屋の賃貸借契約期間が重複しています")

    def refresh_occupancy(db, actor, unit_id):
        unit = get(db, "units", unit_id)
        leases = db.execute(
            "SELECT status FROM leases WHERE tenant_id=? AND unit_id=? AND status NOT IN ('ENDED','CANCELLED')",
            (TENANT_ID, unit_id),
        ).fetchall()
        applications = db.execute(
            "SELECT status FROM applications WHERE tenant_id=? AND unit_id=?", (TENANT_ID, unit_id),
        ).fetchall()
        lease_states = {row["status"] for row in leases}
        application_states = {row["status"] for row in applications}
        if "OCCUPIED" in lease_states:
            status = "OCCUPIED"
        elif "TERMINATION_PENDING" in lease_states:
            status = "TERMINATION_PENDING"
        elif lease_states or "APPROVED" in application_states:
            status = "CONTRACTING"
        elif application_states & {"RECEIVED", "SCREENING"}:
            status = "APPLYING"
        else:
            status = "VACANT"
        if unit["occupancy_status"] != status:
            update(db, actor, "units", unit, {"occupancy_status": status})
            audit(db, actor.user_id, "rental.unit.occupancy_updated", "unit", unit_id, status)

    def detail(db, table, row_id):
        row = decode(get(db, table, row_id))
        if table == "buildings":
            counts = db.execute(
                """SELECT occupancy_status, COUNT(*) AS count FROM units
                   WHERE tenant_id=? AND building_id=? GROUP BY occupancy_status""", (TENANT_ID, row_id),
            ).fetchall()
            row["occupancy_counts"] = {state: 0 for state in occupancy_states}
            row["occupancy_counts"].update({item["occupancy_status"]: item["count"] for item in counts})
            row["unit_count"] = sum(row["occupancy_counts"].values())
        if table == "units":
            today = datetime.now(JST).date()
            contract = db.execute(
                """SELECT mc.* FROM management_contract_units cu JOIN management_contracts mc
                   ON mc.tenant_id=cu.tenant_id AND mc.id=cu.management_contract_id
                   WHERE cu.tenant_id=? AND cu.unit_id=? AND mc.status IN ('ACTIVE','ENDED')
                     AND cu.valid_from<=? AND (cu.valid_to IS NULL OR cu.valid_to>=?)
                     AND mc.start_date<=? AND (mc.end_date IS NULL OR mc.end_date>=?)
                   ORDER BY cu.valid_from DESC, mc.id DESC LIMIT 1""",
                (TENANT_ID, row_id, today, today, today, today),
            ).fetchone()
            row["building_name"] = get(db, "buildings", row["building_id"])["building_name"]
            row["current_management_contract"] = decode(contract) if contract else None
            row["management_status"] = "MANAGED" if contract else "UNMANAGED"
            row["current_lease"] = db.execute(
                """SELECT * FROM leases WHERE tenant_id=? AND unit_id=?
                   AND status IN ('SIGNED','OCCUPIED','TERMINATION_PENDING')
                   AND (start_date<=? OR actual_move_in_date<=?)
                   AND (actual_move_out_date IS NULL OR actual_move_out_date>?)
                   AND (status IN ('OCCUPIED','TERMINATION_PENDING') OR scheduled_end_date IS NULL OR scheduled_end_date>=?)
                   ORDER BY status IN ('OCCUPIED','TERMINATION_PENDING') DESC, start_date DESC, id DESC LIMIT 1""",
                (TENANT_ID, row_id, today, today, today, today),
            ).fetchone()
            row["recent_repairs"] = db.execute(
                """SELECT id, work_order_code, received_date, description, status FROM work_orders
                   WHERE tenant_id=? AND unit_id=? ORDER BY received_date DESC, id DESC LIMIT 10""",
                (TENANT_ID, row_id),
            ).fetchall()
        if table == "management_contracts":
            row["units"] = assignments(db, row_id)
        if table == "applications":
            row["lease"] = db.execute(
                "SELECT id, lease_code, status FROM leases WHERE tenant_id=? AND application_id=?",
                (TENANT_ID, row_id),
            ).fetchone()
        return row

    def write(operation, *, isolation="READ COMMITTED"):
        try:
            with connect() as db:
                # Ordinary writes read the latest commit after taking their locks. Close snapshots
                # use one consistent view across all ledger and business-source queries.
                db.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
                return operation(db)
        except IntegrityError as error:
            if error.args[0] == 1062:
                conflict("同じコード、部屋番号、または申込の契約が既に登録されています")
            if error.args[0] == 1452:
                invalid("参照先のデータが見つかりません")
            raise
        except OperationalError as error:
            if error.args[0] in {1205, 1213}:
                conflict("同時に変更されています。最新のデータを読み込んでください")
            raise

    def create_record(db, actor, table, payload, *, application=None):
        payload = dict(payload)
        extra = {}
        rows = None
        if table == "parties":
            extra = {"party_code": uuid.uuid4().hex, "status": "ACTIVE"}
        elif table == "units":
            extra = {"management_status": "UNMANAGED", "occupancy_status": "VACANT"}
        elif table == "fee_plans":
            extra = dict(fields(table, {"plan_version": payload.pop("plan_version", 1)}, ("plan_version",)),
                         status="DRAFT")
        elif table == "management_contracts":
            plan = fields(table, {"fee_plan_id": payload.pop("fee_plan_id", None)}, ("fee_plan_id",))
            rows = parse_assignments(payload.pop("units", []))
            cutoff = payload.pop("settlement_cutoff_day", 31)
            if type(cutoff) is not int or cutoff != 31:
                invalid("精算締め日は月末固定です")
            extra = dict(plan, settlement_cutoff_day=31, status="DRAFT")
        elif table == "applications":
            payload.setdefault("assigned_user_id", actor.user_id)
            extra = {"status": "RECEIVED", "screening_result": "PENDING"}
        elif table == "leases":
            extra = {"status": "DRAFT"}
            if application:
                extra["application_id"] = application["id"]

        if table == "management_contracts":
            payload.setdefault("assigned_user_id", actor.user_id)
        values = fields(table, {**defaults.get(table, {}), **payload}, editable[table].split(), create=True)
        values.update(extra)
        validate_refs(db, table, values)
        validate_business(db, table, values)
        if rows is not None:
            unit_locks(db, [item["unit_id"] for item in rows])
            values.update(plan_snapshots(db, values["fee_plan_id"], values["start_date"]))
            check_assignments(db, values, rows)
        if table in {"applications", "leases"}:
            unit_locks(db, [values["unit_id"]])
        if table in {"units", "applications", "leases"}:
            require_active_parties(db, table, values)
        if table == "leases":
            check_lease_period(db, values)
        row_id = insert(db, actor, table, values)
        if table == "leases" and values["deposit_amount"]:
            sync_expected_deposit(db, actor, row_id, values)
        if table == "parties":
            db.execute("UPDATE parties SET party_code=? WHERE tenant_id=? AND id=?",
                       (f"P-{row_id}", TENANT_ID, row_id))
        if rows is not None:
            save_assignments(db, actor, row_id, rows, [])
        if table in {"applications", "leases"}:
            refresh_occupancy(db, actor, values["unit_id"])
        audit(db, actor.user_id, f"rental.{table}.created", table, row_id, "登録")
        return detail(db, table, row_id)

    def parse_assignments(raw):
        if not isinstance(raw, list) or len(raw) > 100 or any(not isinstance(row, dict) for row in raw):
            invalid("部屋割当は100件以内で指定してください")
        rows = [fields("management_contract_units", row, editable["management_contract_units"].split(), create=True)
                for row in raw]
        if len({assignment_key(row) for row in rows}) != len(rows):
            conflict("同じ部屋と開始日の割当が重複しています")
        for row in rows:
            ordered_dates(row, "valid_from", "valid_to")
        return rows

    def edit_record(db, actor, table, row_id, payload):
        if table in {"applications", "leases"}:
            unit_locks(db, [get(db, table, row_id)["unit_id"]])
        row = get(db, table, row_id, lock=True)
        payload = dict(payload)
        check_version(payload, row)
        changed_assignments = table == "management_contracts" and "units" in payload
        rows = parse_assignments(payload.pop("units")) if changed_assignments else None
        allowed = editable[table].split()
        if table == "management_contracts" and row["status"] in {"ENDED", "CANCELLED"}:
            invalid("終了または取消済みの管理契約は変更できません")
        if table == "management_contracts" and row["status"] == "ACTIVE":
            allowed = [key for key in allowed if key not in {"owner_party_id", "principal_party_id", "payee_party_id", "start_date"}]
        if table == "applications":
            allowed = [key for key in allowed if key not in {"unit_id", "applicant_party_id"}]
            if row["status"] in {"CONTRACTED", "REJECTED", "WITHDRAWN"}:
                allowed = ["external_procedure_status", "external_reference", "notes"]
        if table == "leases":
            allowed = [key for key in allowed if key != "unit_id"]
            if row["application_id"] is not None:
                allowed.remove("tenant_party_id")
            if row["status"] != "DRAFT":
                allowed = ["external_signature_status"]
        values = fields(table, payload, allowed)
        if table == "fee_plans" and row["status"] != "DRAFT" and \
                any(key != "plan_name" for key in values):
            # M-31: the legacy generic CRUD must not rewrite a live
            # fee plan version (new-model immutability). Changes go
            # through a new version on the G1-03 fee-plan path.
            conflict("有効化済みの料金プランは旧 CRUD では変更できません。"
                     "新版を G1-03 料金プラン経路で作成してください")
        if not values and rows is None:
            invalid("更新項目を入力してください")
        merged = row | values
        owner_changed = table == "units" and merged["owner_party_id"] != row["owner_party_id"]
        if owner_changed:
            for related in ("management_contract_units", "applications", "leases", "complaints",
                            "work_orders", "inspections", "settlement_lines"):
                if db.execute(f"SELECT 1 FROM {related} WHERE tenant_id=? AND unit_id=? LIMIT 1",
                              (TENANT_ID, row_id)).fetchone():
                    invalid("業務履歴のある部屋の所有権変更は、旧管理契約の終了と新管理契約の作成で行ってください")
        validate_refs(db, table, values)
        if owner_changed:
            require_active_parties(db, table, values)
        validate_business(db, table, merged)
        affected = []
        today = datetime.now(JST).date()
        if table == "management_contracts":
            previous = assignments(db, row_id)
            affected = [item["unit_id"] for item in [*previous, *(rows or [])]]
            unit_locks(db, affected)
            if rows is None:
                check_assignments(db, merged, previous)
            else:
                keys = {assignment_key(item) for item in rows}
                omitted = [item for item in previous if assignment_key(item) not in keys]
                cutoff = today - timedelta(days=1)
                if row["end_date"]:
                    cutoff = min(cutoff, row["end_date"])
                rows.extend(close_assignments(omitted, cutoff, draft=row["status"] == "DRAFT"))
                check_assignments(db, merged, rows)
                save_assignments(db, actor, row_id, rows, previous, draft=row["status"] == "DRAFT")
                # Assignment-only edits also advance the contract version.
                values.setdefault("end_date", row["end_date"])
        if table == "leases" and row["status"] == "DRAFT":
            require_active_parties(db, table, merged)
            check_lease_period(db, merged)
            if values.keys() & {"deposit_amount", "start_date"}:
                sync_expected_deposit(db, actor, row_id, merged)
        update(db, actor, table, row, values)
        if affected and (rows is not None or "end_date" in values):
            refresh_management(db, actor, affected, today)
        audit(db, actor.user_id, f"rental.{table}.updated", table, row_id, "更新")
        return detail(db, table, row_id)

    transitions = {
        "parties": {"inactivate": (("ACTIVE",), "INACTIVE", ())},
        "fee_plans": {
            "activate": (("DRAFT",), "ACTIVE", ()),
            "retire": (("ACTIVE",), "RETIRED", ()),
        },
        "management_contracts": {
            "activate": (("DRAFT",), "ACTIVE", ()),
            "end": (("ACTIVE",), "ENDED", ("end_date", "termination_reason")),
            "cancel": (("DRAFT",), "CANCELLED", ()),
        },
        "applications": {
            "screen": (("RECEIVED",), "SCREENING", ("notes",)),
            "approve": (("SCREENING",), "APPROVED", ("notes",)),
            "reject": (("SCREENING",), "REJECTED", ("cancellation_reason",)),
            "withdraw": (("RECEIVED", "SCREENING", "APPROVED"), "WITHDRAWN", ("cancellation_reason",)),
        },
        "leases": {
            "sign": (("DRAFT",), "SIGNED", ("signed_date",)),
            "cancel": (("DRAFT", "SIGNED"), "CANCELLED", ("cancellation_reason",)),
            "move-in": (("SIGNED",), "OCCUPIED", ("actual_move_in_date",)),
            "notice": (("OCCUPIED",), "TERMINATION_PENDING",
                       ("termination_notice_date", "scheduled_move_out_date", "termination_reason")),
            "move-out": (("TERMINATION_PENDING",), "ENDED", ("actual_move_out_date",)),
        },
    }

    def lease_transition(db, row, action, values, today):
        if action == "sign":
            values.setdefault("signed_date", today)
        elif action == "move-in":
            values.setdefault("actual_move_in_date", today)
        elif action == "notice":
            values.setdefault("termination_notice_date", today)
            if not values.get("scheduled_move_out_date"):
                invalid("退去予定日を入力してください")
        elif action == "move-out":
            values.setdefault("actual_move_out_date", today)
        merged = row | values
        for key in ("signed_date", "actual_move_in_date", "termination_notice_date", "actual_move_out_date"):
            if key in values and (values[key] is None or values[key] > today):
                invalid(f"実績日は本日以前の日付を指定してください（{key}）")
        validate_business(db, "leases", merged)
        if action == "sign":
            require_active_parties(db, "leases", row)
            check_lease_period(db, merged)
        if action == "cancel":
            if not values.get("cancellation_reason"):
                invalid("賃貸借契約の取消理由を入力してください")
            values["termination_reason"] = values.pop("cancellation_reason")
        if action == "move-in":
            occupied = db.execute(
                """SELECT id FROM leases WHERE tenant_id=? AND unit_id=? AND id<>?
                   AND status IN ('OCCUPIED','TERMINATION_PENDING') LIMIT 1""",
                (TENANT_ID, row["unit_id"], row["id"]),
            ).fetchone()
            if occupied:
                conflict("同じ部屋に退去前の賃貸借契約があります")

    def transition_record(db, actor, table, row_id, action, payload):
        if table in {"applications", "leases"}:
            unit_locks(db, [get(db, table, row_id)["unit_id"]])
        row = get(db, table, row_id, lock=True)
        payload = dict(payload)
        check_version(payload, row)
        sources, target, allowed = transitions[table][action]
        if table == "fee_plans" and action in {"activate", "retire"}:
            # M-31: legacy fee-plan activation must not bypass the
            # new model's executive-only activation, and after the
            # management_fee cutover it is closed entirely.
            if action == "activate" and \
                    actor.account_role not in {"executive", "administrator"}:
                raise HTTPException(
                    403, "料金プランの有効化は executive のみ可能です"
                         "（G1-03 料金プラン経路の有効化要件）")
            refuse_if_cutover_activated(
                db, ("management_fee",), "旧料金プラン有効化・退役")
        if row["status"] not in sources:
            invalid(f"現在の状態（{row['status']}）から指定の操作はできません（{target}）")
        values = fields(table, payload, allowed)
        today = datetime.now(JST).date()
        if table == "parties":
            check_party_inactivation(db, row_id)
        if table == "management_contracts":
            rows = assignments(db, row_id)
            affected = [item["unit_id"] for item in rows]
            unit_locks(db, affected)
            if action == "activate":
                if not any(assignment_has_period(item) for item in rows):
                    invalid("有効化には部屋の割当が必要です")
                check_assignments(db, row, rows)
                # Spec 4.3 gate: no activation over a shared period while
                # share_settlement_enabled=false (all of G1).
                g102_assert_share_gate(
                    db, row_id, row["start_date"], row["end_date"] or date(9999, 12, 31))
                require_active_parties(db, table, row)
                values.update(plan_snapshots(db, row["fee_plan_id"], row["start_date"]))
                for unit_id in sorted({item["unit_id"] for item in rows if assignment_has_period(item)}):
                    unit = get(db, "units", unit_id)
                    if unit["owner_party_id"] != row["owner_party_id"]:
                        update(db, actor, "units", unit, {"owner_party_id": row["owner_party_id"]})
                        audit(db, actor.user_id, "rental.unit.owner_updated", "unit", unit_id,
                              f"管理契約 {row_id}: {unit['owner_party_id']} → {row['owner_party_id']}")
            elif action == "end":
                if not values.get("termination_reason"):
                    invalid("契約の終了理由を入力してください")
                values["end_date"] = values.get("end_date") or row["end_date"] or today
                ordered_dates(row | values, "start_date", "end_date")
                save_assignments(db, actor, row_id, close_assignments(rows, values["end_date"]), rows)
        if table == "applications":
            if action in {"reject", "withdraw"} and not values.get("cancellation_reason"):
                invalid("却下または取下げの理由を入力してください")
            if action in {"approve", "reject"}:
                values["screening_result"] = target
        if table == "leases":
            lease_transition(db, row, action, values, today)
        update(db, actor, table, row, dict(values, status=target))
        if table == "management_contracts" and action == "activate":
            # Spec 3.2: V1 terms version is generated at activation.
            g102_ensure_terms_v1(db, "management", get(db, table, row_id),
                                 actor_id=actor.user_id)
        if table == "leases" and action == "sign":
            # Spec 3.2: V1 terms version is generated at signing.
            g102_ensure_terms_v1(db, "lease", get(db, table, row_id),
                                 actor_id=actor.user_id)
        if table == "management_contracts" and action in {"activate", "end"}:
            refresh_management(db, actor, affected, today)
        if table in {"applications", "leases"}:
            refresh_occupancy(db, actor, row["unit_id"])
        audit(db, actor.user_id, f"rental.{table}.{action}", table, row_id, f"{row['status']} → {target}")
        return detail(db, table, row_id)

    def generate_lease(db, actor, row_id, payload):
        unit_locks(db, [get(db, "applications", row_id)["unit_id"]])
        row = get(db, "applications", row_id, lock=True)
        if db.execute("SELECT id FROM leases WHERE tenant_id=? AND application_id=?", (TENANT_ID, row_id)).fetchone():
            conflict("この申込から賃貸借契約は既に作成されています")
        payload = dict(payload)
        check_version(payload, row)
        if row["status"] != "APPROVED":
            invalid("承認された申込からのみ賃貸借契約を作成できます")
        copied = {
            "unit_id": row["unit_id"], "tenant_party_id": row["applicant_party_id"],
            "start_date": row["desired_move_in_date"].isoformat(),
            "rent_amount": row["proposed_rent"], "common_fee_amount": row["proposed_common_fee"],
        }
        if payload.keys() & copied.keys():
            invalid("部屋・申込者・入居希望日・申込金額は申込から引き継ぎます")
        lease = create_record(db, actor, "leases", copied | payload, application=row)
        update(db, actor, "applications", row, {"status": "CONTRACTED"})
        audit(db, actor.user_id, "rental.applications.contracted", "applications", row_id, f"賃貸借契約 {lease['id']}")
        return lease

    def list_records(table, limit, offset, status, owner_only, building_id, occupancy_status):
        filters = ["t.tenant_id=?"]
        args = [TENANT_ID]
        if status is not None:
            if table == "units":
                invalid("部屋は occupancy_status で絞り込んでください")
            filters.append("t.status=?")
            args.append(status)
        if table == "parties" and owner_only:
            filters.append(
                "EXISTS (SELECT 1 FROM management_contracts mc WHERE mc.tenant_id=t.tenant_id AND mc.owner_party_id=t.id)"
            )
        select, join = "t.*", ""
        select_args = ()
        if table == "units":
            select += """, b.building_name, EXISTS (
                SELECT 1 FROM management_contract_units cu JOIN management_contracts mc
                  ON mc.tenant_id=cu.tenant_id AND mc.id=cu.management_contract_id
                WHERE cu.tenant_id=t.tenant_id AND cu.unit_id=t.id AND mc.status IN ('ACTIVE','ENDED')
                  AND cu.valid_from<=? AND (cu.valid_to IS NULL OR cu.valid_to>=?)
                  AND mc.start_date<=? AND (mc.end_date IS NULL OR mc.end_date>=?)
            ) AS currently_managed"""
            select_args = (datetime.now(JST).date(),) * 4
            join = "JOIN buildings b ON b.tenant_id=t.tenant_id AND b.id=t.building_id"
            for column, value in (("building_id", building_id), ("occupancy_status", occupancy_status)):
                if value is not None:
                    filters.append(f"t.{column}=?")
                    args.append(value)
        if table in {"applications", "leases"}:
            party = "applicant_party_id" if table == "applications" else "tenant_party_id"
            select += ", p.display_name, u.unit_number, b.building_name"
            join = f"""JOIN parties p ON p.tenant_id=t.tenant_id AND p.id=t.{party}
                       JOIN units u ON u.tenant_id=t.tenant_id AND u.id=t.unit_id
                       JOIN buildings b ON b.tenant_id=u.tenant_id AND b.id=u.building_id"""
        if table == "management_contracts":
            select += ", p.display_name"
            join = "JOIN parties p ON p.tenant_id=t.tenant_id AND p.id=t.owner_party_id"
        with connect() as db:
            if table == "units" and building_id is not None:
                get(db, "buildings", building_id)
            rows = db.execute(
                f"SELECT {select} FROM {table} t {join} WHERE {' AND '.join(filters)} ORDER BY t.id LIMIT ? OFFSET ?",
                (*select_args, *args, limit, offset),
            ).fetchall()
            if table == "units":
                for row in rows:
                    row["management_status"] = "MANAGED" if row.pop("currently_managed") else "UNMANAGED"
            return [decode(row) for row in rows]

    @router.get("/staff", dependencies=[Depends(require_staff)])
    def staff(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        with connect() as db:
            return db.execute(
                """SELECT id, COALESCE(display_name,name) AS display_name FROM users
                   WHERE account_status='ACTIVE' AND role IN
                   ('executive','administrator','hq_staff','store_manager','advisor','finance')
                   ORDER BY id LIMIT ? OFFSET ?""", (limit, offset),
            ).fetchall()

    @router.get("/charge-types", dependencies=[Depends(require_staff)])
    def charge_types(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        with connect() as db:
            return db.execute(
                """SELECT id, charge_code, charge_name FROM charge_types
                   WHERE tenant_id=? AND status='ACTIVE' ORDER BY id LIMIT ? OFFSET ?""", (TENANT_ID, limit, offset),
            ).fetchall()

    @router.post("/charge-types", status_code=201,
                 dependencies=[Depends(require_staff)])
    def create_charge_type(payload: ChargeTypeCreateInput,
                           actor=Depends(require_staff)):
        # FIX-D (F-X2-5): charge-type creation path.  Gate follows the
        # existing master-data creation convention (require_staff, the
        # same gate as the GET above and the generic resource POSTs);
        # the frozen specs do not name a narrower role for this master.
        def create(db):
            values = fields(
                "charge_types", payload.model_dump(),
                ("charge_code", "charge_name", "beneficiary_type",
                 "tax_category", "refundable", "recurring",
                 "settlement_eligible"),
                create=True)
            code = values["charge_code"]
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,39}", code):
                invalid("費目コードは英大文字で始まる英数字・"
                        "アンダースコア40字以内で指定してください")
            if values["beneficiary_type"] not in \
                    CHARGE_TYPE_BENEFICIARIES:
                invalid("受益者種別が正しくありません"
                        "（beneficiary_type）")
            if values["tax_category"] not in \
                    CHARGE_TYPE_TAX_CATEGORIES:
                invalid("税区分が正しくありません（tax_category）")
            if db.execute(
                    """SELECT 1 FROM charge_types
                       WHERE tenant_id=? AND charge_code=?""",
                    (TENANT_ID, code)).fetchone():
                conflict("同じ費目コードが既に登録されています")
            values["status"] = "ACTIVE"
            row_id = insert(db, actor, "charge_types", values)
            audit(db, actor.user_id, "rental.charge_types.created",
                  "charge_types", row_id, "登録")
            return detail(db, "charge_types", row_id)
        return write(create)


    def register_resource(table):
        dependencies = [Depends(require_staff)]
        path = "/" + table.replace("_", "-")

        @router.get(path, dependencies=dependencies, name=f"rental_{table}_list")
        def listing(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                    status: str = None, owner_only: bool = False, building_id: int = None,
                    occupancy_status: str = None):
            return list_records(table, limit, offset, status, owner_only, building_id, occupancy_status)

        @router.get(f"{path}/{{row_id}}", dependencies=dependencies, name=f"rental_{table}_detail")
        def read(row_id: int):
            with connect() as db:
                return detail(db, table, row_id)

        @router.post(path, status_code=201, name=f"rental_{table}_create")
        def create(payload: dict, actor=Depends(require_staff)):
            return write(lambda db: create_record(db, actor, table, payload))

        @router.put(f"{path}/{{row_id}}", name=f"rental_{table}_update")
        def edit(row_id: int, payload: dict, actor=Depends(require_staff)):
            return write(lambda db: edit_record(db, actor, table, row_id, payload))

        def register_transition(action):
            @router.post(f"{path}/{{row_id}}/{action}", name=f"rental_{table}_{action}")
            def change(row_id: int, payload: dict, actor=Depends(require_staff)):
                return write(lambda db: transition_record(db, actor, table, row_id, action, payload))

        for action in transitions.get(table, {}):
            register_transition(action)

    for table in editable:
        if table != "management_contract_units":
            register_resource(table)

    @router.post("/applications/{row_id}/create-lease", status_code=201)
    def create_lease(row_id: int, payload: dict, actor=Depends(require_staff)):
        return write(lambda db: generate_lease(db, actor, row_id, payload))

    def money_values(table, payload, allowed, *, required=()):
        values = fields(table, payload, allowed.split())
        for key in required:
            if values.get(key) is None or values[key] == "":
                invalid(f"必須項目を入力してください（{key}）")
        if "amount" in values and (values["amount"] is None or values["amount"] <= 0):
            invalid("金額は正の整数円を入力してください")
        return values

    def money_version(payload, row, key="version"):
        # Existing records always use update()'s version check. A client can
        # also supply its last read version to check for intervening changes.
        if key in payload:
            check_version({"version": payload.pop(key)}, row)

    def allocation_versions(payload, *keys):
        versions = {key: payload.get(key) for key in keys}
        for key, version in versions.items():
            if type(version) is not int or version < 1:
                invalid(f"正の整数の version を指定してください（{key}）")
        return versions

    def month_value(value):
        if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}(-01)?", value):
            try:
                month = date.fromisoformat(value[:7] + "-01")
                if month.year >= 1000:
                    return month
            except ValueError:
                pass
        invalid("所属月は YYYY-MM または月初日で指定してください")

    def month_end(month):
        return month.replace(day=monthrange(month.year, month.month)[1])

    def today_jst():
        return datetime.now(JST).date()

    def require_open_period(db, day):
        period = day.strftime("%Y-%m")
        # Use the same period key as close preparation and lock existing snapshots
        # before testing their state, including a snapshot pending approval.
        db.execute(
            "INSERT INTO month_close_period_locks(period) VALUES (?) ON DUPLICATE KEY UPDATE period=period",
            (period,),
        )
        closes = db.execute("SELECT status FROM month_closes WHERE period=? FOR UPDATE", (period,)).fetchall()
        if any(row["status"] in {"CLOSED", "REOPEN_REQUESTED"} for row in closes):
            raise HTTPException(423, f"{period} は月次締め済みです")

    def cutover_state_of(db, domain):
        """G1-03 cutover domain state (system_configs cutover_state:*),
        NOT_STARTED when never transitioned."""
        row = db.execute(
            "SELECT value_json FROM system_configs WHERE config_key=?",
            (f"cutover_state:{domain}",)).fetchone()
        if row is None:
            return "NOT_STARTED"
        try:
            value = json.loads(row["value_json"])
        except (TypeError, ValueError):
            return "NOT_STARTED"
        return value if isinstance(value, str) else "NOT_STARTED"

    def refuse_if_cutover_activated(db, domains, route_label):
        """M-31: once a G1-03 domain is ACTIVATED, its legacy write
        entrance is closed. The formal g103 engine is the only write
        path; no parallel financial writes may remain."""
        active = [d for d in domains
                  if cutover_state_of(db, d) == "ACTIVATED"]
        if active:
            conflict(f"{route_label}は切替済み領域（{', '.join(active)}）"
                     "では使用できません。G1-03 正式経路を使用してください")

    def refuse_if_g103_managed_payment(db, payment_id):
        """M-31: a payment already living in the G1-03 attribution /
        bank-import pipeline (attribution facts or a bank-transaction
        link) must not be written through the legacy allocation
        entrance, which moves funds with the legacy engine."""
        managed = db.execute(
            """SELECT 1 FROM payment_attributions
               WHERE tenant_id=? AND payment_id=? LIMIT 1""",
            (TENANT_ID, payment_id)).fetchone() or db.execute(
            """SELECT 1 FROM bank_transactions
               WHERE tenant_id=? AND payment_id=? LIMIT 1""",
            (TENANT_ID, payment_id)).fetchone()
        if managed:
            conflict("この入金は G1-03 帰属・消込経路で管理されています。"
                     "旧消込入口は使用できません")

    def management_for_period(db, unit_id, start, end, *, full_coverage=False):
        # The caller holds the unit lock, which also guards management assignments.
        rows = db.execute(
            """SELECT mc.*, cu.valid_from AS assigned_from, cu.valid_to AS assigned_to
               FROM management_contract_units cu JOIN management_contracts mc
                 ON mc.tenant_id=cu.tenant_id AND mc.id=cu.management_contract_id
               WHERE cu.tenant_id=? AND cu.unit_id=? AND mc.status IN ('ACTIVE','ENDED')
                 AND cu.valid_from<=? AND (cu.valid_to IS NULL OR cu.valid_to>=?)
                 AND mc.start_date<=? AND (mc.end_date IS NULL OR mc.end_date>=?)""",
            (TENANT_ID, unit_id, end, start, end, start),
        ).fetchall()
        eligible = []
        for row in rows:
            first = max(start, row["start_date"], row["assigned_from"])
            last = min(end, row["end_date"] or end, row["assigned_to"] or end)
            if first <= last:
                eligible.append((first, row["id"], last, row))
        if not eligible:
            return None
        eligible.sort(key=lambda item: item[:2])
        if full_coverage:
            if len({row_id for _, row_id, _, _ in eligible}) > 1:
                return "MANAGEMENT_CHANGED_MIDMONTH"
            covered_until = start.toordinal() - 1
            for first, _, last, _ in eligible:
                if first.toordinal() > covered_until + 1:
                    break
                covered_until = max(covered_until, last.toordinal())
            if covered_until < end.toordinal():
                return "PARTIAL_MANAGEMENT_COVERAGE"
        return decode(eligible[0][3])

    def sync_expected_deposit(db, actor, lease_id, lease):
        existing = db.execute(
            "SELECT * FROM deposits WHERE tenant_id=? AND lease_id=? ORDER BY id FOR UPDATE",
            (TENANT_ID, lease_id),
        ).fetchall()
        amount = lease["deposit_amount"]
        if existing and any(row["received_amount"] or row["refunded_amount"] or row["transferred_amount"]
                            for row in existing):
            if sum(row["agreed_amount"] for row in existing) != amount:
                invalid("受領済みの敷金額は変更できません")
            return
        if not amount and not existing:
            return
        contract = None
        if amount:
            start = lease["start_date"]
            contract = management_for_period(db, lease["unit_id"], start, start)
            if contract is None:
                invalid("敷金を登録するには契約開始日に有効な管理契約が必要です")
        values = {
            "agreed_amount": amount, "status": "EXPECTED" if amount else "CLOSED",
        }
        if contract:
            values.update(management_contract_id=contract["id"], custodian_type=contract["deposit_custodian"])
        if existing:
            row = existing[0]
            if any(row[key] != value for key, value in values.items()):
                update(db, actor, "deposits", row, values)
                audit(db, actor.user_id, "rental.deposits.expected_updated", "deposits", row["id"], f"約定額 {amount} 円")
        else:
            deposit_id = insert(db, actor, "deposits", dict(
                values, lease_id=lease_id, received_amount=0, refunded_amount=0, transferred_amount=0,
            ))
            audit(db, actor.user_id, "rental.deposits.expected", "deposits", deposit_id, f"約定額 {amount} 円")

    def g102_invalidate_skipped_month(db, actor, contract_id, period):
        """M-16-R1-R1-R1 / M-16-R1-R1-R1-R1-R1 (rental-side wiring):
        this per-(contract, month) entry IS the fact-side trigger for
        rental facts (charges / settlements / payments): the writing
        transaction itself names the affected contract, so no
        CONFIRMED-disposition pre-screening decides the locking set.
        A settlement / charge fact
        written for (contract, month) makes that month's evidence
        non-empty by construction, so a CONFIRMED SKIPPED for the same
        contract+month is auto-invalidated inside the writing
        transaction -- no operator revalidate call is needed."""
        # M-16-R1-R1-R1-R1: the COMMON contract-level guard -- the same
        # management_contracts row lock confirm_disposition takes -- is
        # acquired first, and the CONFIRMED set is re-read FOR UPDATE
        # (latest read) inside it, so a fact write and a confirmation
        # serialize on one lock in either order.
        db.execute(
            """SELECT id FROM management_contracts WHERE tenant_id=? AND id=?
               FOR UPDATE""",
            (TENANT_ID, contract_id)).fetchone()
        rows = db.execute(
            """SELECT id FROM contract_month_dispositions WHERE tenant_id=?
               AND management_contract_id=? AND period_month=?
               AND status='CONFIRMED' AND result='SKIPPED' FOR UPDATE""",
            (TENANT_ID, contract_id, period)).fetchall()
        for row in rows:
            db.execute(
                """UPDATE contract_month_dispositions SET status='INVALIDATED',
                   updated_by=?, updated_at=UTC_TIMESTAMP(6), version=version+1
                   WHERE tenant_id=? AND id=?""",
                (actor.user_id, TENANT_ID, row["id"]))
            audit(db, actor.user_id, "g102.dispositions.revalidate",
                  "contract_month_dispositions", row["id"],
                  "INVALIDATED: facts appeared after confirmation")

    def g102_invalidate_skipped_contract(db, actor, contract_id):
        """M-16-R1-R1-R1-R1-R1-R1 (GPT round 7): contract-wide variant
        for facts whose disposition evidence is NOT month-scoped.
        disposition_evidence() counts a contract's UNALLOCATED
        payments across ALL months (no period filter), so one such
        payment landing in September is evidence against EVERY
        month's CONFIRMED SKIPPED of that contract -- invalidating
        only the payment's own month would leave the other months'
        CONFIRMED rows consumable on stale evidence (the round-7
        serial counter-example: 2029-08 CONFIRMED surviving a
        September receipt). Same common contract lock and FOR UPDATE
        re-read as the per-month entry; every CONFIRMED SKIPPED row
        of the contract is invalidated, by the same by-construction
        argument (the contract-wide evidence is now non-empty for
        each of those months)."""
        db.execute(
            """SELECT id FROM management_contracts WHERE tenant_id=? AND id=?
               FOR UPDATE""",
            (TENANT_ID, contract_id)).fetchone()
        rows = db.execute(
            """SELECT id FROM contract_month_dispositions WHERE tenant_id=?
               AND management_contract_id=?
               AND status='CONFIRMED' AND result='SKIPPED' FOR UPDATE""",
            (TENANT_ID, contract_id)).fetchall()
        for row in rows:
            db.execute(
                """UPDATE contract_month_dispositions SET status='INVALIDATED',
                   updated_by=?, updated_at=UTC_TIMESTAMP(6), version=version+1
                   WHERE tenant_id=? AND id=?""",
                (actor.user_id, TENANT_ID, row["id"]))
            audit(db, actor.user_id, "g102.dispositions.revalidate",
                  "contract_month_dispositions", row["id"],
                  "INVALIDATED: contract-wide facts appeared after confirmation")

    def charge_values(lease, contract, charge_type, month, amount, source, first=None, last=None, due=None):
        code = charge_type["charge_code"]
        rule = contract["charge_rule_snapshot"].get(code)
        if not rule or rule["id"] != charge_type["id"] or rule["beneficiary_type"] not in {"OWNER", "COMPANY"}:
            return None
        snapshot = dict(rule)
        if snapshot["beneficiary_type"] == "OWNER":
            snapshot["owner_party_id"] = contract["owner_party_id"]
        tax_amount = 0
        if rule["tax_category"] == "TAXABLE":
            configured_rate = rule.get("tax_rate")
            rate = Decimal("0.10") if configured_rate is None else Decimal(str(configured_rate))
            # Exact arithmetic preserves floor rounding even for BIGINT amounts.
            numerator, denominator = rate.as_integer_ratio()
            tax_amount = amount * numerator // (denominator + numerator)
            snapshot["tax_rate"] = str(rate)
        key = uuid.uuid4().hex
        return dict(
            charge_code=f"C-{key}", lease_id=lease["id"], management_contract_id=contract["id"],
            charge_type_id=charge_type["id"], service_month=month, service_from=first, service_to=last,
            due_date=due or month.replace(day=min(lease["payment_due_day"], month_end(month).day)),
            amount=amount, tax_category=rule["tax_category"], tax_amount=tax_amount,
            beneficiary_snapshot=json.dumps(snapshot), source_type=source,
            source_reference=key, status="UNPAID",
        )

    def lease_service_period(lease, month, last_day):
        first = max(month, lease["actual_move_in_date"] or lease["start_date"])
        last = min(last_day, lease["actual_move_out_date"] or lease["scheduled_move_out_date"]
                   or lease["scheduled_end_date"] or last_day)
        return first, last

    def g105_b4_billing_boundary(db, lease_id):
        """PATCH-02-04 generator boundary input (G1-05 B4 wiring).

        Returns (legal_end_date, hold_candidate_date):
        - legal_end_date: the confirmed legal end of the lease from
          the B3 termination-case record (the case legal_end_date is
          set only by the confirmed-effective paths -- the
          qualification-separated TERMINATION_EFFECTIVE chain head),
          or None when the lease has no effective termination.
        - hold_candidate_date: the earliest candidate end date while
          one of the three enumerated hold triggers is open:
          (i) a termination candidate still in CANDIDATE state,
          (ii) a termination-effect legal determination still
          PENDING (UNCONFIRMED) or DISPUTED (CONTESTED),
          (iii) a unilateral notice whose end date is still under
          management confirmation (scheduled date recorded, legal
          end not confirmed). Ordinary proposals / negotiations do
          NOT hold generation. USAGE_DAMAGES is never generated here
          (the generator only ever selects RENT / COMMON_FEE)."""
        head_rows = db.execute(
            """SELECT e.payload, e.fact_date FROM lifecycle_events e
               WHERE e.tenant_id=? AND e.subject_type='LEASE'
                 AND e.subject_id=?
                 AND e.event_kind='TERMINATION_EFFECTIVE'
                 AND e.confirmation_status IN ('CONFIRMED',
                                               'NOT_REQUIRED')
                 AND NOT EXISTS (
                     SELECT 1 FROM lifecycle_events sup
                     WHERE sup.tenant_id=e.tenant_id
                       AND sup.root_event_id=e.root_event_id
                       AND sup.supersedes_event_id=e.id
                       AND sup.confirmation_status IN ('CONFIRMED',
                                                       'NOT_REQUIRED'))
               ORDER BY e.id""",
            (TENANT_ID, lease_id)).fetchall()
        legal_end = None
        for head_row in head_rows:
            try:
                head_payload = json.loads(head_row["payload"] or "{}")
            except (TypeError, ValueError):
                head_payload = {}
            if not isinstance(head_payload, dict):
                head_payload = {}
            candidate_end = head_payload.get("effective_end_date") or \
                (str(head_row["fact_date"]) if head_row["fact_date"]
                 else None)
            if candidate_end is not None:
                candidate_end = str(candidate_end)[:10]
                if legal_end is None or candidate_end > legal_end:
                    legal_end = candidate_end
        if legal_end is not None:
            return date.fromisoformat(legal_end), None
        # No TERMINATION_EFFECTIVE chain head exists for this lease:
        # fall back to the termination-case record (the case
        # legal_end_date is set only by the confirmed-effective
        # paths). The chain head, when present, is authoritative --
        # the F-B4-1 defect was the case MAX being consulted even
        # when a valid chain said otherwise.
        row = db.execute(
            """SELECT MAX(legal_end_date) AS d FROM termination_cases
               WHERE tenant_id=? AND subject_type='LEASE'
                 AND subject_id=? AND legal_end_date IS NOT NULL""",
            (TENANT_ID, lease_id)).fetchone()
        legal_end = row["d"] if row else None
        if legal_end is not None:
            return legal_end, None
        triggers = []
        cand = db.execute(
            """SELECT COUNT(*) AS n FROM termination_candidates c
               WHERE c.tenant_id=? AND c.subject_type='LEASE'
                 AND c.subject_id=? AND c.qualification='CANDIDATE'
                 AND c.transition_seq=(
                     SELECT MAX(c2.transition_seq)
                     FROM termination_candidates c2
                     WHERE c2.tenant_id=c.tenant_id
                       AND c2.candidate_id=c.candidate_id)""",
            (TENANT_ID, lease_id)).fetchone()
        case_row = db.execute(
            """SELECT MIN(scheduled_end_date) AS d FROM termination_cases
               WHERE tenant_id=? AND subject_type='LEASE'
                 AND subject_id=? AND legal_end_date IS NULL
                 AND case_status <> 'CLOSED'
                 AND scheduled_end_date IS NOT NULL""",
            (TENANT_ID, lease_id)).fetchone()
        earliest_case = case_row["d"] if case_row else None
        if cand and cand["n"]:
            triggers.append(earliest_case)
        det = db.execute(
            """SELECT determination_status, effective_date
               FROM legal_determinations
               WHERE tenant_id=? AND subject_type='LEASE'
                 AND subject_id=? AND topic IN
                     ('TERMINATION_EFFECT','LANDLORD_TERMINATION_EFFECT')
               ORDER BY id DESC LIMIT 1""",
            (TENANT_ID, lease_id)).fetchone()
        if det and det["determination_status"] in ("PENDING", "DISPUTED"):
            triggers.append(det["effective_date"] or earliest_case)
        agreed_row = db.execute(
            """SELECT COUNT(*) AS n FROM lifecycle_events
               WHERE tenant_id=? AND subject_type='LEASE'
                 AND subject_id=? AND event_kind='TERMINATION_AGREED'
                 AND confirmation_status IN ('CONFIRMED',
                                             'NOT_REQUIRED')""",
            (TENANT_ID, lease_id)).fetchone()
        agreed_exists = bool(agreed_row and agreed_row["n"])
        det_confirmed_effective = det is not None and \
            det["determination_status"] == "CONFIRMED_EFFECTIVE"
        if earliest_case is not None and not agreed_exists and \
                not det_confirmed_effective:
            triggers.append(earliest_case)
        dated = [d for d in triggers if d is not None]
        if triggers and not dated:
            lease_row = db.execute(
                "SELECT scheduled_end_date FROM leases "
                "WHERE tenant_id=? AND id=?",
                (TENANT_ID, lease_id)).fetchone()
            if lease_row and lease_row["scheduled_end_date"]:
                dated.append(lease_row["scheduled_end_date"])
        return None, (min(dated) if dated else None)

    def g105_b4_snapshot(db, lease, contract, as_of=None):
        """PATCH-02-03 responsibility snapshot (values, never
        re-derived later): debtor = the primary LESSEE party of the
        lease at generation time, creditor = the management
        contract's owner party as ORIGINAL_LANDLORD."""
        lp = db.execute(
            """SELECT id, party_id FROM lease_parties
               WHERE tenant_id=? AND lease_id=? AND party_role='LESSEE'
                 AND is_primary=1 ORDER BY valid_from DESC, id DESC
               LIMIT 1""",
            (TENANT_ID, lease["id"])).fetchone()
        terms_version_id = None
        if as_of is not None:
            tv = db.execute(
                """SELECT id FROM lease_terms_versions
                   WHERE tenant_id=? AND contract_id=?
                     AND version_status<>'SUPERSEDED'
                     AND effective_from<=?
                     AND (effective_to IS NULL OR effective_to>? )
                   ORDER BY effective_from DESC, id DESC LIMIT 1""",
                (TENANT_ID, lease["id"], as_of, as_of)).fetchone()
            terms_version_id = tv["id"] if tv else None
        return dict(
            debtor_party_id=(lp["party_id"] if lp
                             else lease["tenant_party_id"]),
            debtor_lease_party_id=(lp["id"] if lp else None),
            creditor_party_id=contract["owner_party_id"],
            creditor_source="ORIGINAL_LANDLORD",
            snapshot_terms_version_id=terms_version_id,
        )

    @router.post("/maintenance/establish-lease-terms-v1")
    def establish_lease_terms_v1(payload: dict = None,
                                 actor=Depends(require_staff)):
        """FIX-I WS1 (F-R5-01): the regular establishment path for the
        initial (v1) lease terms of migrated leases. Scans every lease
        of the tenant and calls the existing idempotent primitive
        g102_ensure_terms_v1 scoped to leases, with the source fixed to
        "MIGRATION" (the same value the original backfill used).
        backfill_g102 is never re-run: the only writes are the missing
        lease_terms_versions rows plus this audit row."""

        def operation(db):
            leases = db.execute(
                "SELECT * FROM leases WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,),
            ).fetchall()
            established, already_present, ineligible = [], 0, 0
            for lease in leases:
                existing = db.execute(
                    """SELECT id FROM lease_terms_versions
                       WHERE tenant_id=? AND contract_id=? AND terms_version=1""",
                    (TENANT_ID, lease["id"]),
                ).fetchone()
                if existing:
                    already_present += 1
                    continue
                version_id = g102_ensure_terms_v1(
                    db, "lease", lease, actor_id=actor.user_id,
                    source="MIGRATION")
                if version_id is None:
                    ineligible += 1
                else:
                    established.append(lease["id"])
            result = {
                "examined": len(leases),
                "established": len(established),
                "already_present": already_present,
                "ineligible": ineligible,
                "established_lease_ids": established,
            }
            audit(db, actor.user_id,
                  "rental.maintenance.lease_terms_v1_established",
                  "lease_terms_versions", None,
                  f"examined={result['examined']} "
                  f"established={result['established']} "
                  f"already_present={already_present} "
                  f"ineligible={ineligible}")
            return result

        return write(operation)

    @router.post("/maintenance/recompose-charge-rule-snapshots")
    def recompose_charge_rule_snapshots(payload: dict = None,
                                        actor=Depends(require_staff)):
        """FIX-J WS-B (F-R5-03): the regular recomposition path for
        already-posted management contracts whose charge_rule_snapshot
        is in the fee-plan summary form (7 keys, no per-charge-code
        entries -- the g106 migration shape before WS-A). A contract
        is a target iff NONE of the keys of its charge_rule_snapshot
        is a charge code of the tenant's charge_types (the shape
        predicate fixed by the FIX-J pre-confirmation verdict ruling
        5; the contract's origin is never consulted). The
        recomposition derives the per-charge-code form with the one
        shared derivation (derive_charge_rule_snapshot -- the
        plan_snapshots semantics themselves) from the contract's fee
        plan and the tenant's charge_types dictionary only, and
        applies the identical derived value to BOTH the contract row
        and the embedded charge_rule_snapshot of the contract's
        current terms version (the version the row mirrors: the
        non-SUPERSEDED version effective today, resolved with the
        spec 3.2 / resolve_terms_version semantics). It is a
        re-synthesis of the existing version's embedded snapshot --
        no new terms version is created and the g102 amendment path
        is not used. Contracts that cannot be derived or whose
        current version cannot be identified are skipped fail-closed
        with counted reasons; per-code-form contracts are untouched,
        so a re-run is a no-op."""

        def operation(db):
            today = date.today()
            contracts = db.execute(
                "SELECT * FROM management_contracts WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,),
            ).fetchall()
            code_rows = db.execute(
                "SELECT charge_code FROM charge_types WHERE tenant_id=? AND status='ACTIVE'",
                (TENANT_ID,),
            ).fetchall()
            active_codes = {row["charge_code"] for row in code_rows}
            recomposed, already_ok = [], 0
            skipped = {}

            def skip(contract_id, reason):
                skipped.setdefault(reason, []).append(contract_id)

            for raw in contracts:
                contract = decode(dict(raw))
                snapshot = contract.get("charge_rule_snapshot")
                if isinstance(snapshot, str):
                    snapshot = json.loads(snapshot)
                if not isinstance(snapshot, dict):
                    snapshot = {}
                if any(key in active_codes for key in snapshot):
                    already_ok += 1
                    continue
                contract_id = contract["id"]
                if not active_codes:
                    skip(contract_id, "NO_ACTIVE_CHARGE_TYPES")
                    continue
                plan = None
                if contract.get("fee_plan_id") is not None:
                    plan = db.execute(
                        "SELECT * FROM fee_plans WHERE tenant_id=? AND id=?",
                        (TENANT_ID, contract["fee_plan_id"]),
                    ).fetchone()
                if plan is None:
                    skip(contract_id, "FEE_PLAN_MISSING")
                    continue
                if plan["status"] != "ACTIVE":
                    skip(contract_id, "FEE_PLAN_NOT_ACTIVE")
                    continue
                derived = derive_charge_rule_snapshot(db, TENANT_ID)
                if not derived:
                    skip(contract_id, "NO_ACTIVE_CHARGE_TYPES")
                    continue
                version_row = db.execute(
                    """SELECT * FROM contract_terms_versions
                       WHERE tenant_id=? AND contract_id=?
                         AND version_status<>'SUPERSEDED'
                         AND effective_from<=?
                         AND (effective_to IS NULL OR effective_to>?)
                       ORDER BY effective_from DESC, terms_version DESC
                       LIMIT 1""",
                    (TENANT_ID, contract_id, today, today),
                ).fetchone()
                if version_row is None:
                    skip(contract_id, "NO_CURRENT_TERMS_VERSION")
                    continue
                terms_snapshot = version_row["terms_snapshot"]
                if isinstance(terms_snapshot, str):
                    terms_snapshot = json.loads(terms_snapshot)
                terms_snapshot = dict(terms_snapshot)
                terms_snapshot["charge_rule_snapshot"] = derived
                fresh = get(db, "management_contracts", contract_id)
                update(db, actor, "management_contracts", fresh,
                       {"charge_rule_snapshot": json.dumps(derived)})
                update(db, actor, "contract_terms_versions",
                       dict(version_row),
                       {"terms_snapshot": json.dumps(terms_snapshot,
                                                     ensure_ascii=False)})
                recomposed.append(contract_id)
            result = {
                "examined": len(contracts),
                "recomposed": len(recomposed),
                "already_per_code_form": already_ok,
                "skipped": sum(len(ids) for ids in skipped.values()),
                "skip_reasons": {reason: len(ids)
                                 for reason, ids in skipped.items()},
                "skipped_contract_ids": skipped,
                "recomposed_contract_ids": recomposed,
            }
            audit(db, actor.user_id,
                  "rental.maintenance.charge_rule_snapshots_recomposed",
                  "management_contracts", None,
                  f"examined={result['examined']} "
                  f"recomposed={result['recomposed']} "
                  f"already_per_code_form={already_ok} "
                  f"skipped={result['skipped']} "
                  f"skip_reasons={result['skip_reasons']}")
            return result

        return write(operation)

    @router.post("/maintenance/recompose-terms-snapshot-fee-plan-keys")
    def recompose_terms_snapshot_fee_plan_keys(payload: dict = None,
                                               actor=Depends(require_staff)):
        """FIX-K WS-1 (F-R5-04): the regular recomposition path for
        terms versions whose embedded terms_snapshot lacks the
        top-level fee_plan_id key (the g106 migration shape). Target
        identification is by snapshot SHAPE only: the contract's
        current terms version (resolved exactly like WS-B) whose
        terms_snapshot has no top-level fee_plan_id. The recomposed
        values are derived ONLY from the contract row's frozen
        fee_plan_id / fee_plan_version. Before applying, the embedded
        fee_plan_snapshot's plan_code / plan_version are verified
        against the fee_plans row the contract row references; a
        mismatch is skipped fail-closed with a counted reason
        (FEE_PLAN_MISSING / PLAN_SNAPSHOT_MISMATCH / NO_TERMS_VERSION).
        The application is a re-synthesis of the EXISTING version's
        embedded snapshot (the two keys are added; every other
        embedded element is unchanged) -- no new terms version is
        created, the g102 amendment path is not used, and the contract
        row is not modified. payee_party_id is NOT added (ruling K-1:
        adding it would change the RW-8 proof structure). fee_segments'
        required shape is not weakened. Re-running is a no-op."""

        def operation(db):
            today = date.today()
            contracts = db.execute(
                "SELECT * FROM management_contracts WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,),
            ).fetchall()
            recomposed, already_ok = [], 0
            skipped = {}

            def skip(contract_id, reason):
                skipped.setdefault(reason, []).append(contract_id)

            for raw in contracts:
                contract = decode(dict(raw))
                contract_id = contract["id"]
                version_row = db.execute(
                    """SELECT * FROM contract_terms_versions
                       WHERE tenant_id=? AND contract_id=?
                         AND version_status<>'SUPERSEDED'
                         AND effective_from<=?
                         AND (effective_to IS NULL OR effective_to>?)
                       ORDER BY effective_from DESC, terms_version DESC
                       LIMIT 1""",
                    (TENANT_ID, contract_id, today, today),
                ).fetchone()
                if version_row is None:
                    skip(contract_id, "NO_TERMS_VERSION")
                    continue
                terms_snapshot = version_row["terms_snapshot"]
                if isinstance(terms_snapshot, str):
                    terms_snapshot = json.loads(terms_snapshot)
                if not isinstance(terms_snapshot, dict):
                    terms_snapshot = {}
                if terms_snapshot.get("fee_plan_id") is not None:
                    already_ok += 1
                    continue
                plan = None
                if contract.get("fee_plan_id") is not None:
                    plan = db.execute(
                        "SELECT * FROM fee_plans WHERE tenant_id=? AND id=?",
                        (TENANT_ID, contract["fee_plan_id"]),
                    ).fetchone()
                if plan is None:
                    skip(contract_id, "FEE_PLAN_MISSING")
                    continue
                embedded = terms_snapshot.get("fee_plan_snapshot")
                if isinstance(embedded, dict) and embedded:
                    if embedded.get("plan_code") != plan["plan_code"] or \
                            int(embedded.get("plan_version") or 0) != \
                            int(plan["plan_version"]):
                        skip(contract_id, "PLAN_SNAPSHOT_MISMATCH")
                        continue
                fresh_snapshot = dict(terms_snapshot)
                fresh_snapshot["fee_plan_id"] = contract["fee_plan_id"]
                fresh_snapshot["fee_plan_version"] = \
                    contract["fee_plan_version"]
                update(db, actor, "contract_terms_versions",
                       dict(version_row),
                       {"terms_snapshot": json.dumps(fresh_snapshot,
                                                     ensure_ascii=False)})
                recomposed.append(contract_id)
            result = {
                "examined": len(contracts),
                "recomposed": len(recomposed),
                "already_has_fee_plan_id": already_ok,
                "skipped": sum(len(ids) for ids in skipped.values()),
                "skip_reasons": {reason: len(ids)
                                 for reason, ids in skipped.items()},
                "skipped_contract_ids": skipped,
                "recomposed_contract_ids": recomposed,
            }
            audit(db, actor.user_id,
                  "rental.maintenance.terms_snapshot_fee_plan_keys_recomposed",
                  "management_contracts", None,
                  f"examined={result['examined']} "
                  f"recomposed={result['recomposed']} "
                  f"already_has_fee_plan_id={already_ok} "
                  f"skipped={result['skipped']} "
                  f"skip_reasons={result['skip_reasons']}")
            return result

        return write(operation)

    @router.post("/maintenance/recompose-terms-snapshot-fee-plan-version")
    def recompose_terms_snapshot_fee_plan_version(payload: dict = None,
                                                  actor=Depends(require_staff)):
        """FIX-M WS-M2 (F-R5-11): the regular recomposition path that
        re-points terms snapshots (and the management-contract mirror)
        from one fee plan version to the next version of the same
        plan_code (default FP-G107 plan_version 1 -> 2). Target
        identification is by snapshot SHAPE only: the contract's
        current terms version (resolved exactly like WS-B/WS-1: the
        non-SUPERSEDED version effective TODAY -- execution-date
        resolution, FIX-M review filing 2) whose terms_snapshot
        references the from-version BOTH by fee_plan_id pointing at
        the from-version row AND by the embedded fee_plan_snapshot's
        plan_code / plan_version matching it; a snapshot where only
        one side matches is skipped fail-closed with a counted reason
        (PLAN_SNAPSHOT_MISMATCH). Preconditions are verified
        fail-closed BEFORE any write (whole refusal, no partial
        application): the to-version row exists, is ACTIVE, its
        included_charge_types is exactly ["RENT"], its amount-related
        columns equal the from-version's, and every target contract's
        start_date lies within the to-version's effective period
        (FIX-M review filing 1; the plan_snapshots shape requirement).
        The recomposition is a re-synthesis of the EXISTING version's
        embedded snapshot: fee_plan_id / fee_plan_version are
        re-pointed and the embedded fee_plan_snapshot is re-derived
        from the to-version fee_plans row in the snapshot_fields form
        (no hand input, no edited copy of the old embedding); every
        other embedded element is preserved byte-identically, and the
        management contract row's mirror (the same three keys) is set
        to the same values in the same transaction. No new terms
        version is created and the g102 amendment path is not used.
        Re-running is a no-op (already re-pointed contracts are out of
        the target predicate)."""

        def operation(db):
            body = payload or {}
            plan_code = body.get("plan_code") or "FP-G107"
            from_version = int(body.get("from_version") or 1)
            to_version = int(body.get("to_version") or 2)
            rows = db.execute(
                """SELECT * FROM fee_plans WHERE tenant_id=?
                   AND plan_code=? AND plan_version IN (?, ?)
                   ORDER BY plan_version""",
                (TENANT_ID, plan_code, from_version, to_version),
            ).fetchall()
            plans = {int(r["plan_version"]): decode(dict(r)) for r in rows}
            v_from = plans.get(from_version)
            v_to = plans.get(to_version)
            if v_from is None:
                invalid(f"付け替え元の fee plan {plan_code} v{from_version} が存在しません")
            if v_to is None:
                invalid(f"付け替え先の fee plan {plan_code} v{to_version} が存在しません")
            if v_to["status"] != "ACTIVE":
                invalid(f"付け替え先の fee plan {plan_code} v{to_version} が ACTIVE ではありません")
            if v_to.get("included_charge_types") != ["RENT"]:
                invalid("付け替え先の fee plan の included_charge_types が [\"RENT\"] ではありません")
            amount_fields = ("rate", "calculation_basis", "tax_inclusive",
                             "tax_rate", "vacancy_exempt", "rounding_rule",
                             "minimum_fee")
            differing = [key for key in amount_fields
                         if str(v_from[key]) != str(v_to[key])]
            if differing:
                invalid("付け替え先の fee plan の金額関連列が付け替え元と一致しません"
                        f"（{', '.join(differing)}）")
            today = date.today()
            contracts = db.execute(
                "SELECT * FROM management_contracts WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,),
            ).fetchall()
            targets, already_v2, not_target = [], 0, 0
            skipped = {}

            def skip(contract_id, reason):
                skipped.setdefault(reason, []).append(contract_id)

            for raw in contracts:
                contract = decode(dict(raw))
                contract_id = contract["id"]
                version_row = db.execute(
                    """SELECT * FROM contract_terms_versions
                       WHERE tenant_id=? AND contract_id=?
                         AND version_status<>'SUPERSEDED'
                         AND effective_from<=?
                         AND (effective_to IS NULL OR effective_to>?)
                       ORDER BY effective_from DESC, terms_version DESC
                       LIMIT 1""",
                    (TENANT_ID, contract_id, today, today),
                ).fetchone()
                if version_row is None:
                    skip(contract_id, "NO_TERMS_VERSION")
                    continue
                terms_snapshot = version_row["terms_snapshot"]
                if isinstance(terms_snapshot, str):
                    terms_snapshot = json.loads(terms_snapshot)
                if not isinstance(terms_snapshot, dict):
                    terms_snapshot = {}
                embedded = terms_snapshot.get("fee_plan_snapshot")
                if isinstance(embedded, str):
                    try:
                        embedded = json.loads(embedded)
                    except ValueError:
                        embedded = None
                if not isinstance(embedded, dict):
                    embedded = {}
                ref_id = terms_snapshot.get("fee_plan_id")
                ref_is_from = ref_id is not None and int(ref_id) == int(v_from["id"])
                ref_is_to = ref_id is not None and int(ref_id) == int(v_to["id"])
                emb_is_from = embedded.get("plan_code") == plan_code and \
                    int(embedded.get("plan_version") or 0) == from_version
                emb_is_to = embedded.get("plan_code") == plan_code and \
                    int(embedded.get("plan_version") or 0) == to_version
                if ref_is_to and emb_is_to:
                    already_v2 += 1
                    continue
                if not (ref_is_from and emb_is_from):
                    if ref_is_from or emb_is_from or ref_is_to or emb_is_to:
                        skip(contract_id, "PLAN_SNAPSHOT_MISMATCH")
                    else:
                        not_target += 1
                    continue
                if contract.get("fee_plan_id") is not None and \
                        int(contract["fee_plan_id"]) != int(ref_id):
                    skip(contract_id, "MIRROR_MISMATCH")
                    continue
                targets.append((contract, dict(version_row), terms_snapshot))
            for contract, _vrow, _snap in targets:
                start = contract["start_date"]
                if start < v_to["effective_from"] or \
                        (v_to["effective_to"] and start > v_to["effective_to"]):
                    invalid("対象契約の開始日が付け替え先 fee plan の有効期間外です"
                            f"（contract {contract['id']}）")
            fresh_embedded = {
                key: str(v_to[key]) if isinstance(v_to[key], Decimal) else v_to[key]
                for key in snapshot_fields}
            recomposed = []
            for contract, version_row, terms_snapshot in targets:
                contract_id = contract["id"]
                fresh_snapshot = dict(terms_snapshot)
                fresh_snapshot["fee_plan_id"] = v_to["id"]
                fresh_snapshot["fee_plan_version"] = to_version
                fresh_snapshot["fee_plan_snapshot"] = fresh_embedded
                update(db, actor, "contract_terms_versions",
                       version_row,
                       {"terms_snapshot": json.dumps(fresh_snapshot,
                                                     ensure_ascii=False)})
                update(db, actor, "management_contracts",
                       contract,
                       {"fee_plan_id": v_to["id"],
                        "fee_plan_version": to_version,
                        "fee_plan_snapshot": json.dumps(fresh_embedded,
                                                        ensure_ascii=False)})
                recomposed.append(contract_id)
            result = {
                "examined": len(contracts),
                "recomposed": len(recomposed),
                "already_v2": already_v2,
                "not_target": not_target,
                "skipped": sum(len(ids) for ids in skipped.values()),
                "skip_reasons": {reason: len(ids)
                                 for reason, ids in skipped.items()},
                "skipped_contract_ids": skipped,
                "recomposed_contract_ids": recomposed,
                "plan_ref_before": {"id": v_from["id"],
                                    "plan_code": plan_code,
                                    "plan_version": from_version},
                "plan_ref_after": {"id": v_to["id"],
                                   "plan_code": plan_code,
                                   "plan_version": to_version},
            }
            audit(db, actor.user_id,
                  "rental.maintenance.terms_snapshot_fee_plan_version_recomposed",
                  "management_contracts", None,
                  f"examined={result['examined']} "
                  f"recomposed={result['recomposed']} "
                  f"already_v2={already_v2} "
                  f"not_target={not_target} "
                  f"skipped={result['skipped']} "
                  f"skip_reasons={result['skip_reasons']} "
                  f"plan {plan_code} v{from_version}->v{to_version}")
            return result

        return write(operation)

    @router.post("/g105/maintenance/bind-issued-package")
    def bind_issued_package(payload: dict = None,
                            actor=Depends(require_staff)):
        """FIX-O WS-O2 (F-R5-12): the regular binding path for legacy
        documents that reached ISSUED without a package (package_hash
        NULL). Targets are identified by SHAPE only: status='ISSUED'
        AND package_hash IS NULL. Per document, fail-closed
        preconditions (any failure skips the document with a counted
        reason, never a partial binding, never an overwrite):
        (1) content_snapshot parses and its canonical hash equals
        content_hash, (2) status re-confirmed ISSUED under row lock,
        (3) package_manifest / file_id / doc_number all still unset.
        The binding is composed ONLY from the row's frozen values
        (approval_hash carried as-is, NULL included; no invented
        values): official file rendered from the frozen snapshot
        with re-derivation check, doc_number from the shared
        sequence, manifest in the g104 issue form, package_hash =
        canonical_sha256(manifest). NEVER rewritten: status /
        issued_by / issued_at / content_snapshot / content_hash /
        approval_hash / second_confirmer fields / revision_no.
        Existing delivery rows are never rewritten. The audit row
        records that this binding happened through the maintenance
        (backfill) path, with execution time and actor -- it never
        pretends the package existed at issuance time. Idempotent:
        bound documents leave the target predicate, so a re-run is
        a 0-target no-op."""

        def operation(db):
            from backend import domain_g104 as _g104
            rows = db.execute(
                """SELECT id FROM document_instances
                   WHERE tenant_id=? AND status='ISSUED'
                     AND package_hash IS NULL ORDER BY id""",
                (TENANT_ID,)).fetchall()
            bound = []
            skipped = {}

            def skip(doc_id, reason):
                skipped.setdefault(reason, []).append(doc_id)

            for raw in rows:
                doc_id = int(raw["id"])
                doc = get(db, "document_instances", doc_id, lock=True)
                if doc["status"] != "ISSUED" or doc["package_hash"]:
                    skip(doc_id, "NOT_TARGET_ANYMORE")
                    continue
                if doc["package_manifest"] is not None or \
                        doc["file_id"] is not None or \
                        doc["doc_number"] is not None:
                    skip(doc_id, "PARTIALLY_BOUND")
                    continue
                content = doc["content_snapshot"]
                if isinstance(content, str):
                    try:
                        parsed = json.loads(content) if content else {}
                    except ValueError:
                        skip(doc_id, "SNAPSHOT_UNPARSEABLE")
                        continue
                else:
                    parsed = content
                if _g104.canonical_sha256(parsed) != doc["content_hash"] \
                        and hashlib.sha256(json.dumps(
                            parsed, ensure_ascii=False,
                            sort_keys=True).encode("utf-8")).hexdigest() \
                        != doc["content_hash"]:
                    skip(doc_id, "CONTENT_HASH_MISMATCH")
                    continue
                issued_at = doc["issued_at"]
                year = (issued_at + timedelta(hours=9)).year \
                    if isinstance(issued_at, datetime) else \
                    datetime.utcnow().year
                db.execute(
                    """INSERT INTO doc_number_sequences
                       (tenant_id, fiscal_year, last_seq, created_by,
                        updated_by)
                       VALUES (?, ?, 0, ?, ?)
                       ON DUPLICATE KEY UPDATE fiscal_year=fiscal_year""",
                    (TENANT_ID, year, actor.user_id, actor.user_id))
                seq_row = db.execute(
                    """SELECT * FROM doc_number_sequences
                       WHERE tenant_id=? AND fiscal_year=?
                       FOR UPDATE""",
                    (TENANT_ID, year)).fetchone()
                next_seq = int(seq_row["last_seq"]) + 1
                update(db, actor, "doc_number_sequences", seq_row,
                       {"last_seq": next_seq})
                doc_number = f"DOC-{year}-{next_seq:06d}"
                pdf, digest = _g104._build_instance_pdf_bytes(
                    dict(doc), doc_number)
                _pdf2, digest2 = _g104._build_instance_pdf_bytes(
                    dict(doc), doc_number)
                if digest != digest2:
                    skip(doc_id, "FILE_REDERIVATION_MISMATCH")
                    continue
                storage_dir = os.environ.get(
                    "ATTACHMENT_STORAGE_DIR", "/app/attachments")
                os.makedirs(storage_dir, exist_ok=True)
                stamp = datetime.utcnow().strftime("%Y%m%d%H%M%S%f")
                storage_key = (f"g105/instances/{doc_id}-{stamp}-"
                               f"{uuid.uuid4().hex[:8]}.pdf")
                path = os.path.join(storage_dir, storage_key)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as handle:
                    handle.write(pdf)
                file_id = insert(db, actor, "stored_files", dict(
                    storage_key=storage_key,
                    original_name=f"{doc_number}.pdf",
                    mime_type="application/pdf",
                    size_bytes=len(pdf),
                    sha256=digest,
                    uploaded_by=actor.user_id,
                    status="ACTIVE"))
                manifest = {
                    "doc_number": doc_number,
                    "document_type": doc["document_type"],
                    "legal_class": doc["legal_class"],
                    "template_version_id": doc["template_version_id"],
                    "recipient_party_id": doc["recipient_party_id"],
                    "content_hash": doc["content_hash"],
                    "approval_hash": doc["approval_hash"],
                    "file_id": file_id,
                    "file_sha256": digest,
                }
                package_hash = _g104.canonical_sha256(manifest)
                update(db, actor, "document_instances", doc, dict(
                    doc_number=doc_number, file_id=file_id,
                    package_manifest=_g104.canonical_json(manifest),
                    package_hash=package_hash))
                bound.append(doc_id)
            result = {
                "examined": len(rows),
                "bound": len(bound),
                "bound_document_ids": bound,
                "skipped": sum(len(v) for v in skipped.values()),
                "skip_reasons": {r: len(v) for r, v in skipped.items()},
                "skipped_document_ids": skipped,
                "binding_path": "FIX-O WS-O2 maintenance backfill",
            }
            audit(db, actor.user_id,
                  "rental.maintenance.issued_package_bound",
                  "document_instances", None,
                  f"examined={result['examined']} "
                  f"bound={result['bound']} "
                  f"bound_ids={bound} "
                  f"skipped={result['skipped']} "
                  f"skip_reasons={result['skip_reasons']} "
                  f"path=FIX-O-WS-O2-backfill "
                  f"at={datetime.utcnow().isoformat()}Z "
                  f"by={actor.user_id}")
            return result

        return write(operation)

    def opening_coverage_contract(db, lease_id):
        """FIX-T (F-RUN010-01): the management contract covering a
        lease for opening-deposit maintenance placement. This is a
        verbatim copy of the query semantics of domain_g106.py
        coverage_contract (the opening-path coverage rule): the
        contract bound by the latest management_contract_units row
        for the lease unit wins (ORDER BY cu.valid_from DESC,
        cu.id DESC LIMIT 1), with no date predicate and no status
        predicate. Returns the contract row or None. Local to
        rental.py so the dependency direction is not reversed;
        coverage_contract itself is unchanged."""
        return db.execute(
            """SELECT mc.* FROM management_contracts mc
               JOIN management_contract_units cu
                 ON cu.tenant_id=mc.tenant_id
                 AND cu.management_contract_id=mc.id
               JOIN leases l ON l.tenant_id=cu.tenant_id
                 AND l.unit_id=cu.unit_id
               WHERE mc.tenant_id=? AND l.id=?
               ORDER BY cu.valid_from DESC, cu.id DESC LIMIT 1""",
            (TENANT_ID, lease_id)).fetchone()

    @router.post("/maintenance/place-opening-deposit")
    def place_opening_deposit(payload: dict = None,
                              actor=Depends(require_staff)):
        """FIX-S WS-S1 (F-X4-02): maintenance placement path for an
        opening deposit row that the opening import (F4, spec 3.3)
        deliberately did not place -- the OWNER-held deposit whose
        coverage contract custodian differs (the L-303 shape).
        Targets are enumerated in the payload (lease_id +
        custodian_type + agreed_amount + received_amount only);
        management_contract_id and custodian_party_id are DERIVED
        from product facts, never taken from the payload:
        coverage via the opening-path coverage rule (FIX-T,
        F-RUN010-01): the management contract bound by the LATEST
        management_contract_units row for the lease unit
        (ORDER BY valid_from DESC, id DESC -- the coverage_contract
        rule of the opening import path, with no date predicate and
        no status predicate), custodian party via
        the G1-02 backfill rule (OWNER -> the lease unit's
        owner_party_id; a value that cannot be derived stays NULL
        and is recorded, never guessed). The coverage derivation
        follows the opening path because this endpoint completes an
        opening row that was not placed: the contract bound is the
        one the opening placement itself would have bound (the
        latest coverage row), not a period evaluation at the lease
        start date -- that evaluation is structurally unsatisfiable
        when contract/coverage start after the lease start
        (F-RUN010-01). Per target, fail-closed
        preconditions under the lease row lock; any failure skips
        that target with a counted reason from the closed set
        (TARGET_NOT_FOUND / ALREADY_PLACED / NO_COVERAGE_CONTRACT /
        AMOUNT_MISMATCH / CUSTODIAN_OUT_OF_DOMAIN /
        COMPANY_CUSTODY_OUT_OF_SCOPE / DUPLICATE_CONFLICT) and
        writes nothing. Deliberately NO coverage-contract
        deposit_custodian consistency check: that predicate is what
        excluded the row at opening, and re-applying it would block
        this complement permanently; the registry (payload) is the
        authority for custodian_type, guarded fail-closed by the
        amount match, coverage existence, absence of an existing
        row and the value domain. COMPANY custody is out of scope
        (its opening form binds a fund segment; that is opening
        import scope, not a maintenance placement). The placed row
        takes the opening form: status HELD, refunded/transferred 0,
        applied_amount 0, migration_batch_id NULL (S-4: the row does
        not pretend to belong to a completed opening batch; its
        provenance is this audit row). No fund_ledger_entries /
        opening_fund_segments rows are created (formula-6 neutral),
        and existing deposits rows are never updated or deleted
        (insert only). Idempotent: a re-run finds the row and skips
        every target as ALREADY_PLACED."""

        def operation(db):
            targets = (payload or {}).get("targets") or []
            placed = []
            skipped = {}

            def skip(lease_id, reason):
                skipped.setdefault(reason, []).append(lease_id)

            for target in targets:
                if not isinstance(target, dict):
                    continue
                lease_id = target.get("lease_id")
                custodian_type = target.get("custodian_type")
                agreed = target.get("agreed_amount")
                received = target.get("received_amount")
                lease = None
                if isinstance(lease_id, int):
                    lease = db.execute(
                        """SELECT * FROM leases WHERE tenant_id=?
                           AND id=? FOR UPDATE""",
                        (TENANT_ID, lease_id)).fetchone()
                if lease is None:
                    skip(lease_id, "TARGET_NOT_FOUND")
                    continue
                existing = db.execute(
                    """SELECT id FROM deposits WHERE tenant_id=?
                       AND lease_id=? FOR UPDATE""",
                    (TENANT_ID, lease_id)).fetchall()
                if existing:
                    skip(lease_id, "ALREADY_PLACED")
                    continue
                contract = opening_coverage_contract(db, lease_id)
                if contract is None or isinstance(contract, str):
                    skip(lease_id, "NO_COVERAGE_CONTRACT")
                    continue
                if not isinstance(agreed, int) or \
                        not isinstance(received, int) or \
                        agreed != lease["deposit_amount"] or \
                        received < 0 or received > agreed:
                    skip(lease_id, "AMOUNT_MISMATCH")
                    continue
                if custodian_type not in ("COMPANY", "OWNER", "OTHER"):
                    skip(lease_id, "CUSTODIAN_OUT_OF_DOMAIN")
                    continue
                if custodian_type == "COMPANY":
                    skip(lease_id, "COMPANY_CUSTODY_OUT_OF_SCOPE")
                    continue
                custodian_party_id = None
                if custodian_type == "OWNER":
                    unit = db.execute(
                        """SELECT owner_party_id FROM units
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, lease["unit_id"])).fetchone()
                    if unit is not None:
                        custodian_party_id = unit["owner_party_id"]
                try:
                    deposit_id = insert(db, actor, "deposits", dict(
                        lease_id=lease_id,
                        management_contract_id=contract["id"],
                        custodian_type=custodian_type,
                        agreed_amount=agreed,
                        received_amount=received,
                        refunded_amount=0,
                        transferred_amount=0,
                        status="HELD",
                        applied_amount=0,
                        custodian_party_id=custodian_party_id,
                        migration_batch_id=None))
                except IntegrityError:
                    skip(lease_id, "DUPLICATE_CONFLICT")
                    continue
                placed.append({
                    "lease_id": lease_id,
                    "deposit_id": deposit_id,
                    "management_contract_id": contract["id"],
                    "custodian_party_id": custodian_party_id,
                })
            result = {
                "examined": len(targets),
                "placed": len(placed),
                "placed_deposits": placed,
                "skipped": sum(len(v) for v in skipped.values()),
                "skip_reasons": {r: len(v) for r, v in skipped.items()},
                "skipped_targets": skipped,
                "placement_path": "FIX-S maintenance placement",
            }
            audit(db, actor.user_id,
                  "rental.maintenance.opening_deposit_placed",
                  "deposits", None,
                  f"examined={result['examined']} "
                  f"placed={result['placed']} "
                  f"placed_deposits={placed} "
                  f"skipped={result['skipped']} "
                  f"skip_reasons={result['skip_reasons']} "
                  f"skipped_targets={skipped} "
                  f"path=FIX-S maintenance placement "
                  f"at={datetime.utcnow().isoformat()}Z "
                  f"by={actor.user_id}")
            return result

        return write(operation)

    def parking_charge_values(parking, contract, charge_type, month,
                              last_day):
        """FIX-I WS2 (F-R5-02): build a parking rent_charges row with the
        same rule / tax / beneficiary semantics as charge_values, but the
        subject is the parking contract: amount is the contract's fixed
        monthly_rent (no proration), and due_date is the parking
        contract's own start day clamped to the month end (the analogue
        of a lease's payment_due_day clamp). The beneficiary snapshot
        carries the subject identity (parking_contract_id + contract
        code). Returns None when the attributed contract has no usable
        RENT rule (counted as NO_CHARGE_RULE by the caller)."""
        rule = contract["charge_rule_snapshot"].get(charge_type["charge_code"])
        if not rule or rule["id"] != charge_type["id"] or \
                rule["beneficiary_type"] not in {"OWNER", "COMPANY"}:
            return None
        snapshot = dict(rule)
        if snapshot["beneficiary_type"] == "OWNER":
            snapshot["owner_party_id"] = contract["owner_party_id"]
        snapshot["parking_contract_id"] = parking["id"]
        snapshot["contract_code"] = parking["contract_code"]
        amount = parking["monthly_rent"]
        tax_amount = 0
        if rule["tax_category"] == "TAXABLE":
            configured_rate = rule.get("tax_rate")
            rate = Decimal("0.10") if configured_rate is None \
                else Decimal(str(configured_rate))
            numerator, denominator = rate.as_integer_ratio()
            tax_amount = amount * numerator // (denominator + numerator)
            snapshot["tax_rate"] = str(rate)
        key = uuid.uuid4().hex
        return dict(
            charge_code=f"C-{key}", lease_id=None,
            parking_contract_id=parking["id"],
            management_contract_id=contract["id"],
            charge_type_id=charge_type["id"], service_month=month,
            service_from=month, service_to=last_day,
            due_date=month.replace(
                day=min(parking["start_date"].day, last_day.day)),
            amount=amount, tax_category=rule["tax_category"],
            tax_amount=tax_amount,
            beneficiary_snapshot=json.dumps(snapshot, ensure_ascii=False),
            source_type="MONTHLY_RECURRING", source_reference=key,
            status="UNPAID",
            debtor_party_id=parking["tenant_party_id"],
            debtor_lease_party_id=None,
            creditor_party_id=contract["owner_party_id"],
            creditor_source="ORIGINAL_LANDLORD",
            snapshot_terms_version_id=None,
        )

    @router.post("/charges/generate")
    def generate_charges(payload: dict, actor=Depends(require_staff)):
        if payload.keys() != {"service_month"}:
            invalid("所属月を指定してください（service_month）")
        month = month_value(payload["service_month"])
        last_day = month_end(month)

        def operation(db):
            require_open_period(db, month)
            leases = db.execute(
                """SELECT id, unit_id FROM leases WHERE tenant_id=?
                   AND status IN ('SIGNED','OCCUPIED','TERMINATION_PENDING','ENDED')
                   AND COALESCE(actual_move_in_date, start_date)<=?
                   AND COALESCE(actual_move_out_date, scheduled_move_out_date, scheduled_end_date, ?)>=?
                   ORDER BY unit_id, id LIMIT 5001""",
                (TENANT_ID, last_day, last_day, month),
            ).fetchall()
            if len(leases) > 5000:
                invalid("月次生成の対象が上限（5,000契約）を超えています")
            unit_locks(db, [lease["unit_id"] for lease in leases])
            types = db.execute(
                """SELECT id, charge_code FROM charge_types WHERE tenant_id=?
                   AND charge_code IN ('RENT','COMMON_FEE') ORDER BY id""", (TENANT_ID,),
            ).fetchall()
            duplicates = {
                (row["lease_id"], row["charge_type_id"]) for row in db.execute(
                    """SELECT lease_id, charge_type_id FROM rent_charges
                       WHERE tenant_id=? AND service_month=? AND source_type='MONTHLY_RECURRING'""",
                    (TENANT_ID, month),
                ).fetchall()
            }
            generated = []
            parking_generated = []
            generated_contracts = set()
            reasons = dict.fromkeys(
                ("ALREADY_EXISTS", "NO_MANAGEMENT_CONTRACT", "NO_CHARGE_RULE",
                 "MANAGEMENT_CHANGED_MIDMONTH", "PARTIAL_MANAGEMENT_COVERAGE"), 0,
            )
            excluded_leases = 0
            for candidate in leases:
                lease = get(db, "leases", candidate["id"], lock=True)
                if lease["status"] not in {"SIGNED", "OCCUPIED", "TERMINATION_PENDING", "ENDED"}:
                    continue
                first, last = lease_service_period(lease, month, last_day)
                if first > last:
                    continue
                # PATCH-02-04 (G1-05 B4): the generator's period-end
                # boundary input is the confirmed legal_end_date --
                # never the move-out date. Early move-out does not
                # truncate rent (it is generated up to legal_end);
                # a delayed move-out does not extend it. While one
                # of the three enumerated hold triggers is open, the
                # month whose period extends past the earliest
                # candidate end date is held (not generated); months
                # fully inside the candidate date generate normally.
                # Candidate confirmation makes the boundary the
                # legal_end_date (the held period is then generated
                # up to it on the next run); candidate rejection
                # releases the hold in full. A boundary inside a
                # CLOSED month never reaches here (require_open_period
                # above); such months follow the supplementary path.
                _legal_end, _hold_candidate = g105_b4_billing_boundary(
                    db, lease["id"])
                if _legal_end is not None:
                    if _legal_end < first:
                        continue
                    last = min(last_day, _legal_end)
                elif _hold_candidate is not None and last > _hold_candidate:
                    continue
                # M-01-R1-R1-R1: lease billing consumes the terms version
                # in effect on the ACTUAL service dates. No valid
                # version -> hard rejection of the whole run (zero
                # writes); a mid-period version switch is explicitly
                # blocked rather than silently billed on the mirror.
                lease_versions = db.execute(
                    """SELECT * FROM lease_terms_versions WHERE tenant_id=?
                       AND contract_id=? AND version_status<>'SUPERSEDED'
                       AND effective_from<=? AND (effective_to IS NULL OR effective_to>?)
                       ORDER BY effective_from, terms_version""",
                    (TENANT_ID, lease["id"], last, first)).fetchall()
                if not lease_versions:
                    invalid("有効な賃貸条項バージョンが存在しないため請求を生成できません"
                            "（契約ミラー値へのフォールバックは禁止されています）")
                # M-01-R1-R1-R1-R1-R1: an INTERSECTING version is not
                # enough -- the same full-coverage guard as
                # calculate_settlement is applied to the lease service
                # period [first, last]. A terms version is a HALF-OPEN
                # interval [effective_from, effective_to): its exclusive
                # end is effective_to ITSELF (the last covered day is
                # effective_to - 1). Only the service period's end is
                # inclusive, so its exclusive end is last + 1 day.
                _cursor = first
                for _version in lease_versions:
                    if _version["effective_from"] > _cursor:
                        break
                    _vend = (_version["effective_to"]
                             if _version["effective_to"] is not None
                             else last + timedelta(days=1))
                    if _vend > _cursor:
                        _cursor = _vend
                if _cursor <= last:
                    invalid("有効な賃貸条項バージョンがサービス期間の一部しか"
                            "覆っていないため請求を生成できません"
                            "（部分カバレッジでの請求生成は禁止されています）")
                # G1-03 carryover 5: a mid-period terms-version switch no
                # longer blocks billing. The service period is split on
                # the versions' HALF-OPEN intervals [effective_from,
                # effective_to) -- the same segmentation convention the
                # section 5 management-fee engine uses on the contract
                # side -- and each segment is priced with ITS version's
                # snapshot, then summed into the single monthly charge.
                # M-36 (RW-5): the first segment's snapshot must NOT
                # override the lease for later segments. Every segment
                # below is priced from its OWN frozen snapshot; the
                # lease row itself is never rewritten here.
                pending = [row for row in types if (lease["id"], row["id"]) not in duplicates]
                reasons["ALREADY_EXISTS"] += len(types) - len(pending)
                if not pending:
                    continue
                contract = management_for_period(db, lease["unit_id"], first, last, full_coverage=True)
                if contract is None:
                    excluded_leases += 1
                    reasons["NO_MANAGEMENT_CONTRACT"] += len(pending)
                    continue
                if isinstance(contract, str):
                    reasons[contract] += len(pending)
                    continue
                for charge_type in pending:
                    amount_key = "rent_amount" if charge_type["charge_code"] == "RENT" else "common_fee_amount"
                    # M-36 (RW-5): every segment is priced from ITS OWN
                    # frozen terms snapshot -- the segment amount AND
                    # its proration_rule. A segment whose snapshot lacks
                    # either is a hard failure: falling back to the
                    # lease mirror would price frozen business from
                    # unfrozen facts. Segments tile [first, last] (the
                    # gap check above already proved coverage); overlap
                    # is proven impossible here, so no day is priced
                    # twice and the tiling itself is the proof.
                    amount = 0
                    _segments = []
                    _covered_until = first.toordinal() - 1
                    for _version in lease_versions:
                        _seg_first = max(first, _version["effective_from"])
                        _seg_end_exclusive = _version["effective_to"] or (last + timedelta(days=1))
                        _seg_last = min(last, _seg_end_exclusive - timedelta(days=1))
                        if _seg_first > _seg_last:
                            continue
                        if _seg_first.toordinal() <= _covered_until:
                            invalid("賃貸条項バージョンの区間が重複しているため請求を生成できません（区間の二重計価は禁止されています）")
                        _snap = _version["terms_snapshot"]
                        _snap = (json.loads(_snap)
                                 if isinstance(_snap, (str, bytes)) else _snap)
                        if not isinstance(_snap, dict) or _snap.get(amount_key) is None or _snap.get("proration_rule") is None:
                            invalid("賃貸条項スナップショットに区間の金額または proration_rule が欠落しているため請求を生成できません（契約ミラー値へのフォールバックは禁止されています）")
                        _monthly = _snap[amount_key]
                        _rule = _snap["proration_rule"]
                        _seg_days = (_seg_last - _seg_first).days + 1
                        if _rule == "ACTUAL_DAYS_FLOOR":
                            _seg_amount = _monthly * _seg_days // last_day.day
                        elif _seg_first == first and _seg_last == last:
                            _seg_amount = _monthly
                        else:
                            _seg_amount = _monthly * _seg_days // last_day.day
                        amount += _seg_amount
                        _covered_until = max(_covered_until, _seg_last.toordinal())
                        _segments.append(dict(
                            terms_version=_version["terms_version"],
                            segment_from=_seg_first.isoformat(),
                            segment_to=_seg_last.isoformat(),
                            days=_seg_days, monthly_amount=_monthly,
                            proration_rule=_rule, amount=_seg_amount))
                    values = charge_values(lease, contract, charge_type, month, amount, "MONTHLY_RECURRING", first, last)
                    if values is not None:
                        # PATCH-02-03 (G1-05 B4): responsibility
                        # snapshot is stored as values on the charge.
                        values.update(g105_b4_snapshot(
                            db, lease, contract, as_of=first))
                    if values is not None:
                        # Reproducible provenance: each segment's frozen
                        # version and amount source ride on the charge.
                        _bs = values["beneficiary_snapshot"]
                        _bs = json.loads(_bs) if isinstance(_bs, (str, bytes)) else dict(_bs)
                        _bs["rent_segments"] = _segments
                        values["beneficiary_snapshot"] = json.dumps(_bs, ensure_ascii=False)
                    if values is None:
                        reasons["NO_CHARGE_RULE"] += 1
                    else:
                        generated.append(insert(db, actor, "rent_charges", values))
                        generated_contracts.add(values["management_contract_id"])
            # FIX-I WS2 (F-R5-02): parking charges, in the same
            # operation / transaction / audit as the lease charges
            # above. A parking contract is generated only when it
            # covers the whole month and the parking lot's building is
            # covered, for every unit, by one single management
            # contract; anything else is counted under a reason code,
            # never silently dropped and never guessed.
            parking_reasons = dict.fromkeys(
                ("ALREADY_EXISTS", "NO_MANAGEMENT_CONTRACT",
                 "PARTIAL_MANAGEMENT_COVERAGE", "PARTIAL_PARKING_COVERAGE",
                 "NO_CHARGE_RULE"), 0,
            )
            rent_type = next((row for row in types
                              if row["charge_code"] == "RENT"), None)
            parking_rows = db.execute(
                """SELECT pc.*, pl.building_id AS building_id,
                          pl.lot_code AS lot_code
                   FROM parking_contracts pc
                   JOIN parking_lots pl
                     ON pl.tenant_id=pc.tenant_id AND pl.id=pc.parking_lot_id
                   WHERE pc.tenant_id=? AND pc.status='ACTIVE'
                   ORDER BY pc.id""",
                (TENANT_ID,),
            ).fetchall()
            parking_duplicates = {
                (row["parking_contract_id"], row["charge_type_id"])
                for row in db.execute(
                    """SELECT parking_contract_id, charge_type_id
                       FROM rent_charges
                       WHERE tenant_id=? AND service_month=?
                         AND source_type='MONTHLY_RECURRING'
                         AND parking_contract_id IS NOT NULL""",
                    (TENANT_ID, month),
                ).fetchall()
            }
            for parking in parking_rows:
                if parking["start_date"] > month or (
                        parking["end_date"] is not None
                        and parking["end_date"] < last_day):
                    if parking["start_date"] <= last_day and (
                            parking["end_date"] is None
                            or parking["end_date"] >= month):
                        parking_reasons["PARTIAL_PARKING_COVERAGE"] += 1
                    continue
                if rent_type is None:
                    parking_reasons["NO_CHARGE_RULE"] += 1
                    continue
                if (parking["id"], rent_type["id"]) in parking_duplicates:
                    parking_reasons["ALREADY_EXISTS"] += 1
                    continue
                unit_ids = [row["id"] for row in db.execute(
                    "SELECT id FROM units WHERE tenant_id=? AND building_id=?",
                    (TENANT_ID, parking["building_id"]),
                ).fetchall()]
                unit_locks(db, unit_ids)
                contracts = []
                attribution_block = None
                for unit_id in unit_ids:
                    found = management_for_period(
                        db, unit_id, month, last_day, full_coverage=True)
                    if found is None:
                        attribution_block = "NO_MANAGEMENT_CONTRACT"
                        break
                    if isinstance(found, str):
                        attribution_block = "PARTIAL_MANAGEMENT_COVERAGE"
                        break
                    contracts.append(found)
                if attribution_block is None:
                    if not contracts:
                        attribution_block = "NO_MANAGEMENT_CONTRACT"
                    elif len({c["id"] for c in contracts}) > 1:
                        attribution_block = "PARTIAL_MANAGEMENT_COVERAGE"
                if attribution_block is not None:
                    parking_reasons[attribution_block] += 1
                    continue
                values = parking_charge_values(
                    parking, contracts[0], rent_type, month, last_day)
                if values is None:
                    parking_reasons["NO_CHARGE_RULE"] += 1
                    continue
                parking_generated.append(
                    insert(db, actor, "rent_charges", values))
                generated_contracts.add(values["management_contract_id"])
            for _cid in sorted(generated_contracts):
                g102_invalidate_skipped_month(db, actor, _cid, month)
            result = {"service_month": month, "generated_count": len(generated),
                      "skipped_count": sum(reasons.values()), "skip_reasons": reasons,
                      "leases_without_management_contract": excluded_leases,
                      "parking_generated_count": len(parking_generated),
                      "parking_generated_charge_ids": parking_generated,
                      "parking_skipped_count": sum(parking_reasons.values()),
                      "parking_skip_reasons": parking_reasons}
            if generated or parking_generated:
                all_generated = generated + parking_generated
                audit(db, actor.user_id, "rental.charges.generated", "rent_charges", None,
                      f"{month:%Y-%m} {len(all_generated)} 件 / 請求ID {all_generated[0]}〜{all_generated[-1]}")
            return result

        return write(operation)

    @router.post("/charges", status_code=201)
    def create_charge(payload: dict, actor=Depends(require_staff)):
        options = dict(payload)
        month = month_value(options.pop("service_month", None))
        values = money_values("rent_charges", options, "lease_id charge_type_id amount due_date",
                              required=("lease_id", "charge_type_id", "amount"))

        def operation(db):
            require_open_period(db, month)
            unit_locks(db, [get(db, "leases", values["lease_id"])["unit_id"]])
            lease = get(db, "leases", values["lease_id"], lock=True)
            if lease["status"] in {"DRAFT", "CANCELLED"}:
                invalid("署名済みの賃貸借契約を指定してください")
            charge_type = get(db, "charge_types", values["charge_type_id"])
            if charge_type["status"] != "ACTIVE" or charge_type["recurring"] or charge_type["charge_code"] == "DEPOSIT":
                invalid("有効な一回性の費目を指定してください。敷金は敷金台帳で管理します")
            contract = management_for_period(db, lease["unit_id"], month, month_end(month))
            if contract is None:
                invalid("対象月に有効な管理契約がありません")
            charge = charge_values(lease, contract, charge_type, month, values["amount"], "MANUAL",
                                   due=values.get("due_date"))
            if charge is not None:
                # PATCH-02-03 (G1-05 B4): responsibility snapshot.
                charge.update(g105_b4_snapshot(db, lease, contract))
            if charge is None:
                invalid("管理契約に使用可能な費目ルールがありません")
            row_id = insert(db, actor, "rent_charges", charge)
            audit(db, actor.user_id, "rental.charges.created", "rent_charges", row_id, f"{values['amount']} 円")
            # M-16-R1-R1-R1-R1-R1: fact-side SKIPPED trigger (as in
            # charges/generate): this charge is a fact for the contract.
            g102_invalidate_skipped_month(db, actor, contract["id"], month)
            return charge_detail(db, row_id)

        return write(operation)

    allocation_sign = "CASE WHEN reversal_of_id IS NULL THEN amount ELSE -ABS(amount) END"

    def allocated_amount(db, key, row_id):
        return int(db.execute(
            f"""SELECT COALESCE(SUM({allocation_sign}),0) AS total
                FROM payment_allocations WHERE tenant_id=? AND {key}=?""", (TENANT_ID, row_id),
        ).fetchone()["total"])

    def allocations_for(db, key, row_id, limit=None, offset=0):
        filters = "a.tenant_id=?"
        args = [TENANT_ID]
        if row_id is not None:
            filters += f" AND a.{key}=?"
            args.append(row_id)
        pagination = ""
        if limit is not None:
            pagination = " LIMIT ? OFFSET ?"
            args.extend((limit, offset))
        return db.execute(
            f"""SELECT a.*, c.charge_code, c.version AS charge_version, p.payment_code,
                       (SELECT r.id FROM payment_allocations r WHERE r.tenant_id=a.tenant_id
                        AND r.reversal_of_id=a.id LIMIT 1) AS reversed_by_id
                FROM payment_allocations a JOIN rent_charges c ON c.tenant_id=a.tenant_id AND c.id=a.charge_id
                JOIN payments p ON p.tenant_id=a.tenant_id AND p.id=a.payment_id
                WHERE {filters} ORDER BY a.id DESC{pagination}""", tuple(args),
        ).fetchall()

    def query_charges(db, *, month=None, lease_id=None, status=None, row_id=None, contract_id=None,
                      available=False, limit=50, offset=0):
        restrictions = ["c.tenant_id=?"]
        args = [TENANT_ID]
        for column, value in (("service_month", month), ("lease_id", lease_id), ("status", status),
                              ("id", row_id), ("management_contract_id", contract_id)):
            if value is not None:
                restrictions.append(f"c.{column}=?")
                args.append(value)
        if available:
            restrictions.append("c.status IN ('UNPAID','PARTIALLY_PAID') AND c.amount>0")
        rows = db.execute(
            f"""SELECT c.*, t.charge_code AS charge_type_code, t.charge_name, l.lease_code,
                       p.display_name AS tenant_name,
                       pk.contract_code AS parking_contract_code,
                       pl.lot_code AS parking_lot_code, COALESCE((SELECT SUM({allocation_sign})
                         FROM payment_allocations a WHERE a.tenant_id=c.tenant_id AND a.charge_id=c.id),0)
                         AS allocated_amount
                FROM rent_charges c
                JOIN charge_types t ON t.tenant_id=c.tenant_id AND t.id=c.charge_type_id
                LEFT JOIN leases l ON l.tenant_id=c.tenant_id AND l.id=c.lease_id
                LEFT JOIN parties p ON p.tenant_id=l.tenant_id AND p.id=l.tenant_party_id
                LEFT JOIN parking_contracts pk ON pk.tenant_id=c.tenant_id
                     AND pk.id=c.parking_contract_id
                LEFT JOIN parking_lots pl ON pl.tenant_id=pk.tenant_id
                     AND pl.id=pk.parking_lot_id
                WHERE {' AND '.join(restrictions)}
                ORDER BY c.service_month DESC, c.id LIMIT ? OFFSET ?""",
            (*args, limit, offset),
        ).fetchall()
        today = today_jst()
        for row in rows:
            row.pop("recurring_month", None)
            row["allocated_amount"] = int(row["allocated_amount"])
            row["remaining_amount"] = 0 if row["status"] == "CANCELLED" else row["amount"] - row["allocated_amount"]
            row["overdue_days"] = max(0, (today - row["due_date"]).days) if row["remaining_amount"] > 0 else 0
            row["beneficiary_snapshot"] = decode(row)["beneficiary_snapshot"]
        return rows

    def charge_detail(db, row_id):
        rows = query_charges(db, row_id=row_id)
        if not rows:
            raise HTTPException(404, "請求が見つかりません")
        return dict(rows[0], allocations=allocations_for(db, "charge_id", row_id))

    @router.get("/charges", dependencies=[Depends(require_staff)])
    def charges(month: str = None, service_month: str = None, lease_id: int = None, status: str = None,
                payment_id: int = None, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        month = month_value(month or service_month) if month or service_month else None
        with connect() as db:
            contract_id = None
            if payment_id is not None:
                payment = get(db, "payments", payment_id)
                if payment["status"] in {"ALLOCATED", "REVERSED"}:
                    return []
                contract_id = effective_payment_contract(db, payment)
            return query_charges(db, month=month, lease_id=lease_id, status=status, contract_id=contract_id,
                                 available=payment_id is not None, limit=limit, offset=offset)

    @router.get("/charges/overdue", dependencies=[Depends(require_staff)])
    def overdue_charges(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        today = today_jst()
        with connect() as db:
            rows = db.execute(
                f"""SELECT l.id AS lease_id, l.lease_code, p.display_name AS tenant_name,
                           SUM(c.amount - COALESCE((SELECT SUM({allocation_sign})
                               FROM payment_allocations a WHERE a.tenant_id=c.tenant_id AND a.charge_id=c.id),0))
                               AS remaining_amount,
                           MIN(c.due_date) AS oldest_due_date, COUNT(*) AS charge_count
                    FROM rent_charges c JOIN leases l ON l.tenant_id=c.tenant_id AND l.id=c.lease_id
                    JOIN parties p ON p.tenant_id=l.tenant_id AND p.id=l.tenant_party_id
                    WHERE c.tenant_id=? AND c.status IN ('UNPAID','PARTIALLY_PAID') AND c.due_date<?
                    GROUP BY l.id,l.lease_code,p.display_name HAVING remaining_amount>0
                    ORDER BY oldest_due_date,l.id LIMIT ? OFFSET ?""", (TENANT_ID, today, limit, offset),
            ).fetchall()
            for row in rows:
                row["remaining_amount"] = int(row["remaining_amount"])
                due = row["oldest_due_date"]
                if isinstance(due, str):
                    due = date.fromisoformat(due)
                row["overdue_days"] = (today - due).days
            return rows

    @router.get("/charges/{row_id}", dependencies=[Depends(require_staff)])
    def read_charge(row_id: int):
        with connect() as db:
            return charge_detail(db, row_id)

    @router.post("/charges/{row_id}/cancel")
    def cancel_charge(row_id: int, payload: dict, actor=Depends(require_staff)):
        if payload.get("version") is None:
            invalid("version を指定してください")
        reason = reversal_reason(payload)

        def operation(db):
            require_open_period(db, get(db, "rent_charges", row_id)["service_month"])
            charge = get(db, "rent_charges", row_id, lock=True)
            options = dict(payload)
            options.pop("reason")
            money_version(options, charge)
            money_values("reasons", options, "")
            if charge["status"] == "CANCELLED":
                conflict("この請求は取消済みです")
            if allocated_amount(db, "charge_id", row_id):
                invalid("消込済みの請求です。先に消込を取り消してください")
            update(db, actor, "rent_charges", charge, {"status": "CANCELLED", "cancellation_reason": reason})
            audit(db, actor.user_id, "rental.charges.cancelled", "rent_charges", row_id, reason)
            return charge_detail(db, row_id)

        return write(operation)
    def by_key(db, table, key):
        return db.execute(f"SELECT * FROM {table} WHERE tenant_id=? AND idempotency_key=?",
                          (TENANT_ID, key)).fetchone()

    def payment_pool(payment):
        return "UNIDENTIFIED" if payment["management_contract_id"] is None else "UNALLOCATED"

    def effective_payment_contract(db, payment):
        if payment["management_contract_id"] is not None:
            return payment["management_contract_id"]
        row = db.execute(
            """SELECT c.management_contract_id FROM payment_allocations a
               JOIN rent_charges c ON c.tenant_id=a.tenant_id AND c.id=a.charge_id
               WHERE a.tenant_id=? AND a.payment_id=? AND a.reversal_of_id IS NULL AND NOT EXISTS (
                 SELECT 1 FROM payment_allocations r WHERE r.tenant_id=a.tenant_id AND r.reversal_of_id=a.id
               ) LIMIT 1""", (TENANT_ID, payment["id"]),
        ).fetchone()
        return row["management_contract_id"] if row else None

    def ledger_entry(db, actor, *, account_id, contract_id, category, entry_type, direction,
                     amount, posting, source_type, source_id, group, reversal_of_id=None, reason=None,
                     accounting_month=None):
        return insert(db, actor, "fund_ledger_entries", dict(
            entry_code=f"L-{uuid.uuid4().hex}", transaction_group_id=group,
            fund_account_id=account_id, management_contract_id=contract_id, fund_category=category,
            entry_type=entry_type, direction=direction, amount=amount, posting_date=posting,
            accounting_month=accounting_month or posting.replace(day=1), source_type=source_type, source_id=source_id,
            reversal_of_id=reversal_of_id, reason=reason,
        ))

    def require_fund_account(account):
        if account["status"] != "ACTIVE" or not account["is_simulated"] or account["currency"] != "JPY":
            invalid("有効な円建ての模擬口座を指定してください")
        return account

    def fund_account_by_code(db, code):
        account = db.execute("SELECT * FROM fund_accounts WHERE tenant_id=? AND account_code=?",
                             (TENANT_ID, code)).fetchone()
        if account is None:
            invalid("指定された資金口座がありません")
        return require_fund_account(account)

    def payment_balance(row):
        row["allocated_amount"] = int(row["allocated_amount"])
        row["remaining_amount"] = 0 if row["status"] == "REVERSED" else row["amount"] - row["allocated_amount"]
        row["unallocated_amount"] = row["remaining_amount"]
        row["unallocated_category"] = payment_pool(row)
        return row

    def payment_detail(db, row_id):
        row = get(db, "payments", row_id)
        return dict(payment_balance(dict(row, allocated_amount=allocated_amount(db, "payment_id", row_id))),
                    effective_management_contract_id=effective_payment_contract(db, row),
                    allocations=allocations_for(db, "payment_id", row_id))

    @router.get("/payments", dependencies=[Depends(require_staff)])
    def payments(status: str = None, available: bool = False,
                 limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        filters = ["p.tenant_id=?"]
        args = [TENANT_ID]
        if status:
            filters.append("p.status=?")
            args.append(status)
        if available:
            filters.append("p.status IN ('UNALLOCATED','PARTIALLY_ALLOCATED')")
        with connect() as db:
            rows = db.execute(
                f"""SELECT p.*, COALESCE((SELECT SUM({allocation_sign}) FROM payment_allocations a
                        WHERE a.tenant_id=p.tenant_id AND a.payment_id=p.id),0) AS allocated_amount
                    FROM payments p WHERE {' AND '.join(filters)}
                    ORDER BY received_date DESC, id DESC LIMIT ? OFFSET ?""", (*args, limit, offset),
            ).fetchall()
            return [payment_balance(row) for row in rows]

    @router.get("/payments/{row_id}", dependencies=[Depends(require_staff)])
    def read_payment(row_id: int):
        with connect() as db:
            return payment_detail(db, row_id)

    @router.post("/payments", status_code=201)
    def create_payment(payload: dict, actor=Depends(require_staff)):
        required = "received_date amount payer_name payment_source fund_account_id idempotency_key"
        values = money_values("payments", payload,
                              required + " management_contract_id payer_party_id external_reference notes",
                              required=required.split())

        parameters = dict.fromkeys(("management_contract_id", "payer_party_id", "external_reference", "notes")) | values

        def operation(db):
            existing = by_key(db, "payments", values["idempotency_key"])
            if existing:
                return idempotent_result(db, "payments", existing, parameters)
            posting = values["received_date"]
            if posting > today_jst():
                invalid("入金日は本日以前の日付を指定してください")
            require_open_period(db, posting)
            account = get(db, "fund_accounts", values["fund_account_id"], lock=True)
            existing = by_key(db, "payments", values["idempotency_key"])
            if existing:
                return idempotent_result(db, "payments", existing, parameters)
            require_fund_account(account)
            if account["account_code"] != "ESCROW":
                invalid("入金は預り金口座にのみ登録できます")
            validate_refs(db, "payments", values)
            contract_id = values.get("management_contract_id")
            if contract_id is not None and get(db, "management_contracts", contract_id)["status"] not in {"ACTIVE", "ENDED"}:
                invalid("有効または終了済みの管理契約を指定してください")
            code = f"P-{uuid.uuid4().hex}"
            row_id = insert(db, actor, "payments", dict(values, payment_code=code, status="UNALLOCATED"))
            ledger_entry(db, actor, account_id=account["id"], contract_id=contract_id, category=payment_pool(
                         {"management_contract_id": contract_id}), entry_type="RECEIPT", direction="IN",
                         amount=values["amount"], posting=posting, source_type="payment", source_id=row_id, group=code)
            audit(db, actor.user_id, "rental.payments.created", "payments", row_id, f"{values['amount']} 円")
            # M-16-R1-R1-R1-R1-R1: fact-side SKIPPED trigger: an
            # UNALLOCATED payment is disposition evidence for its
            # contract. M-16-R1-R1-R1-R1-R1-R1 (GPT round 7): that
            # evidence query is NOT month-scoped -- it counts the
            # contract's UNALLOCATED payments across all months --
            # so the trigger is contract-wide, not the receipt month
            # only; a per-month trigger left other months' CONFIRMED
            # SKIPPED consumable on stale evidence.
            if contract_id is not None:
                g102_invalidate_skipped_contract(db, actor, contract_id)
            return payment_detail(db, row_id)

        return idempotent_write(operation, "payments", parameters)

    def idempotent_result(db, table, existing, parameters):
        if any(existing[key] != value for key, value in parameters.items()):
            conflict("同じ冪等キーで異なる内容が指定されています")
        return payment_detail(db, existing["id"]) if table == "payments" else existing

    def idempotent_write(operation, table, parameters):
        try:
            return write(operation)
        except HTTPException as error:
            if error.status_code != 409:
                raise
            # A unique-key race across different parent rows or posting months
            # rolls back the losing transaction before reading the winner.
            with connect() as db:
                existing = by_key(db, table, parameters["idempotency_key"])
                if existing:
                    return idempotent_result(db, table, existing, parameters)
            raise

    def charge_category(charge):
        snapshot = decode(charge)["beneficiary_snapshot"]
        if snapshot["beneficiary_type"] == "COMPANY":
            return "COMPANY_FUNDS"
        if snapshot["beneficiary_type"] != "OWNER":
            invalid("この請求には消込可能な資金区分が設定されていません")
        code = charge["charge_type_code"]
        return "OWNER_RENT" if code == "RENT" else "OWNER_OTHER"

    def move_allocation_funds(db, actor, payment, charge, allocation_id, amount, posting, *, original=None, reason=None):
        group = f"A-{uuid.uuid4().hex}"
        account = payment["fund_account_id"]
        if original is None:
            category = charge_category(charge)
            contract_id = charge["management_contract_id"]
            legs = [(account, payment["management_contract_id"], payment_pool(payment), "OUT", None),
                    (account, contract_id, category, "IN", None)]
            if category == "COMPANY_FUNDS":
                # Reclassify in escrow, then transfer the full amount out of escrow.
                company = fund_account_by_code(db, "COMPANY")
                legs.extend([
                    (account, contract_id, category, "OUT", None),
                    (company["id"], contract_id, category, "IN", None),
                ])
        else:
            prior = ledger_for_source(db, "payment_allocation", original["id"])
            if not prior or any(row["amount"] != amount for row in prior) or (
                len(prior) in (1, 2) and any(row["fund_account_id"] != account for row in prior)
            ):
                conflict("元の消込と台帳が一致しません")
            legs = [(row["fund_account_id"], row["management_contract_id"], row["fund_category"],
                     "OUT" if row["direction"] == "IN" else "IN", row["id"]) for row in prior]
            if len(prior) == 1 and prior[0]["direction"] == "IN":
                # Historic seed rows booked cash directly to the final category.
                legs.append((account, payment["management_contract_id"], payment_pool(payment), "IN", None))
            elif len(prior) not in (2, 4) or sum(row["direction"] == "IN" for row in prior) * 2 != len(prior):
                conflict("元の消込台帳を確認できません")
        for account, contract_id, category, direction, reversed_id in legs:
            ledger_entry(db, actor, account_id=account, contract_id=contract_id, category=category,
                         entry_type="ALLOCATION_REVERSAL" if original else "ALLOCATION",
                         direction=direction, amount=amount, posting=posting, source_type="payment_allocation",
                         source_id=allocation_id, group=group, reversal_of_id=reversed_id, reason=reason)

    def ledger_for_source(db, source, row_id):
        return db.execute(
            """SELECT * FROM fund_ledger_entries WHERE tenant_id=? AND source_type=? AND source_id=?
               ORDER BY id""", (TENANT_ID, source, row_id),
        ).fetchall()

    def update_allocation_status(db, actor, payment, charge, paid, collected):
        charge_status = "PAID" if collected == charge["amount"] else "PARTIALLY_PAID" if collected else "UNPAID"
        payment_status = "ALLOCATED" if paid == payment["amount"] else "PARTIALLY_ALLOCATED" if paid else "UNALLOCATED"
        update(db, actor, "rent_charges", charge, {"status": charge_status})
        update(db, actor, "payments", payment, {"status": payment_status})

    @router.post("/payments/{row_id}/allocate", status_code=201)
    def allocate_payment(row_id: int, payload: dict, actor=Depends(require_staff)):
        versions = allocation_versions(payload, "payment_version", "charge_version")
        required = "charge_id amount idempotency_key"
        values = money_values("payment_allocations", {key: value for key, value in payload.items() if key not in versions},
                              required, required=required.split())

        parameters = dict(values, payment_id=row_id, reversal_of_id=None)

        def operation(db):
            key = values["idempotency_key"]
            existing = by_key(db, "payment_allocations", key)
            if existing:
                return idempotent_result(db, "payment_allocations", existing, parameters)
            posting = today_jst()
            require_open_period(db, posting)
            payment = get(db, "payments", row_id, lock=True)
            refuse_if_g103_managed_payment(db, row_id)
            existing = by_key(db, "payment_allocations", key)
            if existing:
                return idempotent_result(db, "payment_allocations", existing, parameters)
            if get(db, "fund_accounts", payment["fund_account_id"])["account_code"] != "ESCROW":
                invalid("預り金口座の入金のみ消込できます")
            charge = get(db, "rent_charges", values["charge_id"], lock=True)
            check_version({"version": versions["payment_version"]}, payment)
            check_version({"version": versions["charge_version"]}, charge)
            if payment["status"] == "REVERSED" or charge["status"] == "CANCELLED":
                invalid("取消済みの入金または請求は消し込めません")
            if payment["received_date"] > posting:
                invalid("入金日以降に消込してください")
            contract_id = effective_payment_contract(db, payment)
            if contract_id is not None and contract_id != charge["management_contract_id"]:
                invalid("同じ管理契約の請求にのみ消込できます")
            amount = values["amount"]
            paid = allocated_amount(db, "payment_id", row_id) + amount
            if paid > payment["amount"]:
                invalid("消込額が入金の未消込残高を超えています")
            collected = allocated_amount(db, "charge_id", charge["id"]) + amount
            if collected > charge["amount"]:
                invalid("消込額が請求の未収残高を超えています")
            allocation_id = insert(db, actor, "payment_allocations", dict(
                values, payment_id=row_id, allocation_date=posting, allocated_by=actor.user_id,
            ))
            charge["charge_type_code"] = get(db, "charge_types", charge["charge_type_id"])["charge_code"]
            move_allocation_funds(db, actor, payment, charge, allocation_id, amount, posting)
            update_allocation_status(db, actor, payment, charge, paid, collected)
            audit(db, actor.user_id, "rental.allocations.created", "payment_allocations", allocation_id,
                  f"入金 {row_id} / 請求 {charge['id']} / {amount} 円")
            return get(db, "payment_allocations", allocation_id)

        return idempotent_write(operation, "payment_allocations", parameters)

    def reversal_reason(payload):
        return money_values("reasons", {"reason": payload.get("reason")}, "reason", required=("reason",))["reason"]

    @router.post("/payment_allocations/{row_id}/reverse")
    def reverse_allocation(row_id: int, payload: dict, actor=Depends(require_staff)):
        versions = allocation_versions(payload, "allocation_version", "payment_version", "charge_version")
        values = money_values("payment_allocations", {key: value for key, value in payload.items() if key not in versions},
                              "reason idempotency_key", required=("reason",))
        reason = values["reason"]
        key = values.get("idempotency_key", f"REV-{uuid.uuid4().hex}")
        parameters = {"idempotency_key": key, "reversal_of_id": row_id, "reason": reason}

        def operation(db):
            existing = by_key(db, "payment_allocations", key)
            if existing:
                return idempotent_result(db, "payment_allocations", existing, parameters)
            posting = today_jst()
            require_open_period(db, posting)
            original = get(db, "payment_allocations", row_id)
            payment = get(db, "payments", original["payment_id"], lock=True)
            refuse_if_g103_managed_payment(db, original["payment_id"])
            charge = get(db, "rent_charges", original["charge_id"], lock=True)
            existing = by_key(db, "payment_allocations", key)
            if existing:
                return idempotent_result(db, "payment_allocations", existing, parameters)
            check_version({"version": versions["allocation_version"]}, original)
            check_version({"version": versions["payment_version"]}, payment)
            check_version({"version": versions["charge_version"]}, charge)
            if original["reversal_of_id"] is not None or db.execute(
                "SELECT 1 FROM payment_allocations WHERE tenant_id=? AND reversal_of_id=? LIMIT 1",
                (TENANT_ID, row_id),
            ).fetchone():
                conflict("この消込は取消済み、または取消記録です")
            if db.execute(
                """SELECT 1 FROM settlement_lines l JOIN owner_settlements s
                     ON s.tenant_id=l.tenant_id AND s.id=l.settlement_id
                   WHERE l.tenant_id=? AND l.source_type='payment_allocation' AND l.source_id=?
                     AND s.status='FINALIZED' LIMIT 1""", (TENANT_ID, row_id),
            ).fetchone():
                conflict("確定済み精算の消込は、後続の精算の調整明細で訂正してください")
            if original["allocation_date"] > posting:
                invalid("消込日以降に取消してください")
            amount = original["amount"]
            paid = allocated_amount(db, "payment_id", payment["id"]) - amount
            collected = allocated_amount(db, "charge_id", charge["id"]) - amount
            if min(paid, collected) < 0:
                conflict("有効消込残高と取消額が一致しません")
            reversing_id = insert(db, actor, "payment_allocations", dict(
                payment_id=payment["id"], charge_id=charge["id"], allocation_date=posting, amount=amount,
                allocated_by=actor.user_id, idempotency_key=key,
                reversal_of_id=row_id, reason=reason,
            ))
            move_allocation_funds(db, actor, payment, charge, reversing_id, amount, posting, original=original, reason=reason)
            update_allocation_status(db, actor, payment, charge, paid, collected)
            audit(db, actor.user_id, "rental.allocations.reversed", "payment_allocations", reversing_id,
                  f"元の消込 {row_id} / {amount} 円 / {reason}")
            return get(db, "payment_allocations", reversing_id)

        return idempotent_write(operation, "payment_allocations", parameters)

    @router.post("/payments/{row_id}/reverse")
    def reverse_payment(row_id: int, payload: dict, actor=Depends(require_staff)):
        if payload.get("version") is None:
            invalid("version を指定してください")
        reason = reversal_reason(payload)

        def operation(db):
            posting = today_jst()
            require_open_period(db, posting)
            payment = get(db, "payments", row_id, lock=True)
            refuse_if_g103_managed_payment(db, row_id)
            options = dict(payload)
            options.pop("reason")
            money_version(options, payment)
            money_values("reasons", options, "")
            if payment["status"] == "REVERSED":
                conflict("この入金は取消済みです")
            if payment["received_date"] > posting:
                invalid("入金日以降に取消してください")
            if allocated_amount(db, "payment_id", row_id):
                invalid("消込済みの金額があります。先に消込を取り消してください")
            receipts = [row for row in ledger_for_source(db, "payment", row_id) if row["direction"] == "IN"]
            ledger_entry(db, actor, account_id=payment["fund_account_id"], contract_id=payment["management_contract_id"],
                         category=payment_pool(payment), entry_type="PAYMENT_REVERSAL", direction="OUT",
                         amount=payment["amount"], posting=posting, source_type="payment", source_id=row_id,
                         group=f"P-{uuid.uuid4().hex}", reversal_of_id=receipts[0]["id"] if receipts else None, reason=reason)
            update(db, actor, "payments", payment, {"status": "REVERSED"})
            audit(db, actor.user_id, "rental.payments.reversed", "payments", row_id, reason)
            return payment_detail(db, row_id)

        return write(operation)

    @router.get("/payment_allocations", dependencies=[Depends(require_staff)])
    def payment_allocations(payment_id: int = None, charge_id: int = None,
                            limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        if payment_id is not None and charge_id is not None:
            invalid("入金または請求のいずれか一方で絞り込んでください")
        with connect() as db:
            return allocations_for(db, "charge_id" if charge_id is not None else "payment_id",
                                   charge_id if charge_id is not None else payment_id, limit, offset)
    @router.get("/deposits", dependencies=[Depends(require_staff)])
    def deposits(lease_id: int = None, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        with connect() as db:
            return db.execute(
                """SELECT d.*, l.lease_code FROM deposits d
                   JOIN leases l ON l.tenant_id=d.tenant_id AND l.id=d.lease_id
                   WHERE d.tenant_id=? AND (? IS NULL OR d.lease_id=?)
                   ORDER BY d.id DESC LIMIT ? OFFSET ?""", (TENANT_ID, lease_id, lease_id, limit, offset),
            ).fetchall()

    @router.get("/deposits/{row_id}", dependencies=[Depends(require_staff)])
    def read_deposit(row_id: int):
        with connect() as db:
            deposit = get(db, "deposits", row_id)
            lease = get(db, "leases", deposit["lease_id"])
            return dict(deposit, lease_code=lease["lease_code"], lease_status=lease["status"],
                        ledger_entries=ledger_for_source(db, "deposit", row_id))

    def deposit_operation(db, actor, row_id, payload, receive):
        date_key = "received_date" if receive else "refunded_date"
        note_key = "payer_name" if receive else "reason"
        options = dict(payload)
        version = {"version": options.pop("version", None)}
        if version["version"] is None:
            invalid("version を指定してください")
        values = money_values("deposit_event", options, f"amount {date_key} {note_key}",
                              required=("amount", date_key, note_key))
        posting = values[date_key]
        if posting > today_jst():
            invalid("実績日は本日以前の日付を指定してください")
        require_open_period(db, posting)
        if receive:
            lease_id = get(db, "deposits", row_id)["lease_id"]
            lease = get(db, "leases", lease_id, lock=True)
        deposit = get(db, "deposits", row_id, lock=True)
        money_version(version, deposit)
        if deposit["custodian_type"] != "COMPANY":
            invalid("自社保管の敷金のみ受領・返還できます")
        if receive and lease["status"] == "CANCELLED":
            invalid("取消済みの賃貸借契約の敷金は受領できません")
        entries = ledger_for_source(db, "deposit", row_id)
        if any(entry["posting_date"] > posting for entry in entries):
            invalid("敷金の直近の台帳日付以降の日付を指定してください")
        amount = values["amount"]
        received, refunded, transferred = (deposit[key] for key in (
            "received_amount", "refunded_amount", "transferred_amount",
        ))
        if receive:
            if deposit["status"] not in {"EXPECTED", "PARTIALLY_HELD", "HELD"}:
                invalid("返還を開始した敷金には受領を追加できません")
            received += amount
            if received > deposit["agreed_amount"]:
                invalid("受領額が敷金の約定額を超えています")
            status = "HELD" if received == deposit["agreed_amount"] else "PARTIALLY_HELD"
        else:
            refunded += amount
            if refunded + transferred > received:
                invalid("返還額が敷金の預り残高を超えています")
            status = "CLOSED" if refunded + transferred == received else "PARTIALLY_RETURNED"
        if not receive and sum(entry["amount"] if entry["direction"] == "IN" else -entry["amount"]
                               for entry in entries) < amount:
            invalid("返還日の敷金預り残高が不足しています")
        escrow = fund_account_by_code(db, "ESCROW")
        note = f"支払者 {values[note_key]}" if receive else values[note_key]
        ledger_entry(db, actor, account_id=escrow["id"], contract_id=deposit["management_contract_id"],
                     category="DEPOSIT", entry_type="RECEIPT" if receive else "REFUND",
                     direction="IN" if receive else "OUT", amount=amount, posting=posting,
                     source_type="deposit", source_id=row_id, group=f"D-{uuid.uuid4().hex}", reason=note)
        update(db, actor, "deposits", deposit, {"received_amount": received, "refunded_amount": refunded, "status": status})
        action = "received" if receive else "refunded"
        audit(db, actor.user_id, f"rental.deposits.{action}", "deposits", row_id, f"{amount} 円 / {note}")
        return get(db, "deposits", row_id)

    @router.post("/deposits/{row_id}/receive")
    def receive_deposit(row_id: int, payload: dict, actor=Depends(require_staff)):
        return write(lambda db: deposit_operation(db, actor, row_id, payload, True))

    @router.post("/deposits/{row_id}/refund")
    def refund_deposit(row_id: int, payload: dict, actor=Depends(require_staff)):
        return write(lambda db: deposit_operation(db, actor, row_id, payload, False))

    fund_categories = ("OWNER_RENT", "OWNER_OTHER", "DEPOSIT", "UNALLOCATED", "UNIDENTIFIED", "COMPANY_FUNDS")
    signed_entry = "CASE WHEN e.direction='IN' THEN e.amount WHEN e.direction='OUT' THEN -e.amount ELSE 0 END"

    def reconcile_business_sources(db):
        # Keep each contract and each business source independent so differences cannot offset.
        rows = db.execute(
            f"""WITH contract_ids AS (
                    SELECT id,contract_code FROM management_contracts WHERE tenant_id=?
                ), active_allocations AS (
                    SELECT a.payment_id, a.charge_id, a.amount
                    FROM payment_allocations a
                    WHERE a.tenant_id=? AND a.reversal_of_id IS NULL AND NOT EXISTS (
                        SELECT 1 FROM payment_allocations r
                        WHERE r.tenant_id=a.tenant_id AND r.reversal_of_id=a.id
                    )
                ), payment_usage AS (
                    SELECT payment_id, SUM(amount) AS used_amount FROM active_allocations GROUP BY payment_id
                ), business_amounts AS (
                    SELECT p.management_contract_id AS contract_id,
                           CASE WHEN p.management_contract_id IS NULL THEN 'unidentified' ELSE 'unallocated' END AS source,
                           p.amount-COALESCE(u.used_amount,0) AS amount
                    FROM payments p LEFT JOIN payment_usage u ON u.payment_id=p.id
                    WHERE p.tenant_id=? AND p.status<>'REVERSED'
                    UNION ALL
                    SELECT management_contract_id, 'deposit', received_amount-refunded_amount-transferred_amount
                    FROM deposits WHERE tenant_id=?
                    UNION ALL
                    SELECT c.management_contract_id, 'owner_allocation', a.amount
                    FROM active_allocations a JOIN rent_charges c ON c.id=a.charge_id AND c.tenant_id=?
                    WHERE JSON_UNQUOTE(JSON_EXTRACT(c.beneficiary_snapshot,'$.beneficiary_type'))='OWNER'
                    UNION ALL
                    SELECT NULL, 'company_funds', a.amount
                    FROM active_allocations a JOIN rent_charges c ON c.id=a.charge_id AND c.tenant_id=?
                    WHERE JSON_UNQUOTE(JSON_EXTRACT(c.beneficiary_snapshot,'$.beneficiary_type'))='COMPANY'
                ), totals AS (
                    SELECT contract_id, source, SUM(amount) AS business_amount, 0 AS ledger_amount
                    FROM business_amounts GROUP BY contract_id,source
                    UNION ALL
                    SELECT e.management_contract_id,
                           CASE WHEN e.fund_category IN ('UNALLOCATED','UNIDENTIFIED') THEN 'unallocated'
                                WHEN e.fund_category='DEPOSIT' THEN 'deposit' ELSE 'owner_allocation' END,
                           0, SUM({signed_entry})
                    FROM fund_ledger_entries e JOIN fund_accounts f
                      ON f.tenant_id=e.tenant_id AND f.id=e.fund_account_id AND f.account_code='ESCROW'
                    WHERE e.tenant_id=? AND e.management_contract_id IS NOT NULL
                      AND e.fund_category IN ('UNALLOCATED','UNIDENTIFIED','DEPOSIT','OWNER_RENT','OWNER_OTHER')
                      AND e.entry_type NOT IN ('SETTLEMENT_FEE','SETTLEMENT_REPAIR','SETTLEMENT_ADJUSTMENT','SETTLEMENT_REMIT')
                    GROUP BY e.management_contract_id, 2
                    UNION ALL
                    SELECT NULL, 'unidentified', 0, COALESCE(SUM({signed_entry}),0)
                    FROM fund_ledger_entries e
                    WHERE e.tenant_id=? AND e.management_contract_id IS NULL AND e.fund_category='UNIDENTIFIED'
                    UNION ALL
                    SELECT NULL, 'company_funds', 0, COALESCE(SUM({signed_entry}),0)
                    FROM fund_ledger_entries e JOIN fund_accounts f
                      ON f.tenant_id=e.tenant_id AND f.id=e.fund_account_id AND f.account_code='COMPANY'
                    WHERE e.tenant_id=? AND e.fund_category='COMPANY_FUNDS' AND e.entry_type NOT IN ('SETTLEMENT_FEE','SETTLEMENT_ADJUSTMENT')
                )
                SELECT c.id AS management_contract_id, c.contract_code, t.source,
                       SUM(t.business_amount) AS business_amount, SUM(t.ledger_amount) AS ledger_amount
                FROM contract_ids c LEFT JOIN totals t ON t.contract_id=c.id
                GROUP BY c.id,c.contract_code,t.source
                UNION ALL
                SELECT NULL, NULL, source, SUM(business_amount), SUM(ledger_amount)
                FROM totals WHERE contract_id IS NULL GROUP BY source
                ORDER BY management_contract_id""",
            (TENANT_ID,) * 9,
        ).fetchall()
        contracts = {}
        independent = {}
        for row in rows:
            contract_id = row["management_contract_id"]
            checks = independent if contract_id is None else contracts.setdefault(contract_id, {
                source: {"business_amount": 0, "ledger_amount": 0, "difference": 0}
                for source in ("unallocated", "deposit", "owner_allocation")
            })
            if row["source"] is not None:
                business, ledger = int(row["business_amount"]), int(row["ledger_amount"])
                checks[row["source"]] = {"business_amount": business, "ledger_amount": ledger,
                                         "difference": business - ledger}
        settlement_checks = {
            "settlement_fee_escrow": ("SETTLEMENT_FEE", "ESCROW", "management_fee"),
            "settlement_fee_company": ("SETTLEMENT_FEE", "COMPANY", "management_fee"),
            "settlement_repair": ("SETTLEMENT_REPAIR", "ESCROW", "approved_expenses"),
            "settlement_adjustment": ("SETTLEMENT_ADJUSTMENT", "ESCROW", "adjustment_amount"),
            "settlement_adjustment_company": ("SETTLEMENT_ADJUSTMENT", "COMPANY", "company_adjustment"),
            "settlement_remittance": ("SETTLEMENT_REMIT", "ESCROW", "actual_amount"),
        }
        finalized = db.execute(
            """SELECT management_contract_id, SUM(management_fee) AS management_fee,
                      SUM(approved_expenses) AS approved_expenses, SUM(adjustment_amount) AS adjustment_amount
               FROM owner_settlements WHERE tenant_id=? AND status='FINALIZED' GROUP BY management_contract_id""",
            (TENANT_ID,),
        ).fetchall()
        successful = db.execute(
            """SELECT s.management_contract_id, SUM(r.actual_amount) AS actual_amount
               FROM owner_remittances r JOIN owner_settlements s ON s.tenant_id=r.tenant_id AND s.id=r.settlement_id
               WHERE r.tenant_id=? AND r.status='SIMULATED_REMITTED' AND s.status='FINALIZED'
               GROUP BY s.management_contract_id""", (TENANT_ID,),
        ).fetchall()
        expected = {r["management_contract_id"]: dict(r) for r in finalized}
        for r in successful:
            expected[r["management_contract_id"]]["actual_amount"] = r["actual_amount"]
        company_corrections = db.execute(
            """SELECT s.management_contract_id, SUM(l.amount) AS amount
               FROM settlement_lines l JOIN owner_settlements s ON s.tenant_id=l.tenant_id AND s.id=l.settlement_id
               JOIN settlement_lines original ON original.tenant_id=l.tenant_id AND original.id=l.adjustment_of_id
               WHERE s.tenant_id=? AND s.status='FINALIZED' AND l.line_type='ADJUSTMENT'
                 AND original.line_type='MANAGEMENT_FEE' AND JSON_EXTRACT(l.rule_snapshot,'$.correction_legs') IS NOT NULL
               GROUP BY s.management_contract_id""", (TENANT_ID,),
        ).fetchall()
        for correction in company_corrections:
            expected[correction["management_contract_id"]]["company_adjustment"] = correction["amount"]
        posted = db.execute(
            f"""SELECT e.management_contract_id, f.account_code, e.entry_type, SUM({signed_entry}) AS amount
                FROM fund_ledger_entries e JOIN fund_accounts f ON f.tenant_id=e.tenant_id AND f.id=e.fund_account_id
                WHERE e.tenant_id=? AND (
                  (f.account_code='ESCROW' AND e.fund_category IN ('OWNER_RENT','OWNER_OTHER')
                   AND e.entry_type IN ('SETTLEMENT_FEE','SETTLEMENT_REPAIR','SETTLEMENT_ADJUSTMENT','SETTLEMENT_REMIT'))
                  OR (f.account_code='COMPANY' AND e.fund_category='COMPANY_FUNDS' AND e.entry_type IN ('SETTLEMENT_FEE','SETTLEMENT_ADJUSTMENT'))
                ) GROUP BY e.management_contract_id,f.account_code,e.entry_type""", (TENANT_ID,),
        ).fetchall()
        legs = {(r["management_contract_id"], r["account_code"], r["entry_type"]): int(r["amount"]) for r in posted}
        for contract_id, checks in contracts.items():
            for name, (entry_type, account, field) in settlement_checks.items():
                business = int(expected.get(contract_id, {}).get(field, 0))
                ledger = legs.get((contract_id, account, entry_type), 0) * (-1 if account == "ESCROW" else 1)
                checks[name] = dict(business_amount=business, ledger_amount=ledger, difference=business-ledger)
        codes = {row["management_contract_id"]: row["contract_code"] for row in rows}
        contract_checks = [dict(checks, management_contract_id=contract_id, contract_code=codes[contract_id])
                           for contract_id, checks in contracts.items()]
        return contract_checks, independent

    settlement_statuses = {
        "submit": ({"DRAFT"}, "SUBMITTED"),
        "approve": ({"SUBMITTED"}, "APPROVED"),
        "reject": ({"SUBMITTED"}, "DRAFT"),
        "finalize": ({"APPROVED"}, "FINALIZED"),
        "cancel": ({"DRAFT", "SUBMITTED", "APPROVED"}, "CANCELLED"),
    }
    owner_categories = ("OWNER_RENT", "OWNER_OTHER")

    def settlement_lines(db, row_id):
        return [decode(line) for line in db.execute(
            "SELECT * FROM settlement_lines WHERE tenant_id=? AND settlement_id=? ORDER BY id",
            (TENANT_ID, row_id),
        ).fetchall()]

    def settlement_carry_out(db, row):
        if row["status"] != "FINALIZED" or not row["payable_amount"]:
            return None
        successor = db.execute(
            """SELECT id, calculation_snapshot FROM owner_settlements
               WHERE tenant_id=? AND management_contract_id=? AND settlement_month=?
                 AND status='FINALIZED'""",
            (TENANT_ID, row["management_contract_id"], _month_shift(row["settlement_month"], 1)),
        ).fetchone()
        if successor:
            carry = decode(successor)["calculation_snapshot"].get("carry_in")
            if carry and carry["settlement_id"] == row["id"]:
                return dict(settlement_id=successor["id"], amount=carry["amount"],
                            original_scheduled_amount=carry.get("original_scheduled_amount", row["payable_amount"]))
        return None

    def remittance_carried_forward(row, remittance):
        return bool(row["carry_out"]) and (
            remittance["status"] in {"SCHEDULED", "FAILED"}
            or (remittance["status"] == "CANCELLED" and remittance["failure_reason"] == "後続の精算へ繰越")
        )

    def settlement_detail(db, row):
        row = decode(row)
        row["carry_out"] = settlement_carry_out(db, row)
        row["lines"] = settlement_lines(db, row["id"])
        row["remittances"] = [
            dict(decode(item), label="模擬送金") for item in db.execute(
                "SELECT * FROM owner_remittances WHERE tenant_id=? AND settlement_id=? ORDER BY id",
                (TENANT_ID, row["id"]),
            ).fetchall()
        ]
        for remittance in row["remittances"]:
            remittance["carried_forward"] = remittance_carried_forward(row, remittance)
        row["contract_code"] = get(db, "management_contracts", row["management_contract_id"])["contract_code"]
        row["remittance_label"] = "模擬送金"
        return row

    finance_roles = {"finance", "executive", "administrator"}
    approval_roles = {"executive", "store_manager", "administrator"}

    def require_role(actor, roles):
        if actor.account_role not in roles:
            raise HTTPException(403, "この操作を実行する権限がありません")

    def settlement_period(db, month, operation_date):
        for period in sorted({month, operation_date.replace(day=1)}):
            require_open_period(db, period)

    def period_record(db, period, *, lock=False):
        suffix = " FOR UPDATE" if lock else ""
        return db.execute(
            """SELECT id, status, snapshot_version, version, prepared_by, closed_by, snapshot_json, snapshot_sha256
               FROM month_closes WHERE period=? ORDER BY snapshot_version DESC LIMIT 1""" + suffix,
            (period,),
        ).fetchone()

    def period_result(period, row):
        if not row:
            return dict(period=period, status="OPEN")
        result = dict(row)
        snapshot = json.loads(result.pop("snapshot_json"))
        result["snapshot"] = snapshot if snapshot.get("scope") == "rental" else None
        return dict(result, period=period)

    def rental_period_snapshot(db, month):
        snapshot = dict(scope="rental", period=month.strftime("%Y-%m"))
        for name, table, day, amount, condition in (
            ("charges", "rent_charges", "service_month", "amount", "AND status<>'CANCELLED'"),
            ("payments", "payments", "received_date", "amount", ""),
            ("allocations", "payment_allocations", "allocation_date", allocation_sign, ""),
            ("settlements", "owner_settlements", "settlement_month", "payable_amount", "AND status<>'CANCELLED'"),
        ):
            totals = db.execute(
                f"""SELECT COUNT(*) AS count, COALESCE(SUM({amount}),0) AS amount FROM {table}
                    WHERE tenant_id=? AND {day} BETWEEN ? AND ? {condition}""",
                (TENANT_ID, month, month_end(month)),
            ).fetchone()
            snapshot[name] = {key: int(value) for key, value in totals.items()}
        snapshot["accounts"] = fund_account_balances(db, month)
        reconciliation, independent = reconcile_business_sources(db)
        snapshot["business_reconciliation"] = reconciliation
        snapshot["independent_reconciliation"] = independent
        deposits = db.execute(
            """SELECT entry_type, COUNT(*) AS count, SUM(amount) AS amount
               FROM fund_ledger_entries WHERE tenant_id=? AND accounting_month=?
                 AND source_type='deposit' AND entry_type IN ('RECEIPT','REFUND')
               GROUP BY entry_type""", (TENANT_ID, month),
        ).fetchall()
        deposit_totals = {row["entry_type"]: dict(count=row["count"], amount=int(row["amount"])) for row in deposits}
        snapshot["deposit_receipts"] = deposit_totals.get("RECEIPT", dict(count=0, amount=0))
        snapshot["deposit_refunds"] = deposit_totals.get("REFUND", dict(count=0, amount=0))
        # Cost confirmation is stored in UTC. Month boundaries are midnight JST.
        start, end = (datetime(day.year, day.month, 1, tzinfo=JST).astimezone(timezone.utc).replace(tzinfo=None)
                      for day in (month, _month_shift(month, 1)))
        repairs = db.execute(
            """SELECT COUNT(*) AS count, COALESCE(SUM(actual_amount),0) AS amount FROM work_orders
               WHERE tenant_id=? AND cost_confirmed_at>=? AND cost_confirmed_at<?""",
            (TENANT_ID, start, end),
        ).fetchone()
        snapshot["confirmed_repairs"] = {key: int(value) for key, value in repairs.items()}
        snapshot["remittances"] = [dict(row, result_date=str(row["result_date"])) for row in db.execute(
            """SELECT id, settlement_id, status, scheduled_amount, actual_amount,
                      COALESCE(remitted_date, scheduled_date) AS result_date
               FROM owner_remittances WHERE tenant_id=?
                 AND COALESCE(remitted_date, scheduled_date) BETWEEN ? AND ?
               ORDER BY id""", (TENANT_ID, month, month_end(month)),
        ).fetchall()]
        return snapshot

    @router.get("/periods/{month}")
    def read_rental_period(month: str, actor=Depends(require_staff)):
        period = month_value(month).strftime("%Y-%m")
        with connect() as db:
            return period_result(period, period_record(db, period))

    @router.post("/periods/{month}/prepare", status_code=201)
    def prepare_rental_period(month: str, actor=Depends(require_staff)):
        require_role(actor, finance_roles)
        day = month_value(month)
        period = day.strftime("%Y-%m")

        def operation(db):
            require_open_period(db, day)
            previous = period_record(db, period, lock=True)
            if previous and previous["status"] == "PREPARED":
                # M-31: legacy and G1-03 month-close entrances share
                # the same month_closes record, period lock and
                # snapshot chain; a second parallel prepare is refused
                # (close or cancel the existing prepare first).
                conflict("この期間は既に PREPARED です"
                         "（新旧月締入口で同一の期間記録を共有します）")
            revision = previous["snapshot_version"] + 1 if previous else 1
            snapshot = json.dumps(rental_period_snapshot(db, day), sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
            row_id = str(uuid.uuid4())
            db.execute(
                """INSERT INTO month_closes(id,period,snapshot_version,status,snapshot_json,snapshot_sha256,
                   prepared_by,prepared_at) VALUES (?,?,?,'PREPARED',?,?,?,UTC_TIMESTAMP(6))""",
                (row_id, period, revision, snapshot, digest, actor.user_id),
            )
            audit(db, actor.user_id, "rental.periods.prepare", "month_close", row_id, period)
            return period_result(period, period_record(db, period))

        return write(operation, isolation="REPEATABLE READ")

    @router.post("/periods/{month}/close")
    def close_rental_period(month: str, payload: dict, actor=Depends(require_staff)):
        require_role(actor, finance_roles | approval_roles)
        day = month_value(month)
        period = day.strftime("%Y-%m")

        if (payload.keys() != {"id", "version"} or not isinstance(payload["id"], str) or not payload["id"]
                or type(payload["version"]) is not int or payload["version"] < 1):
            invalid("締め準備の id と version を指定してください")

        def operation(db):
            require_open_period(db, day)
            row = period_record(db, period, lock=True)
            result = period_result(period, row)
            if (result["status"] != "PREPARED" or result["snapshot"] is None
                    or row["id"] != payload["id"] or row["version"] != payload["version"]):
                conflict("締め準備が更新されました。最新の準備内容を確認してください")
            if row["prepared_by"] == actor.user_id:
                invalid("準備者とは別のユーザーが締め処理を行ってください")
            snapshot = rental_period_snapshot(db, day)
            if any(check["difference"] for check in snapshot["independent_reconciliation"].values()):
                invalid("未識別資金プールまたは自社資金の独立照合に差額があります")
            if any(check["difference"] for contract in snapshot["business_reconciliation"]
                   for check in contract.values() if isinstance(check, dict)):
                invalid("管理契約の業務データと資金台帳に照合差額があります")
            if db.execute(
                """SELECT id FROM owner_settlements WHERE tenant_id=? AND settlement_month=?
                   AND status IN ('DRAFT','SUBMITTED','APPROVED') LIMIT 1""", (TENANT_ID, day),
            ).fetchone():
                invalid("未完了の精算があります")
            if result["snapshot"] != snapshot:
                conflict("集計が更新されました。月次締めを再準備してください")
            db.execute(
                """UPDATE month_closes SET status='CLOSED',closed_by=?,closed_at=UTC_TIMESTAMP(6),
                   version=version+1 WHERE id=?""", (actor.user_id, row["id"]),
            )
            audit(db, actor.user_id, "rental.periods.close", "month_close", row["id"], period)
            return period_result(period, period_record(db, period))

        return write(operation, isolation="REPEATABLE READ")

    def settlement_peers(db, contract_id):
        return db.execute(
            """SELECT * FROM owner_settlements WHERE tenant_id=? AND management_contract_id=?
               AND status<>'CANCELLED' ORDER BY settlement_month DESC""",
            (TENANT_ID, contract_id),
        ).fetchall()

    def owner_balances(db, contract_id, cutoff=None):
        escrow = fund_account_by_code(db, "ESCROW")
        # Only prior settlements can have posted when calculating a new month.
        # Their deductions and transfers affect opening funds even when posted late.
        date_filter = "" if cutoff is None else """ AND (e.accounting_month<=? OR
            e.entry_type IN ('SETTLEMENT_FEE','SETTLEMENT_REPAIR','SETTLEMENT_ADJUSTMENT','SETTLEMENT_REMIT'))"""
        args = (TENANT_ID, contract_id, escrow["id"])
        rows = db.execute(
            f"""SELECT e.fund_category, SUM({signed_entry}) AS balance FROM fund_ledger_entries e
                WHERE e.tenant_id=? AND e.management_contract_id=? AND e.fund_account_id=?
                  AND e.fund_category IN ('OWNER_RENT','OWNER_OTHER'){date_filter}
                GROUP BY e.fund_category""",
            args if cutoff is None else (*args, cutoff),
        ).fetchall()
        return dict.fromkeys(owner_categories, 0) | {r["fund_category"]: int(r["balance"]) for r in rows}

    def settlement_sources(db, contract_id, cutoff):
        return db.execute(
            """SELECT a.id, a.amount, a.allocation_date, a.payment_id, c.service_month, c.beneficiary_snapshot,
                      t.charge_code AS charge_type_code, c.charge_code, l.unit_id
               , p.received_date AS received_date
               FROM payment_allocations a
               JOIN rent_charges c ON c.tenant_id=a.tenant_id AND c.id=a.charge_id
               JOIN charge_types t ON t.tenant_id=c.tenant_id AND t.id=c.charge_type_id
               LEFT JOIN leases l ON l.tenant_id=c.tenant_id AND l.id=c.lease_id
               JOIN payments p ON p.tenant_id=a.tenant_id AND p.id=a.payment_id
               WHERE a.tenant_id=? AND c.management_contract_id=? AND a.allocation_date<=?
                 AND a.reversal_of_id IS NULL AND p.status<>'REVERSED' AND c.status<>'CANCELLED'
                 AND JSON_UNQUOTE(JSON_EXTRACT(c.beneficiary_snapshot,'$.beneficiary_type'))='OWNER'
                 AND NOT EXISTS (SELECT 1 FROM payment_allocations r
                                 WHERE r.tenant_id=a.tenant_id AND r.reversal_of_id=a.id)
               ORDER BY a.id""",
            (TENANT_ID, contract_id, cutoff),
        ).fetchall()

    def available_owner_funds(db, contract, month, cutoff):
        balances = owner_balances(db, contract["id"], cutoff)
        eligible = []
        for source in settlement_sources(db, contract["id"], cutoff):
            code = source["charge_type_code"]
            rule = contract["charge_rule_snapshot"].get(code, {})
            charge_rule = decode(source)["beneficiary_snapshot"]
            # FIX-L WS-E (P2-2, FIX-K WS-2 form (a) twin): eligible_month
            # is a business-date attribution -- the month of the payment
            # received_date -- never the execution timestamp
            # (allocation_date). allocation_date itself is NOT rewritten.
            _rd = source["received_date"]
            _rd_month = (_rd.replace(day=1) if not isinstance(_rd, str)
                         else date.fromisoformat(str(_rd)[:10]).replace(day=1))
            eligible_month = max(_rd_month, source["service_month"])
            if code == "DEPOSIT" or not charge_rule.get("settlement_eligible", rule.get("settlement_eligible")) or eligible_month > month:
                balances[charge_category(source)] -= source["amount"]
            else:
                eligible.append((source, eligible_month))
        if any(value < 0 for value in balances.values()):
            conflict("管理契約の精算可能残高と資金台帳が一致しません")
        return balances, eligible

    def calculate_settlement(db, contract, month):
        contract_id = contract["id"]
        # M-01-R1-R1-R1: terms are resolved by ACTUAL business date over
        # the whole settlement month. There is NO fallback to the
        # contract mirror when no valid version exists -- that is a hard
        # rejection. A month spanned by more than one version is
        # explicitly blocked (this F01-line calculation is single
        # version; segmented management-fee calculation is not silently
        # approximated with one version).
        next_month = _month_shift(month, 1)
        covering = db.execute(
            """SELECT * FROM contract_terms_versions WHERE tenant_id=?
                AND contract_id=? AND version_status<>'SUPERSEDED'
                AND effective_from<? AND (effective_to IS NULL OR effective_to>?)
                ORDER BY effective_from, terms_version""",
            (TENANT_ID, contract_id, next_month, month)).fetchall()
        cursor = month
        for version in covering:
            if version["effective_from"] > cursor:
                break
            end = version["effective_to"] or next_month
            if end > cursor:
                cursor = end
        if cursor < next_month:
            invalid("有効な条項バージョンが存在しないため精算を生成できません"
                    "（契約ミラー値へのフォールバックは禁止されています）")
        if len(covering) > 1:
            invalid("精算月中に条項バージョンが切り替わるため、単一バージョン"
                    "計算では精算できません（明示的ブロック：区間別計算は G1-03）")
        terms_row = covering[0]
        if terms_row is not None:
            snap = terms_row["terms_snapshot"]
            snap = json.loads(snap) if isinstance(snap, (str, bytes)) else snap
            if isinstance(snap, dict):
                contract = dict(contract)
                for key in ("fee_plan_id", "fee_plan_version", "fee_plan_snapshot",
                            "charge_rule_snapshot", "settlement_cutoff_day",
                            "remittance_day", "deposit_custodian", "branch_id",
                            "payee_party_id"):
                    if key in snap and snap[key] is not None:
                        contract[key] = snap[key]
                contract["terms_version"] = terms_row["terms_version"]
        cutoff = month_end(month)
        prior = next((peer for peer in settlement_peers(db, contract_id)
                      if peer["settlement_month"] < month), None)
        previous = prior if prior and prior["settlement_month"] == _month_shift(month, -1) else None
        prior_sources = db.execute(
            """SELECT l.source_type, l.source_id, SUM(l.amount) AS amount
               FROM settlement_lines l JOIN owner_settlements s ON s.id=l.settlement_id AND s.tenant_id=l.tenant_id
               WHERE s.tenant_id=? AND s.management_contract_id=? AND s.status='FINALIZED'
                 AND s.settlement_month<? AND l.line_type IN ('OPENING','INCOME','REPAIR')
               GROUP BY l.source_type,l.source_id""", (TENANT_ID, contract_id, month),
        ).fetchall()
        used = {(r["source_type"], r["source_id"]): int(r["amount"]) for r in prior_sources}
        balances, eligible = available_owner_funds(db, contract, month, cutoff)
        lines = []
        opening = previous["closing_available_balance"] if previous else 0
        collected = fee_base = 0
        fee_plan = contract["fee_plan_snapshot"]
        for item, eligible_month in eligible:
            remaining = item["amount"] - used.get(("payment_allocation", item["id"]), 0)
            if remaining <= 0:
                continue
            if previous and eligible_month != month:
                continue
            lines.append(dict(
                line_type="INCOME", source_type="payment_allocation", source_id=item["id"],
                description=item["charge_code"], amount=remaining, unit_id=item["unit_id"], tax_amount=0,
                source_month=item["service_month"].isoformat(),
                rule_snapshot=dict(payment_id=item["payment_id"], charge_type=item["charge_type_code"],
                                   allocation_date=item["allocation_date"].isoformat(),
                                   eligible_month=eligible_month.isoformat()),
            ))
            collected += remaining
            if item["charge_type_code"] in fee_plan["included_charge_types"]:
                fee_base += remaining
        if sum(balances.values()) != opening + collected:
            conflict(f"期首残高が資金台帳と一致しません（計算 {opening} 円 / 台帳 {sum(balances.values()) - collected} 円）")

        rate = Decimal(str(fee_plan["rate"]))
        tax_rate = Decimal(str(fee_plan["tax_rate"]))
        numerator, denominator = rate.as_integer_ratio()
        rounded_fee = fee_base * numerator // denominator
        minimum_applied = bool(fee_base and rounded_fee < fee_plan["minimum_fee"])
        vacancy_exempt = bool(fee_plan["vacancy_exempt"] and fee_base == 0)
        plan_fee = fee_plan["minimum_fee"] if minimum_applied else rounded_fee
        tax_numerator, tax_denominator = tax_rate.as_integer_ratio()
        tax_inclusive = fee_plan["tax_inclusive"]
        tax = plan_fee * tax_numerator // (tax_denominator + tax_numerator if tax_inclusive else tax_denominator)
        fee = plan_fee if tax_inclusive else plan_fee + tax

        repairs = db.execute(
            """SELECT w.* FROM work_orders w WHERE w.tenant_id=? AND w.management_contract_id=?
                 AND w.status IN ('COST_CONFIRMED','CLOSED') AND w.cost_bearer='OWNER'
                 AND w.actual_amount IS NOT NULL AND w.cost_confirmed_at IS NOT NULL AND EXISTS (
                   SELECT 1 FROM inspections i WHERE i.tenant_id=w.tenant_id AND i.work_order_id=w.id
                 )
               ORDER BY w.cost_confirmed_at,w.id""", (TENANT_ID, contract_id),
        ).fetchall()
        pending = []
        for repair in repairs:
            confirmed_at = repair["cost_confirmed_at"].replace(tzinfo=timezone.utc).astimezone(JST)
            confirmed = confirmed_at.date().replace(day=1)
            amount = repair["actual_amount"] - used.get(("work_order", repair["id"]), 0)
            if confirmed <= month and amount > 0 and has_work_order_management_contract(db, repair):
                pending.append(dict(line_type="REPAIR", source_type="work_order", source_id=repair["id"],
                                    description=repair["work_order_code"], unit_id=repair["unit_id"],
                                    source_month=confirmed.isoformat(), amount=amount,
                                    due_at=confirmed_at.replace(tzinfo=None).isoformat()))
        if prior:
            pending.extend(item for item in decode(prior)["calculation_snapshot"]["outstanding"]
                           if item["line_type"] == "MANAGEMENT_FEE")

        pending.sort(key=lambda item: (item["source_month"], item["due_at"], item["source_id"]))
        fee_item = dict(line_type="MANAGEMENT_FEE", source_type="owner_settlement", source_id=None,
                        description="管理料", source_month=month.isoformat(), amount=fee,
                        tax_amount=tax, due_at=cutoff.isoformat() + "T23:59:59.999999")
        current_start = next((i for i, item in enumerate(pending)
                              if item["source_month"] == month.isoformat()), len(pending))
        if fee:
            pending.insert(current_start, fee_item)
        available = opening + collected
        outstanding, deductions = [], []
        management_fee = approved_expenses = 0
        for item in pending:
            paid = min(available, item["amount"])
            available -= paid
            item_tax = item.get("tax_amount", 0)
            paid_tax = item_tax * paid // item["amount"]
            if paid:
                rule = dict(requested_amount=item["amount"], carried=item["source_month"] < month.isoformat())
                line = {key: value for key, value in item.items() if key != "due_at"}
                line.update(amount=paid, tax_amount=paid_tax, rule_snapshot=rule)
                lines.append(line)
                deductions.append(line)
                if item["line_type"] == "MANAGEMENT_FEE":
                    management_fee += paid
                else:
                    approved_expenses += paid
            if paid < item["amount"]:
                outstanding.append(dict(item, amount=item["amount"] - paid, tax_amount=item_tax - paid_tax))
        snapshot = dict(
            allocations=[line for line in lines if line["line_type"] in {"INCOME", "OPENING"}],
            fee=dict(plan=fee_plan, base=fee_base, rounded_fee=rounded_fee, minimum_applied=minimum_applied,
                     vacancy_exempt_applied=vacancy_exempt, fee_before_tax_treatment=plan_fee, amount=fee,
                     tax_amount=tax, formula=("floor(base × rate); minimum if base > 0; "
                         + ("floor(fee × tax_rate / (1 + tax_rate))"
                            if tax_inclusive else "fee + floor(fee × tax_rate)"))),
            deductions=deductions, outstanding=outstanding, ledger_available=balances, adjustments=[],
            deduction_order=["CARRY_FORWARD", "MANAGEMENT_FEE", "REPAIR"],
        )
        if previous and opening:
            snapshot["carry_in"] = dict(settlement_id=previous["id"], amount=opening)
        totals = dict(opening_available_balance=opening, collected_income=collected, management_fee=management_fee,
                      approved_expenses=approved_expenses, adjustment_amount=0, payable_amount=available,
                      closing_available_balance=available, outstanding_expense_balance=sum(i["amount"] for i in outstanding))
        if any(not 0 <= value < 2**63 for value in totals.values()):
            invalid("精算金額が登録できる範囲を超えています")
        return totals, snapshot, lines

    def settlement_snapshot(snapshot, row_id):
        for item in (*snapshot["deductions"], *snapshot["outstanding"]):
            if item["source_id"] is None:
                item["source_id"] = row_id
        return snapshot

    def insert_settlement_line(db, actor, row_id, line):
        data = dict(line, settlement_id=row_id, source_id=line["source_id"] or row_id)
        if data.get("rule_snapshot") is not None:
            data["rule_snapshot"] = json.dumps(data["rule_snapshot"], ensure_ascii=False)
        return insert(db, actor, "settlement_lines", data)

    @router.get("/settlements", dependencies=[Depends(require_staff)])
    def list_settlements(month: str = None, management_contract_id: int = None,
                         limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        filters, args = ["s.tenant_id=?"], [TENANT_ID]
        if month is not None:
            filters.append("s.settlement_month=?")
            args.append(month_value(month))
        if management_contract_id is not None:
            filters.append("s.management_contract_id=?")
            args.append(management_contract_id)
        with connect() as db:
            return db.execute(
                f"""SELECT s.id,s.settlement_code,s.settlement_month,s.management_contract_id,s.status,
                           s.payable_amount,c.contract_code,'模擬送金' AS remittance_label
                    FROM owner_settlements s JOIN management_contracts c
                      ON c.id=s.management_contract_id AND c.tenant_id=s.tenant_id
                    WHERE {' AND '.join(filters)} ORDER BY s.settlement_month DESC,s.id DESC LIMIT ? OFFSET ?""",
                (*args, limit, offset),
            ).fetchall()

    @router.get("/settlements/{row_id}", dependencies=[Depends(require_staff)])
    def read_settlement(row_id: int):
        with connect() as db:
            return settlement_detail(db, get(db, "owner_settlements", row_id))

    @router.post("/settlements/generate", status_code=201)
    def generate_settlement(payload: dict, actor=Depends(require_staff)):
        require_role(actor, finance_roles)
        if payload.keys() != {"management_contract_id", "settlement_month"}:
            invalid("管理契約と精算月を指定してください")
        contract_id = payload["management_contract_id"]
        if type(contract_id) is not int or not 0 < contract_id < 2**63:
            invalid("管理契約を指定してください")
        month = month_value(payload["settlement_month"])

        def operation(db):
            refuse_if_cutover_activated(
                db, ("management_fee", "expenses"), "旧精算生成")
            settlement_period(db, month, today_jst())
            contract = decode(get(db, "management_contracts", contract_id, lock=True))
            if contract["status"] not in {"ACTIVE", "ENDED"} or contract["start_date"] > month_end(month):
                invalid("精算月に適用できる管理契約を指定してください")
            # Spec 4.3 gate: no settlement generation over a shared period.
            g102_assert_share_gate(db, contract_id, month, _month_shift(month, 1))
            peers = settlement_peers(db, contract_id)
            if any(peer["settlement_month"] == month for peer in peers):
                conflict("同じ管理契約・月の精算が既にあります")
            if peers and not any(peer["settlement_month"] == _month_shift(month, -1) for peer in peers):
                invalid("前月未精算のため精算を生成できません")
            if peers and (peers[0]["settlement_month"] > month or peers[0]["status"] != "FINALIZED"):
                conflict("精算は月順に確定してください")
            totals, snapshot, lines = calculate_settlement(db, contract, month)
            row_id = insert(db, actor, "owner_settlements", dict(
                totals, settlement_code=f"S-{uuid.uuid4().hex}", management_contract_id=contract_id,
                settlement_month=month, cutoff_date=month_end(month), status="DRAFT", calculation_snapshot="{}",
            ))
            snapshot = settlement_snapshot(snapshot, row_id)
            db.execute("UPDATE owner_settlements SET calculation_snapshot=? WHERE tenant_id=? AND id=?",
                       (json.dumps(snapshot, ensure_ascii=False), TENANT_ID, row_id))
            for line in lines:
                insert_settlement_line(db, actor, row_id, line)
            audit(db, actor.user_id, "rental.settlements.generate", "owner_settlements", row_id, month.isoformat())
            # M-16: the new settlement is itself disposition evidence.
            g102_invalidate_skipped_month(db, actor, contract_id, month)
            return settlement_detail(db, get(db, "owner_settlements", row_id))

        return write(operation)

    def lock_settlement(db, row_id):
        row = get(db, "owner_settlements", row_id)
        operation_date = today_jst()
        settlement_period(db, row["settlement_month"], operation_date)
        contract = decode(get(db, "management_contracts", row["management_contract_id"], lock=True))
        return decode(get(db, "owner_settlements", row_id, lock=True)), contract, operation_date

    @router.post("/settlements/{row_id}/adjustments", status_code=201)
    def add_settlement_adjustment(row_id: int, payload: dict, actor=Depends(require_staff)):
        require_role(actor, finance_roles)

        def operation(db):
            row, _, _ = lock_settlement(db, row_id)
            refuse_if_cutover_activated(
                db, ("management_fee", "expenses"), "旧精算調整")
            if row["status"] != "DRAFT":
                invalid("下書きの精算のみ調整できます")
            options = dict(payload)
            check_version(options, row)
            values = fields("settlement_lines", options, ("amount", "description", "adjustment_of_id"), create=True)
            amount = values["amount"]
            prior_id = values.get("adjustment_of_id")
            if prior_id is None:
                invalid("訂正元の確定済み精算明細を指定してください")
            prior = db.execute("SELECT * FROM settlement_lines WHERE tenant_id=? AND id=?",
                               (TENANT_ID, prior_id)).fetchone()
            if prior is None:
                invalid("訂正元の確定済み精算明細を指定してください")
            original = get(db, "owner_settlements", prior["settlement_id"])
            if (original["status"] != "FINALIZED" or original["settlement_month"] >= row["settlement_month"]
                    or original["management_contract_id"] != row["management_contract_id"]):
                invalid("同じ管理契約の前月以前の確定明細を指定してください")
            income = prior["line_type"] in {"INCOME", "OPENING"}
            if (income and amount <= 0) or (not income and (
                    prior["line_type"] not in {"MANAGEMENT_FEE", "REPAIR"} or amount >= 0)):
                invalid("訂正額の符号は元の収納・控除と逆になるよう指定してください（収納は正、控除は負）")
            used = db.execute(
                """SELECT COALESCE(SUM(ABS(l.amount)),0) AS amount FROM settlement_lines l
                   JOIN owner_settlements s ON s.tenant_id=l.tenant_id AND s.id=l.settlement_id
                   WHERE l.tenant_id=? AND l.adjustment_of_id=? AND l.line_type='ADJUSTMENT'
                     AND s.status<>'CANCELLED'""", (TENANT_ID, prior_id),
            ).fetchone()["amount"]
            if used + abs(amount) > prior["amount"]:
                invalid("同じ原明細への累計訂正額が原明細の金額を超えています")
            legs = correction_legs(db, original, prior, int(used), abs(amount))
            payable = row["payable_amount"] - amount
            adjustment = row["adjustment_amount"] + amount
            if not 0 <= payable < 2**63 or not -(2**63) < adjustment < 2**63:
                invalid("調整後の模擬送金予定額が有効な範囲を超えます")
            line = dict(values, line_type="ADJUSTMENT", source_type="settlement_line",
                        source_id=prior_id, tax_amount=0, rule_snapshot={"correction_legs": legs})
            snapshot = row["calculation_snapshot"]
            if "rounded_fee" not in snapshot["fee"]:
                conflict("精算の計算根拠が変更されました。取消して再生成してください")
            correction_balances(snapshot["ledger_available"], [*snapshot["adjustments"], line])
            line_id = insert_settlement_line(db, actor, row_id, line)
            snapshot["adjustments"].append(dict(line, id=line_id))
            update(db, actor, "owner_settlements", row, dict(
                adjustment_amount=adjustment, payable_amount=payable,
                closing_available_balance=payable, calculation_snapshot=json.dumps(snapshot, ensure_ascii=False),
            ))
            audit(db, actor.user_id, "rental.settlements.adjust", "settlement_lines", line_id, f"{amount} 円")
            return settlement_detail(db, get(db, "owner_settlements", row_id))

        return write(operation)

    def correction_legs(db, original, prior, offset, amount):
        # Deduction ledger legs are aggregated per settlement and type. Locate
        # the original line's slice of each account's ordered posting stream.
        line_type = prior["line_type"]
        if line_type in {"INCOME", "OPENING"}:
            postings = [leg for leg in ledger_for_source(db, "payment_allocation", prior["source_id"])
                        if leg["fund_category"] in owner_categories
                        and leg["direction"] == "IN" and leg["management_contract_id"] == original["management_contract_id"]]
        else:
            offset += sum(line["amount"] for line in settlement_lines(db, original["id"])
                          if line["line_type"] == line_type and line["id"] < prior["id"])
            entry_type = "SETTLEMENT_FEE" if line_type == "MANAGEMENT_FEE" else "SETTLEMENT_REPAIR"
            postings = [leg for leg in ledger_for_source(db, "owner_settlement", original["id"])
                        if leg["entry_type"] == entry_type]

        positions = {}
        legs = []
        for leg in postings:
            account = leg["fund_account_id"]
            start = positions.get(account, 0)
            end = positions[account] = start + leg["amount"]
            overlap = min(end, offset + amount) - max(start, offset)
            if overlap > 0:
                legs.append(dict(account_id=account, category=leg["fund_category"], amount=overlap,
                                 direction="IN" if leg["direction"] == "OUT" else "OUT",
                                 reversal_of_id=leg["id"]))
        expected = amount * (2 if line_type == "MANAGEMENT_FEE" else 1)
        if sum(leg["amount"] for leg in legs) != expected:
            invalid("訂正元の資金台帳を確認できません")
        return legs

    def correction_balances(available, adjustments):
        balances = available.copy()
        for adjustment in adjustments:
            for leg in adjustment["rule_snapshot"]["correction_legs"]:
                category = leg["category"]
                if category in balances:
                    balances[category] += leg["amount"] * (1 if leg["direction"] == "IN" else -1)
        if min(balances.values()) < 0:
            invalid("訂正対象の資金区分の預り金残高が不足しています")
        return balances

    def post_correction(db, actor, row, posting, adjustment):
        group = f"S-{uuid.uuid4().hex}"
        for leg in adjustment["rule_snapshot"]["correction_legs"]:
            ledger_entry(db, actor, **leg, contract_id=row["management_contract_id"],
                         posting=posting, source_type="settlement_line", source_id=adjustment["id"],
                         entry_type="SETTLEMENT_ADJUSTMENT", group=group, reason=adjustment["description"])

    def settlement_posting(db, actor, row, posting, balances, source_type, source_id, entry_type, amount, *, company=False):
        escrow = fund_account_by_code(db, "ESCROW")["id"]
        common = dict(contract_id=row["management_contract_id"], posting=posting,
                      source_type=source_type,
                      source_id=source_id, entry_type=entry_type, group=f"S-{uuid.uuid4().hex}")
        if amount > sum(balances.values()):
            conflict("管理契約の預り金残高が不足しています")
        remaining = amount
        for category in owner_categories:
            used = min(balances[category], remaining)
            if used:
                ledger_entry(db, actor, **common, account_id=escrow, category=category, direction="OUT", amount=used)
                balances[category] -= used
                remaining -= used
        if company and amount:
            destination = fund_account_by_code(db, "COMPANY")["id"]
            ledger_entry(db, actor, **common, account_id=destination, category="COMPANY_FUNDS",
                         direction="IN", amount=amount)

    def has_reconciliation_difference(db, contract_id):
        reconciliation, _ = reconcile_business_sources(db)
        checks = next(item for item in reconciliation if item["management_contract_id"] == contract_id)
        return any(check["difference"] for check in checks.values() if isinstance(check, dict))

    def finalize_settlement(db, actor, row, contract, operation_date):
        if has_reconciliation_difference(db, contract["id"]):
            conflict("管理契約の業務データと資金台帳に照合差額があります")
        totals, snapshot, _ = calculate_settlement(db, contract, row["settlement_month"])
        settlement_snapshot(snapshot, row["id"])
        saved = row["calculation_snapshot"]
        snapshot["adjustments"] = saved["adjustments"]
        if snapshot != saved or totals["payable_amount"] - row["adjustment_amount"] != row["payable_amount"]:
            conflict("精算の計算根拠が変更されました。取消して再生成し、再承認してください")
        balances = correction_balances(snapshot["ledger_available"], saved["adjustments"])
        for adjustment in sorted(saved["adjustments"], key=lambda item: item["amount"] > 0):
            post_correction(db, actor, row, operation_date, adjustment)
        settlement_posting(db, actor, row, operation_date, balances, "owner_settlement", row["id"], "SETTLEMENT_FEE",
                           row["management_fee"], company=True)
        settlement_posting(db, actor, row, operation_date, balances, "owner_settlement", row["id"], "SETTLEMENT_REPAIR",
                           row["approved_expenses"])
        carry = snapshot.get("carry_in")
        if carry:
            source = get(db, "owner_settlements", carry["settlement_id"])
            carry["original_scheduled_amount"] = source["payable_amount"]
            audit(db, actor.user_id, "rental.settlements.carry_forward", "owner_settlements",
                  source["id"], json.dumps(dict(carry, successor_settlement_id=row["id"])))
        return json.dumps(snapshot, ensure_ascii=False)

    def settlement_remittance(row_id, payload, actor, *, schedule=False):
        require_role(actor, finance_roles)

        def operation(db):
            source = get(db, "owner_settlements", row_id)
            if settlement_carry_out(db, source):
                conflict("後続の精算に引き継いだ残高は、その精算で模擬送金してください")
            row, contract, operation_date = lock_settlement(db, row_id)
            # M-31 / INV-10: simulated remittances stay isolated, but
            # once the remittance domain is ACTIVATED a settlement
            # that carries a formal remittance obligation must be
            # paid through the formal engine, never the simulated one.
            if cutover_state_of(db, "remittance") == "ACTIVATED" and \
                    db.execute(
                        """SELECT 1 FROM remittance_obligations
                           WHERE tenant_id=? AND settlement_id=?
                           LIMIT 1""", (TENANT_ID, row_id)).fetchone():
                conflict("この精算には G1-03 送金義務が存在します。"
                         "模擬送金ではなく正式送金経路を使用してください")
            options = dict(payload)
            check_version(options, row)
            if row["status"] != "FINALIZED":
                invalid("確定済みの精算のみ模擬送金できます")
            remittances = settlement_detail(db, row)["remittances"]
            if any(item["status"] == "SIMULATED_REMITTED" for item in remittances):
                conflict("この精算は模擬送金済みです")
            values = fields("owner_remittances", options, ("scheduled_date",), create=True)
            if any(peer["settlement_month"] > row["settlement_month"] for peer in settlement_peers(db, contract["id"])):
                conflict("後続の精算に引き継いだ残高は、その精算で模擬送金してください")
            if not schedule and has_reconciliation_difference(db, contract["id"]):
                invalid("管理契約の業務データと資金台帳に照合差額があります")
            balances, _ = available_owner_funds(db, contract, row["settlement_month"], row["cutoff_date"])
            live = owner_balances(db, contract["id"])
            balances = {key: min(value, live[key]) for key, value in balances.items()}
            if min(balances.values()) < 0:
                conflict("管理契約の預り金残高が不足しています")
            payee = get(db, "parties", contract["payee_party_id"])
            destination = dict(payee_party_id=payee["id"], display_name=payee["display_name"],
                               remittance_destination_ref=payee["remittance_destination_ref"], label="模擬送金")
            reference = f"SIM-{uuid.uuid4().hex}"
            pending = next((item for item in reversed(remittances) if item["status"] in {"FAILED", "SCHEDULED"}), None)
            data = dict(values, destination_snapshot=json.dumps(destination, ensure_ascii=False),
                        payee_party_id=payee["id"], scheduled_amount=row["payable_amount"])
            if schedule:
                if pending:
                    conflict("実行待ちの模擬送金があります")
                remit_id = insert(db, actor, "owner_remittances", dict(
                    data, status="SCHEDULED", settlement_id=row_id, remittance_code=reference,
                ))
                update(db, actor, "owner_settlements", row, {"closing_available_balance": row["closing_available_balance"]})
                audit(db, actor.user_id, "rental.settlements.schedule_remittance", "owner_remittances", remit_id, "模擬送金予定")
                return settlement_detail(db, get(db, "owner_settlements", row_id))
            data.update(actual_amount=row["payable_amount"], status="SIMULATED_REMITTED",
                        simulation_reference=reference, remitted_date=operation_date, failure_reason=None)
            if pending:
                remit_id = pending["id"]
                if pending["status"] == "SCHEDULED":
                    if values["scheduled_date"] != pending["scheduled_date"]:
                        invalid("登録済みの模擬送金予定日を指定してください")
                    data.update(destination_snapshot=json.dumps(pending["destination_snapshot"], ensure_ascii=False),
                                payee_party_id=pending["payee_party_id"])
                update(db, actor, "owner_remittances", pending, data)
            else:
                remit_id = insert(db, actor, "owner_remittances",
                                  dict(data, settlement_id=row_id, remittance_code=reference))
            settlement_posting(db, actor, row, operation_date, balances, "owner_remittance", remit_id, "SETTLEMENT_REMIT",
                               row["payable_amount"])
            update(db, actor, "owner_settlements", row, {"closing_available_balance": 0})
            audit(db, actor.user_id, "rental.settlements.remit", "owner_remittances", remit_id, "模擬送金")
            return settlement_detail(db, get(db, "owner_settlements", row_id))

        return write(operation)

    @router.post("/settlements/{row_id}/remit")
    def remit_settlement(row_id: int, payload: dict, actor=Depends(require_staff)):
        return settlement_remittance(row_id, payload, actor)

    @router.post("/settlements/{row_id}/remittances", status_code=201)
    def schedule_settlement_remittance(row_id: int, payload: dict, actor=Depends(require_staff)):
        return settlement_remittance(row_id, payload, actor, schedule=True)

    @router.post("/settlements/{row_id}/remittances/{remit_id}/cancel")
    def cancel_settlement_remittance(row_id: int, remit_id: int, payload: dict, actor=Depends(require_staff)):
        require_role(actor, finance_roles)

        def operation(db):
            row, _, _ = lock_settlement(db, row_id)
            remit = get(db, "owner_remittances", remit_id, lock=True)
            if remit["settlement_id"] != row_id:
                raise HTTPException(404, "模擬送金が見つかりません")
            options = dict(payload)
            check_version(options, remit)
            fields("owner_remittances", options, ())
            if settlement_carry_out(db, row):
                conflict("後続の精算に引き継いだ残高は、その精算で模擬送金してください")
            if remit["status"] != "SCHEDULED":
                invalid("予定の模擬送金のみ取り消せます")
            update(db, actor, "owner_remittances", remit, {"status": "CANCELLED"})
            update(db, actor, "owner_settlements", row, {"closing_available_balance": row["closing_available_balance"]})
            audit(db, actor.user_id, "rental.settlements.cancel_remittance", "owner_remittances", remit_id, "模擬送金取消")
            return settlement_detail(db, get(db, "owner_settlements", row_id))

        return write(operation)

    @router.post("/settlements/{row_id}/{action}")
    def transition_settlement(row_id: int, action: str, payload: dict, actor=Depends(require_staff)):
        if action not in settlement_statuses:
            raise HTTPException(404, "精算操作が見つかりません")
        require_role(actor, approval_roles if action in {"approve", "reject"} else finance_roles)

        def operation(db):
            row, contract, operation_date = lock_settlement(db, row_id)
            data = dict(payload)
            check_version(data, row)
            fields("owner_settlements", data, ())
            sources, target = settlement_statuses[action]
            if row["status"] not in sources:
                invalid("現在の精算状態ではこの操作はできません")
            values = {"status": target}
            if action == "submit":
                values["submitted_by"] = actor.user_id
            elif action in {"approve", "reject"} and row["submitted_by"] == actor.user_id:
                invalid("提出者と同じユーザーは承認・差戻しできません")
            elif action == "approve":
                values.update(approved_by=actor.user_id, approved_at=datetime.now(timezone.utc).replace(tzinfo=None))
            elif action == "reject":
                values.update(submitted_by=None, approved_by=None, approved_at=None)
            elif action == "finalize":
                refuse_if_cutover_activated(
                    db, ("management_fee", "expenses"), "旧精算確定")
                # Spec 4.3 gate re-checked at finalize time.
                g102_assert_share_gate(db, row["management_contract_id"],
                                       row["settlement_month"],
                                       _month_shift(row["settlement_month"], 1))
                values["calculation_snapshot"] = finalize_settlement(db, actor, row, contract, operation_date)
            update(db, actor, "owner_settlements", row, values)
            audit(db, actor.user_id, f"rental.settlements.{action}", "owner_settlements", row_id,
                  f"{row['status']} → {target}")
            return settlement_detail(db, get(db, "owner_settlements", row_id))

        return write(operation)

    @router.get("/settlement-lines/{row_id}", dependencies=[Depends(require_staff)])
    def read_settlement_line(row_id: int):
        with connect() as db:
            return decode(get(db, "settlement_lines", row_id))

    @router.get("/payment_allocations/{row_id}", dependencies=[Depends(require_staff)])
    def read_payment_allocation(row_id: int):
        with connect() as db:
            rows = allocations_for(db, "id", row_id)
            if not rows:
                raise HTTPException(404, "消込記録が見つかりません")
            return rows[0]

    def fund_account_balances(db, month=None):
        through_month = " AND e.accounting_month<=?" if month is not None else ""
        rows = db.execute(
            f"""SELECT f.id, f.account_code, f.account_name, f.status, e.fund_category,
                       COALESCE(SUM({signed_entry}),0) AS balance
                FROM fund_accounts f LEFT JOIN fund_ledger_entries e
                  ON e.tenant_id=f.tenant_id AND e.fund_account_id=f.id{through_month}
                WHERE f.tenant_id=?
                GROUP BY f.id,f.account_code,f.account_name,f.status,e.fund_category ORDER BY f.id""",
            (month, TENANT_ID) if month is not None else (TENANT_ID,),
        ).fetchall()
        accounts = {}
        for row in rows:
            account = accounts.setdefault(row["id"], {
                key: row[key] for key in ("id", "account_code", "account_name", "status")
            } | {"balance": 0, "categories": {}})
            balance = int(row["balance"])
            account["balance"] += balance
            if row["fund_category"] is not None:
                account["categories"][row["fund_category"]] = balance
        return list(accounts.values())

    @router.get("/funds/summary", dependencies=[Depends(require_staff)])
    def funds_summary():
        with connect() as db:
            accounts = fund_account_balances(db)
            reconciliation, independent = reconcile_business_sources(db)
        escrow = next((row for row in accounts if row["account_code"] == "ESCROW"), None)
        categories = dict.fromkeys(fund_categories, 0)
        if escrow:
            categories.update({key: value for key, value in escrow["categories"].items() if key in categories})
        return {"accounts": accounts, "escrow_categories": categories,
                "reconciliation_difference": (escrow["balance"] if escrow else 0) - sum(categories.values()),
                "business_reconciliation": reconciliation, "independent_reconciliation": independent}

    @router.get("/funds/ledger", dependencies=[Depends(require_staff)])
    def funds_ledger(fund_account_id: int = None, category: str = None, month: str = None,
                     limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        filters = ["tenant_id=?"]
        args = [TENANT_ID]
        for column, value in (("fund_account_id", fund_account_id), ("fund_category", category),
                              ("accounting_month", month_value(month) if month else None)):
            if value is not None:
                filters.append(f"{column}=?")
                args.append(value)
        with connect() as db:
            return db.execute(
                f"""SELECT * FROM fund_ledger_entries WHERE {' AND '.join(filters)}
                    ORDER BY posting_date DESC,id DESC LIMIT ? OFFSET ?""", (*args, limit, offset),
            ).fetchall()

    @router.get("/funds/by-contract", dependencies=[Depends(require_staff)])
    def funds_by_contract(month: str, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                          management_contract_id: int = None):
        service_month = month_value(month)
        contract_filter = "AND mc.id=?" if management_contract_id is not None else ""
        contract_args = () if management_contract_id is None else (management_contract_id,)
        with connect() as db:
            rows = db.execute(
                f"""SELECT mc.id AS management_contract_id, mc.contract_code,
                    SUM(CASE WHEN e.fund_category IN ('OWNER_RENT','OWNER_OTHER') AND e.accounting_month<? THEN {signed_entry} ELSE 0 END) AS opening_balance,
                    SUM(CASE WHEN e.fund_category IN ('OWNER_RENT','OWNER_OTHER') AND e.accounting_month=? AND e.direction='IN' THEN e.amount ELSE 0 END) AS monthly_in,
                    SUM(CASE WHEN e.fund_category IN ('OWNER_RENT','OWNER_OTHER') AND e.accounting_month=? AND e.direction='OUT' THEN e.amount ELSE 0 END) AS monthly_out,
                    SUM(CASE WHEN e.fund_category='DEPOSIT' AND e.accounting_month<? THEN {signed_entry} ELSE 0 END) AS deposit_opening_balance,
                    SUM(CASE WHEN e.fund_category='DEPOSIT' AND e.accounting_month=? AND e.direction='IN' THEN e.amount ELSE 0 END) AS deposit_monthly_in,
                    SUM(CASE WHEN e.fund_category='DEPOSIT' AND e.accounting_month=? AND e.direction='OUT' THEN e.amount ELSE 0 END) AS deposit_monthly_out
                    FROM management_contracts mc LEFT JOIN fund_ledger_entries e
                      ON e.tenant_id=mc.tenant_id AND e.management_contract_id=mc.id AND e.accounting_month<=?
                      AND e.fund_category IN ('OWNER_RENT','OWNER_OTHER','DEPOSIT')
                    WHERE mc.tenant_id=? AND mc.status IN ('ACTIVE','ENDED')
                      AND (mc.start_date<=? OR e.id IS NOT NULL) {contract_filter}
                    GROUP BY mc.id,mc.contract_code ORDER BY mc.id LIMIT ? OFFSET ?""",
                (*([service_month] * 7), TENANT_ID, month_end(service_month), *contract_args, limit, offset),
            ).fetchall()
        for row in rows:
            for prefix in ("", "deposit_"):
                keys = [prefix + key for key in ("opening_balance", "monthly_in", "monthly_out")]
                opening, incoming, outgoing = (int(row[key]) for key in keys)
                row.update(zip(keys, (opening, incoming, outgoing)))
                row[prefix + "closing_balance"] = opening + incoming - outgoing
        return {"month": service_month, "basis": "CASH_FLOW", "items": rows}

    case_location = "building_id unit_id"
    case_fields = "category urgency description assigned_user_id"
    inspection_fields = "inspection_type inspection_date result findings next_inspection_date"
    approval_actions = {"approve", "reapprove"}
    work_actions = {
        "estimate": (("RECEIVED",), "ESTIMATED", "estimated_amount cost_bearer", ("estimated_amount",)),
        "approve": (("ESTIMATED",), "APPROVED", "approved_amount", ("approved_amount",)),
        "arrange": (("APPROVED",), "ARRANGED", "contractor_party_id scheduled_date",
                    ("contractor_party_id", "scheduled_date")),
        "complete": (("ARRANGED",), "COMPLETED", "completed_date actual_amount", ("completed_date", "actual_amount")),
        "inspect": (("COMPLETED",), "INSPECTED", "inspected_date", ("inspected_date",)),
        "confirm-cost": (("INSPECTED",), "COST_CONFIRMED", "actual_amount", ("actual_amount",)),
        "reapprove": (("COMPLETED", "INSPECTED"), None, "approved_amount", ("approved_amount",)),
        "close": (("COST_CONFIRMED",), "CLOSED", "", ()),
        "cancel": (("RECEIVED", "ESTIMATED", "APPROVED", "ARRANGED"), "CANCELLED", "", ()),
    }
    complaint_actions = {
        "start": ("OPEN", "IN_PROGRESS"),
        "resolve": ("IN_PROGRESS", "RESOLVED"),
        "close": ("RESOLVED", "CLOSED"),
    }

    def case_data(table, payload, allowed, required):
        return money_values(table, payload, allowed, required=required.split())

    def check_location(db, values):
        if values.get("unit_id") is not None:
            unit = get(db, "units", values["unit_id"], lock=True)
            if unit["building_id"] != values["building_id"]:
                invalid("指定した部屋はこの建物に属していません")

    def linked_work_order(db, complaint_id):
        return db.execute(
            """SELECT id, work_order_code, status FROM work_orders
               WHERE tenant_id=? AND complaint_id=? ORDER BY id LIMIT 1""",
            (TENANT_ID, complaint_id),
        ).fetchone()

    def insert_case(db, actor, table, values):
        row_id = insert(db, actor, table, values)
        note = f"修繕 {values['work_order_id']} の検収" if values.get("work_order_id") else "登録"
        audit(db, actor.user_id, f"rental.{table}.created", table, row_id, note)
        return get(db, table, row_id)

    def _record_rental_impacts(db, actor, complaint_row, *,
                               impact_key, operation, spans):
        """S3-R1-08: old-path fact changes are detected by the SAME
        single impact core as the new path
        (backend.domain_g104.record_complaint_report_impacts_core);
        the former second detector in this module is deleted. The
        audit writer binds the core to this transaction with the
        same audit-event shape the g104 endpoint reads back."""
        from backend import domain_g104 as _g104

        def write_audit(note, ref):
            audit(db, actor.user_id, "g104.complaints.report_impact",
                  "complaints", complaint_row["id"],
                  json.dumps({"result": "SUCCEEDED", "ref": ref,
                              "note": json.dumps(note, ensure_ascii=False)},
                             ensure_ascii=False))

        contract_ids = set()
        if complaint_row["management_contract_id"] is not None:
            contract_ids.add(int(complaint_row["management_contract_id"]))
        for link in db.execute(
            """SELECT management_contract_id FROM complaint_case_links
               WHERE tenant_id=? AND complaint_id=?""",
            (TENANT_ID, complaint_row["id"]),
        ).fetchall():
            contract_ids.add(int(link["management_contract_id"]))
        return _g104.record_complaint_report_impacts_core(
            db, TENANT_ID, int(complaint_row["id"]),
            impact_key=impact_key, operation=operation,
            contract_ids=contract_ids, spans=spans,
            write_audit=write_audit,
        )

    def _rental_derive(db, complaint_id):
        """S3-R1-06: the old path derives complaint state through
        the same single core as the new path. S3-R2-05(2): a legacy
        row with no action facts yet is derived from the facts its
        own columns still carry (legacy_virtual_actions), never
        silently read as OPEN."""
        from backend import domain_g104 as _g104
        actions = db.execute(
            """SELECT * FROM complaint_actions
               WHERE tenant_id=? AND complaint_id=? ORDER BY id""",
            (TENANT_ID, complaint_id),
        ).fetchall()
        if not actions:
            crow = db.execute(
                """SELECT * FROM complaints
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, complaint_id),
            ).fetchone()
            if crow is not None:
                actions = _g104.legacy_virtual_actions(crow)
        return _g104.derive_complaint_status(actions)

    def _workflow_projection(derived_status, current_status, *,
                             closing=False):
        """S3-R3-05-B: the ONE mapping from the core's business
        derived status to the old UI workflow status. The old path
        NEVER falls back to the row's previous status: a derived
        RESOLVED projects to RESOLVED (CLOSED when the operation is
        the closing transition), and a derived OPEN projects to OPEN
        whenever the row still claims a terminal state (RESOLVED /
        CLOSED) -- the stale terminal projection is exactly the
        failure this mapping removes -- and to IN_PROGRESS while the
        complaint is being worked in the old workflow."""
        if derived_status == "RESOLVED":
            return "CLOSED" if closing else "RESOLVED"
        if current_status in ("RESOLVED", "CLOSED"):
            return "OPEN"
        return "IN_PROGRESS"

    def _materialize_legacy(db, actor, row):
        """S3-R3-05-A (rental side): first-write materialisation of
        a legacy row's own recorded facts, in the caller's
        transaction (see domain_g104.legacy_materialization_rows)."""
        from backend import domain_g104 as _g104
        existing = db.execute(
            """SELECT 1 FROM complaint_actions
               WHERE tenant_id=? AND complaint_id=? LIMIT 1""",
            (TENANT_ID, int(row["id"])),
        ).fetchone()
        if existing is not None:
            return 0
        n = 0
        for vals in _g104.legacy_materialization_rows(row):
            insert(db, actor, "complaint_actions", vals)
            n += 1
        return n

    def _rental_occ_date(row):
        if row["occurred_unknown"] == 1 or row["occurred_at"] is None:
            return None
        return row["occurred_at"].replace(
            tzinfo=timezone.utc).astimezone(JST).date()

    def create_work_order_record(db, actor, values, complaint):
        if complaint is not None:
            if linked_work_order(db, complaint["id"]):
                conflict("この苦情には既に修繕が登録されています")
            if complaint["building_id"] != values["building_id"] or (
                complaint["unit_id"] is not None and values.get("unit_id") not in (None, complaint["unit_id"])
            ):
                invalid("修繕の建物・部屋が苦情と一致しません")
            if values.get("unit_id") is None:
                values["unit_id"] = complaint["unit_id"]

        check_location(db, values)
        if values.get("unit_id") is not None:
            received = values["received_date"]
            management = management_for_period(db, values["unit_id"], received, received)
            contract_id = management["id"] if management else None
            if values.get("management_contract_id") not in (None, contract_id):
                invalid("指定した管理契約は受付日にこの部屋を管理していません")
            values["management_contract_id"] = contract_id
        elif values.get("management_contract_id") is not None:
            invalid("建物単位の修繕には管理契約を指定できません")
        validate_refs(db, "work_orders", values)
        return insert_case(db, actor, "work_orders", dict(
            values, work_order_code=f"WO-{uuid.uuid4().hex}", status="RECEIVED",
        ))

    @router.post("/work-orders", status_code=201)
    def create_work_order(payload: dict, actor=Depends(require_staff)):
        if "complaint_id" in payload:
            invalid("苦情との紐付けは苦情の修繕化から行ってください")
        values = case_data(
            "work_orders", payload,
            f"{case_location} {case_fields} received_date management_contract_id cost_bearer",
            f"building_id {case_fields} received_date",
        )

        def operation(db):
            return create_work_order_record(db, actor, values, None)

        return write(operation)

    @router.post("/complaints", status_code=201)
    def create_complaint(payload: dict, actor=Depends(require_staff)):
        values = case_data(
            "complaints", payload, f"{case_location} {case_fields} reporter_party_id received_at",
            f"building_id {case_fields} received_at",
        )

        def operation(db):
            validate_refs(db, "complaints", values)
            check_location(db, values)
            row = insert_case(db, actor, "complaints", dict(
                values, complaint_code=f"CMP-{uuid.uuid4().hex}", status="OPEN",
            ))
            # FIX-E (COV04-M01): the old creation path writes the same
            # authoritative action fact as every other path -- a
            # RECEIVED entry in complaint_actions, in the same
            # transaction. complaints.status/received_at alone are no
            # longer a second truth.
            insert(db, actor, "complaint_actions", dict(
                complaint_id=row["id"],
                action_type="RECEIVED",
                occurred_at=values.get("received_at"),
                occurred_unknown=0,
                actor=values.get("assigned_user_id") or actor.user_id,
                summary=values.get("description") or "苦情受付",
            ))
            return row

        return write(operation)

    @router.post("/inspections", status_code=201)
    def create_inspection(payload: dict, actor=Depends(require_staff)):
        values = case_data(
            "inspections", payload, f"{case_location} {inspection_fields}",
            "building_id inspection_type inspection_date result",
        )
        values["inspected_by"] = actor.user_id
        ordered_dates(values, "inspection_date", "next_inspection_date")

        def operation(db):
            validate_refs(db, "inspections", values)
            check_location(db, values)
            return insert_case(db, actor, "inspections", values)

        return write(operation)

    def change_case(db, actor, table, row, action, values, note=""):
        update(db, actor, table, row, values)
        target = values.get("status", row["status"])
        audit(db, actor.user_id, f"rental.{table}.{action}", table, row["id"],
              f"{row['status']} → {target}{note}")
        return get(db, table, row["id"])

    def has_work_order_management_contract(db, row):
        if row["unit_id"] is None or row["management_contract_id"] is None:
            return False
        received = row["received_date"]
        contract = management_for_period(db, row["unit_id"], received, received)
        return contract is not None and contract["id"] == row["management_contract_id"]

    @router.post("/work-orders/{row_id}/{action}")
    def transition_work_order(row_id: int, action: str, payload: dict, actor=Depends(require_staff)):
        if action not in work_actions:
            raise HTTPException(404, "指定された修繕操作が見つかりません")
        if action in approval_actions and actor.account_role not in {
            "executive", "finance", "store_manager", "administrator",
        }:
            raise HTTPException(403, "修繕を承認する権限がありません")
        sources, target, allowed, required = work_actions[action]

        def operation(db):
            row = get(db, "work_orders", row_id, lock=True)
            data = dict(payload)
            check_version(data, row)
            if row["status"] not in sources:
                invalid("現在の修繕状態ではこの操作はできません")
            findings = None
            if action == "inspect":
                findings = fields("inspections", {"findings": data.pop("findings", None)}, ("findings",))["findings"]
            note = ""
            if action == "cancel":
                reason = data.pop("cancellation_reason", None)
                if not isinstance(reason, str) or not reason.strip() or len(reason) > 16000:
                    invalid("取消理由を入力してください（16,000文字以内）")
                note = f" / 取消理由: {reason.strip()}"
            values = money_values("work_orders", data, allowed, required=required)
            if action == "estimate":
                if not values.get("cost_bearer", row["cost_bearer"]):
                    invalid("見積時に費用負担者を指定してください")
            if action in approval_actions:
                values["approved_by"] = actor.user_id
            if action == "complete":
                if values["completed_date"] < row["received_date"]:
                    invalid("完了日は受付日以後にしてください")
                if values["completed_date"] > today_jst():
                    invalid("完了日に未来日は指定できません")
            if action == "inspect":
                if row["completed_date"] is None or values["inspected_date"] < row["completed_date"]:
                    invalid("検収日は作業完了日以後にしてください")
                if values["inspected_date"] > today_jst():
                    invalid("検収日に未来日は指定できません")
                values["inspected_by"] = actor.user_id
            validate_refs(db, "work_orders", values)
            if action == "inspect":
                inspection = insert_case(db, actor, "inspections", {
                    "building_id": row["building_id"], "unit_id": row["unit_id"], "work_order_id": row_id,
                    "inspection_type": "REPAIR_ACCEPTANCE", "inspection_date": values["inspected_date"],
                    "inspected_by": values["inspected_by"], "result": "PASS", "findings": findings,
                })
                note = f" / 検収記録 {inspection['id']}"
            if action == "confirm-cost":
                if row["cost_bearer"] == "OWNER":
                    if row["unit_id"] is not None:
                        get(db, "units", row["unit_id"], lock=True)
                    if not has_work_order_management_contract(db, row):
                        invalid("オーナー負担の費用確定には有効な管理契約が必要です")
                if row["approved_amount"] is None or values["actual_amount"] > row["approved_amount"]:
                    invalid("実費が承認額を超えています。先に再承認（reapprove）してください")
                now = datetime.now(timezone.utc)
                require_open_period(db, now.astimezone(JST).date())
                values["cost_confirmed_at"] = now.replace(tzinfo=None)
                note = f" / 確定実費 {values['actual_amount']} 円"
            if "approved_amount" in values:
                note = f" / 承認額 {values['approved_amount']} 円 / 承認者 {values['approved_by']}"
            if target:
                values["status"] = target
            return change_case(db, actor, "work_orders", row, action, values, note)

        return write(operation)

    @router.post("/complaints/{row_id}/create-work-order", status_code=201)
    def convert_complaint(row_id: int, payload: dict, actor=Depends(require_staff)):
        def operation(db):
            row = get(db, "complaints", row_id, lock=True)
            data = dict(payload)
            check_version(data, row)
            if linked_work_order(db, row_id):
                conflict("この苦情には既に修繕が登録されています")
            if row["status"] not in {"OPEN", "IN_PROGRESS"}:
                invalid("受付または対応中の苦情のみ修繕化できます")
            values = case_data(
                "work_orders", data, f"{case_fields} received_date management_contract_id cost_bearer", "",
            )
            for key in case_fields.split():
                values.setdefault(key, row[key])
            received = row["received_at"]
            values.setdefault("received_date", received.replace(tzinfo=timezone.utc).astimezone(JST).date())
            order = create_work_order_record(db, actor, dict(
                values, building_id=row["building_id"], unit_id=row["unit_id"], complaint_id=row_id,
            ), row)
            # S3-R3-05-A: a legacy row's recorded facts are
            # materialised in this transaction before the first real
            # action lands.
            _materialize_legacy(db, actor, row)
            # S3-R2-05(1): the INVESTIGATION fact is appended FIRST,
            # the single core re-derives the state, and only the
            # resulting projection is written to the complaints row
            # (the former change_case-before-fact order is gone).
            act_at = datetime.now(timezone.utc)
            act_id = insert(db, actor, "complaint_actions", dict(
                complaint_id=row_id,
                action_type="INVESTIGATION",
                occurred_at=act_at.replace(tzinfo=None),
                occurred_unknown=0,
                actor=actor.user_id,
                summary="対応開始（修繕化）",
            ))
            (conv_derived, _l, conv_resolved_at, _s) = \
                _rental_derive(db, row_id)
            # S3-R3-05-B: projection AND resolved_at both come from
            # the single core via the unified mapping -- the convert
            # path no longer leaves a stale resolved_at behind.
            change_case(db, actor, "complaints", row, "create-work-order",
                        {"status": _workflow_projection(
                            conv_derived, row["status"]),
                         "resolved_at": conv_resolved_at},
                        f" / 修繕 {order['id']}")
            act_d = act_at.astimezone(JST).date()
            _record_rental_impacts(
                db, actor, row, impact_key=f"action:{act_id}",
                operation="ACTION_INVESTIGATION",
                spans=[(_rental_occ_date(row), None), (act_d, act_d)],
            )
            return order

        return write(operation)

    @router.post("/complaints/{row_id}/{action}")
    def transition_complaint(row_id: int, action: str, payload: dict, actor=Depends(require_staff)):
        if action not in complaint_actions:
            raise HTTPException(404, "指定された苦情操作が見つかりません")
        source, target = complaint_actions[action]
        # FIX-E (COV04-M15): resolving/closing a complaint changes the
        # statutory derived status; the old path enforces the same
        # manager discipline as the new path. Other staff roles keep
        # reception/start, but cannot effect this fact change here.
        if action in ("resolve", "close"):
            normalized = {
                "store_manager": "manager", "administrator": "executive",
                "hq_staff": "hq_finance", "finance": "hq_finance",
            }.get(actor.account_role, actor.account_role)
            if normalized not in ("manager", "executive"):
                with connect() as audit_db:
                    audit(audit_db, actor.user_id,
                          "rental.complaints.transition.rejected",
                          "complaints", row_id,
                          json.dumps({"result": "REJECTED",
                                      "reason": "role gate: manager/executive required",
                                      "action": action}, ensure_ascii=False),
                          result="REJECTED",
                          error_code="RENTAL_COMPLAINTS_TRANSITION_REJECTED")
                raise HTTPException(403, "苦情の解決・終了は管理者権限が必要です")

        def operation(db):
            row = get(db, "complaints", row_id, lock=True)
            data = dict(payload)
            check_version(data, row)
            if row["status"] != source:
                invalid("現在の苦情状態ではこの操作はできません")
            if action == "resolve":
                summary = re.sub(r"^\\s+|\\s+$", "", data.get("resolution_summary", "")) if isinstance(
                    data.get("resolution_summary"), str) else ""
                values = case_data("complaints", dict(data, resolution_summary=summary),
                                   "resolution_summary", "resolution_summary")
                resolved_dt = datetime.now(timezone.utc).replace(tzinfo=None)
                if resolved_dt < row["received_at"]:
                    invalid("解決日時は受付日時以後にしてください")
            else:
                values = fields("complaints", data, ())
                resolved_dt = None
            # S3-R3-05-A: a legacy row's recorded facts are
            # materialised in this transaction before the first real
            # action lands.
            _materialize_legacy(db, actor, row)
            # S3-R1-06: ONE write discipline for both paths -- the
            # authoritative action fact is appended FIRST, the
            # derived state is recomputed by the single core, and
            # only the resulting projection (operational status per
            # the explicit mapping + resolved_at from the same valid
            # fact set) is written to the complaints row. The old
            # order (direct status write, then an action append that
            # nothing re-derived from) is gone.
            act_id = None
            act_d = None
            if action == "start":
                act_at = datetime.now(timezone.utc)
                act_id = insert(db, actor, "complaint_actions", dict(
                    complaint_id=row_id,
                    action_type="INVESTIGATION",
                    occurred_at=act_at.replace(tzinfo=None),
                    occurred_unknown=0,
                    actor=actor.user_id,
                    summary="対応開始（旧画面）",
                ))
                act_d = act_at.astimezone(JST).date()
            elif action == "resolve":
                act_id = insert(db, actor, "complaint_actions", dict(
                    complaint_id=row_id,
                    action_type="RESOLVED",
                    occurred_at=resolved_dt,
                    occurred_unknown=0,
                    actor=actor.user_id,
                    summary=values.get("resolution_summary") or "解決（旧画面）",
                ))
                act_d = resolved_dt.replace(
                    tzinfo=timezone.utc).astimezone(JST).date()
            (derived_status, _latest, derived_resolved_at,
             _state_change) = _rental_derive(db, row_id)
            # S3-R2-05(1): the final projection is decided ONLY by
            # the single derivation core over the appended facts.
            # The operation target is no longer written directly:
            # e.g. a RESOLVED appended while a later-dated REOPENED
            # fact exists derives OPEN, and the projection must say
            # so (status stays in-progress, resolved_at=None).
            values["resolved_at"] = derived_resolved_at
            # S3-R3-05-B: the final projection is decided ONLY by
            # the unified mapping over the core's derived status --
            # the former fallback to row["status"] (which kept a
            # stale RESOLVED/CLOSED terminal state whenever the core
            # derived OPEN) is removed.
            projected = _workflow_projection(
                derived_status, row["status"],
                closing=(action == "close"))
            result = change_case(db, actor, "complaints", row, action,
                                 dict(values, status=projected))
            if act_id is not None:
                res_d = (derived_resolved_at.replace(
                    tzinfo=timezone.utc).astimezone(JST).date()
                    if derived_resolved_at is not None else None)
                _record_rental_impacts(
                    db, actor, row, impact_key=f"action:{act_id}",
                    operation=("ACTION_RESOLVED" if action == "resolve"
                               else "ACTION_INVESTIGATION"),
                    spans=[(_rental_occ_date(row), res_d), (act_d, act_d)],
                )
            return result

        return write(operation)

    def case_rows(db, table, filters, args, limit, offset=0):
        return db.execute(
            f"""SELECT t.*, b.building_name, u.unit_number
                FROM {table} t JOIN buildings b ON b.tenant_id=t.tenant_id AND b.id=t.building_id
                LEFT JOIN units u ON u.tenant_id=t.tenant_id AND u.id=t.unit_id
                WHERE t.tenant_id=? AND {' AND '.join(filters)} ORDER BY t.id DESC LIMIT ? OFFSET ?""",
            (TENANT_ID, *args, limit, offset),
        ).fetchall()

    def register_case_reads(table):
        path = "/" + table.replace("_", "-")
        dependencies = [Depends(require_staff)]

        @router.get(path, dependencies=dependencies, name=f"rental_{table}_list")
        def listing(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                    status: str = None, urgency: str = None, building_id: int = None):
            conditions = {"building_id": building_id}
            if table != "inspections":
                conditions.update(status=status, urgency=urgency)
            filters, args = ["1=1"], []
            for column, value in conditions.items():
                if value is not None:
                    filters.append(f"t.{column}=?")
                    args.append(value)
            with connect() as db:
                return case_rows(db, table, filters, args, limit, offset)

        @router.get(path + "/{row_id}", dependencies=dependencies, name=f"rental_{table}_detail")
        def detail(row_id: int):
            with connect() as db:
                rows = case_rows(db, table, ["t.id=?"], (row_id,), 1)
                if not rows:
                    raise HTTPException(404, "指定されたデータが見つかりません")
                row = rows[0]
                if table == "work_orders":
                    row["inspections"] = case_rows(db, "inspections", ["t.work_order_id=?"], (row_id,), 100)
                    row["complaint"] = (
                        get(db, "complaints", row["complaint_id"]) if row["complaint_id"] else None
                    )
                    row["settlement_eligible"] = (
                        row["status"] in {"COST_CONFIRMED", "CLOSED"} and row["cost_bearer"] == "OWNER"
                        and row["actual_amount"] is not None and row["cost_confirmed_at"] is not None
                        and bool(row["inspections"]) and has_work_order_management_contract(db, row)
                    )
                    row["settlement_participated"] = db.execute(
                        """SELECT 1 FROM settlement_lines l JOIN owner_settlements s
                             ON s.tenant_id=l.tenant_id AND s.id=l.settlement_id
                           WHERE l.tenant_id=? AND l.source_type IN ('work_order','WORK_ORDER') AND l.source_id=?
                             AND s.status<>'CANCELLED' LIMIT 1""",
                        (TENANT_ID, row_id),
                    ).fetchone() is not None
                if table == "complaints":
                    row["work_order"] = linked_work_order(db, row_id)
                return row

    for case_table in ("work_orders", "complaints", "inspections"):
        register_case_reads(case_table)

    app.include_router(router)
