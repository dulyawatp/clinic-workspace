# Manual lot picking and recovery implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pharmacy can prepare a whole prescription from a selected lot and release an undelivered pick.

**Architecture:** Extend existing Clinic pick evidence; keep native Pick List and invoice-based Delivery Note lifecycles. Separate eligibility for a new allocation from authority to undo an old one.

**Tech Stack:** Frappe/ERPNext 16, Marley Health, Python/pytest, React, Zod, Vitest.

**Spec:** `docs/superpowers/specs/2026-12-24-manual-lot-picking-design.md`

## Global Constraints

No new SQL, locks, privileges, Sales Order, reservation entries, automatic substitution or replay.
Use existing private UAT only. Preserve both original race drafts. Verify backup before authorized writes.
Backend paths below are relative to `frappe-apps/clinic_ui/clinic_ui`; tests under `../tests/unit`.

## Review Focus

- Two draft picks of 2 against 2 must not create availability by excluding the selected row.
- Overlapping native reservations must not be subtracted twice.
- An expired lot can be released but not reallocated.
- A cancelled historical row must not block a new pick or obscure another active pick.
- Concurrent delivery and cancellation must not both succeed.

### 1. Read-only evidence

- [ ] In `test_dispensing_stock.py` cover `test_lot_demand` (same lot 2+2=4, other lot independent), partial delivery, hidden picks, pagination, exclusion once, direct plus bundle counted once, unknown reservation overlap unavailable. In `test_dispensing_preparation.py` cover permissions, expiry and unchanged plain stock.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_dispensing_{stock,preparation}.py` expecting missing lot behavior.
- [ ] Extend `runtime/dispensing_stock.py` with `outstanding_quantities(db, order, excluded, *, tracked=False)` returning Bin demand and per-lot demand in one scan. Preserve `outstanding_quantity` for untracked callers. In `runtime/dispensing_preparation.py` authorize warehouse/item/batch and obtain native `get_batch_qty(batch_no, warehouse, item_code)` with default reservation behavior. Never expose competing identities.
- [ ] Repeat focused tests, then review aggregate and negative cases before wiring writes.

### 2. Recovery and allocation

- [ ] In `test_dispensing_pick.py` and `test_dispensing_orders_api.py` write failing tests for one native Delete on draft, one Cancel on submitted, independently denied permissions, stale child/revision, linked delivery, expired lot, cancelled history, re-pick and uncertain results. Test same-lot group refusal before insert and exclusion of own draft once.
- [ ] Use the same active-pick lookup in `runtime/dispensing_preparation.py` and `runtime/dispensing_handover.py:_pick`. Replace the raw presence probe with native ORM evidence. Ignore verified cancelled history without hiding duplicate active rows or relying on the actor's visible list alone.
- [ ] In `runtime/dispensing_pick.py` bind review to current authorized request, pick, child, lot and action. Recheck under existing transaction boundaries; delete or cancel by native document methods, then verify persisted state. No quantity edit or stock write on release.
- [ ] Extend `api/dispensing.py` and `endpoints/dispensing.py` using existing authenticated review/confirm conventions. Include chosen lot in pick review and grouped demand. Verify exact native allocation on readback after Save and Submit.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_dispensing_{pick,orders_api,preparation}.py` before and after implementation; require red then green.

### 3. Delivery and UI

- [ ] Test `test_dispensing_{handover,delivery}.py` for lot drift, grouped shortage, stale payment, cancellation conflict, fresh allocation, historical expiry and rollback. Extend `runtime/dispensing_{handover,delivery}.py` to recheck aggregate selected quantities and verify the native outbound bundle by voucher, child, lot and quantity, not by copying its ID.
- [ ] Test `app/src/features/pharmacy/NativeAuthorizedOrders.test.tsx` and `NativePaidHandover.test.tsx` for explicit choice, changed selection, unavailable vs zero, release confirmation, and no replay. Update `app/src/transport/native/{authorizedOrders,dispensing}.ts`, `NativeAuthorizedOrders.tsx`, `NativeAuthorizedOrderBatch.tsx`, `NativePaidHandover.tsx` and `app/src/i18n/catalog/{th,en}.json` together. Never expose competing picks.
- [ ] Run `pnpm --filter @clinic/app test src/features/pharmacy` and `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit -k dispensing` for red/green. Reconcile writers, run root AGENTS.md checks and native build, independently review and commit/push by milestone.
- [ ] UAT: use new synthetic Clinic-linked picks only. Verify two simultaneous last-unit requests yield one save, release vs delivery is exclusive, no stock movement on preparation/release, one decrement on delivery, TH/EN mobile and desktop. Stop on ambiguity; do not activate unverified behavior.
