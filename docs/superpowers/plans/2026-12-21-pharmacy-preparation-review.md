# Pharmacy preparation review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Pharmacy explicitly inspect native stock and existing preparation for one recorded prescription before writing anything.

**Architecture:** Separate read-only action inside the existing authorized-order detail. Never treat the result as a reservation, unit conversion, or authorization to post.

**Tech Stack:** Frappe 16, ERPNext 16, Python, React and TypeScript.

**Spec:** [Pick List](../specs/2026-12-21-pharmacy-pick-list-design.md)

## Global Constraints

POST `clinic_ui.api.dispensing.review_preparation` with exactly `{request,version}`. Use current Pharmacy actor and `dispensing_orders.review_order`. Return exactly `{request,version,company,item_code,quantity,stock_uom,state,balances}`; first six copied from detail. `state` is `unpicked`, `draft`, `submitted` or `manual_review`. Only unpicked may have balances: array of up to 20 unique `{warehouse,actual_qty}` with positive finite numeric actual_qty. Empty means no visible positive balance, not proof of zero. Show actual stock, never infer available/reserved or dose conversion. No writes, billing signal, role changes or patient fields. No site access by implementers.

## Review Focus

- Hidden, cancelled, malformed or duplicate pick: never present as unpicked.
- Same SKU different prescription: match only exact MR.
- Only inspect actor-readable non-group enabled warehouses in the exact company.
- Never show stale stock on session, order, tab or detail changes.
- No automatic retry or submit, never equate stock unit with dose.

---

### Task 1: Runtime

- [ ] Add `frappe-apps/clinic_ui/tests/unit/test_dispensing_preparation.py` covering all four states, hidden/duplicate picks, mismatched identity, company, native masks, invalid quantities, prior share loss and batch/serial. Assert `result["balances"] == []` for non-unpicked states.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_dispensing_preparation.py` red.
- [ ] Create `frappe-apps/clinic_ui/clinic_ui/runtime/dispensing_preparation.py` with `review_preparation(gateway, request_name, version)` per contract. Require native Pick List Read and child link field access. Scoped DB existence/count for hidden conflicts only, never disclose unchecked rows. Validate exact readable parent and sole locations row, Delivery/manual, reference, full quantities, warehouse and stock unit for existing draft/submitted. Reject ambiguity; stock item only, batch/serial manual review. Bounded actor Bin list, checked documents/fields, fail closed on overflow. No locking scans.
- [ ] Repeat focused pytest green; report command and exits.

### Task 2: Read action

- [ ] Add strict projection, whitelist, denial and no-leak tests in `frappe-apps/clinic_ui/tests/unit/test_dispensing_orders_api.py` and `test_whitelist_surface.py`. Assert `gateway.deny` for extra keys, invalid states, nonfinite balances, duplicate warehouses, or identity mismatch.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/{test_dispensing_orders_api,test_whitelist_surface}.py` red then green.
- [ ] Extend `frappe-apps/clinic_ui/clinic_ui/{api,endpoints}/dispensing.py` as for review_order, lazy import Task 1 function. Strict exact response; no passthrough.

### Task 3: Pharmacy UI

- [ ] Test exact POST, strict parsing, identity mismatch, visible results for each state, stale late responses and privacy clearing in `app/src/transport/native/authorizedOrders.test.ts` and `app/src/features/pharmacy/NativeAuthorizedOrders.test.tsx`. Assert no request before explicit click.
- [ ] Run `cd app && ./node_modules/.bin/vitest run authorizedOrders NativeAuthorizedOrders` red then green.
- [ ] Extend corresponding implementation files and `app/src/i18n/catalog/{th,en}.json`. Show stock unit separately from clinical dosage and state that balances are not reservations. Keep existing order detail usable if inspection fails.
- [ ] Parent reviews all three diffs, runs broad tests, typecheck/build and commits reviewed paths. Native draft, independent readback and explicit submission follow separately after concurrency and unit checks.
