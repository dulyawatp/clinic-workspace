# Native receiving and cashier checks — 1 January 2027

## Starting state

Private UAT still served `523cbc94`. The site date was 1 January 2027,
with one applicable fiscal year ending 31 December 2027. Neither the
accounting nor the stock freeze date blocked the test date. Both synthetic
lots were enabled and unexpired. Pharmacy had native read, write, create
and submit permission on Purchase Order, Purchase Receipt and Serial and
Batch Bundle. The tested clinic admin had no Purchase Receipt read, create
or submit permission. These checks alone do not prove a UI or RPC denial.

In a separate Chrome session, the synthetic admin selected the Administrator
workspace and opened `/clinic/pharmacy/receive` directly. The PHA-05 guard
displayed “Permission denied” and the receiving surface was absent. The
browser allowed only login, session bootstrap and pinned page assets, not
business RPCs. This proves navigation denial, not server-side submit denial.

## Sequential stale receipt submission

Pharmacy created a fresh five-unit PO at THB 5 per unit and a linked manual
receipt draft split 2 + 3 across two existing lots. Session A held the
posting confirmation. A second session for the same operator saved 1 + 4
on that draft. After independent native readback and a fresh verified
backup, A submitted the original version once. The server returned HTTP
409 `STALE_VERSION`. Session C reopened the 1 + 4 draft; its signed version
matched the edited document, not the version A submitted.

All 45 monitored checks matched immediately before and after the stale
attempt. The order remained 0% received. No stock movement, invoice or
ledger posting resulted. Five backup manifests and 20 file checksums were
verified. An initial login check stopped before any order request, and a
queue check stopped one backup preparation before stale submission. Neither
caused a business retry. This was sequential, not a concurrent posting test.

Of 45 monitored checks, 38 were unchanged since the last allowance restore.
The seven remaining digests matched after substituting prior values in
memory only: name, modified and to_rename on four GL and two stock ledger
entries; modified on three appointments; and idx on one each of Purchase
Order, Batch, Item and Serial and Batch Bundle. No balance, appointment
status or lot quantity change was needed to reproduce the earlier digests.
This comparison does not identify the process that changed the metadata.

## Cashier handover prerequisites

The original synthetic cashier and a different dual-role operator could
both list one specified settled THB 500 patient transfer. Each had native
non-share Payment Entry write and linked invoice, company and customer
read. The invoice was Paid with zero outstanding and one exact appointment
link. A pharmacy-only operator could also see the Payment Entry and had
write on it, but lacked the linked invoice and company reads. Clinic UI
filtering does not establish native Payment Entry isolation.

Explicit Payment Entry print was false. The installed Frappe
`frappe.www.printview.validate_print_permission` accepts document read
or print. No role change is justified by that flag alone. These were
read-only checks, not proof of history search, printing, attachment,
collector deactivation or interrupted-payment recovery.

Offline candidate `abb1eb97` applies only the 21-file `dadaeba` change to
`523cbc94` (matching stable patch ID), including `runtime/visit_settlement.py`
and the whitelist test. Typecheck and native build passed. App: 5,172 passed;
Clinic and site template: 11,624 passed, 41 skipped; Photos: 2,352 passed,
14 skipped. Independent review found no blocker to synthetic UAT. This was
not a deployment.

## Cashier history deployment

The same private UAT subsequently switched from `523cbc94` to `abb1eb97`.
The offline backup verified 15 files, 895 tables, six sequences and 70
site members. The relay was interrupted for about 147 seconds. The 45
monitored checks matched before shutdown, before reopening and after
reopening. All ten services ran, with all four prior containers stopped.
The private, host and backend checks each returned HTTP 200 for three
routes and matched seven asset hashes. These are service and integrity
checks, not proof of a successful cashier transaction or a restore drill.

## Two-operator receipt lookup

The original cashier opened Payments from the role home. The different
dual-role operator selected Cashier and opened Payments from the cashier
workspace. Each searched once by the same synthetic payment number in a
fresh Chrome session, selected the matching row, and saw the original
invoice, THB 500 transfer and enabled receipt and file-selection controls.
The operator blocked unrelated card requests, so this does not validate
the unpaid invoice list, appointment queue or finance preview.

Before the first search, two Batch indices and one PO index changed.
Restoring only those values in memory reproduced the prior hashes. A fresh
baseline then matched after both searches across all 45 checks and the
separate receipt, File and Access Log evidence. The invoice and payment
each had two balanced GL entries; the payment ledger amounts were +500
and −500, with no stock entries for either document. No payment, receipt
print or upload was requested by these search runs.

## Medication without charge

Both installed Medication Linked Item rows were billable. In the installed
Marley `medication.py`, `update_item_and_item_price` disables an existing
linked Item when it is non-billable (lines 95–122); `insert_item` also
initializes a newly created non-billable Item as disabled (line 145).
The installed `patient_encounter.py:541–550` linked-item search excludes
disabled Items. Clinic's `runtime/cashier_estimate.py:443–451` separately
withholds issue when the handoff contains a no-charge medication.
Switching an existing medication to non-billable is therefore not a safe
way to test free dispensing. No medication was changed. Mixed and wholly
free native posting remain unverified; a missing price is not a free line.
