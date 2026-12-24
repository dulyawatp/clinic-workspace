# Pharmacy: manual lot selection and outstanding picks

## Decision and scope

Pharmacy chose A: keep preparation separate from delivery, explicitly select
the physical lot, and account for stock already being prepared. Preserve
the invoice-based handover design: no Sales Order, no split quantity within
one Medication Request, no billing dependency on Pick List, full settlement
before Delivery Note. Do not enable stock reservation, add privileges, SQL,
locks, background cleanup or a second inventory ledger.

## Approaches

- **A (chosen):** extend the existing outstanding-pick check to the selected
  item, warehouse and batch. This is a Clinic UI availability check, not an
  exclusive reservation across ERPNext clients.
- **B:** automatic allocation can change lots, split a row or skip allocation
  for already-picked rows. It does not guarantee the selected physical lot.
- **C:** native manual picking alone allowed two simultaneous drafts of two
  units each against two physical units in UAT. No Submit was attempted;
  this is not evidence of negative stock or duplicate delivery.
- **D:** selecting only at delivery loses separate preparation tracking.
  Native reservation from Pick List requires a Sales Order Item in the
  installed release and does not fit the current workflow.

## Pharmacy experience

For batch-tracked medication, choose the warehouse, then an authorized lot
per prescription line. Show lot, expiry, quantity, outstanding picks and
remaining pickable units in stock UOM. Distinguish physical stock from
native availability net of reservations. Never present unknown as zero.
When demand exceeds supply, show the shortage and zero pickable units;
do not silently substitute another lot. Changing selection invalidates
review. Start with no lot selected even for a single option. In group mode,
changing a lot clears that line's selection and group confirmation, not
other lines. Select-all never chooses lots. Preserve untracked stock and
independent selection of ready lines.
Do not enable serialized items as a side effect.

Save Draft and Submit remain separate. A saved draft counts even if its
browser closes; it does not expire automatically. Show the confirmed lot
and expiry again at handover, not a second editable selection. Do not
expose other staff, patient, competing pick or bundle identifiers.

## Quantity and write boundaries

Use native `get_batch_qty` with item, warehouse and batch. Keep its default
reservation and expiry behavior. Check Batch and warehouse access and field
visibility independently. Retain the existing aggregate Bin check. Attribute
each outstanding row once, by verified direct lot or corresponding bundle.
Keep the existing Bin calculation (`stock_qty - delivered_qty`) unchanged
for ordinary stock. For lot demand count active drafts at `stock_qty` and
submitted rows at `picked_qty`
minus `delivered_qty`, in stock units. Ignore
cancelled and fully delivered quantities. Do not double count reservation
overlap or infer lot availability from a warehouse total. If attribution
cannot be proved, report availability as unavailable for the affected stock.

Group selected demand by item, warehouse and lot. Exclude no rows on create,
only selected draft child IDs on Submit and selected submitted child IDs on
handover. Always add the whole selected demand back once. Two competing
drafts of two against two prevent either from proceeding until reconciled;
do not choose a winner. Recheck permissions, quantities,
expiry and selected identities at the existing fresh-read boundary. Use
native manual Pick List fields and let ERPNext create its bundle on Submit.
Keep Sales Invoice → Delivery Note mapping with exact invoice and pick child
links. Let the native controller derive the outbound bundle; verify persisted
allocation, not equality of bundle IDs. Historical status uses posted facts,
not today's lot eligibility. Read back uncertain results; never replay.

## Approved recovery

Pharmacy may explicitly delete a linked draft or cancel a submitted,
undelivered Pick List. Show the action appropriate to the document state
and native permission, with the exact item, lot where applicable, warehouse
and quantity for confirmation. Do not require available stock to undo a
pick: an expired or overcommitted lot is a reason to release it.

Recheck current access, request, pick and child identity, revision and
absence of delivery before native Delete or Cancel. Refuse stale, unrelated,
partially delivered or delivered picks. Never delete a submitted document,
reverse a delivery, change payment, or manually adjust stock. Recompute
availability from native state and allow re-picking after confirmed recovery.
Keep cancelled history distinct from active picks. Never auto-release,
retry an uncertain write, or touch unrelated test drafts.

## Acceptance

Verify read-only quantity evidence first. Do not enable tracked writes until
the full Pick List and Delivery Note path has been verified.

Test a 2-unit lot with 4 units in drafts, own-row exclusion, same-lot grouped
demand, different lots, expiry-day behavior, partial delivery, hidden picks,
revocation, ambiguous reservations and stale confirmation. Verify ordinary
stock, one delivery per selected group, one decrement and no duplicate bill.
Check Thai/English on mobile and desktop. Before activation, prove concurrent
Clinic UI behavior on authorized synthetic fixtures: when two otherwise
valid requests each consume the same last units, only one may save. A
later refusal at Submit alone does not meet this criterion. Reconcile native
documents and ledgers. Preserve the two existing UAT drafts untouched.
