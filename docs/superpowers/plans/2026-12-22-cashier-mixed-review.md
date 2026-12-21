# Cashier mixed estimate review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show the complete native catalogue estimate on explicit request for a billable shared visit with medication.

**Architecture:** Use the existing estimate POST and the private resolver from 6e5fda1. Keep preview, posting and payment separate. The browser matches the ordered snapshot and displays server amounts without calculating.

**Tech Stack:** Frappe, pytest, TypeScript, React, Vitest.

**Spec:** [Invoice-based handover](../specs/2026-12-21-invoice-based-handover-design.md)

## Global Constraints

No rights changes, new RPC, site access, commits or delegation by writers. Preserve service-only behavior. Mixed eligibility requires complete display and quantity, exactly one consultation (native unknown/null, quantity 1, verified against practitioner charge), and snapshot/Pending labs and medications with medication UOM. No-charge medication and unknown lab rows stay visible without any mixed estimate or partial total. Unknown medication state invalidates the snapshot. Never allow mixed preview. Do not transmit private identifiers. Parent runs broad tests and commits after independent review.

## Review Focus

No-charge rows; reordered duplicate medications; stale appointment responses; fractional lab quantity; private fields in response.

### Task 1: Endpoint

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/cashier_billing_handoff.py`, `frappe-apps/clinic_ui/tests/unit/test_cashier_{billing_handoff_endpoints,mixed_estimate}.py`.

- [ ] Test `estimate(gateway, body, csrf_token)` through real publication and private resolver with substituted native boundaries: 500.00 + 2 × 10.00 returns 520.00, exact public rows including stock_uom, changed MR unavailable, preview unavailable. Cover incomplete and no-charge before pricing.
- [ ] Run `PYTHONPATH=. python3 -m pytest -q tests/unit/test_cashier_{billing_handoff_endpoints,mixed_estimate}.py` from the app package and capture failure.
- [ ] Lift the mixed block only for complete estimate. Reuse runtime validation and existing projection, no mapping or identifiers.
- [ ] Repeat focused tests and verify pass.

### Task 2: Transport

**Files:** `app/src/transport/native/private-billing-handoff.ts`, `app/src/transport/native/private-billing-{estimate,preview}.test.ts`.

- [ ] Test `canReviewPrivateBillingEstimate(snapshot: PrivateBillingSnapshot): boolean` and `reviewPrivateBillingEstimate` for two medications, fractional lab, changed order, UOM, private fields, incomplete/no-charge and preview denial.
- [ ] Run `npm test -- src/transport/native/private-billing-estimate.test.ts src/transport/native/private-billing-preview.test.ts` from app and capture failure.
- [ ] Export the predicate (true for legacy); use strict mixed estimate schema and compare every ordered field, including UOM. Preserve legacy and preview schemas. Send appointment_number only.
- [ ] Repeat focused tests and verify pass.

### Task 3: Cashier display

**Files:** `app/src/features/finance/CashierPrivateBillingHandoff.tsx`, `app/src/features/finance/PrivateBillingHandoff.test.tsx`.

- [ ] Test explicit estimate with complete billable mixed rows, server prices, fractional lab and duplicate medication display, no preview, no-charge stays unpriced, late A response never binds to B.
- [ ] Run `npm test -- src/features/finance/PrivateBillingHandoff.test.tsx` from app and capture failure.
- [ ] Use Task 2 predicate for estimate only. Preserve abort and stale response protection, TH/EN labels and existing layout. Explain estimate is not an invoice or balance due.
- [ ] Repeat focused tests after transport settles; parent verifies integration, typecheck, build, suites and commits reviewed files.
