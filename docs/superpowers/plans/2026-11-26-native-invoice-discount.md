# Native Invoice Discount Implementation Plan

**Superseded — do not execute this plan.** This plan assumed Cashier entry. See the [Doctor-issued invoice discount design](../specs/2026-11-26-doctor-issued-invoice-discount-design.md) for the revised workflow.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Produce and verify a native discounted Cashier invoice preview.

**Architecture:** Use the existing Sales Invoice transport and a shared server-side prepared document for preview and submit. The pinned ERPNext controller sets totals and rounding; Clinic keeps its native authorization and transaction postconditions.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Python unittest, React/Vitest, Playwright MCP.

**Spec:** [Native Cashier invoice discount](../specs/2026-11-26-native-invoice-discount-design.md)

## Global Constraints

- Keep `clinic_ui_invoice_discount_enabled`, default off, and the existing fixed-amount preview response.
- Use native `apply_discount_on = "Grand Total"` and `discount_amount`. No custom deduction table, dependency upgrade, permission grant, or alternate finance route.
- Review and verify locally before any separately scoped rollout. `18089` UAT is unsaved preview only; no posting.

## Review Focus

- Flag off or native discount field missing/masked: plain preview still works; positive discount cannot dispatch (Task 1).
- Native required configuration missing: refuse before dispatch rather than guessing account or routing (Task 1).
- Rounding or native GL shape differs from the old Clinic assumptions: show only native totals, retain complete reconciliation (Task 1).
- Calculation throws or returned facts disagree: no successful discounted response or commit (Task 1).
- Browser returns a valid preview but triggers an unintended write or changes an existing fixture: treat UAT as failed (Task 2).

### Task 1: Local native invoice parity

**Files:** Use `frappe-apps/clinic_ui/clinic_ui/core/finance_contract.py`, `endpoints/finance_write.py`, and `runtime/frappe_gateway.py` under `frappe-apps/clinic_ui/clinic_ui/`. Extend `frappe-apps/clinic_ui/tests/unit/{test_finance_contract,test_endpoints_finance_write,test_gateway_finance_invoice_lane}.py`; extend `app/src/features/finance/finance-write.test.tsx` for the existing control and readback.

**Interfaces:** Retain `native_finance_invoice_detail(payload, discount_enabled=False)`, `save_invoice_draft(gateway, body, csrf_token=None)`, `submit_invoice(gateway, body, csrf_token=None)` and the existing wire fields. Add `Gateway.native_finance_invoice_preview(prepared)` to return native facts (`net_total`, `discount`, `total_taxes`, `grand_total` and any additional facts the existing posting verifier needs); never insert or submit in that method.

- [ ] Trace pinned Sales Invoice metadata, the tax calculation/controller, and GL posting sources. Record which fields, amounts, and accounts the stock Grand Total discount reads and which facts it writes. Verify the controller calculation used for preview has no posting, queue, or persistence operation; if not, stop and report the blocker before implementing.
- [ ] Write focused failing tests. An ordinary 100 invoice with fixed discount 10 must preview `discount == 10` and `total == 90` when enabled and eligible. Assert the prepared doc uses `Grand Total`, `discount_amount == 10`, and no `deductions`; preview calls neither native create nor commit. Assert the same prepared inputs and expected facts reach the submit verifier. Cover native rounding and an out-of-range discount, a disabled flag, missing/masked metadata and missing required masters, controller exceptions, and a posted-fact mismatch. Assert safe refusal/no dispatch for preflight failures and no commit after mismatched posting facts. In UI, assert the server total is displayed after preview and the control stays hidden when `discount_available` is false.
- [ ] From `frappe-apps/clinic_ui`, run `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_finance_contract tests.unit.test_endpoints_finance_write tests.unit.test_gateway_finance_invoice_lane -q`; from root run `pnpm --filter @clinic/app test src/features/finance/finance-write.test.tsx`. Confirm the new assertions fail for the unimplemented discount path.
- [ ] Replace the active deduction path with the native parent fields and native metadata/authority checks. Calculate on the unsaved Sales Invoice and use the same prepared payload and recalculated expectations before submit. Preserve ordinary undiscounted behavior and compare posted invoice and complete ledger facts against the verified native shape. Do not claim stock behavior from a stub: validate the calculation against the pinned controller in a local isolated no-save check before treating the candidate as deployable.
- [ ] Rerun the focused tests to green. Reconcile the diff, then run Python unit discovery, app and proxy suites, `pnpm typecheck`, `pnpm --filter @clinic/app build:native`, comparative lint for changed frontend files, and `git diff --check`. Review transaction and permission behavior independently. Commit the verified slice locally without `.gitignore`; do not push.

### Task 2: Installed unsaved-preview evidence

**Files:** Private UAT evidence only; update the existing role matrix at `docs/assessments/2026-11-25-seven-role-native-uat-matrix.md` with a sanitized result after verification.

**Consumes:** Task 1 candidate and provenance; the existing synthetic `18089` Cashier, enrolled/native session transport, rollback artifact, and five appointment/patient fingerprints.

- [ ] Read `deploy/local-sit/README.md`. Verify target identity, candidate, app-only rollback, and the Cashier's native permissions and readable finance masters without changing them. If prerequisites are missing, report exactly what is absent before any setup or deployment.
- [ ] Confirm exact app-only rollout plus discount-setting scope. Record the current setting so it can be restored if needed. Capture independent pre-preview footprints for Sales Invoice, Payment Entry, GL Entry, Payment Ledger Entry, Stock Ledger Entry, and Email Queue plus the five appointment/patient fingerprints.
- [ ] In guarded Playwright MCP as the synthetic Cashier, choose one verified item/price, record the undiscounted total, and preview a valid fixed discount. Assert the server returns the reduced native total, and no submit or payment request is sent. Do not post or retry a write.
- [ ] Independently compare after-preview footprints and existing fixture fingerprints. Report the observed totals, whether the setting was left enabled, and limitations. Keep private artifacts out of Git; stop on a discrepancy.
