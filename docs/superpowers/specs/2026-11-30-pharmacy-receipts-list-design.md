# Pharmacy receipts list

## Goal

Pharmacy staff can find and reopen their work without remembering a supplier delivery reference. Today the native Receive stock screen starts with item lookup and offers an exact delivery-reference lookup inside the form. It does not show saved drafts or posted receipts.

## Approach

- **List first (recommended):** Keep the existing Receive stock destination and make it open to a searchable Receipts list. A separate **New receipt** action opens the existing form. This supports both resuming interrupted work and finding an older receipt.
- **Recent receipts beside the form:** Smaller change, but leaves finding older receipts and switching between draft and posted work unresolved.
- **Improve exact lookup only:** Useful as a fallback, but still makes staff know a reference before they can browse.

## Design

- Default to **All receipts**, showing drafts and posted receipts together, with **Drafts** and **Posted** filters and no date cutoff. Label the status on every row, show the most recent records first, and paginate. Search by receipt ID, supplier, or delivery reference. Show receipt ID, supplier, warehouse, posting date, and total with currency. Describe multiple warehouses honestly rather than picking one.
- Open the exact native ERPNext Purchase Receipt. Lead the review with item, warehouse, quantity, unit purchase cost, and total. Label **Draft · Stock unchanged** or **Posted · Read-only**. Reopen eligible drafts with the existing post safeguards. A receipt outside Clinic's supported posting workflow remains viewable read-only if permitted, with a clear explanation rather than a silent missing action. Keep **Back to receipts** and restore the current search, filter, and page. Keep unrelated purchase-order status out of direct receipt review.
- Keep the existing **New receipt → Save draft for review → Post receipt** behavior. Saving a draft does not move stock. Posting updates the same receipt ID. On confirmed post, that record is no longer a draft and is findable under **Posted**. Opening, searching, and filtering never post stock.
- Respect native Frappe document and field permissions for the enrolled Pharmacy account. Do not grant access, bypass receipt validation, or widen which receipts Clinic can post. Keep the exact-reference lookup as a recovery fallback. Preserve the separate sample and purchase-order workflows.
- Use the existing Clinic visual system and Impeccable. On desktop, provide a compact list; on phone, prioritize receipt ID, supplier, status, and amount without horizontal scrolling. Keep Thai and English labels, keyboard navigation, and distinct loading, empty, no-match, and unavailable states.

## Acceptance

- On a fresh visit to Receive stock, **All receipts** is selected; drafts and posted receipts can be distinguished by their labels and narrowed with status filters. A user can find a saved draft, open it, and return to the same list context on phone, tablet, and desktop. A posted receipt opens read-only under the same ID, without needing its delivery reference.
- Only permitted data is visible; opening a receipt and browsing the list leave native records and stock unchanged. Existing draft, recover, and post behavior continues to pass regression checks.
- Validate locally before requesting UAT deployment. Verify the installed list with the ordinary Pharmacy role and existing fictional posted receipt `MAT-PRE-2026-00001`, without creating or posting a receipt during that check.

Quantity by warehouse, batch and expiry visibility, replenishment, and dispensing remain separate follow-up work. This pass does not add receipt editing, cancellation, or returns.
