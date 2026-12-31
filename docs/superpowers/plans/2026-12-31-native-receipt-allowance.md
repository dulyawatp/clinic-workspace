# Native PO Receipt Allowance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let ERPNext decide over-receipt on open PO lines without weakening duplicate or posting safeguards.

**Architecture:** Keep mapped remainder as display/default and the exact PO child as the source. Remove only duplicate quantity ceilings, not mapping or posted-state validation. Preserve the existing native transaction and signed status contracts.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1, React, Vitest, pytest.

**Spec:** [Approved native allowance design](../specs/2026-12-31-native-receipt-allowance-design.md)

## Global Constraints

Private UAT only. No core changes, new locks, SQL, role grants, global settings changes or hardcoded allowances. Use only synthetic data, backups and single UI actions. No retries on uncertain results.

## Review Focus

- An open line with 5 remaining accepts an attempted 6; a fulfilled line stays closed.
- Changed PO revisions, missing permissions and duplicate deliveries still block.
- A split must equal the requested quantity, not the mapped remainder.
- Native rejection must not leave stock or accounting effects.
- Lost responses require readback; a setting change must not leak into later tests.

### Task 1: Native submission boundary

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/{po_receipts,purchase_receipts}.py`, `frappe-apps/clinic_ui/clinic_ui/runtime/po_receipts.py`, `frappe-apps/clinic_ui/tests/unit/{test_po_receipts,test_native_purchase_receipt_lots}.py`.

**Interface:** Existing preview, draft, named status and submit payloads. `can_submit` permits an attempt, not guaranteed acceptance.

- [ ] Add `test_open_po_overage_reaches_native_submit` and `test_linked_lot_overage_reaches_native_submit`: 5 pending, 6 requested, 2+4 manual split. Exercise native success and denial without implementing a test tolerance calculator.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/{test_po_receipts,test_native_purchase_receipt_lots}.py`; verify failure at the old cap.
- [ ] Remove requested-quantity ceilings in save, edit, status and posting paths. Keep positive quantities, open mapped child, signed review, native authorization, stale and duplicate checks. Verify child progress against actual posted quantity.
- [ ] Repeat focused tests including closed, stale, denied and duplicate cases; require green and independent review before committing.

### Task 2: Pharmacy controls

**Files:** `app/src/features/pharmacy/{NativePoReceiptReview,NativeReceiptDraft}.tsx` and corresponding `.test.tsx`, `app/src/i18n/catalog/{th,en}.json`, `app/src/transport/native/{po-receipts,receipt-lots}.test.ts`.

**Interface:** Keep mapped `qty` separate from entered `qty`; preserve existing native DTOs and errors.

- [ ] Add tests for 6 against 5, invalid 0, mismatched split, native rejection and uncertain readback without replay.
- [ ] Run `pnpm --filter @clinic/app test src/features/pharmacy/{NativePoReceiptReview,NativeReceiptDraft}.test.tsx src/transport/native/{po-receipts,receipt-lots}.test.ts`; verify old-cap failures.
- [ ] Remove remaining-based maxima and misleading range text in both flows. Show ordinary remainder and explain native validation at posting in TH/EN.
- [ ] Repeat focused tests and `pnpm --filter @clinic/app typecheck`; review and commit.

### Task 3: UAT verification

**Evidence:** `docs/assessments/2026-12-31-po-batch-receiving-uat.md`.

- [ ] Review the combined diff and run app tests, Clinic pytest, Photos pytest and native build on the selected release. Verify recovery and backup before same-site manual deployment.
- [ ] Verify zero allowance and no override on the test account. For each path use fresh orders; confirm rejection of 6 against 5 at zero. Record draft state and zero posting effects.
- [ ] Back up and set the isolated synthetic Item to 20% through an authorized native configuration path. Verify the stored value and unchanged global settings. Test 6 and 7 on separate 5-unit lines via UI.
- [ ] Check receipt and PO progress, Batch, bundle, Bin, SLE and GL, and no invoice/payment or duplicate. Verify rejected writes independently; reconcile unknown results before further business actions.
- [ ] Restore the original Item setting and verify it even if testing stops. Record limits, independently review, commit and push evidence only.
