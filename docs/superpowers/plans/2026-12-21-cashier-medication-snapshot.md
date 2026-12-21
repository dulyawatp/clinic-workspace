# Cashier medication snapshot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Carry complete prepared medication rows through the private shared billing snapshot and render them truthfully without charging a partial visit.

**Architecture:** Preserve legacy canonical JSON and fingerprints. Add a medication-only shape to validated snapshots, never to the current priced response. Build from server evidence only; do not enable live publication before the separate actor handoff is authorized.

**Tech Stack:** Python, Frappe, TypeScript, React.

**Spec:** docs/superpowers/specs/2026-12-21-payment-first-dispensing-design.md

## Global Constraints

No permission changes, site calls, new endpoints, public medication publication, migrations, commits or subdelegation by implementers. Parent integrates. Exact read and queue medication row: `kind: "medication"`, `service_display` valid existing catalogue label, `quantity` integer 1..9007199254740991, `billing_status_at_snapshot: "Pending"`, `state: "snapshot" | "no_charge"`, `stock_uom` same safe short label rules. No IDs, instructions, stock details or patient fields on wire. No charge means explicitly nonbillable, not an unknown price. Preserve all service-only behavior and shapes. Incomplete medication evidence is unavailable, never publish an unknown medication. No total, pricing or preview for medication-containing snapshots in this increment.

## Review Focus

Legacy canonical stability; mixed snapshots with duplicate SKU but different references; accidental disclosure; mixed free and charged quantities; stale totals on visit switch.

For mixed snapshots only, Lab quantities may be positive finite numbers up to 9007199254740991, including fractions. Consultation quantity remains one. Preserve unknown null quantities for service rows. Do not widen legacy read or priced contracts.

### Task 1: Shared billing contract

**Files:** under `frappe-apps/clinic_ui/`, `clinic_ui/core/cashier_billing_handoff.py`, `clinic_ui/runtime/cashier_billing_handoff_store.py`, `clinic_ui/endpoints/cashier_billing_handoff.py`, `tests/unit/test_cashier_billing_handoff{,_store,_endpoints}.py`.

**Interfaces:** Existing `produce_handoff`, `validate_handoff`, `_canonical_payload`, `_decode_handoff`, `_shared_projection`. Add trailing optional `stock_uom=None` to BillingHandoffRow. Input medication source row uses existing source fields + stock_uom, state present/no_charge, billing_status Pending. Medication allowed only CAS_SHARED authorized_reprojection, with exactly one consultation. Validate on construction and persisted read. Bind unit into fingerprint and durable JSON for medication only. Never alter old row wire/storage shapes. Refuse pricing for mixed snapshots before native pricing.

- [ ] Test `assert _decode_handoff(_canonical_payload(mixed)) == mixed`, legacy byte/fingerprint compatibility, malformed and tampered units/flags, duplicate MR, shared-only, API projection and no partial prices.
- [ ] Run `PYTHONPATH=. python3 -m pytest -q tests/unit/test_cashier_billing_handoff*.py` for RED.
- [ ] Implement contract above; repeat focused tests for GREEN. Parent reviews and commits.

### Task 2: Cashier reader and display

**Files:** `app/src/transport/native/private-billing-handoff.ts`, `app/src/features/finance/CashierPrivateBillingHandoff.tsx`, `app/src/features/finance/PrivateBillingHandoff.test.tsx` and focused transport tests under `app/src/transport/native/private-billing-*.test.ts` if needed.

**Interfaces:** Extend read and queue only per Global Constraints. Require exactly one consultation when medication present. Strictly reject malformed or extra fields. Show Medication / ยา, quantity with stock unit, No charge / ไม่คิดเงิน distinguished from Pending. No price actions, old totals or financial claims for these visits; explain estimate/preview unavailable in TH/EN. No client arithmetic/filtering. Keep existing service-only actions and priced schemas.

- [ ] Test `expect(screen.getByText("ไม่คิดเงิน")).toBeVisible()` and English, multi-unit rows, malformed read and queue, stale totals on switch, no pricing requests.
- [ ] Run `./node_modules/.bin/vitest run PrivateBillingHandoff private-billing` in app for RED.
- [ ] Implement with existing UI conventions and impeccable; repeat for GREEN. Parent verifies types/build and commits.

### Task 3: Bind the reconciled evidence

**Files:** `frappe-apps/clinic_ui/clinic_ui/runtime/medication_billing_rows.py` and `frappe-apps/clinic_ui/tests/unit/test_medication_billing_readiness.py`.

**Interfaces:** `with_medication_sources(source, reviewed, prepared, catalogue_entries)` returns a new shared reprojection source with entries from authorized server catalogue and rows from `medication_billing_rows`. Empty medication set returns unchanged source. Digest binds previous source revision and full joined evidence including MR, medication and pick revisions, warehouse and child. Do not accept browser input or persist.

- [ ] Test `assert mixed["source_revision"] != source["source_revision"]`, changed pick and Medication versions, changed catalogue label, complete mixed roundtrip, absent catalogue and no mutation. Catalogue entries bind content, not a separate Item version.
- [ ] Run `PYTHONPATH=. python3 -m pytest -q tests/unit/test_medication_billing_readiness.py` for RED.
- [ ] Implement, repeat focused tests, independent review and run full backend/frontend checks before commit.
