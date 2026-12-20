# Outpatient medication delivery before billing

Decision: Pharmacy confirms physical handover before Cashier bills. This is a
design, not permission to change roles, add fields or post documents. The
initial proof uses a separate synthetic visit on 18093, never the consultation
and Lab concurrency fixtures. No production changes.

## Approaches

- **Selected: delivery first.** A submitted Delivery Note records handover
  and stock movement. Cashier uses the delivered lines, not a second copy of
  the prescription. Unpaid deliveries stay visible for reconciliation.
- Invoice first gives Delivery Note Item a native Sales Invoice reference but
  charges before actual delivery. A stock transfer alone proves neither
  delivery to the intended customer nor fulfillment of a particular order.

## Staff workflow

1. Doctor submits the encounter. Only an actual submitted Medication Request
   constitutes an order. Resolve the encounter, patient, customer, company,
   exact medication, linked stock item, prescribed quantity and unit from
   native records. A draft or a billable flag is not proof of dispensing.
2. Pharmacy reviews the intended recipient, instructions, item, quantity,
   stock unit, warehouse and applicable batch/expiry before handover. Confirm
   only at actual delivery. Use the acting user's normal Delivery Note
   lifecycle. Display the submitted reference and quantity, never infer
   completion from an open form. If physical handover occurred but recording
   is uncertain, show reconciliation required, not a second handover prompt.
3. Cashier reviews the visit's delivered billable lines alongside services
   and Lab charges. Distinguish pending delivery, explicitly nonbillable,
   unknown and inaccessible from zero. Use native pricing, taxes, accounts
   and outstanding amounts. Submit one invoice for the visit, then handle
   explicit patient receipt of payment separately. No stock update on billing.

## Proposed initial scope and unresolved native links

First proof: one fully delivered, billable order for one stocked item, no
substitution, split, return, cancellation or partial issue. Prove one-to-one
identity even with another order for the same item. Never infer identity by
item, date, patient name, amount or free text. Expanded cases need separate
acceptance before general release.

On 18093 Delivery Note Item lacks a direct Medication Request link. Investigate
an existing native relationship first. If none exists, propose a Frappe
Custom Field (Link to Medication Request on Delivery Note Item) for separate
approval, including link visibility and native permission impact. A link
alone cannot prevent duplicate delivery. No Core edits or parallel stock
ledger. Prove the exact link survives validation and submission.

ERPNext `delivery_note.py:make_sales_invoice` maps `delivery_note` and
`dn_detail` with `update_stock=0`. Verify that the same invoice row retains
the Medication Request `reference_dt/reference_dn` and updates native billing
counters once. Never append the same drug via another mapper. Marley
`healthcare/utils.py:get_drugs_to_invoice` reads `Medication.is_billable`,
absent on this installation; the flag exists on Medication Linked Item.
Do not bypass validation or assume this works. Resolve compatibility and
verify the combined service/Lab mapping before enabling billing.

## Proposed operating choices for approval

- Doctor releases a visit to the company's shared Pharmacy queue. No personal
  assignment. Cashier keeps the existing same-company published visit scope
  (`CAS_SHARED`); neither queue confers document access. Prove this narrow
  scope with native permissions before rollout.
- Wait for every ordered medication to have a confirmed disposition before
  issuing the single visit invoice. Pending orders keep the visit open; do
  not infer cancellation or omit a charge. No medication means the existing
  service-only path is unchanged.
- Reconcile by exact order across sessions, including native Desk/API writers
  with the same reference. An unlinked delivery is not fulfillment evidence.
  Do not change unrelated stock operations. If an unlinked handover may have
  occurred, escalate instead of promising duplicate protection.
- The dispensing pharmacist checks the physical handover against native records;
  unresolved discrepancies go to the authorized stock supervisor. Require a
  durable, access-controlled unresolved record visible after logout. Establish
  a native way to retain it before enabling delivery. No automatic re-delivery,
  backdating or reversal, and no new supervisor authority assumed.

## Privacy and acceptance

Pharmacy can already submit Delivery Notes but cannot read Medication Request
or Patient. Cashier cannot read Delivery Note. Determine whether native
permissions can expose only the assigned dispensing work and relevant delivery
lines, including direct Desk/API access, before any grant. No broad patient
history, delegated privileged reads, role changes by default or UI-only
security. If not feasible, return for a decision with the exact exposure.

Use a fresh verified backup and approved synthetic stock before UAT writes.
Reconcile the exact order, customer, warehouse, batch, stock ledger, delivery
row, invoice row, balanced GL, payment ledger, outstanding and payment receipt.
Verify no second stock movement on invoice or payment. Exercise stale orders,
wrong recipients, insufficient stock, duplicate submissions from independent
native sessions, lost responses and native cancellation after delivery. Require
actual overlap and committed-state readback; no blind retry or automatic
reversal. Stop on ambiguity or excess. Builder owns technical discovery,
test design and TH/EN presentation, not new access or clinical policy.
