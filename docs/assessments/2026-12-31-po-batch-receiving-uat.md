# PO batch receiving — private UAT

On selective tree `66971def`, the Pharmacy account could read both
open orders and their exact children through the parent. Both rows were
automatic-batch items. One already had two linked receipt drafts; neither
draft was used. The enabled manual-batch stock item had one visible,
enabled, unexpired batch. The native over-receipt allowance was zero
on the site and on the observed items.

The installed ERPNext `make_purchase_receipt` implementation accepts
`args.filtered_children`, maps the selected child to `purchase_order_item`
and derives pending quantity from the order and prior receipts. This was
source inspection, not an acceptance test of manual-lot mapping.

Before changing configuration, in-memory substitution of the earlier
invoice and payment `idx` values reproduced both table digests. Of 90 GL
rows, the prior 84 matched exactly and the six invoice and payment entries
reconciled by document, account, supplier and amount. The other 25 baseline
fields and 16 supplemental datasets matched.

After verifying a new online database and site backup, the operator set
only `clinic_ui_po_receipt_submit_enabled` to JSON `true` via Frappe
site configuration. The exact expected configuration digest, owner and
mode, worker and scheduler copies, read-only web socket configuration,
Pharmacy batch permissions and all 44 monitored fields matched on a
separate check. Three private routes returned HTTP 200.

This enabled the automatic-batch submit path, not manual lot allocation.
No receipt was submitted, role changed or stock posted by this step.

## New automatic-batch order draft

After a separate backup and read-only form review, Pharmacy created
one synthetic order through Clinic UI (HTTP 200). Its ID matched the
native draft. The single child had 5 Nos at THB 5, total THB 25, with
the company's default warehouse. No existing order rows changed.
Only Purchase Order and Purchase Order Item changed among the monitored
datasets. No receipt linked to the new draft. This is not submission.

## Automatic-batch order submission

After a new verified backup, a separate Pharmacy session reviewed the
same draft. One Submit returned HTTP 200. Native readback confirmed the
same order, child and submitted revision with status `To Receive and Bill`.
The warehouse Bin's ordered quantity increased from 36 to 41 Nos and
projected quantity from 41 to 46. Physical stock remained 5 Nos worth
THB 125. No receipt, batch, Stock Ledger or GL entry was added.

The first comparison flagged Item changes. The order item's last purchase
rate was THB 5. Substituting its prior THB 25 in memory reproduced the
entire previous Item digest. No database value was reset and the order
was not resubmitted.

## Automatic-batch receipt draft

After a fresh backup, Pharmacy previewed the submitted PO through Clinic
UI. The preview created no receipt. A separate session selected the same
child and saved once (HTTP 200). Independent readback found one receipt
with the exact delivery reference and one linked row, 5 Nos at THB 5.
The draft was eligible for submission. Only Purchase Receipt and Purchase
Receipt Item changed. The PO still showed zero received, and the draft
had no Batch, bundle, Stock Ledger or GL entries.

## Automatic-batch receipt posting

Before posting, the PO `idx` changed from 0 to 1. Substituting 0 in
memory reproduced the previous full PO digest. The PO revision was
unchanged. A new verified backup captured the current state.

Pharmacy reopened the draft by PO line and delivery reference in a
fresh Clinic UI session. The read-only review changed no monitored data.
One separate confirmation returned HTTP 200. Native readback and a
second independent check verified:

- The same receipt and PO were `To Bill`. The selected row received
  5 of 5 Nos and the PO showed 100% received, zero billed.
- One enabled Batch had a 365-day shelf life from the posting date.
  Its inward bundle contained one 5-unit entry. The receipt row,
  bundle and single Stock Ledger entry linked to the same transaction.
- Physical quantity increased from 5 to 10 Nos, ordered quantity fell
  from 41 to 36, projected quantity remained 46 and stock value increased
  from THB 125 to THB 150.
- Two GL entries debited inventory THB 25 and credited Stock Received
  But Not Billed THB 25. No purchase invoice or payment was created.

This covers one full automatic-batch receipt. It does not establish
partial receipt, concurrent submissions or manual lot acceptance.

## Manual-batch item order draft

The first read-only run stopped before opening the browser because the
existing synthetic item used a different identifier prefix. The test
operator accepted that exact identifier for the manual case only. The
second review found no existing match and did not create an order.

After a separate verified backup, Pharmacy saved one new PO draft
through Clinic UI (HTTP 200). Native readback matched its identifier,
revision and single item, 5 Nos at THB 5. Only the PO and its child
table changed. No receipt was linked. This did not test submission or
manual lot allocation.

## Additional manual Batch

The first backup precheck stopped before creating a backup folder.
In-memory substitution of the two synthetic
items' prior `idx` values reproduced the earlier Item digest. A new
verified backup covered the current state.

The manual item tracked expiry with zero shelf-life days. Pharmacy
entered an expiry date in Clinic UI; ERPNext supplied the manufacturing
date from the site date. One create action returned HTTP 200, and
independent readback matched the enabled Batch at zero quantity with
no serial/batch entries. Only Batch changed among the monitored tables.
Both unexpired lots were selectable. No receipt was saved in this step.

## Manual-batch item order submission

After a separate verified backup, Pharmacy opened the same draft in a
fresh Clinic UI session. The read-only review did not change the monitored
data. One Submit returned HTTP 200. Independent readback matched the
submitted revision, original child and THB 25 total. The PO was `To
Receive and Bill`, with zero received and no linked receipt.

Ordered and projected quantities each rose from 0 to 5 Nos. Actual
quantity and stock value stayed at zero. Only the PO, its child and the
target Bin changed. Neither Batch changed. Manual allocation and receipt
posting still require acceptance on the new release.

## Linked manual lots: deployment, not receipt acceptance

The existing private UAT now serves selective tree `c1d35075` in place
of `66971def`. Before downtime, in-memory substitution reproduced the
prior PO digest (`idx` only) and the prior ledger digests for two GL
entries and one stock entry (`name`, `modified`, `to_rename` only).
The automatic receipt still accounted for 5 Nos and THB 25. No database
rows were adjusted to reconcile the snapshots.

Source recovery capture preceded shutdown. The offline backup verified
15 files, 895 tables, six sequences and 70 site archive members. The
old scheduler exited 143 and web exited 137; neither reported an OOM
kill. Backend and worker exited 0. The relay was down for 146 seconds.
All 30 recorded actions had paired receipts. Ten services were running,
the four replaced roles had exited, and the queues were empty.

Three routes returned HTTP 200 and seven asset hashes matched through
the backend, private web and HTTPS host. The 28 baseline and 16
supplemental checks matched. The 45 cutover and 25 recovery tests ran
offline; no live restore was performed.

The first read-only Pharmacy browser check stopped at `manual-preview`.
Independent readback found 0% received and no linked receipt rows.
This run establishes neither successful allocation nor posting.

## Manual linked draft: 2 + 3 Nos

The diagnostic run received HTTP 200 for preview. The browser check
expected the generic review heading, which the manual path replaces
with a lot-specific heading. Only the test driver changed. Pharmacy
then selected the submitted PO line, reviewed 5 Nos at THB 5 and
allocated 2 and 3 Nos to the two existing batches. The read-only
review left the PO at 0% received with no linked receipt rows.

After a separate verified online backup, Pharmacy repeated the review
and clicked Save Draft once. HTTP 200 and the saved screen matched.
Independent readback found one draft Purchase Receipt with one item
linked to the exact PO child, one draft bundle and two batch entries.
The PO remained 0% received. No other monitored rows changed, including
Bin, Stock Ledger Entry and GL Entry. This does not establish draft
editing, fresh-session reopen or submission.

## Manual linked draft: reallocation and reopen

Pharmacy reopened the saved revision in a fresh session. Before editing,
the submitted PO's `idx` changed from 1 to 2. Restoring only that value
in memory reproduced the previous table digest. The checks below used
the exact new digest without exempting `idx` from later comparisons.

With a separate verified backup before each edit, Pharmacy changed the
allocation from 2 + 3 to 1 + 4, then back to 2 + 3. Each edit saved once.
A fresh session after each save confirmed the quantities without writing.
The receipt, child, bundle, PO links, batches, delivery reference, 5 Nos
and THB 25 were preserved. All three signed revisions were distinct;
only the version differed between the original and final UI responses.

The first observer rejected changed timestamps and voucher links. The
pre-edit dump and ERPNext validation path explained the changes: the
receipt and bundle shared the new posting time, while replacement entries
carried the preceding bundle time and linked to the receipt. Read-only
verification reconstructed the original hashes and checked both edits
without repeating either save. The 45 monitored datasets showed no
unrelated changes or stock or accounting movement. The restored draft
was eligible for Submit; this is not posting or concurrency acceptance.

## Manual linked receipt: native posting

Before posting, only the manual PO's `idx` changed from 2 to 3.
Substituting 2 in memory reproduced the prior PO digest. After a fresh
verified online backup, Pharmacy reviewed the final draft and confirmed
posting once. HTTP 200 passed the response check, but the browser failed
its subsequent posted-screen check. No second submission was attempted.

Independent native readback confirmed one linked submitted receipt.
Both receipt and PO were `To Bill`: 5 Nos received (100%), 0% billed.
Actual stock rose from 0 to 5 Nos, ordered fell from 5 to 0, projected
remained 5 and stock value rose from THB 0 to 25. One stock ledger entry
recorded +5 Nos and THB +25. Both batches used batchwise valuation;
the warehouse FIFO queue was empty. Two GL entries debited inventory
and credited stock received but not billed by THB 25 each.

The initial observer mistook a new receipt reference on an existing
Batch for a new Batch. The two existing batches now held 2 and 3 Nos.
The first retained its earlier reference; the second had previously
had none. In-memory substitution of the prior quantities, modification
times and second reference reproduced the full prior Batch digest.
Read-only reconciliation passed all 45 monitored checks, with no
additional Batch, linked invoice, payment or unrelated monitored change.
This verifies the native posting, not the immediate confirmation screen.

### Fresh-session posted receipt recovery

Pharmacy searched for and opened the same posted receipt in a fresh
Clinic UI session. The read-only check matched the original intent,
receipt, PO child, both lots (2 + 3 Nos) and THB 25. Neither Save nor
Submit was available. The browser made zero business writes. Repeating
the independent 45-check readback produced the same evidence digest.
This establishes recovery by reopening, not what the first session
displayed immediately after confirmation. No submission was repeated.

## Partial receiving: separate order established

A later readback of the manual receipt still passed the 45 checks.
The receipt's prior digest was reproducible by substituting its former
`idx`. The GL digest was reproducible with the old entry names,
modification times and rename flags. The stock ledger entry had a new
name. Its original modification time was unavailable: economic and
voucher checks passed and unrelated rows matched, but the change was
not proven to be metadata only. Both snapshots were retained. The new
PO checks used the exact later snapshot.

Pharmacy created and submitted a separate automatic-batch PO for
5 Nos at THB 5 each, using a verified backup before each action. Each
action returned HTTP 200 once. The new order was identified by comparing
matching order names before and after Save, then checking the browser
result, child and revision. Draft creation added only the order and
one child. Submit changed only those records and the target Bin:
ordered 36 → 41, projected 46 → 51, actual 10 Nos and value THB 150
unchanged. The order was `To Receive and Bill`, zero received, with
no linked receipt. This establishes the order, not partial receipt.

### First receipt: 2 of 5 Nos

Pharmacy previewed 5 available and reviewed 2 without saving. The first
backup preflight stopped at the queue check before creating any backup.
After all three queues were empty and the worker was idle, a verified
backup preceded one Save Draft (HTTP 200). Only a receipt and its item
were added. A separate verified backup preceded one Submit (HTTP 200).

The exact PO line showed 2 received and 3 remaining, 40% received and
0% billed. The PO remained `To Receive and Bill`. One automatic Batch,
one bundle and one entry were added. A single stock ledger entry
increased quantity by 2 and value by THB 10. Actual stock rose to 12,
ordered fell to 39, projected stayed 51 and value rose to THB 160.
Inventory debit and stock received but not billed credit were THB 10 each.

A fresh Pharmacy session opened the posted receipt and previewed the
same PO child with 3 Nos available, without business writes. Repeating
the 45-check readback reproduced the same evidence digest. The second
receipt and final PO balance are separate acceptance steps.

### Second receipt: 3 of 5 Nos, completing receipt of the order

Before the second receipt, substituting only the former `idx` values
in memory reproduced the earlier PO, first receipt and Item digests.
The second review used the exact current snapshot, the PO revision
after the first receipt, the same child and a distinct delivery note.
Pharmacy previewed 3 available and reviewed 3. Separate verified backups
preceded one Save and one Submit, each HTTP 200.

| Check | First receipt | Second receipt | Combined |
| --- | ---: | ---: | ---: |
| Nos received | 2 | 3 | 5 |
| Stock value increase (THB) | 10 | 15 | 25 |
| Inventory debit (THB) | 10 | 15 | 25 |
| Stock received but not billed credit (THB) | 10 | 15 | 25 |

The two receipts had distinct automatic batches, bundles and stock
ledger entries. Four GL entries balanced. The final Bin held 15 Nos,
36 ordered and 51 projected, with value THB 175. The PO was `To Bill`,
100% received, zero remaining and 0% billed. Fresh read-only UI recovery
opened the second receipt and confirmed 5 received on the same PO child.
The 45-check readback reproduced the same digest after reopening.

The item and global over-receipt allowances were both zero and the site
had no override role configured. This case did not attempt excess
receipt or establish nonzero tolerance, concurrency, invoicing or payment.

### Native allowance release — deployment only

The same private UAT now serves selective tree `dc58a236` (14 files
over `c1d35075`, from `10d8b97` and `6a81c57`). The native build and
typecheck passed. Candidate results: app 5,130 passed; Clinic 11,509
passed, 41 skipped; Photos 2,352 passed, 14 skipped.

Before shutdown, the two partial receipts had new ledger identifiers.
In-memory reconciliation reproduced the prior GL, Item and receipt
digests. Both stock movements still matched their quantities, valuation,
balances and links, but the original full SLE digest was not recovered.
All 27 unrelated SLEs and 94 unrelated GL entries matched using voucher
type and number. The new baseline used exact current records.

The drained backup verified 15 files, 895 tables, six sequences and 70
site archive members. The private relay was interrupted for about 149
seconds. All 45 checks matched before shutdown, before reopening and
after reopening. Ten services ran; the four old containers remained
stopped. Three routes returned HTTP 200 through each of the private,
host and backend checks, with seven matching asset hashes. This was not
a restore drill or a test of excess receipt. No Item allowance changed
during deployment.

### Initial zero-allowance control on `dc58a236`

Pharmacy saved and submitted one 5-unit PO, then saved a 6-unit automatic
receipt draft. Each step returned HTTP 200. One receipt submission returned
HTTP 417. Fresh readback found the identical draft and the same PO child,
with no quantity received. The 45 monitored values matched the pre-submit
snapshot, including 29 stock ledger entries and 98 GL entries. No retry.

The browser did not capture a specific exception class. This release's
sanitizer maps receipt HTTP 417 to generic validation. The evidence shows
no posting effects but **does not prove the rejection reason**. The original
draft is excluded from the subsequent six-case matrix.

### Sanitized rejection release

The same private UAT now serves selective tree `523cbc94`, with just the
17-file delta for `fe0a515` and `2f66282` over `dc58a236`. Typecheck and
native build passed. App: 5,157 passed; Clinic: 11,514 passed, 41 skipped;
Photos: 2,352 passed, 14 skipped.

The drained backup verified 15 files, 895 tables, six sequences and 70 site
members. The relay interruption was about 157 seconds. All 45 checks matched
the post-rejection baseline before shutdown, before reopening and after
reopening. All ten services ran, with the previous four containers stopped.
Three routes returned HTTP 200 and seven asset hashes matched through each
of the private, host and backend paths. No allowance changed at cutover.

### Native over-receipt acceptance on `523cbc94`

Pharmacy used Clinic UI for six fresh orders of five units at THB 5 each.
Each receipt was submitted once and reopened in a fresh session.

| Item allowance | Attempt | Automatic Batch | Manual Lot |
| --- | ---: | --- | --- |
| 0% | 6 | Rejected, draft retained | 2 + 4 rejected, draft retained |
| 20% | 7 | Rejected, draft retained | 2 + 5 rejected, draft retained |
| 20% | 6 | Posted | 2 + 4 posted |

All four rejections returned HTTP 417 with only `OVER_RECEIPT_ALLOWANCE`
as the code. The receipt panel showed the approved English and Thai alerts.
All 45 monitored checks matched across each rejected submit, including stock
and accounting. The earlier generic 417 is not counted.

Each accepted PO line recorded 6 received against 5 ordered. ERPNext showed
100% received and 0% billed. Each stock ledger entry added six units worth
THB 30. Together the receipts debited inventory and credited stock received
but not billed by THB 60 each. No invoice or payment was created.

Only the synthetic item's allowance changed, one item at a time, through
native Item saves by the authorized admin. Both were verified back at 0%;
global settings and roles were not changed. There were 24 transaction and
four configuration backups. Before the seven-unit manual submit, the queue
check stopped backup preparation. The prior hashes matched after accounting
for `idx` changes alone in memory. A fresh baseline and verified backup
preceded the single submit. This does not establish concurrency safety.
