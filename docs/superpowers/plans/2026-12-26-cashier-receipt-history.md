# Cashier receipt history implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let cashiers find, reprint and attach private evidence across shifts without payment mutations.

**Architecture:** Use one authorization and settlement check for discovery, print and attachment. Keep native File and print audit paths; separate native permission remediation from UI filtering.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1, React, Vitest, pytest.

**Spec:** `docs/superpowers/specs/2026-12-26-cashier-receipt-history-design.md`

## Global Constraints

No core changes, permission bypass, raw SQL, new locks, global grants, automatic retries or UAT writes. No unapproved permission hooks. Python paths below relative to `frappe-apps/clinic_ui`; TS paths relative to `app/src`.

## Review Focus

- Supplier Pay visible through direct native APIs even if the UI hides it.
- Ordinary Customer Receive not linked to a patient invoice.
- Access revoked between history and print/upload.
- Wrong File owner after cross-shift upload.
- Lost upload response or late search results after workspace switch.

---

### Task 1: Establish isolation before changing access

- [x] Compare `clinic_ui/core/owner_clinic_role_assignment.py` grants with native read/write/print/share checks on non-owned Receive and supplier Pay. Existing supplier exposure confirmed.
- [ ] Prove least privilege on list and direct document paths: Cashier alone must not read or write Pay; Pharmacy must retain supplier posting; combined roles must retain independent permissions. Check File access and linked documents. Inspect `party_type` (Link to DocType) separately from `payment_type` (Select); a Customer-only filter does not establish Receive or patient linkage. Stop for approval if native configuration cannot separate these records. Do not remove posting rights to make a test green.

### Task 2: Authorize exact receipts and audit the actor

- [ ] Extend `tests/unit/test_payment_receipt.py` and `tests/unit/test_payment_evidence.py`. Test `test_peer_cashier_print` (one actor audit), `test_peer_cashier_upload` (private File owned by uploader; collector unchanged), `test_non_patient_or_revoked_denied` (no render or insert). Include Pay, missing patient linkage, wrong company, reversed invoice, share-only and permission loss.
- [ ] Run `PYTHONPATH=. python3 -m pytest -q tests/unit/test_payment_{receipt,evidence}.py` for red, then green.
- [ ] Extract the existing settlement proof into `clinic_ui/endpoints/payment_receipt_scope.py` as `settled_receipt(gateway, actor, payment, invoice=None, *, for_attachment=False)` returning the verified payment and invoice. Preserve attachment locking only for writes. Reuse it in `clinic_ui/endpoints/payment_receipt.py` and `payment_evidence.py`. Verify native read before print validation, native write before attachment, actual actor in access log and File readback. Preserve existing non-history flows.
- [ ] Verify the acting user in the persisted Access Log in the later functional phase. Frappe `make_access_log` uses deferred insertion outside tests; a mock call does not prove durable logging. Review permission and ledger invariants independently; commit only verified changes.

### Task 3: History search and handover

- [ ] Add `tests/unit/test_payment_history.py` cases for permission-filtered pages, inaccessible matches, exact invoice linkage and no write. Run `PYTHONPATH=. python3 -m pytest -q tests/unit/test_payment_history.py` red then green.
- [ ] Add `clinic_ui/api/payment_receipt.py` history POST and `clinic_ui/endpoints/payment_history.py` function `history(gateway, payload, csrf_token)`. Consume `{query, date, offset}`. Use ordered permission-aware native lists and Task 2 proof; return `{items, has_more}` with only payment, invoice, posting date, authorized customer label, mode, amount and currency. Check RPC surface tests.
- [ ] Test `transport/native/payment-receipt.test.ts` and `features/finance/NativeCashierPaymentPage.test.tsx` for stale session, no collect action, exact selected receipt, and no automatic upload retry. Run `pnpm --filter @clinic/app test src/transport/native/payment-receipt.test.ts src/features/finance/NativeCashierPaymentPage.test.tsx` red then green from root.
- [ ] Wire `transport/native/payment-receipt.ts` and `features/finance/NativeCashierPaymentPage.tsx` to history with existing `ScopedPaymentReceipt.tsx` and `PaymentEvidence.tsx`. Localize TH/EN and check mobile/desktop. Keep outstanding search unchanged.
- [ ] Independent review, repository backend suite, app test/typecheck/native build and scoped lint. Commit and push verified milestone only. Defer live acceptance to the approved functional phase; verify no Payment Entry, GL, payment ledger or stock delta.
