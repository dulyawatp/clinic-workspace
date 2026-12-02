# Delivery-note receiving implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Pharmacy record one supplier delivery with several items in Clinic, finish required lots, and post one native Purchase Receipt.

**Architecture:** Keep the existing receipt list and single-line RPC contract. Add a separately gated multi-line contract backed by the same native Purchase Receipt and document controller. Keep item setup and shared Batch mutations independent of receipt saving and posting; introduce no Clinic receipt database, shadow posted state, or second stock event.

**Tech Stack:** React, TypeScript, Zod, Vitest, Playwright; Clinic UI Frappe handlers, ERPNext 16.52.1, Python unittest.

**Spec:** `docs/superpowers/specs/2026-11-30-pharmacy-receipt-lot-assignment-design.md` at `9a25c6a`; product context in `app/PRODUCT.md`.

## Global constraints

- “A purchase order is optional, not the starting point.”
- “There is no earlier stock posting and no later posting just for the lot assignments.”
- “Posted receipts stay read-only.”
- Preserve Thai/English labels, keyboard and touch access, receipt search and Back restoration, and existing Sample/Demo labels.
- Native Frappe actor, enrolled Pharmacy workspace, session/epoch, CSRF, and effective permissions remain mandatory. Neither Pharmacy role alone grants workspace enrollment. Existing Batch write opt-in stays off by default. No automatic grants, setting changes, expiry invention, item conversion, PO bypass, or UAT operation.
- Use fictional general-inventory data. Do not provision another disposable site for this work. If isolated testing is needed, reuse the existing disposable site and remove it after recording the evidence and verifying that the source and intentional settings are recoverable independently. Preserve the active worktree’s unrelated edits; use a clean worktree rooted at the approved commit. Start with standalone delivery and stock UOM; PO links, alternate units and warehouse overrides require their own proof before enabling. Fail closed for serial, rejection and quality-inspection flows until supported.

## Rollout checkpoint

- Checkpoint `5aa3fed` implemented **Record delivery** and read-only recovery. The per-site `clinic_ui_delivery_receipt_draft_enabled` setting defaults off; literal JSON `true` exposes the new create form. Do not activate that checkpoint as a draft-only rollout.
- The full-workflow candidate requires both `clinic_ui_delivery_receipt_draft_enabled` and `clinic_ui_delivery_receipt_workflow_enabled` to be literal JSON `true`. Leave both off until reviewing the candidate build and the controlled test delivery on existing UAT. Keep `clinic_ui_receipt_batch_master_write_enabled` off. The initial post capability is limited to independently verifiable first-inward FIFO Item/Warehouse pairs, one warehouse and a single native accounting group; earlier stock activity or an unverified accounting shape does not grant Post.
- Promote the same tested image digest and the reviewed non-secret setting changes to UAT. Record the source commit, tested digest and rollback image/settings before rollout. Do not copy disposable credentials, seed data, or a full `site_config.json` to UAT.
- A disposable or mocked pass is not target-site acceptance. Compare the target's installed build, flags, and native permissions with an ordinary Pharmacy actor first, then smoke-test the intended workflow on that site. Diagnose any mismatch before rebuilding.

## Review focus

- A new, never-allocated tracked row is not an emptied saved split. Persist the former only if native proof passes; reject the latter and preserve the saved allocation.
- Repeated item codes on distinct receipt rows must not share bundles or accept another row's identity. Validate native child IDs under the locked parent and use stable UI keys.
- Rejected or lost responses must not permit duplicate creation or posting. Delivery-key or uncertain-outcome recovery must not enable a retry. A definite no-write conflict requires a fresh, intentional exact review before another write.
- Removal or rollback must not delete a shared Batch, leave an orphan, or move stock. A stale commit must not overwrite a newer split.
- Denied setup, inaccessible expiry, unavailable PO and feature-off cases must leave the rest of the working delivery intact. Never present hidden expiry as absent.

### Task 1: Prove the native draft states before committing to the save model

**Files:** `frappe-apps/clinic_ui/clinic_ui/runtime/purchase_receipts.py` (existing native lifecycle adapter); `docs/superpowers/plans/2026-11-30-pharmacy-receipt-lot-native-evidence.md` (append source vs observed result).

**Produces:** Proof matrix for a mixed-item draft, native child/bundle identity, removal, submit, and expected actor restrictions. Parent owns approval of the proof route; native evidence owner runs the isolated checks. Source inspection is not installed proof.

- [ ] Review pinned `purchase_receipt.py`, stock controller and bundle validation, plus the prior single-line native proof. Record whether each constraint is applied on draft save vs submit.
- [ ] On an explicitly authorized disposable site with pinned apps, create a fictional delivery with one ordinary row and two tracked rows. Use manually identified test batches and disable native auto-creation for the witness Item so auto-allocation cannot mask an unassigned line. Under the ordinary enrolled Pharmacy actor, save and reopen without allocating one tracked row; try persisting a partial split separately. Record the outcome of each, the receipt/child IDs, absence of any placeholder or orphan bundle, and zero SLE/GL and PO-received changes. For an unsupported draft state, retain the working copy in the open editor and explain what is required before save; do not invent a second persisted record.
- [ ] Verify two populated tracked rows (including repeated item code on different rows), a same-ID `6+4 → 7+3` edit, row removal, and rejection/rollback with the previous snapshot intact. Submit a fictional receipt once only after explicit test authorization; reconcile quantities and accounting per native row, and verify duplicate submission does not post again. Keep fixture-actor setup separate from ordinary-actor receipt actions.
- [ ] Record exact commands, statuses, relevant pinned versions and private evidence location. Gate any unproven shape rather than widening support based on source alone.

### Task 2: Add a gated native multi-line receipt contract

**Files:** Create `frappe-apps/clinic_ui/clinic_ui/endpoints/delivery_receipts.py` and `frappe-apps/clinic_ui/tests/unit/test_native_delivery_receipts.py`. Modify `api/purchase_receipts.py` (thin wrappers), `endpoints/purchase_receipts.py` (options capability and narrowly shared authority helpers), `endpoints/purchase_receipt_browse.py` (optional review hint), and `runtime/purchase_receipts.py` (native lifecycle only). Update `tests/unit/test_whitelist_surface.py` for the exact new surface.

**Produces:** `options.can_record_delivery?: bool`, exact detail `delivery_review_available?: bool`, and POST RPCs `save_delivery_draft`, `delivery_status`, `submit_delivery_draft` in `clinic_ui.api.purchase_receipts`. A missing/false capability leaves the existing path unchanged.

**Contract:** Create takes `company`, `supplier`, `supplier_delivery_note`, `warehouse`, and `items`. Edit additionally requires exact `name` and signed `version`. Each item has `line_id` (null for new), `item_code`, `qty`, `rate`, and `lots` (each `batch_no`, `qty`); native UOM, row identity, lot-read projection, posting date, currency and totals are server-owned. Omitted previously saved `line_id`s mean remove those draft lines; the save is a full snapshot. Submit takes only `name` and `version`. Status resolves exact `name`, or the existing scoped delivery key, never both. Writes require visibility of the complete snapshot, not just some rows. The response is a signed header plus all permitted rows, native child IDs, `docstatus`, `can_save`, `can_submit`, and the per-row allocation state; key recovery is explicit-null when absent and read-only when found.

- [ ] Write focused tests that reject forged/repeated child IDs, allocate the same tracked item on separate rows with distinct bundles, and allow an unassigned never-allocated row only in the proven draft shape. Assert `can_submit=false` while incomplete. Reject a previously allocated row submitted with an empty split and assert its saved bundle and row are unchanged.
- [ ] Write tests for stale versions, denied field or linked-document access, safe duplicate-key recovery, and rollback when one line fails after another is prepared. Assert no controller calls on stale or denied requests and no success response on partial readback. Run `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_native_delivery_receipts -q` from `frappe-apps/clinic_ui`; confirm RED.
- [ ] Implement the native transaction against the proven states. Derive row ownership, tracked item policy and stock units from native data. Lock and re-read exact parent/child/bundle snapshots; sign all actionable review facts and bind to actor, action and snapshot. Reuse the existing receipt-family duplicate visibility guard. Compare all persisted rows and bundles before returning success and verify the posted ledger by native row. Keep mutations inside one Frappe request transaction; no privileged saves, independent commits or retry loops. If removing an attached draft bundle cannot be verified safe, keep that removal disabled.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_native_delivery_receipts tests.unit.test_native_purchase_receipts tests.unit.test_native_purchase_receipt_lots tests.unit.test_purchase_receipt_browse tests.unit.test_whitelist_surface -q`; expect exit 0 and unchanged legacy scenarios. Review the exact diff and commit only this lane.

### Task 3: Build the list-first React delivery editor

**Files:** Create `app/src/transport/native/delivery-receipts.ts`, `app/src/features/pharmacy/NativeDeliveryDraft.tsx`, and `NativeDeliveryDraft.test.tsx` alongside it. Modify `NativeReceiptWorkspace.tsx`, `NativeReceiptItems.tsx` only as needed for the gated route and item search; reuse `NativeReceiptLots.tsx` and the existing receipt intent guard. Add only scoped styles and `app/src/i18n/catalog/{en,th}.json` keys.

**Consumes:** Task 2 contract. **Produces:** **Record delivery**, **Edit draft**, **Assign lots**, **Review receipt**, and explicit **Post receipt** on the same native receipt. Existing receipt list, detail and legacy paths remain usable.

- [ ] Write mounted tests: add ordinary and tracked rows from one delivery note; enter tracked quantity 10; allocate 6+4, reopen the same draft, edit to 7+3, and remove or restore an allocation without changing quantity. Remove a different item row and assert other row IDs, allocations and quantities stay intact. Verify denied setup preserves every local row and no post or Batch call occurs implicitly. Test the same code on two rows, stale intent, mismatched posted snapshot, and feature-off legacy paths.
- [ ] Run `pnpm --filter @clinic/app test src/features/pharmacy/NativeDeliveryDraft.test.tsx`; confirm RED.
- [ ] Implement typed transport and editor. Lead with supplier and delivery reference and show one default warehouse. Render desktop line summaries with per-line expanded lot details, equivalent stacked phone rows, per-line errors and assigned/remainder in stock units. Lock writes on ambiguous outcomes and only offer exact readback; after a definite conflict, require intentional re-review. Only show the native review's posting date, amount and line identity when offering Post. Maintain focus after row and lot removal. Preserve Clinic's incumbent design; read Impeccable’s craft floor before edits.
- [ ] Rerun the focused tests plus `NativeReceiptWorkspace.test.tsx` and `NativeReceiptLots.test.tsx` with the app filter. Verify no legacy regression, review and commit only this lane.

### Task 4: Resolve missing setup and manage shared Batch details independently

**Files:** `frappe-apps/clinic_ui/clinic_ui/api/receipt_batch_master.py`, `endpoints/receipt_batch_master.py`, `tests/unit/test_receipt_batch_master.py`, `app/src/transport/native/receipt-batch-master.ts`, `NativeReceiptLotMaster.tsx`, `NativeLotRecordDetails.tsx`, and the delivery editor handoff. Add a narrowly scoped `item_tracking_setup.py` endpoint and its unit/whitelist tests only if the existing Item write surface cannot do the authorized, proof-backed operation.

**Produces:** An explicit **Batch tracking not set up** state for an ordinary row when staff say the delivery has a lot. A separate React setup flow for authorized eligible Items and **Edit expiry** / **Delete lot record** for authorized exact Batches, never coupled to receipt save or submit.

- [ ] Prove eligible Item tracking setup and native denial for transacted Items. Add RED tests for denied/ineligible/stale setup, preserving working delivery fields during setup and on return. Never enable tracking just because a lot was entered; provide an explanation if native rules deny changing the Item. Do not touch posted stock or replace the original Item automatically.
- [ ] Add Batch RED tests: native Write denial, default-off write flag, stale exact version, current linked-record deletion denial, and expiry correction preserving lot identity. Use the existing Create/Delete model and exact-read unknown-outcome safeguard. `update_lot_expiry({item, name, version, expiry_date})` may change only shared expiry, subject to native policy; require clear scope copy and exact native readback. No raw ERP errors or permission escalation.
- [ ] Implement only proven setup/master paths. On return, refresh item policy or exact Batch data without discarding receipt rows. Keep PO linkage, purchases outside stock UOM and warehouse overrides unavailable until native and actor acceptance proves those paths; handle their absence without blocking supported standalone entry.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_receipt_batch_master tests.unit.test_whitelist_surface -q` from the Frappe app (include the Item setup module if added), and rerun affected app tests. Review and commit.

### Task 5: Verify the settled change

- [ ] Parent reconciles writer diffs and checks that only approved files changed. From the settled isolated snapshot, run `pnpm typecheck`, `pnpm test`, `pnpm --filter @clinic/app build:native`, `git diff --check`, and `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests/unit -t . -q` from `frappe-apps/clinic_ui`. Record commands, exits and counts. Record lint outcomes against known baseline if lint is run.
- [ ] Browser reviewer adds `app/e2e/native-delivery-receipts.spec.ts` and runs it with the existing mocked native receipt specs (no live backend), covering mixed edit/reopen, no implicit writes, expiry visibility, explicit post, and feature-off fallback. Review rendered English desktop and Thai phone/tablet captures, keyboard traversal and focus restoration; record failures and rerun after repairs.
- [ ] Require separate signed-in disposable Clinic evidence before claiming installed-handler acceptance. Mark which rows, permissions, setup, Batch actions, units and PO modes were actually tested; distinguish mocks, native controller proof and signed-in acceptance. Deployment or any UAT save, setup or post requires separate approval.
