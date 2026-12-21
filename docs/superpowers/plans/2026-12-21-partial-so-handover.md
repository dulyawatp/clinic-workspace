# Full-visit SO partial handover Implementation Plan

> **Historical:** This Sales Order plan is superseded by the
> [invoice-based handover design](../specs/2026-12-21-invoice-based-handover-design.md).
> Do not execute it as authority for activation.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reconcile individual prescription lines across multiple Delivery Notes on one full visit Sales Order.

**Architecture:** First build a private, read-only reconciliation step over already authorized evidence. Do not use this step as posting authority. Native SO creation, actor permissions, service completion, posting and UI require separate integration passes.

**Tech Stack:** Python, pytest, pinned Frappe/ERPNext/Marley.

**Spec:** `docs/superpowers/specs/2026-12-21-full-visit-sales-order-design.md`

## Global Constraints

Paths relative to `frappe-apps/clinic_ui`. No site writes, new grants, browser evidence, pricing changes or public endpoints. One whole prescription per SO line; distinct lines may have identical SKU. No Patient or SI lookup for Pharmacy. No retries.

## Review Focus

- Duplicate SKU must not mark an unrelated line delivered.
- Prior delivery survives logout and payment.
- Draft, cancelled, returned or conflicting evidence must not reopen a line.
- Free stock counts toward demand; already-consumed supplies do not.
- A missing item must not prevent handover of other ready lines.

### Task 1: Reconcile exact fulfillment lines

**Files:** Create `clinic_ui/runtime/dispensing_so_lines.py` and `tests/unit/test_dispensing_so_lines.py`.

**Interfaces:** `reconcile_lines(order: str, lines: tuple, deliveries: tuple) -> dict[str, str]` keyed by SO item name. Inputs are complete server-side projections for one assigned order, already scoped to company and Customer. Each line carries `order, detail, request, item_code, stock_uom, quantity, delivered_qty`. Each DN row carries matching identity and units plus `delivery, delivery_detail, docstatus, is_return, quantity`. Only physical prescriptions enter this function.

- [ ] Add `test_two_then_one`: for three distinct lines A/B/C with A and C sharing an SKU, assert first read `{"A":"delivered","B":"delivered","C":"open"}` and after fresh read with a second DN assert all three delivered. With no DNs and zero counters assert all open.
- [ ] Run `PYTHONPATH=. python3 -m pytest -q tests/unit/test_dispensing_so_lines.py` and confirm missing implementation.
- [ ] Implement `reconcile_lines`. Require unique exact line and request IDs, positive whole ordered quantities, and exact units. Only one submitted non-return full DN row matching the native counter proves delivery. Mark affected lines `manual_review` for other evidence. Reject ambiguous identity, duplicate source lines or unscoped rows with `LinkedEncounterError`.
- [ ] Add tests for crossed requests, draft, cancellation, return, duplicate row, partial quantity, stale counter and unknown detail. Verify a conflict scoped to A leaves C open. Repeat the command and require PASS.
- [ ] Review and commit only the two files with `feat(pharmacy): reconcile prescription deliveries by order line`.

### Task 2: Select ready lines without changing the bill

**Files:** Extend the same module and tests.

**Interfaces:** `selected_demand(lines: tuple, states: dict[str, str], selection: tuple[tuple[str, str], ...]) -> dict[tuple[str, str], int]`. Selection pairs are SO detail and authorized warehouse. Output keys are item code and warehouse in verified stock units.

- [ ] Add `test_selection_excludes_short_line`: select A and B only; assert demand excludes C. Select two open same-SKU lines of quantities 1 and 2 at W, one free, and assert `{("SKU", "W"): 3}`. No price or payment input.
- [ ] Run the Task 1 command, require RED on missing helper.
- [ ] Implement `selected_demand` for whole open lines only. Reject empty, duplicate, unknown, delivered or review selections, inconsistent same-item units and blank warehouses with `LinkedEncounterError`. Never mutate source rows or decrement stock.
- [ ] Test each rejection, rerun the Task 1 command and require PASS. Independently review both tasks, run backend/deployment tests and check the diff.
- [ ] Commit reviewed changes with `feat(pharmacy): aggregate only selected prescription demand` and push the feature branch.

## Follow-on gates, not covered by these helper tests

Before posting, prove native SO author and named access, exact links, stock reservations, service fulfillment, a billed MR's release history, current locked reads and duplicate prevention. Then verify real staff UI on backed-up UAT 18093: both posting orders and concurrency, 2+1 handovers across sessions, one complete bill, no repeated receipt, stock and ledger deltas per DN. Do not reuse the user's Dec 21 case.
