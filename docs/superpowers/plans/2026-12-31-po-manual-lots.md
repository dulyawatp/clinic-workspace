# PO manual lots implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Receive the selected PO line into multiple manual lots without duplicate stock.

**Architecture:** Reuse the exact-child ERPNext mapper, the existing lot receipt API and the native bundle lifecycle. Keep automatic batch receiving separate.

**Tech Stack:** Frappe 16, ERPNext 16, Python, React, TypeScript, Vitest.

**Spec:** `docs/superpowers/specs/2026-12-31-po-manual-lots-design.md`

## Global constraints

Use native actor permissions and configuration. No bypasses, new locks, core changes or automatic retries. Business writes only through Clinic UI on private UAT after a verified backup.

## Review focus

- Two identical SKUs: map only the selected child.
- PO changed or closed after preview: no write.
- Actor loses child or batch access: no disclosure or write.
- Allocation sum differs from reviewed quantity: no posting.
- Lost response: recover by exact identity, never repeat a write.

### Task 1: Native source and lifecycle

- [ ] Test full receipt followed by read-only recovery when the linked PO is now Completed. Reject new writes against closed or exhausted sources, not valid posted readback.
- [ ] Verify native posting boundary and exact PO row progress on submit. Preserve manual bundle checks; do not reuse the automatic posting helper's prohibition on existing bundles.

- [ ] In `frappe-apps/clinic_ui/tests/unit/test_native_purchase_receipt_lots.py` and `test_po_receipts.py` add second-identical-SKU mapping, wrong child, stale/closed PO, reduced remainder, revoked access, invalid allocation, duplicate delivery and native rollback cases.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/{test_native_purchase_receipt_lots,test_po_receipts}.py` and confirm linked cases fail before implementation.
- [ ] In `clinic_ui/endpoints/po_receipts.py` extend `preview` for eligible manual items; expose mapped rate and currency without allowing the automatic save path to handle them. In `clinic_ui/endpoints/purchase_receipts.py` update `_lot_payload`, `_lot_po`, `_lot_insert`, review, edit and submit. Bind `purchase_order`, `purchase_order_item`, `po_modified` as a complete source. Use `runtime/po_receipts.py:map_receipt` for the exact row, not a manually linked bare receipt. Keep the standalone contract unchanged.
- [ ] Re-run both test files, review the native diff and commit the scoped milestone.

### Task 2: Pharmacy UI

- [ ] Add failing transport and UI tests for exact source, allocation mismatch, stale/revoked response and lost-save recovery in `app/src/transport/native/{po-receipts,receipt-lots}.test.ts` and `app/src/features/pharmacy/{NativePoReceiptReview,NativeReceiptWorkspace}.test.tsx`.
- [ ] Run `pnpm --filter @clinic/app test src/transport/native/{po-receipts,receipt-lots}.test.ts src/features/pharmacy/{NativePoReceiptReview,NativeReceiptWorkspace}.test.tsx` and inspect failures.
- [ ] Carry the mapped source through those transport modules. Use `NativePoReceiptReview.tsx` for selection and `NativeReceiptDraft.tsx`, `NativeReceiptLots.tsx`, `NativeReceiptWorkspace.tsx` for editing, posting and recovery. Preserve TH/EN, mobile layout and read-only uncertain states.
- [ ] Repeat tests and `pnpm --filter @clinic/app typecheck`, review and commit.

### Task 3: Private acceptance

- [x] Verify only the approved automatic switch changes.
- [ ] Check the new release diff against the live tree, not branch HEAD alone.
- [ ] Prepare independent UAT backup, recovery and release review. With synthetic Pharmacy, test new PO and batches, preview, draft, edit, reopen and single submit. Compare each stage to the spec. Record failures separately and push verified evidence only.
