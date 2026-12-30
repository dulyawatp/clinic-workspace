# A10 — Non-stock procedure billing on private UAT

## Scope and release

The one-time replacement on the existing private site uses tree
`012f8d96796890ea730dc36dea97497587223e20`. The previous tree was
`69f10d7f1f4e1064d310e51d9dec24cc8b6f4dd1`. The selected delta is
`dc63bea` and `d92fec4..349d6bd` under `app/src` and `frappe-apps/clinic_ui`
only. An independent reconstruction matched all 1,878 tracked blobs and
modes. The rejected first candidate was never deployed.

The release includes the customer-resolved native price list and preserves
authorized native procedure names through billing. It does not include
the unrelated staff savepoint or payment history changes. It does not
enable the legacy procedure writer, mark treatment performed, move stock,
receive funds or change roles. No site migration or production rollout.

## Offline evidence

- Native build and workspace typecheck passed on the selected tree.
  App: 5,004 passed. Clinic: 11,350 passed, 41 skipped. Photos: 2,352
  passed, 14 skipped. These counts are for the selected tree, not HEAD.
- Chrome synthetic checks at 390 and 1,440 px in Thai and English:
  16/16 after fixing the Admin input's UTF-16 truncation. These covered
  Admin review and isolated Cashier snapshot rendering, not a sale.
- The workspace is not fully green: proxy capability tests failed three
  assertions for `write.purchase_order.edit` on the pre-A10 baseline as
  well. Root lint encountered nested Biome configs in ignored work areas;
  clean baseline checks also have existing formatting and lint failures.
  Neither check substitutes for a native UAT transaction.

## Same-site replacement

All 37 offline cutover checks passed. Initial preflight stopped on a busy
worker. After the queues emptied, the operator reconciled the original
intent before stopping ingress. The old web container exited 137 after
the stop timeout, with no OOM or restart and only its logs writable.
The database and queues were drained before taking the backup.

The backup included 894 tables, six sequences and 70 site archive members.
All 14 artifacts were verified; manifest SHA-256:
`0bc74a1b2c2582e1d38c1fc99e9a654f61013d35c43ed5ed5ecf327cb1d22a2c`.
This was checksum and content verification, not a restore exercise.

The replacement package contained 298 files including ten generated UI
assets. Mounted bytes, backend import locations, owner marker and site
configuration matched. All ten services were running after 112.3 seconds
of maintenance. The clinic shell, appointments and checkout returned HTTP
200 via the private, host and backend routes; seven asset hashes matched
per route. Private TLS verification passed. Both the original baseline and
the additional 22-table comparison matched before business testing.

## Functional acceptance

The synthetic Clinic Admin selected an existing non-stock sales Item
and Item Group through the deployed UI. The exact template name
`UAT A10 ทำแผล + dressing / 10%` and settings matched at EN 1440
and TH 390. Reception also saw two available times for a synthetic
patient. No appointment was booked.

**First release: blocked on creation.** One Clinic UI create request returned HTTP 403.
The test operator retained its one-shot intent. Independent readback found
zero matching templates and no change in the 22 monitored tables. No
retry was made.

The selected staff account passed native Template create/read, Item
document write, field checks, Item Group read, price visibility and
concrete unsaved-template create checks. The site write setting was on.
However, `production_read.authorize_if_selected` rejects current-actor
writes by System Managers outside its existing note-type administration
path, which is also used for print layouts and certificate access.
The only enabled non-owner ADM account with template create and all
required Item and price permissions also held System Manager. The other
three ADM accounts lacked native template create. No account permissions
or site settings were changed. Doctor submission, billing and ledger
effects remain unverified.

## Approved correction

For creation of a Clinical Procedure Template only, holding System Manager
alongside Clinic Admin must not disqualify an otherwise authorized user.
The existing role map is unchanged. A read-only check confirmed that
System Manager alone does not grant ADM on this UAT site. The selected
workspace, fresh account and roles, session epoch, CSRF, site write
consent and native record and field permissions still apply. Practitioner
and lab writes keep their existing policy. The first attempt is closed;
use a distinct synthetic template for the next acceptance run.

## Corrected release and staff readback

`f384fbf` was applied selectively to `012f8d9`. The resulting tree
`d6085013ce08d70a70bcb5fc64140adfec5f15d9` differs in only two endpoint
files and one test file. All 1,878 tracked blobs matched, and the ten UI
assets were byte-identical. Independent review passed. The enrolled
ADM + System Manager case reproduced the denial before the change.
Afterward, 67 focused and 87 related tests passed. On the selected tree,
Clinic passed 11,355 tests (41 skipped) and Photos 2,352 (14 skipped).

The 37 offline cutover checks passed. A fresh 14-artifact backup was
verified before switching versions (894 tables, six sequences, 70 site
members; manifest SHA-256
`9cf0f62afa069f3d3a0431d1878875c320955ca327815f15caaf46e14bb9a263`).
The old web container exited 137 without OOM or restarts; only logs were
writable. All ten services returned after 102 seconds. Private TLS, mounted
modules, three shell routes, asset hashes and the 22-table baseline passed.

**Admin creation passed on UAT.** The same staff account reviewed the
new case at EN 1440 and TH 390. One Clinic UI create request returned
HTTP 200. Independent readback found exactly one template named
`UAT A10B ทำแผล + dressing / 10%`, with the expected owner, description,
Item, Item code, group and native rate. It was enabled, billable, linked
to the existing Item and not stock-consuming. The Doctor account passed
native validation. Only Clinical Procedure Template changed in the 22
monitored datasets; the Item comparison excludes modification metadata.

**Reception booking committed; receipt check inconclusive.** The
synthetic patient had no prior appointment. The selected 22:30–23:30
availability window had no prior booking. The browser verifier stopped at
submission, but the web log recorded one HTTP 200 creation and independent
Reception readback found exactly one matching `Open` appointment at
22:30 with 30-minute duration. Owner, patient, practitioner, company,
department, date and type matched. No replay. The booking confirmation UI
is not certified by this readback.

## Reception, Doctor and Cashier — corrected release

The staff sessions below used Clinic UI through the private TLS endpoint
on the same site. Business writes came from the browser, not Desk or
direct API scripts. Each action below had one HTTP 200 write request.
Separate read-only checks reconciled the persisted records.

| Action | Native result |
| --- | --- |
| Reception Check-in | Fresh UI detail showed `Checked In`. Reception and Doctor read the same appointment and patient links. One check-in witness and an assigned queue position; no Encounter yet. |
| Doctor Save draft | One draft Encounter and one Procedure Prescription for the selected template, one session. Appointment became `Closed`; no Service Request or invoice. |
| Doctor Submit | Same Encounter submitted, with one readable submitted Service Request. Patient, company, practitioner, order group, exact template and Item matched. Quantity 1, `Pending`, invoiced quantity 0. |
| Doctor Publish | One explicit publication acknowledged in the company queue. The published reference matched the appointment. Still no invoice, including drafts. |
| Cashier Issue | One submitted, unpaid Sales Invoice for THB 750, owned by the acting Cashier for the expected Customer. Two unit lines: THB 500 against the appointment and THB 250 against the original procedure Service Request. No duplicate invoice. |

A separate read-only check resolved the Customer's selling price list
and found one applicable price per Item, with the consultation rate
matching the practitioner charge. The browser operator matched the
procedure name in the Cashier queue and detail responses, and verified
the estimate and preview against expected prices in both sessions.
The `10%` in the template name did not apply a discount. After the
review-only session the same five datasets differed from the original
baseline as after publication, with the same row-count deltas. This does
not establish identical contents for those five datasets. Item Price
still matched the original baseline, and no invoice existed yet.

After issue, the Service Request was `Invoiced`, invoiced quantity 1.
Two GL entries balanced at THB 750 debit and THB 750 credit. One Payment
Ledger Entry recorded THB 750 outstanding. A separate voucher check
matched the company, Customer and receivable account across the invoice,
GL and payment ledger. It found zero linked Payment Entry Reference or
Stock Ledger Entry rows. No payment was taken. `update_stock=0`; no
linked Stock Ledger Entry, Stock Entry, Bin, Delivery Note or performed
Clinical Procedure change. No role or User Permission changes.

### Read-only access checks

In fresh Doctor sessions, direct links to Clinic Admin clinical settings
and the Cashier billing queue showed localized permission-denied pages
at EN 1440 and TH 390 (four checks). Only home links were available in
the main area. No business requests were made, and a fresh post-issue
comparison of all 22 datasets was unchanged. These are UI route checks,
not attempts to bypass the UI or invoke a denied write RPC.

The Cashier reopened the same submitted invoice through the invoice
list at EN 1440 and TH 390. Both showed two lines, THB 750 total and
THB 750 outstanding. The 22 post-issue datasets matched after both
reads, and the web log still showed just one issue POST.

**Display limitation:** Reopened invoice lines display the sales Item,
not the procedure template name seen during billing. The separate
stored appointment charge breakdown was unavailable at both widths.
The Cashier lacked native read permission for this appointment, Encounter,
Service Request and template. The `posted` endpoint requires readable
appointment evidence before returning that breakdown. No additional
clinical access was granted. This result verifies reopening the invoice,
not reconstruction of clinical details from it.

### Later baseline check

The first post-issue read did not show an Item or Patient delta. By the
time the separate reopening baseline was captured, the synthetic Item
and Patient each had `idx` 1 rather than 0. The subsequent denied-route
and reopening checks matched that later baseline. Comparing all eight
Item and twenty Patient rows with the pre-cutover backup showed only
those two index changes and one Item's `modified` and `modified_by`
metadata. Substituting the two original index values **in memory only**
reproduced both original comparison hashes under the observer's stated
metadata exclusions. No stored data was changed by the comparison.
The cause and precise timing of the index changes are not established.

### Scope and follow-up

This is one synthetic, non-stock procedure plus consultation. It does
not certify repeated same-Item requests, concurrent issue, negative
permissions on live writes, mixed medication visits or payment. It does
not establish that the procedure was performed or that the site is
production-ready.

The isolated Chrome session reported `HttpOnly` but not `Secure` for the
session cookie. The operator verified the exact session over the pinned
HTTPS origin with private CA validation and no HTTP fallback. The cookie
and configuration were not changed. Verify cookie attributes independently
at the reverse proxy and in a direct browser before production approval.
