# One Sales Order for the complete clinic visit

> **Historical:** The Sales Order approach and conflicting decisions are
> superseded by the [invoice-based handover design](2026-12-21-invoice-based-handover-design.md).
> This document is retained for history, not activation.

Supersedes the medication-only SO option in the parallel dispensing design.
The approved scope is one complete Sales Order per visit, including visits
without medication. Pharmacy may read the **whole assigned order**, including
prices and service labels. Its Clinic screen shows only physical fulfillment
lines. This does not authorize browsing unassigned orders, Patient records,
invoices or ledgers. No new site permission or live posting is assumed.

## Approaches

Unrelated SI and DN documents can leave an already billed delivery open to
billing. Direct cross-references require the second writer to discover and
read the first document, including under concurrency. A drug-only SO omits
services. The chosen common full SO gives both teams exact native row links
regardless of posting order. It requires native service completion proof.

## Proposed workflow

1. The treating Doctor confirms the complete visit through the existing
   explicit handoff. Use the authorized Customer link and exact submitted
   sources. Do not repeat a recorded release. The proposed SO author is the
   signed-in Doctor at handoff, subject to approval of narrow native rights.
   Preview native prices, discounts, taxes, currency, warehouse, quantities
   and assignment before an explicit create-and-submit confirmation. Never
   let browser input replace source rows, pricing or recipients.
2. Bind one current submitted order to site, company, appointment and Customer;
   retain exact source type and row identity per SO item, including distinct
   prescriptions with identical SKU. Include consultation, Lab, medications,
   supplies and other authorized services. Missing source adapters, ambiguous
   UOM, unknown charges or conflicting versions block the entire order. Prove
   native treatment of explicit no-charge lines; never infer free from zero.
3. Only named Pharmacy users assigned to the visit through verified release
   evidence may receive native read access. No everyone, write, submit,
   onward share, requested email or automatic group expansion. Check native
   Print/Email exposure, retention, assignment changes and repeated shares
   before activation. No assignment means no Pharmacy disclosure. No general
   SO Reader grant. Cashier needs scoped company order access, not MR access.
4. Cashier maps the complete order once to a non-stock SI. Preserve exact
   `sales_order`/`so_detail` and Marley references, verify every charge and
   native total, then full Customer Receive and receipt. No Pick List,
   delivery or stock-availability prerequisite for billing.
5. Pharmacy verifies the assigned SO, Customer, unchanged release, quantity,
   unit, stock, warehouse and any required batch/serial evidence. Optional
   picking is not delivery. At physical handover submit only the exact goods
   via DN with `against_sales_order`/`so_detail` and exact prescription links.
   No invoice, payment or Patient lookup. A billed MR requires verified
   accounting-only transition, not a bypass of the existing release check.
6. Report billing, settlement and delivery separately. Paid but undelivered
   and delivered but unpaid are valid. Returns, cancellation, substitutions,
   missing or contradictory evidence and uncertain results require reconciliation.
   Never replay a write or force native status, stock or billed counters.

## Partial handover (approved option A)

One order may have several submitted DNs. Pharmacy may select a nonempty
subset of complete, ready prescription lines. With A and B ready and C
unavailable, the first DN delivers A and B only. C remains open on the same
SO, including after payment and logout. A second DN delivers C only. This
does not authorize splitting the quantity within one prescription. No new
invoice, receipt, SO or stock movement for already delivered lines.

Use exact SO item and MR identity, not SKU, row position or parent delivery
percentage. Reconcile submitted DN quantities and native SO line counters
before each handover. A draft, uncertain write, return, cancellation, relink,
unexpected fraction or conflicting evidence requires review of affected
lines, never automatic redelivery. Prove the absence of competing writes
before permitting submission. Aggregate stock demand for selected lines
only, including free items. Shortage on an unselected line cannot block
other verified lines. Never show an unavailable item as delivered.

Proposed defaults, separate from the partial-delivery decision: bill an
authorized ordered Lab without inferring completion; never issue stock for
procedure consumables already consumed; no Payment Entry for zero payable
balance. Prove the corresponding native billing and service completion paths
before enabling these cases.

## Proof before rollout

* Pinned ERPNext `controllers/status_updater.py:50–62` checks order-level
  delivery and billing. `accounts/doctype/sales_invoice/sales_invoice.py:700–720`
  does not update delivery via a non-stock SI. Test service-only native skip
  delivery and mixed goods-only DN separately. Never skip all delivery for
  mixed orders. If services keep the mixed order open, stop and resolve the
  native service completion mechanism before posting. Do not attest to Lab
  fulfillment just because a Lab was ordered.
  Specifically, `stock/doctype/delivery_note/delivery_note.py:167–188` and
  `controllers/status_updater.py:616–640` sum all SO item quantities, not
  just stock lines. With one consultation and one drug unit, delivering
  only the drug yields 50% if nothing else has been delivered. Evaluate
  separate native service-only delivery evidence for mixed orders by
  authorized staff after actual completion; never assign it to Pharmacy.
  This extra document and its author are not yet approved.
* Check SO reserved quantity separately from actual stock and Stock Reservation
  Entries. Do not change global settings. Prove no stock movement at SO,
  Pick, SI or payment; exactly one deduction on DN with balanced native ledgers.
* Test both sequences and simultaneous staff submissions, duplicate SO/SI/DN,
  stale versions, revoked access, same SKU across patients, loss of response,
  and unauthorised users. Verify native billed amounts and MR counters once.
* First validate offline and read existing metadata. Present missing native
  rights, field mappings and reservation effects before granting or migrating.
  Use only backed-up UAT 18093, separate synthetic visits and actual Clinic
  sessions for approved live tests. Leave the user’s Dec 21 fixture untouched.
  No production activation, broad roles, privileged proxy or Core edits.
