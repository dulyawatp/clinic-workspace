# Shared patient receipts

Decision C: cashiers can cover another shift. In the Cashier workspace,
find a settled patient receipt, reprint it or add a private slip. Attribute
each print and upload to the acting user. Do not change the collector, edit
the payment, collect again, expose supplier payments or grant ledger access.

## Approaches

Owner-only (B) prevents handover. Shared print with owner-only attachments
(A) leaves evidence uploads blocked. C covers both. Reuse Frappe's document
authorization, print validator and File lifecycle. Do not grant global print,
write, share, or introduce a second receipt or payment record.

## Permission boundary

Read-only UAT inspection: Clinic Cashier Payment Poster grants non-owner
Payment Entry read/write/create/submit. A Cashier-only actor passed document
read/write for a supplier Pay and another user's Receive; neither passed
explicit print. This is a pre-existing native exposure, not proof that a
submitted amount can be edited. A Clinic-only filter cannot fix direct API
access. Treat native isolation as a release blocker. Verify actual grants,
including combined roles, before changes. Preserve separately authorized
Pharmacy operations.

### Approved isolation extension

The latest decision supersedes the proposed File and DocShare restrictions:
use native private files, parent permissions and authorized sharing first.
The approved Payment Entry hook remains limited to gaps in native role and
User Permissions, which cannot distinguish payment direction (a Select).
No new grants, raw SQL, second ledger or Core patches.

Cashier can handle patient receipts, not supplier payments. Pharmacy retains
supplier payments and the minimum read needed for verified paid dispensing,
not patient collection or access to slips. Combined staff retain the union of
independently authorized duties. Protect both persisted and proposed records.
Distinguish deliberate native shares from unintended access. Preserve the
Clinic receipt checks independently of sharing. If testing demonstrates
unexpected exposure, report the scope and native alternatives before seeking
approval for any new File or DocShare hook. Do not revoke shares automatically.

Manager publication must reconcile the whole authorized source period.
Never authorize a filtered subtotal as complete. If proof is unavailable,
stop publication and block release; this is not a successful Manager test.
No automatic changes to existing shares, permissions or transactions.

Frappe 16.54.0 `www/printview.py:544–558` accepts read **or** print.
Require native non-share document read independently, then call that validator
only for an eligible receipt. Never use a website key, shared-only access or
an ignore flag as a substitute. `core/doctype/file/file.py:197–214` and
`handler.py:241–254` require parent write. Keep that check and private File
create/readback; the uploaded File owner must be the actual actor.

## Workflow

History is separate from unpaid invoices. Search by receipt, invoice, date
and authorized customer identifiers. Display only a submitted Customer
Receive fully allocated to the exact paid, non-return patient Sales Invoice
in the same authorized company, party and currency. Verify patient linkage
from authorized billing evidence, not a new Patient read grant. Recheck
before every operation. No fallback to a generic customer payment when
evidence is unavailable. Preserve native print access logging and original
payment ownership. An uncertain upload must not trigger another upload or
payment. Never expose private file paths in history.
