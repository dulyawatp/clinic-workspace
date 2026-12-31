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
