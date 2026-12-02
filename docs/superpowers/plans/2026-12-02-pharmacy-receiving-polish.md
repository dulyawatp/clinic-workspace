# Pharmacy Receiving Polish Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the working receiving forms easier to complete without weakening draft, lot, or posting safeguards.

**Architecture:** Keep the existing React workspace and native request adapters. Make form actions local to the fields they affect, then simplify the saved-draft presentation using the same guarded exact read and posting confirmation.

**Tech Stack:** React, TypeScript, existing Clinic components and CSS, Vitest, Playwright Chromium.

**Spec:** `docs/superpowers/specs/2026-12-02-pharmacy-receiving-polish-design.md`

## Global Constraints

- Preserve Thai/English, touch and keyboard access, one note per native receipt, work already entered on sibling lines, exact lot lookup and authorized Batch creation, and local-only incomplete splits.
- No added prep step, custom storage, backend/API contract changes, new posting profiles, permissions, or UAT deployment in this polish pass.
- Never auto-post or automatically retry a write.
- Keep unrelated changes in this worktree out of the polish diff. Read Impeccable `craft-floor.md` immediately before UI edits and retain the exact critique snapshot `2026-12-01T18-46-20Z__src-features-pharmacy-nativedeliveryworkspace-tsx.md` until all adopted priority issues are verified.

## Review Focus

- Supplier missing from the initial list: choosing a fallback result must populate the existing Supplier field without losing item or header edits.
- Six of ten assigned: allow the next lot, preserve the physical count, and distinguish complete working quantities from saved quantities.
- Confirmed save followed by a failed exact read: show the saved receipt and a retry for the read only. An ambiguous write takes the existing check-only recovery path.
- Stale posting snapshot: stay out of confirmation mode and never submit from the stale review.
- Long Thai labels and lot IDs: keep the active controls and stock effect legible at 390px; preserve keyboard order and labels.

### Task 1: Put form controls beside the work

**Files:** `app/src/features/pharmacy/NativeDeliveryEntry.tsx`, `NativeDeliveryWorkspace.tsx`, `NativeDeliveryItems.tsx`, `NativeReceiptLots.tsx`, `NativeDeliveryLotEditor.tsx` and existing receiving CSS beside them; `app/src/i18n/catalog/{en,th}.json`; colocated tests and `app/e2e/native-delivery-receipts.spec.ts`.

**Interfaces:** Extend `NativeDeliveryEntryProps` with optional `supplierLookup?: ReactNode` and `referenceRecovery?: ReactNode` slots next to existing labeled fields; preserve all delivery and lot wire types. If the item picker stays open for multi-add, provide **Done adding items** and return focus to **Add item** on closing.

- [ ] Add form tests for fallback lookup beside Supplier and closing/refocusing after selection; choose a supplier while preserving the delivery reference and sibling line values. Extend the mixed draft scenario to require a row-linked, specific **4 remaining** blocker at `6/10`, place **Add another lot** beside the remaining count, and prove the received count stays `10` while adding the second lot. Assert complete but not yet saved lot edits still read as unsaved.
- [ ] Run these focused tests and record the failures for the missing form placement, actionable blocker, or unsaved label.
- [ ] Implement contextual placement, shared input styling, item-search close, and a first-blocker focus link beside **Record delivery**. Reorder the lot actions; preserve the existing explicit recount confirmation and Undo. Base unsaved status on whether the working values differ from their snapshot, not on whether the split balances. No new default choices or validation.
- [ ] Run `pnpm --filter @clinic/app exec vitest run src/features/pharmacy/NativeDeliveryItems.test.tsx src/features/pharmacy/NativeDeliveryLotEditor.test.tsx src/features/pharmacy/NativeDeliveryWorkspace.test.tsx`; expect exit 0. The final browser pass exercises moved controls and mobile wrapping.

### Task 2: Verify successful saves and simplify posting review

**Files:** `app/src/features/pharmacy/NativeDeliveryWorkspace.tsx`, `NativeDeliveryEntry.tsx`, `delivery-entry.css`, `app/src/i18n/catalog/{en,th}.json`, `NativeDeliveryWorkspace.test.tsx`, and `app/e2e/native-delivery-receipts.spec.ts`.

**Interfaces:** Use the existing `readDeliveryStatus({ name }, signal?)`, `DeliveryReview`/`DeliverySubmitReview`, guarded write functions and `confirmPost` review mode. `NativeDeliveryEntry` continues receiving `review` and `reviewActions`; no new route or response fields.

- [ ] Test confirmed create and lot edit: one save request, then an automatic exact read by receipt name after guard cleanup. On exact-read failure the receipt is still shown as saved and retry issues a read only. For an uncertain save assert no automatic retry or success announcement, and retain manual recovery. For stale `reviewForPost` assert no confirmation or submit. In a successful fresh review, assert warehouse, units, quantities and lot IDs are visible before an explicit post click; submit fires exactly once after the click.
- [ ] Run those focused regressions and record the missing automatic read and posting summary failures.
- [ ] After confirmed save, keep its validated snapshot visible while the existing exact read runs outside the write's failure handling. Guard the read with current actor/visit and matching receipt identity. Read failure must not change the write's outcome. Preserve the independent fresh read and conflict comparison on entering posting review. Present the stock summary first from the frozen authoritative snapshot, with receipt/cost details secondary. Use **Edit draft lots**, **Review for posting**, and explicit **Post receipt** labels in both locales.
- [ ] Run `pnpm --filter @clinic/app exec vitest run src/features/pharmacy/NativeDeliveryWorkspace.test.tsx`; expect exit 0. Update tests that used the old manual verification click without weakening uncertainty checks.

### Task 3: Verify the complete receiving form

**Files:** `app/e2e/native-delivery-receipts.spec.ts` and temporary evidence outside the source tree. No backend or release writes.

- [ ] Run mocked browser coverage with `cd app && VITE_CLINIC_NATIVE=1 CLINIC_E2E_NO_BACKEND=1 pnpm exec playwright test e2e/native-delivery-receipts.spec.ts --workers=1`; expect exit 0. Capture English desktop and Thai 390px/834px for mixed entry, split and final review; inspect wrapping, focus, primary actions, and stock impact against the saved critique. Use local fixtures only.
- [ ] Run `pnpm --filter @clinic/app typecheck`, `pnpm --filter @clinic/app test`, and `git diff --check`; retain commands, exit status and test counts. Verify only intended receiving files changed relative to this task's starting tree.
- [ ] Run the requested once-per-polish manual `impeccable detect --json --changed` from `app`; interpret results alongside the visual checks and close only the exact snapshot above if every adopted priority issue has cleared. Report browser evidence as mocked, not UAT acceptance.
