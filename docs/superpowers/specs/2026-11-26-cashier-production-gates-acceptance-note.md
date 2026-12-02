# Cashier production-gate removal — pending-candidate target

**Status:** design/acceptance note only. Backend implementation is underway; this does not claim the target is implemented, deployed, or verified. Do not change any site, Finance flag, permission, or payment state from this note. Reconcile it against the settled candidate before acceptance.

## Intended removal

Remove Finance-only test/release gates from the production-capable Cashier payment path:

- The Finance write/settlement release switch (`native_finance_settlement_verified`) as a prerequisite to capability advertisement or payment dispatch.
- The hard-coded `marley-sit.local` / `shared_slot_v1` site identity and profile restriction.
- Exact Frappe/ERPNext/Healthcare version, controller source-hash, MRO, override, and hook allowlists used as Finance release compatibility checks.
- The disposable one-success payment slot/test budget and its `sit_payment_slot` marker/ACK path as prerequisites for ordinary Cashier use.

These are test/deployment gates, not substitutes for authorization or accounting correctness. Do **not** remove native CAS role checks, same-session CSRF validation, native record/field permissions, native Payment Entry create+submit and Sales Invoice/GL/PLE read checks, or the ordinary payment capability.

Apply native document and field visibility to invoice status and outstanding balance used in caller-facing settlement decisions. After the native GL/PLE DocType read checks, internal verification uses complete, invoice-scoped accounting facts. Do not filter these totals by cashier row visibility or return the underlying ledger rows, fields, or amounts.

## Safety invariants that remain required

The Clinic action still settles exactly one submitted, unpaid invoice in full, in one allocation, in an allowed mode (Cash or Credit Card). Refuse partial, over, split, stale, invalid-account/currency, or unsupported-precision requests. Native server-resolved facts remain authoritative. Verify the persisted Payment Entry, invoice allocation, scoped GL/Payment Ledger effects, and exact zero remaining balance before returning success.

Before posting, reauthorize the same CAS actor and hold the per-invoice row lock plus both complete Payment Ledger Entry ranges using verified native indexes. Retain the per-invoice/PLE locking prerequisites: MariaDB, InnoDB tables, `REPEATABLE-READ`, non-autocommit transaction, Sales Invoice primary index, and full-width voucher/against-voucher PLE indexes. Preserve the native controller insert/submit lifecycle and test its transaction behavior; do not make exact framework version, source hash, or controller MRO an availability/release switch. Keep native field/DocType metadata checks needed to construct and validate the transaction.

Keep uncertain-outcome safety: timeout, lost response, failed postcondition, or ambiguous commit stops further submission until independent readback/reconciliation. The global browser unknown-outcome lock remains and prevents a second request from creating a duplicate. Remove the disposable one-success-per-site test slot/quota.

Replay and concurrency protection is limited to competing or stale payments checked against the current invoice balance and settlement state under the locks above. The `operation_key` on the new path is wire validation only; it is not a durable server-side fence, quota, or idempotency record. No persistent custom operation fence/quota is reintroduced by this target. If an invoice becomes payable again (for example after a reversal), a replay of an earlier request is not durably recognized as a duplicate. This note claims no server idempotency and no site-wide guarantee. Do not add request-time DDL, lazy fence/slot creation, or an alternate payment writer.

A successful native payment result/receipt must not require a new client ACK round trip. The historical ACK behavior in the old `sit_payment_slot` path is a different mechanism for the disposable test flow; it is not the source of the new path's success and must not be carried over as a success prerequisite. If final code retains an ACK handler, limit it to historical operations that require it. Do not expose a receipt on uncertain or unverified posting.

## Scope and concurrency boundary

The guarantee applies to the Clinic payment request and its transaction only. An independent ERPNext Desk action that validated earlier is outside this endpoint and cannot be forced by it to revalidate. Do not claim site-wide exclusivity or alter Desk behavior. Revalidate permissions and invoice facts in the Clinic request, under locks, immediately before native mutation.

This note authorizes no changes to an existing site, shared SIT, `18089`, or production data; no Finance flag edits or permission grants. It does not rewrite the prior full-settlement design; the parent reconciles that historical design against the settled implementation.

## Pending-candidate acceptance checks

- [ ] Capability advertisement and dispatch do not require `native_finance_settlement_verified`, a test-site name/profile, a one-use test slot/budget, or controller/version/hash pins.
- [ ] The sole supported Clinic payment ingress rechecks authenticated CAS identity, CSRF, and native Payment Entry create+submit plus invoice/GL/PLE read permissions. No alternate writer is added.
- [ ] Tests retain exact full-balance rules and native post/readback invariants; partial, over, split, stale, mismatched, and unsupported cases refuse before mutation.
- [ ] Candidate transaction tests prove invoice and PLE locking, native-index use, InnoDB and repeatable-read behavior serialize competing Clinic payments; verify postconditions and zero balance before success.
- [ ] No per-site one-payment quota, `shared_slot_v1` requirement, hard-coded test-site identity, controller/version/hash release allowlist, or hard-false settlement predicate gates payment. No request-time DDL is introduced.
- [ ] `operation_key` is checked only as wire validation on the new path; no persistent operation fence, quota, or durable replay record is added. Tests show competing/stale payments are refused against current balance/settlement state. Tests do not claim replay recognition after the invoice becomes payable again.
- [ ] Successful native payment returns its verified result without a new ACK. Historical ACK behavior (old `sit_payment_slot` path) is isolated to historical compatibility and is not a success prerequisite. Browser/transport tests prove unknown outcomes lock further attempts until reconciliation.
- [ ] Desk concurrency remains explicitly outside the Clinic endpoint guarantee; no site-wide atomicity claim is made.
- [ ] Parent reviews final source paths, diff, tests, and disposable acceptance evidence before any use/readiness claim. No existing site is changed as part of acceptance.

## Source anchors

- Historical [full-settlement design](2026-11-20-cashier-full-settlement-design.md) and [SIT payment-slot operations](../sit-payment-slot-operations.md) remain unchanged; this note records the pending target.
- `frappe-apps/clinic_ui/clinic_ui/core/finance_contract.py:107-180,645-707` — controller/version/source/MRO boundary checks; `:1074,1304,1406` — payment rules and prepared contract.
- `frappe-apps/clinic_ui/clinic_ui/endpoints/session.py:333-379` — Finance capability advertisement; `frappe-apps/clinic_ui/clinic_ui/endpoints/finance_write.py:426-454,814-968` — settlement and native payment; `:971-999` — ACK behavior.
- `frappe-apps/clinic_ui/clinic_ui/runtime/sit_payment_slot.py:9-51,54-93,132-161` — test-site identity/profile/slot; `frappe-apps/clinic_ui/clinic_ui/core/write_budgets.py:32-40` — payment test budget.
- `frappe-apps/clinic_ui/clinic_ui/runtime/frappe_gateway.py:8876-8986` — invoice/PLE locks, DB/index prerequisites, and current release predicate; `:9685+` — operation-level payment lease.
- `app/src/features/finance/NativeCashierPaymentPage.tsx:286-333,428-441` — browser unknown-outcome lock; `app/src/features/finance/finance-write.tsx:552+` — UI capability gate.

All checks remain pending until verified against the final candidate. Authoring this note ran no code, tests, deployment, or site operations.
