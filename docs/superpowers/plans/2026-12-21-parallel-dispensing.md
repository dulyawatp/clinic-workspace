# Parallel outpatient billing and dispensing Implementation Plan

> **Historical:** Conflicting steps are superseded by the
> [invoice-based handover design](../specs/2026-12-21-invoice-based-handover-design.md).
> This plan is retained for history, not activation.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish complete Doctor-authorized charges without waiting for Pharmacy; verify standalone native delivery feasibility before any posting.

**Architecture:** Extend the existing company shared Doctor publication. Derive medication rows solely from the checked Doctor reader. Native delivery remains independently authorized.

**Tech Stack:** Frappe, ERPNext, Marley, Python, pytest.

**Spec:** docs/superpowers/specs/2026-12-21-parallel-dispensing-design.md

## Global Constraints

Paths below relative to `frappe-apps/clinic_ui`. No new endpoints, permissions, writes outside existing handoff store, impersonation or privileged reads. Preserve original service-only behavior and partial-visit denial. No price/stock assertions by the browser. No site access, commits or further delegation by writers. Parent verifies and pushes.

## Review Focus

Missing release, extra MR, same SKU distinct requests, changed Customer, zero stock and no pick must not change authorized charge identification.

### Task 1: Independent Doctor medication evidence

**Files:** `clinic_ui/runtime/medication_billing_rows.py`, `tests/unit/test_medication_billing_rows.py`, `tests/unit/test_medication_billing_readiness.py`, `tests/unit/test_cashier_medication_snapshot.py`.

**Interfaces:** Replace obsolete private join with `medication_billing_rows(company, reviewed)` and `with_medication_sources(source, reviewed, catalogue_entries, *, customer)`; customer is checked native Customer name, nonblank for medication, not a Patient ID. Bind customer, exact medication identity, MR, versions, quantity, charge flag, UOM, labels and previous source revision in deterministic digest without exposing private inputs. No prepared argument, Pick or Bin fields. Preserve empty-set legacy source, explicit false, strict bounds, consistency checks, same-item distinct requests. Do not touch Pharmacy code or its own tests.

- [ ] Replace superseded cross-role tests with doctor-only `assert mixed_responses()["read"]["state"] == "ready"` without pharmacy state. Reject extra pick evidence, inconsistent catalogue, duplicates and invalid customer; verify revision changes.
- [ ] Run `PYTHONPATH=. python3 -m pytest -q tests/unit/test_{medication_billing_rows,medication_billing_readiness,cashier_medication_snapshot}.py` with Bash for RED.
- [ ] Implement minimal changes, repeat for GREEN. Parent integrates before commit.

### Task 2: Wire Doctor shared publication

**Files:** `clinic_ui/runtime/doctor_billing_handoff_source.py`, `tests/unit/test_doctor_billing_handoff_source.py`.

**Interfaces:** Only the existing shared publication may handle medications. Preserve fail-closed direct `_submitted_encounter` and private recipient path. Ensure service resolver cannot accidentally return a partial visit for any caller. For nonempty drug table, use `doctor_medication_billing.reviewed_medications(gateway, appointment, encounter)` for full submitted exact set, verify count and no missing records. Read exact Patient under native permission with unmasked active status and customer link, no Customer doc lookup. Use checked Doctor Item catalogue label, enabled stock sales item with exact stock UOM (not dose); validate masked fields. Call `with_medication_sources(source, reviewed, catalogue_entries, customer=customer)` from `runtime/medication_billing_rows.py`; return its new revision. Preserve previous behavior for visits without meds. No Pharmacy, Bin, SI or DN dependencies.

- [ ] Test actual public Doctor reprojector, no Pick List or Bin access, invalid Patient link and unauthorized catalogue denial, absent release and legacy unchanged.
- [ ] Run `PYTHONPATH=. python3 -m pytest -q tests/unit/test_doctor_billing_handoff_source.py` for RED.
- [ ] Implement and repeat for GREEN. Parent validates joined integration.

### Task 3: Native DN assessment

**Files:** Pinned source review only. Parent records findings in spec.

- [ ] Trace standalone DN validation, customer source, billing status, and independent SI reconciliation. No grants or writes.
- [ ] Separate source findings from live evidence and document blockers before enabling posting.
