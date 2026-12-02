# Pharmacy receiving: end-to-end polish

## Intent

Make receiving follow the supplier’s paperwork: identify the delivery, enter the items and lots, save a draft, and review the stock change before explicitly posting. This refines the existing React workspace; it is not a new workflow or visual redesign.

## Approaches

- **Entry and lots only:** Move misplaced controls and clarify blockers without touching draft or posting screens. Smallest change, but leaves the duplicate “review” clicks.
- **End to end (selected):** Also verify confirmed saves automatically with the existing exact read, and make the final confirmation a concise stock summary. That removes unnecessary decisions without collapsing draft save into stock posting. Lead with stock facts rather than the full accounting receipt; keep receipt details available.

## Staff experience

- **Delivery details.** Keep the supplier’s reference first. Reveal the existing fallback lookup beside **Supplier**, then close it after selection. Keep delivery-reference recovery near the reference and visually secondary. Give item search an explicit **Done adding items** action if it remains open for another addition. Use the same Clinic inputs, visual hierarchy and focus patterns as nearby forms.
- **Items and lots.** On the active tracked line, group the remaining quantity and **Add another lot**. Move received-quantity adjustment below the usual path and retain its explicit confirmation for a recount. Distinguish an incomplete split from a complete but unsaved edit. Beside **Record delivery**, name the first actionable blocker and offer a way to focus its field or row. Do not treat a tracked line with no entered lots as an incomplete split when the existing rules allow that draft.
- **Draft.** After a known successful create or lot edit and guard cleanup, perform the existing exact read on the same receipt. Show **Draft saved · Checking receipt…** during the read. If it fails, keep the saved snapshot, show a read-only retry, and do not present the save as failed or send it again. Uncertain writes keep the existing manual, check-only recovery path. On an authoritative draft, label the existing actions **Edit draft lots** and **Review for posting** when available.
- **Posting.** Keep the existing fresh read and stale/conflict checks when opening the review. Put the destination warehouse, item quantities with units, and tracked lot IDs and quantities in the main summary, with available expiry and receipt/cost details accessible without obscuring the stock effect. Keep **Back to draft** and a separate, deliberate **Post receipt** action. A posted receipt remains read-only, with the receipt ID and destination easy to see.

## Boundaries

Preserve Thai/English, touch and keyboard access, one note per native receipt, work already entered on sibling lines, exact lot lookup and authorized Batch creation, and local-only incomplete splits. No added prep step, custom storage, backend/API contract changes, new posting profiles, permissions, or UAT deployment in this polish pass. Never auto-post or automatically retry a write.

## Verification

Use local mock journeys at English desktop and Thai phone/tablet sizes. Prove that supplier lookup returns focus near Supplier; 6/10 prioritizes adding the other four without changing the received count; and draft save leads to an automatic exact read only after confirmed success. Cover a failed verification read, uncertain save, and stale review. Confirm that opening a posting summary performs no stock write and only explicit confirmation invokes submit. Preserve keyboard focus, responsive wrapping and read-only posted behavior.
