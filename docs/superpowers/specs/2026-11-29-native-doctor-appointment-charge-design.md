# Native Doctor appointment charge review

## Goal

Give an enrolled ordinary Doctor (DOC) a read-only review of the exact consultation charge for one appointment, resolved natively server-side. This closes the charge-review gap without creating invoices, drafts, or submissions, and without the patient-wide service lookup that currently fails on sibling records.

## Current evidence this responds to

- Parent read-only check as ordinary DOC on `HLC-APP-2026-00005`: appointment identity resolved, and the native `get_appointment_billing_item_and_rate` resolved exactly `UAT-1129-CONSULT` at THB 100 from native practitioner configuration. No coverage link, unbilled, and the DOC actor has no Sales Invoice create authority.
- The existing patient-wide path (`getHealthcareInvoiceContext` in `app/src/transport/native/native-healthcare-invoice.ts`, rendered by `LinkedVisitInvoice.tsx`) reads `get_healthcare_services_to_invoice` for the whole patient. It pulls in sibling appointments and raises HTTP 417 when a sibling is unconfigured. It must not be reused or repaired as part of this slice.
- The encounter path is a separate concern: `read_context` (`runtime/production_linked.py:169`) requires the native check-in witness and returns 417 when absent. Charge review must not depend on, weaken, or bypass that requirement.

## Implemented contract

### Server endpoint

The native private Doctor flow renders an exact appointment charge review after the unchanged billing-open preflight. The preflight and legacy billing lane retain their existing contracts; only the native billing rendering branch is replaced. Keep `LinkedVisitInvoice.tsx` and `native-healthcare-invoice.ts` for the legacy lane; do not reuse their patient-wide lookup for native DOC.

- Use the unchanged billing-open preflight and exact authorized appointment identity. Any failure to resolve that identity—including unknown, unauthorized, stale, or mismatched appointment—returns the same generic HTTP 403 response. Do not disclose whether an appointment exists.
- Charge review uses the billing identity path, which does not require the clinical witness; it must not call or relax `read_context`. The billing-open preflight remains unchanged.
- Resolve the charge for exactly one appointment using native `get_appointment_billing_item_and_rate` semantics and the configured consultation fee in the appointment Company's currency. This is the configured fee, never an invoice total; do not substitute a default or fixture value.
- After identity authorization, an unsupported or unsafe price resolution returns HTTP 417 with a scrubbed native error message. No patient data or detailed internal exception is returned.

### Fixed DTO

The response shape is exactly `{appointment, date, status, state, service, amount, currency}`. Do not add fields, including a reason code:

- `appointment`, `date`, and `status` identify the authorized appointment.
- `service` identifies the resolved configured consultation service.
- `state` distinguishes billable from `not_billable`; `not_billable` specifically means the appointment is already invoiced, and the UI displays no fee.
- For a billable state, `amount` is the configured fee and `currency` is the Company's currency.

Never return patient name or identifier, customer, income account, coverage/policy/insurance detail, practitioner income data, sibling appointments, or any other patient-wide projection. No export, no dynamic columns, no client-selected item, rate, or company.

### Refusal of unmodeled variants

The flow resolves only the simple, unambiguous consultation charge. After appointment identity has been authorized, refuse unsupported price resolution with HTTP 417 rather than approximate when any of the following applies:

- nonzero paid amount, foreign Customer default currency, or absent linked Customer
- disabled, non-sales, template, variant, or end-of-life-on-or-before-site-day Item
- coverage/insurance link, service template/package, inpatient, free-follow-up, or other unmodeled native pricing semantics
- missing, ambiguous, or multiple practitioner billing configurations; multiple candidate items/rates; non-positive fee; or currency mismatch

A coverage link must never be silently ignored, dropped, or priced as if uninsured. There is no fabricated charge, fallback item, or hidden “not billable” classification for unsupported pricing.

### Distinct outcomes

Keep authorization and pricing failures distinct:

- `billable` — exact native configured fee is safely resolved.
- `not_billable` — exact appointment was already invoiced; render no fee and add no reason field.
- Exact appointment identity failure — uniform generic HTTP 403, including for unknown appointments.
- Unsupported price after successful identity authorization — HTTP 417 with scrubbed native message and no patient data.

### Frontend

The native private Doctor view consumes only the exact DTO. It shows appointment reference, date, status, and service; it displays configured amount/currency only for `billable`, and no fee for `not_billable`. It offers no prepare, draft, submit, or invoice-creation action, and performs no patient-wide request. Retain the existing `LinkedVisitInvoice.tsx` and `native-healthcare-invoice.ts` legacy lane.

## Explicit non-goals

- No Sales Invoice create, preview, draft, or submit in this slice; the DOC actor's lack of create authority is preserved.
- No receipt behavior; receipt and the actual encounter remain separate slices.
- No permission grants, no site settings, no global changes.
- No broad refactor of the existing invoice or encounter modules.

## Future Cashier handoff

Any later CAS billing handoff is a separate design. It must re-resolve the charge server-side under CAS's own native authority, lock and de-duplicate per appointment, and let the native Sales Invoice controller validate the result. The browser must never supply the item or rate. This Doctor slice stores nothing and writes nothing.

## Acceptance

For enrolled ordinary DOC, the native flow preserves billing-open preflight and returns exactly `{appointment,date,status,state,service,amount,currency}` for the exact authorized appointment. Identity failures, including unknown appointments, are indistinguishable generic HTTP 403s; unsupported pricing after authorization is HTTP 417 with a scrubbed message. Already-invoiced appointments are `not_billable` and show no fee. Unsupported coverage, customer, item, currency, inpatient/template/free-follow-up, and other unmodeled cases are never priced. No patient data is returned, no invoice/draft/ledger record is created, and the encounter-witness requirement and legacy lane are unchanged.
