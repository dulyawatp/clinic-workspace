# Native Pharmacy Repeat Posting Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let eligible repeat deliveries use the same Review → Post receipt flow as first deliveries.

**Architecture:** Reuse the exact draft snapshot, permissions, locks and native `doc.submit()`. Replace the unpublished FIFO/history proof with a receipt-only token and validate the native submitted document on write response and exact read. Keep the existing client-side duplicate-posting guard.

**Tech Stack:** Python/Frappe/ERPNext, React/TypeScript, unittest, Vitest, mocked Playwright.

**Spec:** [Pharmacy repeat delivery posting](../specs/2026-12-02-pharmacy-repeat-delivery-design.md). This plan supersedes the custom proof plan; the prior candidate remains in Git at `205b10a`.

## Global Constraints

- Preserve the native controller compatibility check, permissions, existing document scope, and attached-bundle edit limits.
- Do not add other document types, manual backdating, storage, settings, roles, or a second posting route.
- Keep posted receipts and **Batches & expiry** read-only.
- Do not start or configure a site, deploy, submit a receipt, post stock, change UAT configuration, or use rollback as a substitute for permission to write.

## Review Focus

- A same-day receipt with prior stock and complete split allocations can receive a token; review never writes.
- Changed receipt, child or bundle facts, denied submit, duplicate delivery identity and replay cannot reach native submit.
- A native validation error or an altered/missing submitted document cannot produce success.
- Exact read-only recovery accepts only an authorized matching submitted receipt; no repeat submit after a lost response.
- Existing first-inward, lot editing, bilingual UI and read-only screens retain their own authority and behavior.

### Task 1: Simplify the native endpoint and remove unused proof code

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/delivery_receipts.py`, `frappe-apps/clinic_ui/clinic_ui/runtime/purchase_receipts.py` and their focused unit tests. Remove `delivery_receipt_history.py`, `delivery_receipt_posting.py`, and tests tied solely to removed proof code after confirming no remaining consumers.

**Interfaces:** Keep `_offer_workflow_submit`, `_submit_delivery_draft`, `_recover_posted_delivery`, and `post_receipt(doc)`. `_submit_version(signing_key, reviewed)` signs the existing posting snapshot’s `version` with a new submit domain label; the existing snapshot already covers session, document and child versions, amounts, scope and bundle contents. Keep the installed-controller boundary as a separate check; do not remove it along with valuation checks.

- [ ] **RED:** Update endpoint tests to assert `can_submit` for a complete draft with prior active stock, no history query outside same-voucher integrity checks, and one native submit on valid token. Assert count zero for changed child/bundle, denied permission, duplicate delivery note, and replay. Assert native exception propagates and a mismatched posted readback raises. Exact authorized historical read returns posted status without reconstructing prior ledger history; mismatched or cancelled records do not.
- [ ] **GREEN:** Use the same snapshot/permission checks in offer and submit, retaining exact locks and post-submit document identity, quantities and per-lot comparisons. Return the established strict posted response only for native `docstatus=1`. Remove old history-only branches, adapters and fixtures rather than leave two posting designs.
- [ ] **Check:** From `frappe-apps/clinic_ui`, run `python3 -m unittest tests.unit.test_native_delivery_receipts -v`. Keep first-inward, authorization, native hook compatibility, and draft-save coverage; replace only assertions that enforce the superseded bookkeeping.

### Task 2: Keep the existing client flow and verify locally

**Files:** `app/src/transport/native/delivery-receipts.ts`, `app/src/features/pharmacy/NativeDeliveryWorkspace.tsx`, their tests, and unpublished related UI/copy only if no longer used. The released receipt status and submit API shapes are unchanged.

- [ ] **RED/GREEN:** Remove the unpublished `posted_verification` special response and its special states. Keep the generic bilingual unavailable notice if it needs no extra workflow state. Keep a mocked repeat case with explicit confirmation, one submit, and a dropped-response exact recheck; a mismatched result leaves the duplicate-posting guard intact and sends no further write. Reuse released focus and read-only behavior rather than add an alternative UI.
- [ ] **Check:** From `app`, run `pnpm run typecheck` and `pnpm exec vitest run src/transport/native/delivery-receipts.test.ts src/features/pharmacy/NativeDeliveryEntry.test.tsx src/features/pharmacy/NativeDeliveryWorkspace.test.tsx`. Run the existing `app/e2e/native-delivery-receipts.spec.ts` with `VITE_CLINIC_NATIVE=1 CLINIC_E2E_NO_BACKEND=1` on a free local port. Record exact commands, statuses, and `git diff --check`.
- [ ] **Final verification:** At the reconciled tree, run the backend unit discovery suite once. Report local behavior only. Installed posting, stock/GL evidence, concurrent writes and durable rollback remain unverified; no deployment.
