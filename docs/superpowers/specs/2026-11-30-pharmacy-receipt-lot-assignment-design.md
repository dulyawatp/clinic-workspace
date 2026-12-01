# Pharmacy: find receipts and assign lots

## Job and approach

Ordinary Pharmacy staff start from the **supplier's delivery note** and record the items that actually arrived. Keep the list-first **Receive stock** workspace: staff reopening a receipt usually remember the **item and supplier**, not its ID. A delivery may have several item codes and mix ordinary and batch-tracked stock. A purchase order is optional, not the starting point. Everything staff do is in React; the supplier's delivery note is the source reference for a native **Purchase Receipt**, not an outbound ERPNext Delivery Note. The warehouse-first **Batches & expiry** report remains a separate, read-only stock view.

## Find the delivery

- Lead with **Search item name or code** and an optional **Supplier** filter. Scope the result to both when provided. Keep **All receipts** (default), **Drafts** and **Posted**. Exact receipt ID and delivery reference remain shortcuts; neither is required.
- Lead each result with supplier and the matching item(s) and quantity in its unit. Also show date, delivery reference, warehouse (or **Multiple warehouses**), and status. Keep the ERPNext receipt ID secondary. If one supplier delivered the same item twice, the delivery reference, date and quantities help distinguish them.
- Open the exact ERPNext receipt and show **all** its items; highlight matches without hiding other lines. **Back to receipts** restores supplier, search, status, page and focus when the row still exists.
- Search the authorized receipt set, not just the visible page. Match child item data only when native document and field checks permit it. Hide inaccessible data and ensure it cannot alter search hits, ordering, counts or pagination. A bounded partial search must not claim a final no-match.

## Record delivery, then post stock

1. **Record delivery:** Capture the supplier, delivery-note reference, and all received item rows. Keep the receipt unposted while lots and expiry dates are checked. Verify which incomplete allocations ERPNext can persist and reopen on a draft before offering that save state. Do not create placeholder lots or post stock to hold a place.
2. **Assign lots and post stock:** Reopen the same draft, finish the allocation on each tracked row, and review all lines. **Post receipt** submits the native Purchase Receipt once, after ERPNext validates all required allocations. There is no earlier stock posting and no later posting just for the lot assignments.

| Place | Fields and behavior |
| --- | --- |
| Receipt header | **New receipt** until saved, then native ID and **Draft** or **Posted · Read-only**. Supplier and supplier delivery reference are prominent; show company, native posting date and default destination warehouse. One warehouse is the normal case; show line overrides only when needed and supported. |
| Optional purchase order | If available and permitted, link the exact native PO and line to the received row. Show outstanding quantities and permitted price facts. Staff enter what actually arrived, not the order quantity; ERPNext validates linked quantities. Do not assume ordinary Pharmacy has PO access. |
| Without a purchase order | Add each delivered item and enter quantity and unit purchase cost where supported. Do not substitute a selling price. Keep native company, currency and buying validations. |
| Item line | Item name/code, received quantity and unit, destination warehouse if different, purchase cost and currency. When purchase and stock units differ, show the conversion and express the lot allocation total in the native stock unit. Do not pretend an unverified conversion works. |

## Assign lots under the item (approved 2026-12-01)

Only batch-tracked lines show **Add lot** and the assigned quantity, e.g. **6 of 10 boxes assigned** and **4 boxes still to assign**. Stack the same fields on phones. Keep Thai and English labels and keyboard entry; associate errors with the affected lot.

- **Item setup required:** If the delivery identifies a lot but the item is not batch-tracked, explain that batch tracking is not set up; do not show an empty lot picker as the answer. Pharmacy can resolve setup in React only when native permissions and validation allow it. Preserve unfinished receipt entries during setup; never silently convert an existing item or retroactively change a posted receipt.
- **Use existing lot:** Search permitted lots for this item. Show lot ID and existing expiry before selection. Enter the allocated quantity; expiry is read-only here. Do not restrict inbound lookup merely because a lot is not already stocked in the destination warehouse.
- **Create lot:** Enter a lot identifier and the expiry date when ERPNext requires it. Show manufacture date when needed for the native shelf-life rule. Respect native naming settings, duplicate checks and create permissions; do not silently create or reuse a Batch master through a permission bypass.
- **Same printed lot, different expiry:** Flag the mismatch. If both dates are correct, use distinct ERPNext Batch IDs; do not combine stock or overwrite the old expiry. Retain the printed reference only through a verified field or an explicitly approved site field; do not assume the standard Batch model has a manufacturer-lot field.
- **Before posting:** Lot quantities must be positive, in the native allocation unit, and add up to the quantity accepted for the item. Let the native controller decide whether a given batch and date are valid; make errors actionable without inventing a new clinic rule. Serial-tracked, rejected quantities, quality inspection and other exceptional flows must not silently pass as ordinary receipts if not supported.

## Save, edit and review

The React **Edit lots** workflow on an existing draft was approved on 2026-12-01: reopen the saved split for the same receipt line, change the selected batches or their quantities, then **Save draft** without posting. Reopen the same receipt to verify the saved result. This approval covers the design, not live test writes.

- **Save draft** adds no stock. Keep the same receipt ID on **Edit draft**; authorized staff can correct the current receipt's quantities and lot assignments. Verify what can be safely persisted on an ERPNext draft before promising that an incomplete allocation can be saved and resumed.
- Staff can edit or remove an item row on the draft. Removing it removes only that line and its allocations from the receipt, not the PO line, Item, or Batch records. Keep the other lines unchanged.
- Review supplier, delivery reference, PO if linked, date, destination, items, quantities, purchase totals and all lot allocations before **Post receipt**. Preserve native version, duplicate-delivery and uncertain-response recovery safeguards; do not offer a blind retry.
- Posted receipts stay read-only. Editing an existing lot's expiry is a **separate authorized Batch action**, not part of receipt editing; it affects that lot in every warehouse.
- React presents the workflow; Frappe/ERPNext own Purchase Receipt, Purchase Receipt Item, native Batch and Serial and Batch Bundle records, permissions, validations and stock effects. Use the bundle for multiple allocations on one eligible item line; keep ERPNext technical names out of ordinary entry copy. Verify the controller and permissions on the pinned release before promising support for creates, edits or posting.

## Removing an assignment vs deleting a Batch (approved 2026-12-01)

- All staff actions take place in React. On a draft, **Remove from receipt** removes an allocation from the working copy, not the Batch. Offer Undo before saving. For a 10-unit line split 6 + 4, removing 4 leaves **6 of 10 assigned · 4 remaining**. Keep the received quantity at 10 unless staff explicitly confirm **Change received quantity to 6**. Otherwise reassign the remaining 4 before saving the split.
- Do not save an empty split. If the last allocation is removed locally, offer Undo or selection of a replacement; retain the previously saved assignment until a valid edit is saved. Posted splits are read-only.
- Keep **Delete lot record** separate in React lot details. Require native Batch Delete permission, identify the exact item and Batch before confirmation, and honor ERPNext's linked-record checks at execution. Never delete a Batch as a side effect of removing an assignment. Inline **Create lot** likewise requires native Batch Create permission; correcting shared expiry is not a receipt-line edit.
- Acceptance: reopen a fresh draft and change 6 + 4 to 7 + 3 on the same line; verify removal, Undo, explicit quantity reduction, and rejection of an empty or invalid save without altering the persisted draft or leaving orphan allocations. The standalone 6 + 4 native posting on UAT proved neither these edits nor the React workflow.

## Acceptance before release

- Find a receipt by item and supplier without its ID; distinguish two similar deliveries; reopen the exact draft with all items; verify restoration and inaccessible-item search behavior.
- Start from one fictional supplier delivery note with multiple item codes, including one ordinary row and one tracked row split `6 + 4 = 10`. Verify what can be saved before allocation is complete, zero draft stock movement, same-ID edits and item-row removal, and one native posting with the correct balances for all remaining rows. Cover optional PO links separately with native access and outstanding quantities. Reject `6 + 2` and `6 + 6` at posting and test different-expiry conflicts, applicable unit conversion, denied Batch actions, and duplicate submission protection.
- Check Thai and English phone/tablet/desktop use. Keep non-batched receiving and posted read-only views intact. No implementation or UAT operation is authorized by this design alone.
