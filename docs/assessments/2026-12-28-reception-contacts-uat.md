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

## Outstanding

Live checks did not cover email-only matches, duplicate confirmation,
identical mobile and telephone,
stale/uncertain edits, permission revocation, shared Contacts, global search
with a 140-character email, or the Cashier PDF cache header. Do not infer
these results from automated tests or the successful directory searches.
