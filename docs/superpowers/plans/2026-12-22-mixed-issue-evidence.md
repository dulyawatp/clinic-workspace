# Mixed invoice evidence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Carry a verified mixed native draft into the private accounting checks without authorizing a write.

**Architecture:** Extend the existing evidence pair and document checks. Keep the source-lock and admission path closed to medication until fresh transactional reads and competing-invoice handling are proven.

**Tech Stack:** Python, pytest, native Sales Invoice.

**Spec:** [Invoice-based handover](../specs/2026-12-21-invoice-based-handover-design.md)

## Global Constraints

All paths relative to `frappe-apps/clinic_ui`. No public writes, grants, changes to site, permissions, isolation or source-lock policy. No client-supplied account, price or MR references. Preserve service-only and payment behavior. No commits or site access by writers. Use `PYTHONPATH=. python3 -B -m pytest -p no:cacheprovider -q` with named tests; report RED/GREEN commands and exits.

## Review Focus

Same SKU with distinct prescriptions, unit conversion drift, inconsistent totals, stale source, accidental passage into native insert.

## Native verification still required before issue

The 520 THB fixture models a **fully prepared** draft, not the output of the installed Marley mapper. `set_healthcare_services` sets quantity and rate before calculating totals and filling missing values. Neither the public preview nor this fixture proves that native `stock_qty` and `price_list_rate` are populated at that point. Reject missing or zero values for issue; do not copy quantity or rate into those fields. Verify native preparation on a synthetic unsaved document before connecting issue. Reject mapped and distributed discounts even when current totals match.

Separate release gates: prove current source membership, competing invoice exclusion across writers, and rollback on the losing transaction. A successful private review does not meet those gates.

### Task 1: Private paired accounting evidence

**Files:** `clinic_ui/runtime/cashier_estimate.py`, `tests/unit/test_cashier_invoice_review_rows.py`.

- [ ] Test a genuine mixed fixture mapping two medications, exact accounts and UOM, and one consultation with fractional lab. Reject incomplete accounting, invalid quantities, stock conversion and dirty entry; replace only obsolete mixed evidence veto expectations.
- [ ] Run invoice review tests RED.
- [ ] Reuse the mixed review mapping in `_build_issue_pair` and retain the exact validated unsaved document. Preserve `_mapped_issue_pair` savepoint and scope. Populate Task 2 `ReviewedLine.stock_uom` for every mixed row from verified item stock UOM. Require native `stock_qty` to equal reviewed quantity in stock units, no fallback to quantity if missing. Do not relax existing review or service-only behavior.
- [ ] Run focused GREEN after Task 2 interface lands.

### Task 2: Native lifecycle checks

**Files:** `clinic_ui/runtime/cashier_posting_guard.py`, `tests/unit/test_cashier_posting_guard.py`.

- [ ] Test valid mixed evidence against draft, then reject changed references, quantity, UOM, stock quantity, conversion, amounts or accounts. Include duplicate MR, same SKU distinct MR, fractional medication, altered header and inconsistent sum.
- [ ] Run posting guard tests RED.
- [ ] Append `stock_uom: str | None = None` to `ReviewedLine`. For mixed issue only require THB, exact nonblank UOM for every line, unique exact references with one unit consultation, positive safe quantities (whole medication), exact positive cent money products and total, integer zero update_stock. Bind UOM/stock_uom and stock_qty to each reviewed row and enforce native net/base amounts and rates with no free/adjusted rows. Keep existing scope and one-shot rules. Do not authorize an insert or change payment.
- [ ] Run focused posting guard tests GREEN.

### Task 3: Integration boundary

**Files:** `tests/unit/test_cashier_mixed_estimate.py`, `tests/unit/test_cashier_issue_admission.py` and `clinic_ui/runtime/cashier_issue_admission.py`.

- [ ] Prove a published synthetic handoff supplies mapped evidence for 520.00; changed order cannot supply the same evidence.
- [ ] Require mixed admission denial before source locks or native insert even when a caller provides valid evidence. Test no transaction callback or mapper reaches a write.
- [ ] Independent review and backend/deployment regression, commit only verified paths. No production or UAT cutover.
