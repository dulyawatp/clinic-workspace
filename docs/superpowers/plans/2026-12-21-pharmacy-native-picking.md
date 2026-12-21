# Pharmacy native picking Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pharmacy can review, save, reopen and explicitly submit a manual Delivery Pick List for one full prescription.

**Architecture:** Reuse recorded authorization and preparation review. An explicit preview reads a server-built proposal. A separate confirmation writes exactly once and requires independent readback.

**Tech Stack:** Frappe 16, ERPNext 16, Python, TypeScript, React.

**Spec:** [Approved Pick List](../specs/2026-12-21-pharmacy-pick-list-design.md)

## Global Constraints

Two POST methods in `clinic_ui.api.dispensing`. `review_pick` accepts exactly `{request,version,warehouse}`. Warehouse is a selected exact string for unpicked, null for draft/submitted lookup. Returns exactly `{request,version,company,item_code,quantity,stock_uom,warehouse,state,pick,pick_version,review_token}`. First six must equal open order. State `unpicked`: pick and pick_version null; `draft` or `submitted`: both exact nonempty strings. `review_token` 64 lowercase hex for unpicked/draft, null submitted. Quantity positive integer. `confirm_pick` accepts exactly `{request,version,warehouse,action,review_token}` with exact warehouse string and action `create` or `submit`. Returns exactly `{request,version,action,status:"acknowledged"}`. No patient, price, document or arbitrary field input. All errors generic. No retry, cancellation, stock issue, payment, role changes, test restrictions or site calls by implementers.

## Review Focus

- Reauthorize one exact MR, current share, company and native Pick List document/field rights; no name or SKU matching.
- Whole stock quantity only, explicit human one-to-one unit check, no deriving dose from strength. No batch, serial, substitution or short pick.
- Existing, hidden, cancelled, ambiguous, fulfilled or stale evidence must never produce a second draft.
- Acknowledgement is not proof; lost responses must lead to readback only, not another confirmation.
- Clear previews and clinical data when hidden or switched. Never prefetch or persist patient details.

---

### Task 1: Native proposal and transaction

- [ ] Add `frappe-apps/clinic_ui/tests/unit/test_dispensing_pick.py`. Assert no write on stale version, mismatched proposal/action, unavailable stock, denied rights or duplicate pick. Test exact native draft, same-document submit, no commit, stored identity and post-save drift.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_dispensing_pick.py` red then green.
- [ ] Implement `review_pick(gateway, request_name, version, warehouse)` and `confirm_pick(gateway, expected)` in `frappe-apps/clinic_ui/clinic_ui/runtime/dispensing_pick.py`; can minimally refactor `dispensing_preparation.py` to reuse checked pick doc without changing public contract. Use review_preparation, checked current Bin/warehouse with sufficient actual stock for create and submit. Bind token to actor, MR and clinical revision, warehouse, stock, full row and exact document identity/version. Recheck native parent/child access including writable link. Build new manual Delivery without customer or SO, quantity=stock_qty=picked_qty, conversion_factor=1, explicit MR link. Existing draft must be exact and unchanged. Reauthorize before locks, serialize Clinic writers by exact MR then relevant parent/row and Bin locks, re-review on fresh read-only connection under locks (existing cashier_review_transaction.invoice_review_transaction), compare before native insert or submit on original connection. Reject stale hydrated doc, verify saved row. No broad locking scans or claims about independent Desk writers. Caller rolls back errors.

### Task 2: POST boundary

- [ ] Extend `frappe-apps/clinic_ui/tests/unit/test_dispensing_orders_api.py`, `test_whitelist_surface.py` with strict body, response, no-store, CSRF, impersonation, duplicate keys, denial, rollback and no private message leakage.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/{test_dispensing_orders_api,test_whitelist_surface}.py` red then green.
- [ ] Extend `frappe-apps/clinic_ui/clinic_ui/{api,endpoints}/dispensing.py` like review_preparation and confirm_authorization. Lazy import `runtime.dispensing_pick.review_pick(gateway, request_name, version, warehouse)` and `confirm_pick(gateway, expected)` returning None on success. Exact projection, reject null warehouse unless existing, reject mismatch and never echo token from writes.

### Task 3: Pharmacy interaction

- [ ] Extend `app/src/features/pharmacy/NativeAuthorizedOrders.test.tsx`, `app/src/transport/native/authorizedOrders.test.ts` with explicit review/create, fresh check/reopen, explicit submit, submitted read-only, manual review, lost/stale response, clearing and double-click tests. Assert no write before explicit confirmation.
- [ ] Run `cd app && ./node_modules/.bin/vitest run authorizedOrders NativeAuthorizedOrders` red then green.
- [ ] Implement in corresponding source files, optional focused sibling component, and `app/src/i18n/catalog/{th,en}.json`. Use existing request context and strict schemas; no write retry. After review_preparation select a sufficient warehouse explicitly for unpicked, or inspect existing draft/submitted. Render company, exact MR, SKU, quantity and stock UOM, warehouse, existing pick ID. Require unchecked confirmation of one-to-one stock unit and full count before draft; separate physical picked confirmation before submit. Distinguish preparation from payment, reservation and delivery. After write clear proposal; explicit recheck only, no automatic rearm on unknown result. Invalidate stale replies and clear on hide/session/order change. No credentials or clinical data in storage.
- [ ] Parent integrates reviewed files, runs broad suites/build and synthetic browser checks, commits/pushes. Back up before UAT; one Pharmacy draft, fresh readback and one submit, independently verify unchanged stock and accounting. Record tested scope and remaining blockers before user testing.
