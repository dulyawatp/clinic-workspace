# Mixed visit estimate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Verify a complete Doctor handoff and calculate a private native catalogue estimate for a visit with billable medicines.

**Architecture:** Reuse the Doctor revision function and existing visit checks. Add a private estimate-only resolver; never let it admit an invoice to preview or posting. All rows must be priceable or the entire estimate is unavailable.

**Tech Stack:** Frappe, ERPNext, Marley, Python, pytest.

**Spec:** [Invoice-based handover](../specs/2026-12-21-invoice-based-handover-design.md)

## Global Constraints

All paths below are under `frappe-apps/clinic_ui`. No new permissions, endpoint, browser changes, site access, credential handling, commits or subdelegation by writers. Internal code receives a validated company-scoped CAS_SHARED authorized_reprojection handoff, never browser row inputs. No direct Cashier document reads of clinical records, no impersonation, no Pick/Bin/SO dependency, no writes. Keep the public mixed estimate and preview unavailable during this private verification milestone. No-charge handling remains unproven: never drop those rows, treat them as paid or supply a partial price. Parent owns integration, full suite, review and commit.

## Review Focus

Changed Customer, stale or foreign order, same SKU on separate prescriptions, non-unit quantities, native recalculation changing rows or amounts.

### Task 1: Fresh mixed estimate sources

**Files:** `clinic_ui/runtime/cashier_estimate_sources.py`, `clinic_ui/runtime/medication_billing_rows.py`, optional `clinic_ui/runtime/cashier_medication_sources.py`, `tests/unit/test_cashier_estimate_sources.py`, `tests/unit/test_medication_billing_rows.py`.

**Interface:** `resolve_estimate_sources(gateway, handoff)` returns the same internal four-tuple as `resolve_sources` or None. Legacy `resolve_sources` remains medication-free for mapping and posting.

- [ ] Add a positive mixed fixture built through `with_medication_sources`, two MRs with one SKU and fractional lab; assert changed Customer, request/medication revision, billable flag, item label/UOM, foreign or extra child/order, stale billing status, competing invoice via MR each return None. Assert legacy resolver refuses mixed.
- [ ] Run `python3 -m pytest -q tests/unit/test_cashier_estimate_sources.py` with local PYTHONPATH; capture RED.
- [ ] Share the existing Doctor mixed digest calculation verbatim. Bind all exact encounter children and all orders via narrow parameterized billing projections, bounded by expected counts plus one. No clinical content or general reads. Check submitted active Pending, patient/company/practitioner/encounter linkage, zero invoiced and repeats, total quantity, exact Medication Linked Item and current Item label/UOM/flags. Match canonical revisions and event including current Customer; reject unknown/no-charge medication. Reuse legacy service checks, permitting exact positive finite safe lab quantities only for mixed estimates. Detect any competing SI reference including exact MR, not SKU.
- [ ] Run both focused files GREEN, verify existing fingerprints and service-only behavior unchanged.

### Task 2: Native pricing, not posting

**Files:** `clinic_ui/runtime/cashier_estimate.py`, `tests/unit/test_cashier_estimate.py`, `tests/unit/test_cashier_invoice_review_rows.py` if needed.

**Interface:** `estimate_rows(gateway, handoff)` retains ordered tuple of positive THB pairs and total, or None. Use local import of `resolve_estimate_sources` only for estimates containing medication. Preview and posting keep legacy `_sources` and reject any medication before pricing even if that seam is patched.

- [ ] Test two same-SKU prescriptions with quantities 2 and 1, fractional lab, exact rate and amount, distinct Medication Request references, invalid UOM or fractional stock quantity, unsupported lab UOM, no-charge, native item reorder/amount/total mismatch and no implicit writes. Use isolated source seam for focused pricing tests.
- [ ] Run `python3 -m pytest -q tests/unit/test_cashier_estimate.py tests/unit/test_cashier_invoice_review_rows.py` with local PYTHONPATH; capture RED.
- [ ] Preserve native lookup and native tax/total calculation. Only medicines may be stock, require exact stock UOM, integer quantity and unit conversion. Lab fractions require native UOM permitting fractions. Verify positive exact cents, line amount equals rate times quantity and total equals all amounts using Decimal only for validation. Reject silently rounded data. Do not mutate the draft evidence used by mapping/issue. Keep the savepoint and no-write checks.
- [ ] Run focused tests GREEN, report exact commands/exits and changed paths.

### Task 3: Integration and verification

**Files:** `tests/unit/test_cashier_mixed_estimate.py`.

- [ ] Use the same Doctor fixture and real source resolver through `estimate_rows`; verify a fresh full result then reject a changed source before calculation. Confirm mapping rejects the same handoff.
- [ ] Run focused tests then backend and deployment suite; check implementation and review diffs against `ea300a0`. Commit reviewed paths only.
