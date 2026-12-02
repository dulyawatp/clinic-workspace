# Pharmacy Repeat Deliveries Implementation Plan

Superseded by [Native Pharmacy Repeat Posting](2026-12-02-pharmacy-native-repeat-posting.md). This plan is retained as the record of the earlier stock-history proof candidate.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Pharmacy review and explicitly post native repeat FIFO deliveries without hiding the action solely because an item has stock history in the destination warehouse.

**Architecture:** Derive a bounded receipt-local proof using the native predecessor, FIFO transition, and configured precision; sign the draft and predecessor together. Submit through the existing ERPNext transaction, then verify the persisted position, stock, lots, and accounting before commit. Reuse the same proof at the posted voucher’s own ledger position for read-only recovery.

**Tech Stack:** Python, Frappe 16.54.0, ERPNext 16.52.1, Healthcare 16.6.1, MariaDB, React/TypeScript, Vitest, Chromium.

**Spec:** `docs/superpowers/specs/2026-12-02-pharmacy-repeat-delivery-design.md`

## Global Constraints

- Same-day, standalone FIFO, one warehouse and the existing native accounting group. No PO, alternate-unit, backdate, negative-stock, custom storage, permission or setting changes. Keep attached-bundle edit rules unchanged.
- Native posting only, one explicit confirmation, no automatic write retry. Keep existing first-inward behavior and checks for already supported configurations.
- Support ordinary decimal prices such as `12.34` at configured native precision. Treat batch-wise valuation and batch tracking without batch-wise valuation as distinct native paths; enable only modes proven on the installed version.
- Do not use or configure a disposable site. UAT testing is strictly read-only; no records, flags, permissions, stock posting, rollout or temporary writes followed by rollback. Retain the installed write-based acceptance as a separate, unauthorized release gate.
- Work in an isolated source snapshot containing the exact released polish baseline; do not stage unrelated edits in the current dirty worktree. Review and test the reconciled candidate before any promotion.
- Reuse the captured installed UAT read-only baseline (`MAT-PRE-2026-00010`: draft, existing active same-pair ledger row, `can_submit=false`) before Tasks 1–2. Prove candidate assumptions locally against pinned native source and synthetic tests; mark unverified installed behavior explicitly.

## Review Focus

- Zero stock after a real issue is not first inward, and a changed rate may leave a native FIFO zero-stock sentinel: Tasks 1 and 4.
- A same-rate repeat can merge a queue layer; a decimal changed-rate repeat can round the total differently from the source unit price: Tasks 1 and 4.
- A competing native move can land at the same `posting_datetime`: Tasks 2 and 4.
- Later inbound rows do not invalidate read-only recovery, but changed historical context must not clear an uncertain-write guard: Tasks 2–4.
- A stock delta can look correct even with wrong FIFO or a missing per-lot movement; all layers, bundles and exact accounting must agree: Tasks 1, 2 and 4.

---

### Task 1: Derive the repeat proof from pinned native FIFO

**Files:** `frappe-apps/clinic_ui/clinic_ui/runtime/purchase_receipts.py`, new `runtime/delivery_receipt_history.py` (same package), `tests/unit/test_purchase_receipt_posting_runtime.py` (same app).

**Interfaces:** Preserve `delivery_posting_expectations(frappe, doc, *, for_update=False, posted=False) -> tuple[Mapping, tuple] | None`. The history helper exposes `read_stock_predecessor(frappe, item, warehouse, *, before=None, for_update=False)`; `before` is `None` for draft tail or the exclusive `(posting_datetime, creation)` of the first target SLE for that pair. Return a canonical immutable predecessor snapshot or `None` for no active rows; malformed or ambiguous order is distinct and fails closed. Snapshot covers native identity/order, quantity, value, relevant FIFO state, and tracked baseline required for the enabled native mode. For repeat proofs add an internal `stock_transitions` block to expectations; include normalized predecessor and transitions in the signed context. No native values go to the browser.

- [ ] Add `test_repeat_from_positive_tail_produces_fifo_and_accounting_proof` and `test_repeat_from_zero_after_issue_preserves_history`. Assert a distinct existing predecessor in each, correct quantities/value/delta and accounting preview, and no use of this voucher’s posted delta to calculate the expected amount. Include `12.34`, a changed-cost layer and `test_same_rate_repeat_uses_native_layer_merge`.
- [ ] Run `cd frappe-apps/clinic_ui && python3 -m unittest tests.unit.test_purchase_receipt_posting_runtime -v`. Confirm new cases fail at the existing no-history gate and first-inward cases still pass.
- [ ] Implement the bounded read in native order using `stock/stock_ledger.py:get_previous_sle_of_current_voucher` as the pinned ordering reference. Reject ambiguous ties and unsupported baseline shapes instead of using a custom tiebreaker. Use pinned `stock/valuation.py:FIFOValuation` for ordinary queue transitions; apply and verify the installed bundle transition for each tracked mode separately. Compute expected inventory and GL deltas at native precision against the predecessor, not from this voucher’s result. Preserve the existing strict accounting checks and first-inward verifier; don't drop the precision guard blindly for an unproved shape.
- [ ] Add negative proof cases for incompatible tracked baselines, a malformed FIFO queue, and histories whose quantity/value no longer reconcile. Run the same focused command and record exact exits. Commit only task paths in the isolated branch once reviewed.

### Task 2: Check the native append and transactional recovery

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/{delivery_receipts,delivery_receipt_posting}.py`, runtime history/voucher ledger readback from Task 1, `tests/unit/{test_delivery_receipt_posting,test_native_delivery_receipts}.py`.

**Interfaces:** `_posting_profile(gateway, doc, reviewed, *, center, lock=False, posted=False)` consumes the internal baseline/transition and still returns `(expected, signed_context) | None`. `_posting_matches(..., stock_transitions=None)` consumes complete SLE and GL rows for the same native voucher; use existing fields plus exact post-position, `qty_after_transaction`, `stock_value` and normalized queue when the proof requires them. No new public write endpoint. `_delivery_status` may return a strict posted read-only shape with optional `posted_verification: "unverified"` alongside `docstatus=1`, `can_save=false`, `can_submit=false`, and no submit token; use only where the ordinary read authorization, strict scope and receipt projection succeeded but historical ledger proof cannot be established.

- [ ] Add `test_changed_stock_baseline_rejects_before_native_submit`, `test_non_append_native_post_raises_for_rollback`, `test_repeat_fifo_or_gl_mismatch_raises_for_rollback`, and `test_recovery_uses_voucher_position_not_current_tail`. Assert zero native submit calls for stale/replayed input; one call and an exception for post-proof failure; matching same-time predecessors determined by `creation`; and no editing/post authority on unverified posted reads. Add a test with correct aggregate quantity but the wrong per-lot/FIFO result.
- [ ] Run `cd frappe-apps/clinic_ui && python3 -m unittest tests.unit.test_delivery_receipt_posting tests.unit.test_native_delivery_receipts -v`. Confirm the new behavior checks fail before implementation.
- [ ] Extend the signed-context comparison under the transaction, and derive actual append position from persisted SLEs, including the first target SLE per pair and all target rows in order. Use pinned native stock transaction locks and current reads for involved item/warehouse pairs; prove from installed source and the race test that another native writer cannot go unobserved between append validation and commit. Supplier and Purchase Receipt locks alone do not suffice. Reject unexpected successors, retroactive writes/reposts, changed receipt structure or amounts, queue divergence, or wrong lot movements; propagate failure so the enclosing native request rolls back. If the lab disproves the synchronization assumptions, stop and repair the proof rather than enabling the action.
- [ ] For recovery, verify at the existing voucher’s own order, not the current tail or Bin. Keep successful native submit responses on the verified shape only. Unverified recovery is read-only, never confirms an uncertain write and never authorizes a retry. Do not translate permission denials, missing documents, or storage/operational errors into a posted record.
- [ ] Rerun focused Task 1 and Task 2 commands, record exits, and commit reviewed task paths only.

### Task 3: Explain status without inventing a posting path

**Files:** `app/src/features/pharmacy/{NativeDeliveryWorkspace,NativeDeliveryEntry}.tsx`, `app/src/transport/native/delivery-receipts.ts`, `app/src/i18n/catalog/{en,th}.json`, corresponding feature and transport tests.

**Interfaces:** Exact reads can accept the strict unverified variant from Task 2; keyed checks and native submit success must not treat it as a verified result. Existing `can_submit` stays the source of truth for **Review for posting**. No frontend fallback to the legacy post command.

- [ ] Add tests for eligible repeat and unsupported draft views, and for opening a posted-unverified exact read while an uncertain marker exists. Assert an eligible review displays stock first and offers one post; unsupported drafts show an explanation instead of a dead end, even if lot editing is offered; unverified posted reads show only status and never clear the write guard or reveal Post.
- [ ] Run `cd app && pnpm exec vitest run src/features/pharmacy/NativeDeliveryWorkspace.test.tsx src/features/pharmacy/NativeDeliveryEntry.test.tsx src/transport/native/delivery-receipts.test.ts`; capture the missing status/exact read failures before editing.
- [ ] Add English/Thai status copy and parse the posted-unverified variant only at the exact read boundary. Keep the current review, confirmation, keyboard focus, and read-only recovery mechanics; no extra confirmation screen.
- [ ] Rerun the same focused commands plus `cd app && pnpm run typecheck`; record exact statuses and commit only scoped reviewed files.

### Task 4: Installed proof and final reconciliation

**Files:** Private read-only evidence and test reports only. Do not add a database-writing runner or credentials, config or ledgers to source under the current authorization.

- [ ] Record the reuse of installed UAT negative baseline evidence before product edits. Under the current authorization, verify read-only eligibility and existing stock history only; do not change receipts or rerun the preserved disposable preflight.
- [ ] Reconcile all writers and run once at the settled state: `git diff --check`, `cd frappe-apps/clinic_ui && python3 -m unittest discover -s tests/unit -t . -v`, `cd app && pnpm run typecheck && pnpm test`, and focused mocked Chromium coverage. Preserve exact candidate source and test evidence. No UAT rollout.
- [ ] **Deferred until separately authorized:** Installed comparison through ordinary Pharmacy confirmation: opening mixed receipt → native issue draining one item → changed-cost repeat with tracked split and untracked line → newer receipt. Reconcile voucher SLE/GL and FIFO/bundle data, prove historical recovery, race and stale/replay handling, and induce a verification mismatch to verify durable rollback of receipt/bundles, SLE/GL, Bin and repost/closing state. Until then, report the candidate as not verified for release.
