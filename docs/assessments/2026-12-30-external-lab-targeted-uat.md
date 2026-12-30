# External lab: targeted installation on the existing private UAT

**Result:** One empty `Clinic External Lab Request` DocType and two
unassigned roles were installed. No site-wide migration, role assignment,
Workflow activation, provider configuration or clinical write. This is
not F08, AT-09 or V3-AT-05 acceptance.

## Release and backup

The release was based on `b1e9d87`, not branch HEAD. From `e8a31f0` it
took the three DocType files, role setup and pre-sync hooks only.
The separate report folder hooks remained absent. All ten UI files were
unchanged. The selective Git tree is `64bc271433684a5b71c399c150376aabfa544631`;
the 302-file package manifest SHA-256 is
`442c5a8cf0a92fa9081b1deec422d78b6bf81df9418baeaa0378f07ef029d1fc`.

The selective tree passed 11,384 Clinic Python checks (41 skipped),
2,352 Photos checks (14 skipped), and 39 offline cutover checks. The
initial role test expected a branch-only folder hook; the selective
test instead asserted both folder hooks were absent. The initial Photos
run lacked a Git root and had an empty line in a fork test. After
initializing the candidate Git root, both focused checks and the full
Photos rerun passed; the fork output cause remains unconfirmed.

With ingress, scheduler and workers stopped and queues drained, the
backup covered 894 tables, six sequences, 70 site archive members and
the queue snapshot. All 14 artifacts verified against manifest SHA-256
`d1e0496fa82c29067e6edcc74caf7414fbedcef68fd06f1c6bac8f130fe9d61b`.
No restore was performed. This backup predates schema creation.

## Native installation and independent readback

On the isolated replacement backend, the operator verified package,
site configuration and owner marker. A synthetic enabled System Manager
with native Role create permission ran the approved setup once, then
`frappe.reload_doc("clinic_ui", "doctype", "clinic_external_lab_request")`
without force or permission reset. One targeted import and explicit
commit completed. Native DDL may commit independently.
Fresh read-only sessions verified the following before and after reopening:

- Exactly one new table, zero tracking records, four metadata fields,
  correct controller, and no Workflow. Both roles were enabled, custom
  and had Desk access off. Stored and effective DocPerm matched all
  17 flags per role. Doctor has read/write/create; Reception read/write.
- Neither role had assignments. The five tested accounts (Clinic Admin
  with System Manager, Doctor, Reception, Cashier and Pharmacy) lacked
  read, create, write, delete, submit, share, export and print on the new
  DocType. These are negative DocType checks, not a test of assigned
  practitioners, row-level isolation or browser access.
- All 18 baseline entries and 15 additional dataset digests matched,
  including appointments, encounters, orders, files, user permissions,
  role assignments, invoices, payments, GL, payment and stock ledgers.

All ten services were running on the new release or unchanged supporting
infrastructure. Scheduler present, one idle worker and queues empty at
readback. `/clinic`, `/clinic/appointments` and `/clinic/reception/checkout`
returned 200 on the private path and through the HTTPS proxy from the host
and backend; seven served asset digests matched per path.

## Remaining gates

The targeted import is not a full fresh-install or repeated migration
test. Do not revert to a package missing the controller after DDL.
Before staff access, qualify the site provider choices, linked-order and
practitioner isolation, private results, corrections and state transitions.
The existing appointment attachment is not a received or reviewed order.
