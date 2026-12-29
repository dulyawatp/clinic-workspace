# Reception patient contact UAT — 28 December 2026

**Result:** The ordinary Reception registration, directory search, profile,
edit and clear paths passed on the existing private UAT with a synthetic
patient. Clearing a Patient field is not deletion from linked records.
This is not production approval or completion of all Reception acceptance.

## Release and controls

- Target tree `550a1402d73dc28504f6e283a1d8271309cf6d0e` is the deployed
  D3 tree plus the scoped runtime, app, deployment and test changes from
  `0801b53`, `9e96951` and `f83a752`, not the full development branch.
  Checked 1,479 source blobs, 293 mounted files including 10 UI files.
- Branch checks: Clinic 11,408 passed / 41 skipped, Photos 2,353 / 14,
  app 4,805 passed. A Manager navigation assertion missed a finance request
  once; isolated and full reruns passed unchanged. Target checks: Clinic
  11,185 / 41, Photos 2,352 / 14, app 4,716 passed. The target archive
  initially lacked Git metadata required by the Photos repository-boundary
  test; initialized an isolated repository and reran without source changes.
  Typecheck and native build passed for both. Existing scoped lint findings
  remain; no new diagnostics on the reviewed UI paths.
- Compared all 35 role reviews before and after drain: 22 applied, one
  closed, 12 expired pending with no dispatch evidence. No replay or cleanup.
  Verified 14 backup artifacts including database (894 tables, six
  sequences), sites archive (61 members), queue Redis, old assignment
  marker and deployment evidence. No restore drill or cache Redis backup.
- Backend start to route publication took 36.84 s. Relay stop intent to
  restart completion took 360.53 s. D3 web exited 137 during the controlled
  stop, not flagged OOM. The scheduler process check initially failed
  because Docker required PID in the process list. Confirmed the relay
  was still stopped and no start intent existed; validated the scheduler
  with default `docker top` output before opening ingress.
- Backend, web, worker and scheduler running, zero restarts. Private,
  host TLS and backend TLS checks returned HTTP 200 with seven
  asset hashes matching. The backup baseline matched before provisioning.

## Authority and business results

1. Native check-only showed one new Editor grant: unconditional Patient
   Write at level 0. Applied, rechecked, then activated the 29-entry
   catalog and matching marker. The prior 28 entries were unchanged.
   Staff memberships were unchanged during provisioning.
2. Synthetic Reception initially had Patient Read/Create, no Write/Delete.
   The staff editor offered Editor. One Clinic UI confirmation added only
   Editor and preserved the profile. Native Write became true, Delete
   remained false, and User Version count increased from one to two.
3. A fresh Reception session registered one patient with distinct mobile,
   telephone and email. Patient, Customer and Contact counts each rose by
   one. One Contact linked to the Patient and Customer; both phone rows
   and one email row had the expected respective primary flags. No linked
   User. Each contact search independently found the same profile.
4. One edit replaced surname and all three contact values. All three new
   searches returned the same profile. Native Patient, Customer and Contact
   identities remained stable. Customer name followed Patient. Patient and
   Customer each gained one Version. Contact now had
   four phone rows and two email rows, one primary per contact field.
5. A separate edit cleared only telephone and email. Searching by mobile
   showed the same Patient with mobile preserved and both fields blank.
   Native readback matched. Patient gained another Version. **Contact
   retained the previous primary telephone and email**. A separate
   readback matched the original and replacement values across all four
   Contact phone entries and both Contact email entries.
   Do not use this edit as a request to erase contact data everywhere.
6. User and Email Queue counts stayed at 24 and five. Full User and Dynamic
   Link digests changed during the browser sessions. No User `modified`
   timestamp advanced after registration; the two Dynamic Links modified
   since registration matched the Patient and Customer. DocShare stayed
   at 44 rows with one User share
   modified since cutover and no Patient shares. Sales/Purchase Invoice,
   Payment Entry, GL, Payment Ledger and Stock Ledger digests matched the
   pre-cutover baseline.

## Mobile duplicate review

Reception first verified the cleared profile by its unique mobile. One fresh
registration submit with that mobile, a distinct synthetic surname and no
telephone or email showed one masked mobile candidate and a visible review
notice. No acknowledgement or second submit was sent. The submitted name
matched zero Patients. The ordinary `clinic_ui_patient_registration_operation`
store stayed at 18 rows, with zero matching the site, actor, create kind
and new operation key. Patient, Customer and Contact counts stayed at 17,
17 and 39. All 17 monitored baseline entries, including the accounting
and stock digests, matched before and after the review.

## Shared email and intentional duplicate confirmation

After service recovery, Reception searched for an unused synthetic email
and registered a first Patient. A second registration used that email
with a different name and mobile. The review showed one masked email-only
match for the first Patient. Reception explicitly confirmed once with
the same registration payload and operation key. A fresh search returned
exactly the two expected profiles.

The ordinary operation count went from 18 to 19 to 20. One committed
receipt per key referenced its corresponding Patient. Patient, Customer
and Contact counts each increased by two overall. The two Patients had
distinct Customers and Contacts. Digests of the first Patient, Customer
and Contact matched before and after the second registration. No User
matched the address. User and Email Queue counts stayed at 24 and five.
Invoice, Payment Entry, stock and accounting ledger digests were unchanged.
This case did not test simultaneous submissions or replay.

## Cashier PDF cache header retest

On the same release, a Cashier and a Pharmacy user in their Cashier
workspace each opened the previously issued synthetic certificate once
through Clinic UI. The template was disabled. Both PDF responses returned
HTTP 200 with `Cache-Control` containing `private` and `no-store` and no
`public` directive. Both print tabs opened. Both 11,469-byte PDFs matched
the earlier issued copy byte for byte. The 17 monitored baseline entries
were unchanged. This verifies the response and print tab, not a physical
printer. **Audit persistence failed across the restart described below.**

## OrbStack restart and recovery

At about 21:28 Bangkok time, the operator restarted OrbStack during the
initial email search, before the browser forwarded a registration. No
submission intent existed. MariaDB reported a clean shutdown and readiness.
Docker reassigned the database IP. The `db` alias resolved to the new
address. The backend, worker, scheduler and internal Mailpit had not
restarted automatically; the web server could not resolve its upstream.

After approval, the operator isolated ingress and reused the same pinned
containers, volumes, site and release. No restore, migration, site config
change or role reapplication was performed. The backend passed the route
barrier in 21.28 seconds. All 17 monitored baseline entries matched the
pre-interruption snapshot. There were still 18 registration operations,
17 Patients and zero matches on the proposed email and mobiles. A fresh
six-artifact backup was verified before resuming work, including 894 base
tables, six sequences, 61 site archive members and queue Redis. Private
HTTP and both TLS checks returned 200 and matched seven asset hashes.
The worker was idle, queues empty and scheduler running at final check.

**Open audit issue:** Access Log remained at five rows after the next
scheduled deferred insert run at 22:20 Bangkok time. No rows were found
for the two pre-restart PDF opens, and the Access Log queue was empty.
Installed Frappe queues these inserts in cache Redis, not queue Redis.
Cache Redis saved an RDB on shutdown, but its data directory is on
`tmpfs` with no persistent mount. Startup logs did not show an RDB load.
This is consistent with losing unflushed audit entries; there was no
pre-restart queue snapshot to prove their presence. No audit rows were
backfilled and no PDF was reopened to manufacture evidence. Resolve and
verify audit durability before production.

## December 29 follow-up: 140-character global search

On the existing private UAT running A4 tree `cd98ffb842075d1fed65d0a00f72dc1420e47380`,
Frappe accepted the complete synthetic email unchanged. It had a 64-character
local part and a 62-character subdomain under `example.test`. The controller
rechecked the 14 backup artifacts and the 18 monitored entries before writing.

Reception opened global search from the top bar in English at 1440×960
and Thai at 390×844. Both returned zero results before registration.
After registration, both returned exactly one result matching the opaque
reference independently resolved for the new Patient under Reception's
permissions. Each context sent the full address in one native search POST.
No fallback or exact query in the inspected URLs or browser storage was
observed. This does not assess server logs or browser internals.

Staff submitted one registration through Clinic UI with a unique synthetic
mobile and no telephone. The UI acknowledgement and committed receipt
matched the independently identified Patient, including receipt checks
against the actor and Patient timestamps. The previous 20 operations
were unchanged (17 committed, three pending). No retry was made.

Readback found one new Patient, Customer and Contact, two Contact links,
one primary mobile and one primary email. No invitation was requested.
User count and the monitored Portal User, Call Log, Email Queue, financial
and stock records were unchanged. After both matched searches the worker
was idle, queues empty and all ten services running.

## Outstanding

Live checks did not cover identical mobile and telephone,
stale/uncertain edits, permission revocation or shared Contacts.
The identical-number case was not submitted: a failed native Contact
save can leave a pending registration operation even if the Patient
transaction rolls back.
