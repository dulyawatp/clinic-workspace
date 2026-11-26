# Doctor-Issued Invoice Discount Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Preserve Doctor-issued discounts and make Cashier discount review read-only.

**Architecture:** Reuse linked-visit issuance and native posted-invoice readback. Keep authorization and validation in the backend, and collect payment against the existing invoice rather than rebuilding it.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Python unittest, React/Vitest, Playwright MCP.

**Spec:** [Doctor-issued invoice discount](../specs/2026-11-26-doctor-issued-invoice-discount-design.md)

## Global Constraints

- Keep native Sales Invoice permissions, CSRF, linked-service validation, and uncertain-write handling. Do not widen Doctor or Cashier permissions.
- No alternate billing handoff, duplicate invoice, or Clinic-owned tax and rounding math.
- Do not enable the obsolete Cashier discount path. No upstream changes. `18089` remains unsaved preview only; no invoice issuance or payment posting there.

## Review Focus

- Cashier sends a positive discount directly to Clinic preview or submit: refuse before native mutation.
- Doctor lacks native authority or discount policy is unresolved: do not substitute another identity or assume installed readiness.
- Native draft differs from reviewed totals or rounding: retain the draft for reconciliation; do not submit it.
- Posted discount is masked or unreadable: do not infer its value or present it as zero.
- Preview unexpectedly changes stored records: fail UAT and stop without retry.

### Task 1: Enforce the Cashier boundary

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/finance_write.py`, `frappe-apps/clinic_ui/clinic_ui/core/finance_contract.py`, `app/src/features/finance/finance-write.tsx`, and their existing tests `test_endpoints_finance_write.py`, `test_finance_contract.py`, and `finance-write.test.tsx`.

**Interfaces:** Keep `save_invoice_draft(gateway, body, csrf_token=None)` and `submit_invoice(gateway, body, csrf_token=None)`. A positive `discount` is invalid on both cashier invoice methods. Preserve absent/zero compatibility and the existing safe refusal envelope.

- [ ] Add regressions: in a fake site with the old flag and mock discount support on, both endpoints return validation for `discount: 10`, with no native create or commit; absent/zero still succeeds on existing valid fixtures. Assert the Cashier form never renders a discount editor or sends a positive `discount`, including when a stale preview response advertises it.
- [ ] Run the focused Python and UI tests below; confirm the new regressions fail on the old behavior.
- [ ] Refuse positive Cashier discounts server-side and remove the editor and its request state. Preserve ordinary invoice and payment paths, and retain read-only posted discount rendering. Do not repurpose the old flag in this task.
- [ ] Run from `frappe-apps/clinic_ui`: `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_endpoints_finance_write tests.unit.test_finance_contract -q`. Run from root: `pnpm --filter @clinic/app test src/features/finance/finance-write.test.tsx`. Expect exit 0 for each. Commit locally after focused review.

### Task 2: Verify and reuse the Doctor and posted-invoice paths

**Files:** `app/src/features/clinical/{DoctorInvoicePanel,LinkedVisitInvoice}.tsx`, `app/src/transport/native/{native-invoice-actions,native-invoice,posted-invoice}.ts`, `frappe-apps/clinic_ui/clinic_ui/api/native_invoice.py`, and `frappe-apps/clinic_ui/clinic_ui/runtime/frappe_gateway.py` (`preview_native_invoice`). Use corresponding existing test files; change production files only where evidence shows a gap.

**Interfaces:** `createNativeInvoiceActions(draft, readDocument)` keeps its existing `reviewInvoice`, `submitInvoice`, and `checkInvoiceStatus` actions. `getNativePostedInvoiceDetail(invoiceId, signal?)` remains a permission-respecting read of that posted Sales Invoice.

- [ ] Trace which native permissions cover preview, draft insert, submit and posted read, including the generic `frappe.client.insert` and `frappe.client.submit` used by the Doctor transport. Record where the existing discount setting applies and what it does not protect. Do not claim Clinic UI restrictions govern Desk or generic Frappe methods. If an installed role can change a posted discount under existing authority, report that boundary; do not add a global hook or change role grants without approval.
- [ ] Add missing regression assertions: with fixed discount 10 on 100, the Doctor sends the same native discount to preview and insert, uses the saved draft for explicit submit, and shows the controller's 90 result. Keep the existing percentage option and its native calculation. A native denial does not trigger fallback, and a changed saved total or rounded amount yields a draft outcome with no submit. A permitted Cashier posted read of that invoice shows discount 10 without editing, while a masked discount is unavailable rather than synthesized as zero.
- [ ] Run `pnpm --filter @clinic/app test src/features/clinical/DoctorInvoicePanel.test.tsx src/features/clinical/LinkedVisitInvoice.test.tsx src/transport/native/native-invoice-actions.test.ts src/transport/native/posted-invoice.test.ts` and from `frappe-apps/clinic_ui` run `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_native_invoice_preview -q`. Confirm any missing behavior has a failing regression before editing; retain green coverage for already-existing behavior.
- [ ] Fix confirmed gaps only. Reconcile both tasks and obtain independent review of authorization, pricing, readback and no retry after uncertainty. Run Python unit discovery, app and proxy suites, typecheck, native build, comparative lint for changed frontend files, and `git diff --check`. Commit verified source locally without `.gitignore`; do not push.

### Task 3: Separately approved `18089` preview-only UAT

**Files:** Private evidence; sanitized result in `docs/assessments/2026-11-25-seven-role-native-uat-matrix.md`.

- [ ] Read `deploy/local-sit/README.md`. Verify exact synthetic destination, candidate and app-only rollback, Doctor native authority, eligible linked service and readable finance masters. Separate any required rollout or setup for explicit approval. Do not enable a Cashier discount flag.
- [ ] Record independent fingerprints for Sales Invoice, Payment Entry, GL Entry, Payment Ledger Entry, Stock Ledger Entry, Email Queue, and the five preserved appointments and linked patients. Run one qualifying Doctor unsaved discount preview through guarded Playwright MCP; compare ERPNext totals and verify no invoice insert, invoice submit, or payment request.
- [ ] Compare the after-state independently. Cashier review of a discounted posted record is read-only and only possible if an already-authorized synthetic record exists; otherwise record it as pending, not as passed. No posting and no site write outside the separately approved scope.
