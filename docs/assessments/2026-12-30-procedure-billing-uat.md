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
