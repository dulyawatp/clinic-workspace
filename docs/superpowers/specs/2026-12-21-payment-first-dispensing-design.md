# Outpatient dispensing: payment before handover

> **Historical:** Conflicting decisions are superseded by the
> [invoice-based handover design](2026-12-21-invoice-based-handover-design.md).
> This document is retained for history, not activation.

Superseded for sequencing and stock/billing dependencies by
[Independent outpatient billing and dispensing](2026-12-21-parallel-dispensing-design.md).

This replaces the delivery-first sequence in the December 20 design and plan.
Keep the existing Doctor authorization, retained named MR shares and the
read-only Pharmacy review. Do not repeat a recorded authorization.

## Decisions

Doctor submits the encounter and releases orders. Pharmacy checks the patient,
linked Customer, prescription, unit and availability before billing. No return
to Reception. Cashier issues one non-stock-posting invoice for the complete
visit, receives payment and issues a receipt. Pharmacy verifies payment before
physical handover. Only submission of the exact Delivery Note issues stock.
Visits without medication need no Pharmacy step.

Keep the optional Pharmacy Patient Reader rollout on hold. A clinician with
native authority can verify Patient.customer before publication. Evaluate using
the exact invoice Customer for handover instead of opening Patient records
to Pharmacy. Never match by name. Do not broaden Stock Manager, Reception,
Customer, invoice or payment permissions implicitly.

## Native prescription discovery (read-only UAT, 2026-12-21)

On Marley 16.6.1, `healthcare/utils.py:get_drugs_to_invoice` with
`link_customer=False` returned one exact submitted Medication Request at
quantity one in the signed-in prescribing Doctor's session. It did not write.
This is discovery only, not proof of eligibility, payment or delivery.

The helper calls `frappe.get_cached_value("Medication", name, ["is_billable"])`.
On the installed schema the field belongs to Medication Linked Item, not
Medication. Frappe 16.54.0 `model/document.py:get_cached_value` returns a
list for iterable field names. The observed `[None]` is truthy. Thus the
helper can include a medication without establishing its billing flag.
Do not treat the returned list as proof that all its lines are chargeable.

The same Doctor could independently read the unmasked `linked_items` table
and its `item`, `is_billable`, `stock_uom` fields. Exactly one child matched
the prescribed Item, with `is_billable=1` and stock UOM `Nos`. Preserve
the MR identity independently of the Item. Distinguish an explicit zero
from missing, unreadable or conflicting evidence. Do not silently omit an
unresolved order or substitute the stock unit for a clinical dose.
Non-billable live fixtures and actual invoice submission remain unverified.

## Billing handoff compatibility

The existing binding is unique per visit and recipient. Do not publish a
consultation-only snapshot for a visit with an unresolved prescription:
it cannot simply be replaced later. The synthetic medication visit has no
existing binding. Do not republish the earlier consultation/Lab visit.

Preserve existing fingerprints for visits without prescriptions. For visits
with medication, match the entire submitted encounter child set to the
corresponding active requests by exact child reference, never SKU. Bind
request and catalog revisions and actual billed quantity. Require the
recorded Doctor release and Pharmacy preparation evidence before treating
an order as ready to bill. Keep Cashier projections free of clinical details.
Do not expose partial totals as a complete bill if a line cannot be priced.

## Alternatives and outstanding proof

Delivery first avoids some refund cases but allows unpaid handover. A separate
Reception check adds a second visit to the desk. Neither is the selected flow.
Per-patient restrictions were declined; do not encode synthetic exceptions.

Before activating payment-first posting, establish a complete authorized billing
snapshot without Cashier MR Read, and a native settlement evidence path for
Pharmacy. Do not share a whole invoice or grant ledger access implicitly.
Billing changes MR counters and may change Version history: preserve the
original release proof and verify only evidenced accounting transitions.
Do not relax the existing pre-billing queue to accept billed orders.

Prove SI line → DN line identity (`against_sales_invoice`, `si_detail`, exact
MR link), exclude service lines, and verify one payment allocation, one
stock issue and no duplicate billing. A draft or uncertain physical handover
requires reconciliation across logout, not another delivery. A reversal,
stock shortage or change after payment requires staff review, not automatic
refund, substitution or replay.
