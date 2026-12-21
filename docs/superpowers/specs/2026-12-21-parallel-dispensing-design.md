# Independent outpatient billing and dispensing

> **Historical:** Conflicting decisions are superseded by the
> [invoice-based handover design](2026-12-21-invoice-based-handover-design.md).
> This document is retained for history, not activation.

Supersedes payment-first sequencing and the preparation requirement in the
medication billing readiness and snapshot plans. The prescribing Doctor is
the common source, not the stockroom. Neither team waits for the other.

## Decision and alternatives

Use a non-stock Sales Invoice and Customer Receive for Cashier, and only
a submitted medication-only Delivery Note at physical handover for Pharmacy.
Do not use Sales Invoice stock posting: the cashier does not select the actual
warehouse or witness delivery. Do not share Sales Invoices or grant new
permissions as a side effect of this change. A Pick List is preparation only.

## Evidence

Doctor publishes the complete authorized visit, including every recorded
prescription, mapped to a verified Patient.customer. No Pick List, Bin,
payment, or DN lookup is required for billing. Preserve no-drug visits,
the service-only fingerprint, and the explicit publish action. Preserve
the distinction between non-billable and unknown. No partial financial totals.

Pharmacy must still verify exact named access, unchanged release, Customer,
stock units, available stock and no duplicate delivery. Support billing before
or after handover without bypassing evidence for a billed request. A submitted
invoice is not a dispensing receipt. An unpaid delivery is possible and must
be distinguishable from paid, undelivered and unknown states.

## Native proof required

Verify a standalone DN without Patient Read or SI Read, including how the
native unbilled DN and subsequent independent invoice are reconciled. Do not
silently create a second billable source, mark a free item to force a status,
or manipulate delivered/billed counters. Validate ledger effects and concurrent
writers before enabling real posting. No automatic retries or cancellations.

## Pinned source findings (ERPNext 16.52.1, not live posting proof)

`stock/doctype/delivery_note/delivery_note.py:288–308,404–419,521` allows
no invoice reference subject to Selling Settings and native validation.
Submission updates stock. A standalone DN can still be **To Bill**:
`update_billing_status` (649–664) accounts for `si_detail` or `so_detail`,
not a matching SKU or custom Medication Request reference.

`accounts/doctype/sales_invoice/sales_invoice.py:1184–1204,1341–1352,2217–2250`
checks conflicting DN references, forbids stock posting against a DN, and
recalculates billing via `dn_detail` or `so_detail`. A subsequent independent
SI that only references the prescription does not reconcile a standalone DN.
In the opposite order the native SI → DN map (2660–2692) binds
`against_sales_invoice` and `si_detail`; the Pharmacy user cannot assume SI access.

Another native option is one shared Sales Order line per prescription.
Both sides use that exact line, not two unrelated financial documents.
`delivery_note.py:854–917` allocates amounts by SO line, FIFO, not MR.
`selling/doctype/sales_order/sales_order.py:334–336,523–540` also updates
reserved quantities and may reserve stock. No Sales Order, new rights, or
reservation behavior is authorized or enabled by this source assessment.
