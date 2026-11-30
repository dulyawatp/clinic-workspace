# Pharmacy Receipt Lot Assignment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Pharmacy find a delivery by item and supplier, then record and edit its lot allocations on the same native ERPNext draft.

**Architecture:** Extend the existing read-only receipt browser first. Build the lot-aware write flow only after verifying native Batch, Bundle, Purchase Receipt and PO-line lifecycle and permissions on the pinned versions. Keep the current non-batched flow and authorization for unsupported receipts.

**Tech Stack:** Frappe v16.54.0, ERPNext v16.52.1, Clinic React/TypeScript, Python unittest, Vitest, Playwright and Impeccable.

**Spec:** `docs/superpowers/specs/2026-11-30-pharmacy-receipt-lot-assignment-design.md`.

## Global Constraints

- All reads and writes are scoped to enrolled ordinary Pharmacy and applicable native permissions, including document and field visibility. No permission grants, no direct stock balance edits, no alternate ordering or stock engine.
- Keep item/supplier-first discovery, **All receipts** default, one normal destination, native PO and PO item links, local Thai/English labels, keyboard and phone/tablet/desktop behavior.
- **Save draft** adds no stock. Posted receipts stay read-only. Correcting an existing lot's expiry is outside receipt editing and applies across warehouses. The warehouse-first Batches & expiry report and its plan stay separate.
- Preserve delivery-key and same-ID recovery safeguards. No UAT deployment, writes, synthetic seeding, or permission changes without separate approval.

## Review Focus

1. An inaccessible item name or supplier affects hit counts and page continuation — Task 1 projection and metadata invariance tests.
2. Two matching deliveries, hidden child fields, or repeated item codes lead staff into the wrong record — Tasks 1–2 exact navigation and search restoration tests.
3. A quantity conversion, changed PO remainder, or lot with mismatched expiry slips into posting — Tasks 3–4 cross-checks against authoritative native data.
4. A stale version or lost response causes duplicate Batch, Bundle or stock records — Task 3 lifecycle, conflicting edits and retry/recovery tests.
5. A posted or unsupported receipt receives an edit affordance or a draft falsely claims stock changed — Tasks 2–5 read-only, unavailable and pending-state tests.

---

### Task 0: Verify the native path and narrow the write contract

**Files:** Read `frappe-apps/clinic_ui/clinic_ui/endpoints/{purchase_receipts,purchase_write}.py`, `core/purchase_contract.py`, and pinned native Purchase Receipt, Batch, Serial and Batch Bundle and controller sources. Save evidence and a signed-off input/output contract as `docs/superpowers/plans/2026-11-30-pharmacy-receipt-lot-native-evidence.md`.

- [ ] Identify draft persistence, replacement of a draft's allocation, PO mapping and submit hooks, the point when Batch/Bundle records are created, and which native permissions ordinary Pharmacy needs to select vs create a Batch. Verify native Batch ID naming, required expiry, shelf-life inputs and where a printed lot reference can be preserved. Report unsupported fields without inventing storage.
- [ ] On an authorized isolated synthetic site only, prove native one-line `6 + 4 = 10` allocation for standalone and PO-linked receipts, save/reopen/edit under the same ID, no draft stock rows, linked ERPNext bundle and ledger evidence after one submit, and denial/no side effects for stale drafts or missing create rights. Include a PO purchase-to-stock unit conversion if supported, otherwise reject that write shape. Record commands, exact versions, results and limits. Unit mocks alone do not clear this gate; do not substitute UAT.
- [ ] Pin exact create/edit/recovery/submit payloads and file paths in the evidence, including how a Batch create is associated with the receipt, what can persist incomplete, and rollback semantics. If native permissions or lifecycle cannot support this for ordinary staff, stop the write lane and continue the independent read slice. Do not solve it by escalating privileges or inventing a parallel draft.

### Task 1: Add permission-safe receipt search by item and supplier

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/purchase_receipt_browse.py`, `frappe-apps/clinic_ui/tests/unit/test_purchase_receipt_browse.py`. Reuse the existing read-only `api/purchase_receipts.py` wrappers.

**Interfaces:** `list_receipts({status,query,offset,supplier?}) → {rows,next_offset}`; omitted supplier preserves existing behavior. `query` matches permitted item name/code in addition to existing ID, supplier and delivery-reference matches. An exact readable ID shortcut applies only if it also satisfies the supplier filter; if not, continue ordinary matching. `supplier`, if provided, is a literal case-insensitive substring of the permitted supplier identity or display name. Add `supplier_name:string|null` to the summary when the same display name used to match is permitted; otherwise keep the existing supplier ID. Extend list rows with `items: [{item_code, item_name, qty, uom}]`; values are nullable when withheld, and summaries include only visible lines (only matching lines for an item match). Extend `receipt_detail({name,query?})` with top-level `items` using the same projection for every visible line and `matches_query:boolean` per line using the same server matcher. Do not require a query for direct links or echo its value in results. Keep `review` and `review_state` semantics unchanged.

- [ ] Write RED tests: `test_item_and_supplier_match_authorized_lines`, `test_hidden_line_does_not_change_search_or_continuation`, and `test_exact_receipt_keeps_all_visible_lines`. Cover a match in a later candidate window, a readable parent with masked item data, denied linked Item, supplier/ID conflict, two identical item names from distinct suppliers and separate lines of the same item with different UOMs. Keep quantities attached to their own receipt line; never sum incompatible units.
- [ ] Run RED: from `frappe-apps/clinic_ui`, `python3 -B -m unittest tests.unit.test_purchase_receipt_browse tests.unit.test_native_purchase_receipts -q`. Expect assertion failures for missing item/filter/projection behavior.
- [ ] Implement additive projection and matching inside the existing authorized, query-independent candidate windows. Apply native receipt/child/linked visibility checks before matching and returning any search data. Do not push item or supplier predicates into SQL unless scope equivalence is proven. Preserve honest continuation when a page contains no matches.
- [ ] Re-run the focused command, inspect exact-lookup and unchanged write/ledger regressions, run `git diff --check`, and commit only this backend slice after independent review.

### Task 2: Make the receipt easy to recognize and reopen

**Files:** `app/src/transport/native/receipt-browse.ts`, `app/src/features/pharmacy/NativeReceiptWorkspace{,.test}.tsx`, `app/src/features/pharmacy/receipt-items.css` if needed, `app/src/i18n/catalog/{en,th}.json`.

- [ ] Write RED tests for item plus supplier search, duplicate-looking deliveries, no-match with continuation, all permitted detail lines visible with a matching item highlighted, and Back restoring search/supplier/status/page/row focus. Assert posted and unsupported receipts stay read-only.
- [ ] Run RED: `pnpm --filter @clinic/app test src/features/pharmacy/NativeReceiptWorkspace.test.tsx`.
- [ ] Extend the existing workspace with the approved item/supplier hierarchy, recognizable date and delivery context, and compact item details. Validate the Task 1 response in the transport; keep search terms out of URLs. Retain exact ID and delivery reference search, empty and unavailable states, Thai/English, and the same list-first workspace. Follow Impeccable for existing Clinic Operate UI.
- [ ] Re-run the focused test and app typecheck, review the rendered read slice, and commit it independently. It must not introduce a lot-write affordance before the native gate.

### Task 3: Native lot-aware write and exact-ID recovery

**Files:** `frappe-apps/clinic_ui/clinic_ui/api/purchase_receipts.py`, `frappe-apps/clinic_ui/clinic_ui/endpoints/purchase_receipts.py`, focused implementation/test files from Task 0, and whitelist test. **Requires Task 0 green.**

- [ ] Add RED tests for `6 + 4 = 10`, `6 + 2` and `6 + 6`, mismatched lot/item/expiry, native permission denial, current PO remainder, stock-unit precision, stale draft edit and lost response preserving one receipt ID. Include both standalone and PO-linked receipts, posted replay, and draft versus posted ledger assertions.
- [ ] Run the focused RED command recorded by Task 0. Implement the verified contract using native controller saves/submits, preserving duplicate delivery checks, native PO line links, a version check on the same draft, exact-ID recovery and no blind replay. No out-of-band Batch insert or Bundle mutation that bypasses native permission checks and transaction rules.
- [ ] Re-run the focused command and isolated synthetic lifecycle acceptance; compare receipt, bundle, Batch and ledger effects. Review and commit before wiring editable React controls.

### Task 4: Put lot entry under the receipt item

**Files:** `app/src/features/pharmacy/NativeReceiptWorkspace.tsx`, existing `NativeReceiptDraft.tsx` entry/recovery seam, new `NativeReceiptLots{,.test}.tsx`, native receipt transport and Thai/English catalogs. **Requires Task 3 green.**

- [ ] Add RED tests for Add lot, Select existing vs Create lot, conditional expiry/manufacture date, unit and remaining quantity, mismatched existing expiry with no overwrite, edit same draft, and pending/unknown posting states. Test a linked PO, a standalone receipt and a non-batched receipt.
- [ ] Run `pnpm --filter @clinic/app test src/features/pharmacy/NativeReceiptLots.test.tsx src/features/pharmacy/NativeReceiptDraft.test.tsx`. Implement the item-level inputs and review using the proven contract; readonly receipt identity and PO context stay visible, one destination is the normal case, and unavailable native support does not masquerade as an empty or successful save.
- [ ] Re-run focused tests and app typecheck; run the scoped Impeccable detector and review. Commit only the scoped UI, translations and tests.

### Task 5: Verify the assembled workflow

**Files:** `app/e2e/native-receipt-lots.spec.ts`; scoped evidence in the plan ledger.

- [ ] Mock native responses and exercise search by item/supplier → exact draft → allocate two lots → edit → review → post once → reopen read-only. Run isolated Chromium on Thai phone and English tablet/desktop: `VITE_CLINIC_NATIVE=1 CLINIC_E2E_NO_BACKEND=1 CLINIC_E2E_APP_PORT=14173 pnpm --filter @clinic/app e2e native-receipt-lots.spec.ts --workers=1`. Inspect focus, inline errors, and no horizontal overflow.
- [ ] Run `pnpm typecheck`, `pnpm --filter @clinic/app build:native`, `pnpm --filter @clinic/app test --maxWorkers=2`, and from `frappe-apps/clinic_ui` run `python3 -B -m unittest discover -s tests/unit -t . -q` on the settled candidate. Record exit codes and independently review native provenance, authorization and duplicate safety.
- [ ] Commit verified changes locally. Ask before deploying to `18093`; distinguish any authorized read-only acceptance from live receipt or Batch writes.
