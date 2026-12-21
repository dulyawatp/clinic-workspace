# Pharmacy preparation with a native Pick List

Use a Delivery-purpose Pick List for preparation, not a Delivery Note draft
before payment. Continue to issue stock only at actual handover, as specified
in [payment-first dispensing](2026-12-21-payment-first-dispensing-design.md).
No Patient Reader or new invoice access is included.

## Identity and native access

Add optional `Pick List Item.custom_medication_request` Link to Medication
Request at level 2, without backfill, automatic copy, print or report display.
Match the exact child link, not a medication name, SKU or patient name.
Keep unrelated Pick Lists usable without that field. The alternate approach
of matching by SKU cannot distinguish two prescriptions for the same product.

Offer `Clinic Pharmacy Pick List Link` as a separate opt-in supplemental role.
It provides Pick List level 2 Read/Write and the native level 0 owner-only
Read prerequisite, not standalone access to other users' Pick Lists.
Recipients must already be eligible Pharmacy staff with Stock Manager.
Their field access spans every Pick List they can already access. Do not
expand the existing Delivery Note supplement or standard roles. Verify no
unrelated fields share the level before installation. Preserve all prior
permissions. Cashier gets no Pick List Read.

## Evidence and limits

An authenticated Pharmacy session on UAT could read the synthetic Bin and
validate one unsaved manual Delivery Pick List with `picked_qty=1`, without
a Customer or Sales Order. `before_save` retained the row. No insert, submit,
stock movement, reservation, delivery, or accounting effect was proven.
The installed Delivery Note Item has `against_pick_list` and `pick_list_item`.
Prove both with an exact MR and invoice child before live handover.

Only after backup and native permission checks, test creation, independent
readback and explicit submit through Pharmacy UI. Verify stock and ledgers
are unchanged and review cancellation, concurrent picks, unfulfilled
quantities and lost responses before relying on preparation. No automatic
retry, deletion or cancellation. A Pick List is not a receipt or evidence
of physical delivery. Do not issue a partial service bill.
