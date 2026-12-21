# Private mixed invoice mapping Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Verify mixed native invoice mapping internally, independently of the catalogue estimate and any posting evidence.

**Architecture:** Supersede the earlier mixed preview restriction for private review only. Keep the public endpoint and UI closed for mixed preview, never change posting admission. Preserve the isolated transaction used by public service-only preview and dispensing.

**Tech Stack:** Frappe, ERPNext, Marley, pytest.

**Spec:** [Invoice-based handover](../specs/2026-12-21-invoice-based-handover-design.md)

## Global Constraints

Paths relative to `frappe-apps/clinic_ui`. No site access, grants, commits, subdelegation or broad tests by writers. Existing APIs only. Parent owns integration test `tests/unit/test_cashier_mixed_estimate.py`, broad validation, review and push. Use `PYTHONPATH=. python3 -B -m pytest -p no:cacheprovider -q` with named tests and report RED/GREEN exit evidence.

## Review Focus

Duplicate SKU with swapped MR; fractional-cent changes; dirty entry; replaced request queues; propagation to issue evidence.

### Task 1: Private native mapper review

**Files:** `clinic_ui/runtime/cashier_estimate.py`, `tests/unit/test_cashier_invoice_review_rows.py`.

- [ ] Test `review_invoice_rows(gateway, handoff)` succeeds for consultation 500, lab 0.5 × 20, two same-SKU MRs 2 and 1 × 10 (540.00) with exact references. Test swapped MR, merged lines, quantity drift, nonzero or missing update_stock, altered totals, rounding, dirty entry, writes, mapper failure, rollback/release errors. Keep quantity-one MR blocked from all issue evidence before resolver or pricing.
- [ ] Run focused review tests RED.
- [ ] Branch mixed only inside review, under `_read_mapping`. Use `_priced_visit(..., estimate=True)` and existing `gateway.map_cashier_invoice` with copies, never `_review` estimate fallback. Keep `_mapped_invoice` and issue service-only. Share pure native draft validation. Mixed checks require explicit integer update_stock=0, exact ordered references and UOM/conversion, positive quantity, no adjustments, net/base amounts, exact Decimal rate × qty and sum, matching totals. Reject dirty mixed entry before savepoint. Return only immutable prices; no writes or retries.
- [ ] Run review tests and `tests/unit/test_cashier_issue_admission.py` GREEN.

### Task 2: Transaction continuity

**Files:** `clinic_ui/runtime/cashier_review_transaction.py`, `tests/unit/test_cashier_review_transaction.py`.

- [ ] Test connection replacement, new or replaced after_response/commit_after_response and realtime log, including body exceptions and preservation of original queues.
- [ ] Run focused transaction tests RED.
- [ ] Require same fresh DB and raw connection after yield. Reject queue identity changes and restore prior registrations and contents, remove new ones, preserve original DB and never close it. Do not run callbacks or retry. Preserve lazy connection and existing cleanup semantics. No new blanket restrictions on callers.
- [ ] Run transaction and `tests/unit/test_api_cashier_preview.py` GREEN.

### Task 3: Native input and integration

**Files:** `clinic_ui/runtime/frappe_gateway.py`, `tests/unit/test_cashier_invoice_mapper.py`, `tests/unit/test_cashier_mixed_estimate.py`.

- [ ] Test mixed mapper receives only dt/dn/item/qty, no client prices, and explicitly starts with update_stock=0. Test real Doctor publication, resolver and substituted mapping returns 520.00 internally, public preview still unavailable, stale MR blocks both.
- [ ] Verify RED, initialize update_stock only on medication mapping before set_healthcare_services. Recheck focused tests and read-only separation.
- [ ] Review changes, run backend/deployment suite and commit reviewed paths only.
