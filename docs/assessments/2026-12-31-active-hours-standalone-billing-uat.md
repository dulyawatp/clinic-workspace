# Active schedules and standalone receipt billing — private UAT

## Selective release

The existing private UAT moved from tree `64bc271` to
`647cec9c86a6f669d781fc41553bebed1ce22fd1`. The candidate applied the
`app/src` and `frappe-apps/clinic_ui` changes from `2b32dc1`, `9f7de1a`
and `e80cd1e` only. It is not branch HEAD. External Lab validation, the
linked Encounter lookup refactor and changes to Clinic Photos were not
included. No migration, site creation, permission change or proxy
configuration change.

Candidate checks: app typecheck and native build succeeded; 5,060 app
tests, 11,483 Clinic tests (41 skipped) and 2,352 Photos tests (14
skipped) passed. Package manifest SHA-256 (302 files)
`2428af8aad991c16c37669df93cf476cb6c200f020f0fc3a0ec280d8cac87940`;
UI manifest of hashes (10 files)
`7c20aa443499c5a6bb6a2bcb59c9fd7e765491b86a8ed80baaf2d4517e48165b`.

After stopping the private relay, scheduler, web and worker, the operator
verified empty job and deferred queues, no other site DB connections,
and a fresh offline backup. It covered 895 tables, six sequences, 70 site
archive members and a checked queue snapshot. All 14 artifacts verified
against manifest SHA-256
`279d7efe25200c9864303f1a540a4c4c3f19f2f99371cf99dc11f5ced9cebfef`.
The previous web and scheduler exited 137 and 143 respectively; neither
reported OOM or a runtime error. The previous backend exited 0. Retained
the stopped source for recovery; no restore was performed.

The replacement backend started behind the route barrier. Private checks
preceded relay restoration. The interval from relay stop intent to start
completion was 145 seconds. All ten services were running, with an idle
worker, scheduler process and empty queues. Three shell routes returned
HTTP 200, with seven asset hashes matching per check, over the internal
route and through private HTTPS from the host and backend. All 28 baseline
fields matched before shutdown, in the backup and after restoration.
External Lab remained empty without a Workflow or role assignments.

## Pharmacy — receipt discovery only

After a separate verified online backup, the synthetic Pharmacy user
opened six distinct submitted, unbilled, standalone Purchase Receipts in
Chrome through Clinic UI. Native line read access and Purchase Invoice
read/create permission were confirmed. Each detail supplied its exact
receipt name and revision as the invoice source and displayed the preview
action. The operator did not invoke preview, save, submit or payment.
All six remained unbilled and the 28 baseline fields were unchanged.

This closes the [deployed action gap](2026-12-31-native-functional-checkpoint.md)
for these six single-line sources only.

## Clinic Admin — append with existing appointments

After a fresh verified backup, a synthetic administrator opened the exact
practitioner, service unit and unshared schedule. The initial read-only
check expected storage order on screen. It stopped without sending an
add. The operator was corrected to check weekday/time order in the UI and
preserve the native child order check separately.

The four existing intervals matched. After review, one confirmation added
Friday 18:00–18:30, duration 30 minutes, capacity one. The response was
HTTP 200. A fresh authenticated administrator session saw all five rows.
The native comparison confirmed one additional child (36→37 site-wide),
the intended modifier, unchanged original child identities, values and
order, and unchanged practitioner links and other schedules. The dataset
of all 20 appointments, including the nine for this practitioner, matched
its pre-save hash. Only the schedule and slot datasets changed among the 28
monitored fields. The interval remains in place. This was not a test of
57 slots on UAT, editing or cancelling hours, or concurrent booking.

## Pharmacy — native Purchase Invoice previews

With the accepted schedule change as the new baseline, a separate backup
was verified. The Pharmacy user opened each of the six receipts and
requested one preview per receipt in Clinic UI. All six returned HTTP 200.
The server responses matched independently collected receipt revisions,
child identities, company, supplier, item, quantity, UOM, rate, currency
and total. The operator also checked displayed facts; child IDs and source
revisions are response checks, not visible fields. These were single-line
THB sources.

All 28 monitored fields matched after preview, including the two existing
Purchase Invoices and nine Payment Entries. No invoice was saved, submitted
or paid in this check. Multi-line, posting and settlement acceptance remain
separate.

## Pharmacy — one standalone draft

After the six previews, one synthetic single-line source was selected
for a separate draft test. A fresh online database and site backup verified
against manifest SHA-256
`39f06929b25b3611f92292b3fc0b57fffb37933bb9f912becb90ce5ff08c14de`.
The receipt was submitted and unbilled, with no existing invoice links
by receipt or child. The supplier was enabled, the synthetic bill number
unused and the bill date matched the site date.

Pharmacy reviewed the full quantity and amount again through Clinic UI
and confirmed once. The UI showed a saved unpaid draft (HTTP 200). Its
identity and revision matched the independent native readback. Exactly
one Purchase Invoice and one child were added. The draft belonged to the
acting Pharmacy user, had `docstatus=0` and `update_stock=0`, and matched
the source and child, supplier, company, bill number and date, item, UOM,
quantity, rate, currency and total.

Existing invoice rows and the receipt were unchanged. No payment, GL,
Payment Ledger, Stock Ledger, Bin or Serial and Batch Bundle change was
detected. The invoice count rose from two to three; Payment Entries
remained at nine. This check ended at draft. Do not repeat the Save.

## Pharmacy — post the same invoice without payment

After a new verified backup (manifest SHA-256
`5c4d93932f90706613d1eb114965077e54e5cb64b1fbacd04b104320169850bd`),
a separate Pharmacy session opened the exact draft. The stored draft
already showed the full outstanding amount, but there were no voucher GL
or Payment Ledger rows yet. The operator checked the source quantity and
rate, bill, revision, posting period, write/submit rights and the UI's
Submit action before a single reviewed confirmation.

Clinic UI returned HTTP 200. The same invoice advanced to `docstatus=1`,
Unpaid, THB 5 outstanding. Its new revision matched the independent
readback. The receipt became Completed and 100% billed. Two GL entries
debited Stock Received But Not Billed and credited the supplier payable
for THB 5 each. One Payment Ledger entry matched the invoice and liability.
Stock Ledger, Bin, bundles and Payment Entries were unchanged. Only the
target invoice, receipt, their children and the two ledger datasets
changed among the monitored fields. No payment was initiated in this step.

## Pharmacy — partial and final supplier payments

The synthetic Pharmacy user used the previously exercised native Cash
mapping in THB. No bank transfer was made. Both confirmations were through
Clinic UI in separate sessions. Each had a separate verified backup,
read-only bill and method check, unused reference and exclusive intent.

The first pre-payment check stopped **before** any payment intent. Only
the target Purchase Invoice's `idx` had changed, from 0 to 1. Substituting
0 in memory reproduced the original invoice dataset digest. The other
27 fields, invoice revision, THB 5 outstanding and net payable matched;
no payment allocation existed. Frappe's `model/utils/link_count.py:36–46`
samples document links and `:72–86` increments parent `idx`. The scheduled
job's last execution was 07:16:17 Bangkok time, between the backup at
07:12:44 and detection at 07:17:14. This is consistent with link counting,
not proof of the cause. The original backup was retained. No database
repair or general `idx` exception was applied. A new exact snapshot and
backup were verified before the first confirmation.

| Confirmation | Outstanding and net payable | Native status | New GL / Payment Ledger rows |
| --- | --- | --- | --- |
| THB 2 | 5 → 3 | Partly Paid | 2 / 1 |
| THB 3 | 3 → 0 | Paid | 2 / 1 |

The second session used the verified first payment and updated invoice
revision. Each confirmation returned HTTP 200 and matched one submitted
Payment Entry, one full allocation to this invoice, zero unallocated
amount, a payable debit, an equal Cash credit and a negative Payment
Ledger entry. Both revisions advanced. The final independent read matched
two distinct payments and references totaling THB 5. No stock, bundle,
receipt or unrelated posting changes were observed. All ten services were
running. No payment or confirmation should be replayed.

This establishes single-line standalone receipt settlement, not
multi-line billing, recovery after lost payment responses or concurrency.

## Multi-line receiving — UAT configuration

The Pharmacy user's native readback (`stock-receipts.log:1`) checked
read permission and one child row on all ten visible receipts, with zero
writes. The existing one-row
entry form cannot create the multi-line source needed for a billing test.
The Pharmacy actor had native Item create and Purchase Receipt create,
read, write and submit permissions, but the deployed application also
required site switches for Item creation and the delivery workspace.

Before changing configuration, 26 of 28 monitored datasets still matched
the settlement snapshot. Changing only the target invoice's `idx` from 3
back to 1 in memory reproduced the prior invoice digest. The 76 GL rows
outside the invoice and its two payments matched the pre-posting digest.
The six voucher rows matched their accounts, supplier payable, THB
amounts and submitted state, with `to_rename=0`. Installed ERPNext's
`gl_entry.py:473–490` can rename temporary rows and change `modified`.
This is a possible explanation, not proof of the exact changes to all
six rows. No records were repaired or replayed.

After a fresh verified database and site backup, only the following
site-local settings were enabled on the existing private UAT:

- `clinic_ui_purchase_stock_item_create_enabled`
- `clinic_ui_delivery_receipt_workflow_enabled`
- `clinic_ui_delivery_receipt_draft_enabled`

The three booleans apply to eligible site users, not just the test
account. They do not grant ERPNext permissions. The archived configuration
matched all other keys and values. Common configuration, file ownership
and mode, monitored business data and permission datasets were unchanged.
Broad Batch master writes and the Doctor finish hook remained off.
Activation alone is not acceptance of Item creation, multi-line receiving
or invoice posting.

### Pharmacy browser readback

In two fresh Pharmacy sessions, Clinic UI returned HTTP 200 for both
options requests. The enabled Set up product form matched the option
counts (seven item groups, 239 units) and native stock, purchase and
sales defaults. New receipt opened the delivery workspace. Record delivery
became enabled after a read-only item search, selection and local form
entry. Neither form was submitted. Nonessential background reads were
blocked by the test operator, so this is not a full page integration
test. The post-check matched the configuration and all monitored data.

### Two stock items for the standalone delivery

Pharmacy created two synthetic consumables through Clinic UI, with a
separate verified backup, form check and single Save for each. The first
was independently reconciled before the second. The operator explicitly
cleared the native sales default and left stock and purchasing enabled.

Each readback matched one Pharmacy-owned Item and one UOM Conversion
Detail (`Nos`, factor 1). Effective valuation was FIFO. Neither item had
opening stock, a sales price, serial tracking, Batch tracking or expiry.
No Item Price, Batch, Bin or ledger entries were added. This step did not
receive any goods.

### Two-line draft — not accepted

The Pharmacy form passed a read-only check for two untracked items
(2 × THB 5 and 3 × THB 7). A separate verified backup preceded one
Record delivery action. The request returned HTTP 417. Readback found
no receipt with the delivery reference; all 28 monitored datasets and
the supplemental Item, Batch, permission and bundle checks were unchanged.
The action was not repeated. No posting or supplier invoice followed.

On the deployed `647cec9` build, the native new-document default matched
the actor's and Buying Settings' buying price list. All eight submitted
receipts for this supplier and company had `buying_price_list` as their
only populated excluded header field. On the six standalone receipts,
the ordinary price-list helper accepted the pricing facts, but the
delivery review rejected the header at `delivery_receipts.py:179` in
read-only checks. This demonstrates a compatibility gap, not a captured
traceback for the failed Save. The HTTP status alone cannot establish
whether another validation also failed.

## Pricing compatibility release — private UAT

Selective tree `66971def35639c8cd9f1094014d476943e4fc35f` applies only
the delivery pricing fix and tests from `b690738` to `647cec9`. The
302-file package differed only in `endpoints/delivery_receipts.py`; all
ten UI files were retained. The reviewed implementation reuses the
ordinary receipt validation for the actor's native buying default and
includes validated pricing facts in the review and change checks.

Before switching, the operator captured the running C+B roles and
verified a drained 15-file backup (manifest SHA-256
`48b8da48d013d1a24218c0ce19cfd91178ea9cb566476e6a54bb9360608e11e9`).
The original private relay was restored after offline checks. The stop
and start completion receipts were 160 seconds apart. All ten services
were running; the four previous application roles remained stopped.
All 28 baseline fields and 16 supplemental datasets matched. The three
approved switches remained enabled. No proxy change or migration was
performed.

With the Pharmacy identity, a read-only backend check using the full
posted-receipt recovery helper accepted all six standalone receipts:
four ordinary and two with bundles. A preliminary lower-level probe
without the workflow's bundle timing context had rejected the two
bundled receipts; that probe is not the posted recovery path. Neither
check wrote business data. These are backend checks, not a browser Save.
The failed delivery reference remained absent and was not replayed.
Creation and posting were not part of that read-only check.

## Two-line draft after the pricing fix

On `66971def`, Pharmacy used a new synthetic delivery reference after
confirming that the failed reference was still absent. A fresh online
database and site backup was verified before the new action. The
read-only form check passed, followed by one Record delivery action in
a fresh Clinic UI session. The Save and automatic status read both
returned HTTP 200. The reopened draft had the same two ordered native
child IDs as the Save response and the independent ERPNext readback.

| Stock unit | Quantity | Unit cost (THB) | Amount (THB) |
| --- | ---: | ---: | ---: |
| Nos | 2 | 5 | 10 |
| Nos | 3 | 7 | 21 |

Exactly one standalone Purchase Receipt (`docstatus=0`) and two child
rows were added. The native buying default validated, the total was
THB 31, and existing receipt rows were unchanged. Only the two receipt
datasets changed among the 28 baseline and 16 supplemental checks.
Neither Item had stock history. This establishes draft creation, not
stock posting, supplier billing or settlement. Do not repeat the Save.

## Posting the same two-line receipt

Before posting, one Item `idx` changed from 0 to 1. Substituting its
prior value in memory reproduced the exact earlier Item digest. The
trigger was not established. A fresh backup captured the updated state.
Pharmacy reopened the draft and reviewed it for posting in Clinic UI.
The read-only rehearsal stopped at confirmation. In a fresh session,
both status reads agreed on the document, ordered children and versions.
One Post receipt action returned HTTP 200 and the posted UI matched.

Independent readback found the original receipt submitted as `To Bill`.
Two child-linked Stock Ledger Entries and two Bins showed first inward
movements of 2 Nos (THB 10) and 3 Nos (THB 21). Two GL entries debited
inventory and credited Stock Received But Not Billed for THB 31.
The initial comparison flagged Item changes. The two last purchase
rates were now THB 5 and THB 7. Restoring only those values to zero
in memory reproduced the exact pre-posting Item digest. No stored
records were edited during reconciliation. Other monitored records matched, with
no Purchase Invoice, payment or Payment Ledger change. Do not post again.

## Two-line supplier invoice preview

Before preview, the receipt revision was unchanged and substituting
`idx=0` for `1` in memory reproduced the previous receipt digest. The
GL and Stock Ledger dataset digests also differed from the posting
snapshot. The receipt’s current quantities, values, accounts and links
reconciled; all other rows in those tables matched. No cause is assigned
to the differences. A new backup captured the current state.

Pharmacy opened the same `To Bill` receipt in Clinic UI. Preview returned
HTTP 200 with both source row IDs, 2 × THB 5 and 3 × THB 7, total THB 31.
The rendered lines matched. There were no existing invoice links to the
receipt or either row, and the monitored datasets matched after preview.

In a new session, Pharmacy reviewed and saved one draft (HTTP 200).
The displayed invoice and the native readback agreed on the saved ID
and the response revision matched ERPNext. Exactly one draft and two
ordered lines were added, each linked to its own receipt row. The total
was THB 31 with `update_stock=0`. No other monitored dataset changed,
including the receipt, stock, GL, Payment Ledger and payments.

## Two-line supplier invoice submission

After a separate verified backup and read-only review, Pharmacy confirmed
the same draft once in Clinic UI (HTTP 200). The native invoice ID and
revision matched the response. Both invoice row IDs and receipt links
were preserved. The receipt became `Completed`, 100% billed, with
THB 10 and THB 21 billed against the respective rows.

The invoice was `Unpaid`, outstanding THB 31. Two GL entries debited
Stock Received But Not Billed and credited supplier payables for THB 31.
One Payment Ledger Entry reflected the liability. `update_stock=0`;
there was no invoice stock entry or payment reference. Stock balances,
stock history and other monitored records outside the expected changes
matched. This verifies invoicing, not settlement. Do not submit again.

## Partial supplier payment on the two-line invoice

One Item `idx` had advanced from 1 to 2. Substitution in memory
reproduced the prior Item digest. No stored value was changed to
reconcile the snapshots. A fresh backup captured the new state.

Pharmacy reviewed the THB 31 invoice and the native Cash account, then
recorded one simulated THB 10 payment through Clinic UI (HTTP 200).
One submitted Payment Entry allocated THB 10 to the invoice. Two GL
entries debited supplier payables and credited cash; one Payment Ledger
Entry reduced the liability by THB 10. The invoice became `Partly Paid`.
The outstanding amount and net payable were both THB 21. Stock and
unrelated monitored rows matched. No external transfer was initiated.

## Final supplier payment on the two-line invoice

After a separate backup and read-only review, Pharmacy used the same
Cash account and a distinct reference to record the remaining THB 21
once through Clinic UI (HTTP 200). The final payment added two balanced
GL entries and one Payment Ledger Entry reducing the liability by THB 21.
The two submitted Payment Entries allocated THB 10 and THB 21 to the
same invoice. ERPNext showed `Paid`, zero outstanding and zero net
payable. Stock and unrelated monitored rows were unchanged.

The result screen no longer offered another payment, and a separate
read returned `can_pay=false`. No duplicate request was sent. This
checks the paid state, not concurrent or replayed requests. Both payments
were simulated on private UAT; no external transfer was initiated.
