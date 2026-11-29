# Native Doctor appointment charge review — implementation and verification plan

**Design:** [Native Doctor appointment charge review](../specs/2026-11-29-native-doctor-appointment-charge-design.md)

This is an implementation-contract verification plan for the native Doctor charge-review branch. It does not claim installed acceptance. No site operation or commit is authorized by this plan; the parent owns implementation and deployment.

## Anchors to confirm before coding

- `frappe-apps/clinic_ui/clinic_ui/endpoints/linked_encounter.py:58` — `open_billing_for_appointment`: enrolled DOC selection, legacy lane denied, returns only the appointment id. Keep unchanged.
- `frappe-apps/clinic_ui/clinic_ui/runtime/production_linked.py:183` — `billing_appointment`: billing identity without the check-in witness. Reuse this path for charge review.
- `frappe-apps/clinic_ui/clinic_ui/runtime/production_linked.py:169` — `read_context`: requires the native witness. Do not call, relax, or copy this requirement into charge review.
- `app/src/transport/native/native-healthcare-invoice.ts` — patient-wide legacy `getHealthcareInvoiceContext`; retain for legacy lane and do not use from native DOC.
- `app/src/features/clinical/LinkedVisitInvoice.tsx` — legacy billing UI; retain for legacy lane while the native billing rendering branch uses the private Doctor charge flow.
- Pinned native `get_appointment_billing_item_and_rate` — confirm exact signature, return shape, coverage fields, template/inpatient/free-follow-up behavior, and currency source on the installed version.

## Steps

1. **Confirm native resolution semantics.** Verify configured consultation fee and Company currency; never use invoice total. Confirm detection for nonzero paid amount, foreign Customer default currency, absent linked Customer, disabled/non-sales/template/variant/EOL Item, coverage, inpatient, free follow-up, and other unsupported native semantics. Stop rather than guessing if any condition cannot be detected.
2. **Test exact authorization and response contract.** Cover the unchanged billing-open preflight and uniform generic HTTP 403 for every exact appointment identity failure, including unknown appointment, wrong role/workspace, stale session, or out-of-scope record. After authorization, test HTTP 417 for unsupported price and scrubbed native message.
3. **Test fixed DTO and price states.** Assert the successful response has exactly `{appointment,date,status,state,service,amount,currency}` and no extra reason field or patient data. Test `billable` fee in Company currency; `not_billable` only for already-invoiced and UI displays no fee. Test unsupported/unmodeled cases never emit a fee.
4. **Verify no writes and witness separation.** Assert no Sales Invoice, draft, Payment Entry, or ledger mutation and no change to encounter-witness data. Charge flow must use billing identity and not the witness-gated `read_context`; preserve its existing 417 behavior when a witness is absent.
5. **Verify native rendering-branch replacement.** The native private Doctor flow replaces only the native billing rendering branch after the existing billing-open preflight. Confirm the legacy lane and `LinkedVisitInvoice.tsx` / `native-healthcare-invoice.ts` remain available and unchanged for legacy; the native DOC flow sends no patient-wide request and offers no prepare/draft/submit action.
6. **Run project checks and review scope.** Run focused Python and frontend tests, typecheck/lint as appropriate. Review exact DTO keys, native message scrubbing, absence of patient data, no browser-provided item/rate, no new grants/settings, unchanged billing-open and legacy contracts, and no receipt/encounter scope creep.
6. **Review scope and run project checks.** Run focused Python and frontend tests plus typecheck/lint as appropriate. Inspect the diff for: no patient-wide query, no item/rate from the browser, no new grants or settings, no encounter-witness change, no receipt or encounter scope creep, and no broad refactor.

## Stop conditions

Stop if native resolution cannot distinguish any unsupported charge variant; if the fee would have to be computed, defaulted, or taken from invoice total; if identity failures can reveal appointment existence; if unsupported-price errors are not scrubbed; if the DOC actor would need invoice-create authority; or if any test would create an invoice, draft, or ledger record. Record the blocker; do not approximate a charge or broaden permissions.

## Separate future work

Cashier billing handoff is a separate slice with its own design: server-side re-resolution under CAS authority, per-appointment locking and de-duplication, native Sales Invoice controller validation, and no browser-supplied item or rate. Receipt printing and the actual encounter workflow also remain separate. Completing this slice does not constitute Doctor, Cashier, or six-role sign-off.
