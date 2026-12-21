# Medication billing readiness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reconcile the entire Doctor-reviewed medication set with Pharmacy preparation before pricing.

**Architecture:** Separate authorized server reads from a private pure join. This increment supplies evidence, not a public endpoint, persisted approval, price or posting authority.

**Tech Stack:** Python, Frappe, ERPNext, Marley, pytest.

**Spec:** docs/superpowers/specs/2026-12-21-payment-first-dispensing-design.md

## Global Constraints

Relative to `frappe-apps/clinic_ui`. No writes, privilege changes, new endpoints, impersonation or client-supplied evidence. Keep the existing public service-only path and fingerprint unchanged. Fail closed with `LinkedEncounterError`; unavailable is not free. Parent owns integration, commits and push; no subagent delegation or site calls.

## Review Focus

Draft instead of submitted; stock depleted since submission; different MR for same SKU; combined quantity exceeds one Bin; explicit false vs missing flag.

### Task 1: Pharmacy stock evidence

**Files:** `clinic_ui/runtime/dispensing_pick.py`, `tests/unit/test_dispensing_pick.py`.

**Interfaces:** `prepared_medication(gateway, request_name, version)` calls existing `_proposal` with warehouse None, requires submitted facts, rechecks `_stock` on signed-in actor and exact warehouse. Return only dict keys `request, version, company, item_code, quantity, stock_uom, warehouse, pick, pick_version, pick_item, bin, actual_qty` (pick_item = facts.row). No reservation or durable guarantee.

- [ ] Test `assert result["pick_item"] == row.name`, exact keys, draft, absent pick, masked or depleted stock, revoked grant.
- [ ] Run `PYTHONPATH=. python3 -m pytest -q tests/unit/test_dispensing_pick.py` and observe RED.
- [ ] Implement read with no mutation, no exceptions leaking details. Repeat command for GREEN.
- [ ] Review, then include in integrated commit.

### Task 2: Complete private medication source rows

**Files:** create `clinic_ui/runtime/medication_billing_rows.py`, `tests/unit/test_medication_billing_rows.py`.

**Interfaces:** `medication_billing_rows(company, reviewed, prepared)` takes exact server tuples from `doctor_medication_billing.reviewed_medications` and task 1 (keys `request, version, company, item_code, quantity, stock_uom, warehouse, pick, pick_version, pick_item, bin, actual_qty`). Return tuple in Doctor order, rows only `source_ref` (=request), `item_ref`, `quantity`, `stock_uom`, `request_version`, `medication_version`, `state` (`present` for true or `no_charge` for false), `pick`, `pick_version`, `pick_item`, `warehouse`. Only for a single site within trusted server code. No persistence or readiness assertion beyond matching evidence.

- [ ] Test `assert medication_billing_rows(company, (), ()) == ()`, reversed same SKU with different MR, duplicate/missing/extra/stale rows, cross-company, quantity/unit/SKU drift, invalid versions, explicit false, missing or non-bool flag, nonfinite or conflicting balances, aggregate overdraw including free lines.
- [ ] Run `PYTHONPATH=. python3 -m pytest -q tests/unit/test_medication_billing_rows.py` and observe RED.
- [ ] Require exact shapes, bounded by core MAX_ROWS; canonical versions per Doctor reader, positive integer quantity, unique MR/pick/child, consistent Bin ↔ item/warehouse and unit/stock, summed quantities within actual_qty. No clinical fields or stock balances returned. Repeat command for GREEN.
- [ ] Independent review, parent integrated proof and commit. Later publication still needs authorized transport between actors, Customer proof and full charge mapping.
