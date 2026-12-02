# Pharmacy Receipts List Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let ordinary Pharmacy staff browse, find, and reopen saved ERPNext receipts without first entering a delivery reference.

**Architecture:** Add a native receipt browsing projection, separate from the existing mutation and recovery contracts. Make the enrolled Pharmacy Receive stock route list-first and reuse the existing guarded receipt review for compatible drafts; other permitted records open in read-only detail.

**Tech Stack:** React, React Router, Zod, Clinic i18n and design components, Frappe/ERPNext, unittest, Vitest and Playwright.

**Spec:** `docs/superpowers/specs/2026-11-30-pharmacy-receipts-list-design.md`.

## Global Constraints

- Base the isolated release candidate on `009d9e2`; exclude unrelated uncommitted work.
- Default to **All receipts**, with Drafts and Posted filters, no implicit date cutoff, and the most recent first.
- Preserve native document and field permissions, native posting rules, exact receipt identity, and no-replay recovery. Never broaden what Clinic can post or create another draft when opening one.
- Preserve the separate purchase-order and sample workflows. No new dependencies, migrations, permissions, stock changes, or deployment in local validation.
- Use Impeccable and incumbent Clinic styles; verify Thai and English, keyboard navigation, and phone/tablet/desktop behavior.

## Review Focus

1. Searching a masked field or accessing a guessed inaccessible ID cannot reveal records or values.
2. A permitted multi-line or PO-linked receipt remains viewable with honest warehouse labels but cannot be posted here.
3. A reopened draft with an unresolved save or post marker never gets a new way to post or silently clear the guard.
4. Stale, blocked, and posted records do not expose Post; stale drafts explain the current restriction without altering their dates.
5. A fresh sign-in needs no browser history to find a posted receipt; Back restores list context and focus, and unsupported/deleted detail targets never open the wrong receipt.

### Task 1: Read-only native receipt browsing

**Files:** `frappe-apps/clinic_ui/clinic_ui/{api,endpoints}/purchase_receipts.py`, new `frappe-apps/clinic_ui/clinic_ui/endpoints/purchase_receipt_browse.py`, new `frappe-apps/clinic_ui/tests/unit/test_purchase_receipt_browse.py`, `frappe-apps/clinic_ui/tests/unit/test_whitelist_surface.py`.

**Interfaces:** Public read-only POST `clinic_ui.api.purchase_receipts.list_receipts({status, query, offset})` and `receipt_detail({name})`, normal Frappe `message` envelope and enrolled PHA/CSRF checks. `status` is `"all" | "draft" | "posted"`; `offset` is a nonnegative zero-based multiple of 25; `query` is trimmed, literal, ≤140 characters. List returns `{rows: Summary[], next_offset: number | null}`, ordered by `modified desc, name desc`. `Summary = {name, docstatus: 0|1, supplier: string|null, supplier_delivery_note: string|null, posting_date: string|null, currency: string|null, grand_total: number|null, warehouse: {kind: "single", name:string}|{kind:"multiple"}|null}`. Detail returns `{summary: Summary, review: Receipt|null, review_state: "available"|"unsupported"|"stale"|"unavailable"}`; `Receipt` is the existing `receipt-draft.ts` type. Only supported and permission-checked drafts can carry `review.can_submit: true`; posted status from native ERPNext is not a stock-ledger verification unless the existing review verifies it.

- [ ] Add `test_list_search_scope_fields_and_page`: assert all/draft/posted results, exact ID and supplier/reference partial search, literal wildcard handling, stable tie order, no date cutoff, bounded 25-candidate pages with nullable next offset, and no matches driven by masked fields. Assert the list omits unreadable rows and protected child warehouse values. An underfilled or empty candidate page may continue; do not treat it as a terminal no-match while a continuation exists.
- [ ] Add `test_detail_permission_and_disposition`: guessed unauthorized ID is denied; exact accessible ID returns only permitted data; permitted multi-line/PO records show read-only summary and honest multiple-warehouse status; stale or unverified records do not present active posting; posted summary never confers post authority. Assert no native insert, submit, or commit.
- [ ] Run from `frappe-apps/clinic_ui`: `python3 -B -m unittest tests.unit.test_purchase_receipt_browse tests.unit.test_whitelist_surface -q`. Confirm RED on missing methods/behavior.
- [ ] Implement those interfaces. Use permission-filtered native reads before projection; use scoped native per-document and field checks for child-derived display. A readable exact ID takes precedence. For supplier/reference searches, select bounded candidate windows independently of query text, then match only document-authorized projected values; a hidden field must not affect rows or continuation. Reuse the supported review rules; degrade explicitly to permitted read-only detail without treating a ledger, permission, or unexpected failure as a verified posting. Do not call native write helpers from either endpoint. Add the two new POST methods to the whitelist test.
- [ ] Rerun the focused command plus `tests.unit.test_native_purchase_receipts`; require zero failures and `git diff --check`. Commit backend scope locally after review.

### Task 2: List-first flow and clearer review

**Files:** New `app/src/{transport/native/receipt-browse.ts,features/pharmacy/NativeReceiptWorkspace.tsx,features/pharmacy/NativeReceiptWorkspace.test.tsx}`; modify `app/src/features/pharmacy/{PharmacyReceivePage,NativeReceiptItems,NativeReceiptDraft}.tsx`, `receipt-items.css`, and `app/src/i18n/catalog/{en,th}.json`.

**Interfaces:** `readReceipts(input: {status: ReceiptFilter; query: string; offset: number}, signal: AbortSignal): Promise<ReceiptPage>` and `readReceiptDetail(name: string, signal: AbortSignal): Promise<ReceiptDetail>` validate Task 1's `message` envelope with Zod and reject a mismatched ID. `NativeReceiptWorkspace()` owns the enrolled route. Use `?view=new` for item entry and `?receipt=<name>` for exact detail, honoring the separate PO entry path. Keep search text out of the URL; preserve list state and row focus on in-app or browser Back, and independently load an authorized detail on refresh.

- [ ] Add `opens_all_and_refines`: assert All selected initially, Drafts/Posted and New receipt are separate, submitted search uses ID/supplier/reference query, filters reset the page, and loading, unavailable, empty, and no-match are distinct. An empty page with a continuation retains Next and is not shown as a terminal no-match.
- [ ] Add `opens_and_returns_without_writing`: view `MAT-PRE-2026-00001` as posted/read-only by ID; reopen an eligible draft; Back restores status, search, page and row focus; direct load and invalid detail do not substitute another receipt; opening/listing never calls write RPCs.
- [ ] Add `resumed_review_preserves_guards`: verify accessible quantity/warehouse/unit cost/total and distinct draft/posted labels. An unresolved per-delivery intent mismatch, outstanding post guard, stale/unsupported state or wrong receipt response never enables Post or loses its recovery path. Confirmed post retains the same ID; refreshed filters don't show it as draft.
- [ ] Run `pnpm --filter @clinic/app test src/features/pharmacy/NativeReceiptWorkspace.test.tsx src/features/pharmacy/NativeReceiptDraft.test.tsx`; confirm new tests RED before implementation.
- [ ] Render list first only for enrolled native Pharmacy. Keep New receipt and exact-reference recovery reachable; separate direct review from the unavailable PO-source presentation. Use the existing guarded review state machine for both new and reopened eligible drafts, including its fingerprint and known-ID status checks. Show item, warehouse, quantity, purchase cost and total first; metadata follows. Do not use raw list data to enable posting.
- [ ] Rerun both focused tests and app typecheck; require zero failures and `git diff --check`. Commit frontend scope locally after review.

### Task 3: Verify the complete workflow

**Files:** Add `app/e2e/native-receipts-list.spec.ts`; adapt existing `app/e2e/native-receipt-{draft,items}.spec.ts` to click New receipt first where needed.

- [ ] In isolated mocked Chromium, test new draft → review → Back → find the same draft → post once → find the same ID under Posted. Start a new browser context and find it directly by ID; navigate with keyboard, exercise filters and detail refresh, verify no horizontal overflow on phone, and distinguish no-write browsing from mocked creation and posting.
- [ ] Run `VITE_CLINIC_NATIVE=1 CLINIC_E2E_NO_BACKEND=1 pnpm --filter @clinic/app e2e native-receipts-list.spec.ts native-receipt-draft.spec.ts native-receipt-items.spec.ts` on distinct loopback ports if needed. Review rendered Thai phone and English tablet/desktop screenshots and run the scoped Impeccable detector; require all targeted cases to pass. Commit any focused E2E changes locally.
- [ ] On the isolated settled candidate run `pnpm typecheck`, `pnpm --filter @clinic/app build:native`, `pnpm --filter @clinic/app test`, and, from `frappe-apps/clinic_ui`, `python3 -B -m unittest discover -s tests/unit -t . -q`. Record commands, exit codes and evidence; report anything unverified.
- [ ] Ask before any deployment. If approved, on `18093` use a fresh ordinary Pharmacy browser session to find `MAT-PRE-2026-00001` by ID, verify its read-only posted view and retained list context, and check that no receipt or stock ledger row changed. Do not save, post, or change permissions in that check.
