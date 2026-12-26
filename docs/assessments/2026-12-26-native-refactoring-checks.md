# Native refactoring: qualification notes

Source inspection and synthetic renderer probes are not transaction acceptance.
The installed versions checked were Frappe 16.54.0, ERPNext 16.52.1 and
Marley Health 16.6.1. Use the existing private UAT after refactoring; do not
use Desk, direct writes or replay a previous uncertain attempt.

## Pharmacy: one receipt, multiple lines

ERPNext `stock/doctype/purchase_receipt/purchase_receipt.py:1551–1685`
maps selected child names, not item codes. The mapper subtracts invoiced and
returned quantities and can omit rows. Passing an empty selection means all
rows. A mapper response is not proof that every reviewed row was included.
`accounts/doctype/purchase_invoice/purchase_invoice.py:686` owns the PO
requirement. Do not substitute a locally cached Buying Settings value.

Acceptance through Clinic UI, using fresh synthetic identifiers:

1. Verify the authorized receipt workflow is available before testing. If
   unavailable, record the missing prerequisite, not a pass. Use a submitted
   standalone receipt with multiple separately identifiable lines. Include
   repeated SKU lines where native receipt validation permits them. Capture
   each child name, quantity, UOM, rate, bundle and current billed amount.
2. Preview all lines; check no write. Change the reviewed source in a
   separate authorized workflow and confirm stale review cannot insert.
   With a fresh review, save once. Match every `pr_detail` back to its
   original parent and line; compare native totals rather than summing
   displayed rates. A draft has no stock, GL or payment ledger effects.
3. Submit once. Check billed amounts individually, balanced GL and the
   payable in the payment ledger. The invoice must not move stock, create
   another bundle or imply payment. Reconcile a lost response by reading
   status; never remap to infer that a write succeeded.
4. Pay part, then the remaining native outstanding. Each payment references
   that one invoice, not its individual items. Check allocation and fresh
   balance after each step, final zero balance, balanced GL, payment ledger
   and no stock movement. ERPNext `accounts/utils.py:2154` recalculates
   outstanding from the payment ledger and updates the voucher.
5. Separately, after the concurrency pause ends, verify competing bill
   numbers for one receipt cannot overbill it. A duplicate bill-number test
   alone does not prove this. Reconcile any unresolved result before retry.

## No-charge medication

The installed Marley `healthcare/utils.py:1289` reads a Medication-level
billable flag, whereas the reviewed source is `Medication Linked Item`.
`healthcare/custom_doctype/sales_invoice.py:set_healthcare_services` does
not establish a corresponding ERPNext free line. A zero estimate is not
posting evidence. Keep the [explicit no-charge contract](../superpowers/specs/2026-12-21-invoice-based-handover-design.md#explicit-no-charge-items):
no forced rate, skipped line, implicit promotion or zero Payment Entry.

## Thai certificate rendering

Frappe `utils/data.py:2513` can add `!important` after a CSS data URL,
before the font format descriptor. The legacy print path calls this code
in `utils/pdf.py:113`. The installed backend also has Sarabun as a system
font. Synthetic wkhtmltopdf output used Sarabun with or without the embedded
declaration. A rasterized sample of the canonical template with the
rewritten CSS displayed `ตัวอย่างเท่านั้น ตั้งแต่วันนี้ ชำระเงิน` legibly.
Text extraction did not preserve that exact string. This probe used
synthetic values and the backend renderer, not the full Frappe print
wrapper or a previously issued File. It does not justify switching renderers.

Check both visual output and text extraction on a **new** synthetic issue,
not just the editor preview. Confirm actual renderer, glyphs, page breaks,
private access, recipient scope and audit. Never rewrite or re-sign an
existing certificate as a font fix.
