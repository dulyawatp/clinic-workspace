# A4 — Native appointment calendar verification

## Release scope

The candidate `cd98ffb842075d1fed65d0a00f72dc1420e47380` starts from the
Company deployment `56425e164533c44525081a8c0143bea862478905`. Its 28
changed paths combine the complete-day read dependency from `e4c844a`
with the calendar changes through `a2e5c05`. The two catalogs add only
the 15 calendar keys per language. This is not a deployment of the entire
development branch.

The calendar uses a site-local date, not the browser clock. Week and List
span seven consecutive dates starting at the selected date. List includes
cancelled appointments, which do not occupy Day or Week. Empty space is
not evidence of availability. The booking link carries only the date and
the instruction to open the form. Marley checks availability after staff
select a patient and the required booking context.

## Local checks and scope of evidence

- Backend tests include a window with 201 distinct appointments. The
  repeated synthetic patient does not simulate 201 different patient
  permission checks or establish production response times.
- Matching Reception profiles and doctor assignments are checked on the
  server. A nonmatching Reception role bundle or legacy snapshot-only
  profile without Patient read retains its existing list. A denied
  calendar request does not initiate a broader list read.
- Regression tests exercise withdrawn filter data, same-identity session
  refresh, and booking revocation followed by regrant. Reopening requires
  fresh selections; a pending or uncertain write is not retried.
- The first full Clinic runs failed two exact API inventory tests. The
  missing entry was the authenticated calendar GET. Adding that exact
  endpoint and method to the test expectations left the guest and method
  checks intact. No runtime permission or route changed in that correction.
- A focus-only regression exposed previously loaded rows when the workspace
  remained eligible but per-record authority had changed. The calendar now
  resets the active window on resume. Tests simulate an older response
  arriving late and both orders of focus and visibility events.
- Local browser checks used synthetic responses in English at 1440 CSS
  pixels and Thai at 390. These are layout and keyboard checks, not live
  acceptance or physical phone tests.

## Integrated verification

| Check | Feature branch | Isolated candidate |
|---|---:|---:|
| Clinic Python | 11,483 passed, 41 skipped | 11,263 passed, 41 skipped |
| Photos Python | 2,353 passed, 14 skipped | 2,352 passed, 14 skipped |
| App | 4,995 passed | 4,910 passed |
| Typecheck and native build | Passed | Passed |

The second run repeated Clinic Python, app tests, typecheck and native
builds. The Photos results are from the initial run: the only changes
since then were the calendar component, its test and the Python endpoint
inventory test. Scoped Biome exited 1, matching the respective baselines
by file and diagnostic category (branch 11 errors and two warnings,
candidate 13 errors and two warnings).

The isolated Git index matched all 1,873 source blobs. The controller
recomputed SHA-256 for every file below `public/ui` and compared the full
relative-path map with the build inventory. All ten entries matched, with
inventory SHA-256 `1b630fd24c0df30d0ff2ed43a45f95667c7c197120f9178f8955aa83b7dae1de`.
The Vite
manifest SHA-256 was `c1f297b3671dcf8dab5e1a734ae71cf62c169d48172ee2bbb7f4c2b3671df4a8`.

## Deployment on the existing private UAT

Before staging, a synthetic execution of the embedded baseline script
exposed an indentation error missed by the original mocked test. After
correction, 37 offline tests passed, including a change to an appointment
digest. A read-only check of the running source returned 18 baseline
entries, including 18 appointments. The other 17 entries matched the
previous deployment. Independent review cleared the operational blocker.

The old web container exited 137 after 60.17 seconds. Docker reported no
OOM or restart. Its only writable mount was the log volume. The queue and
deferred cache were empty; the database baseline was checked before the
backend stop. Fourteen fresh backup artifacts were verified, including a
dump with 894 tables and six sequences and a site archive with 63 members.
Backup manifest SHA-256:
`ab6911f08f05bea4261d4151809f857aefd6b386f07775629eb8fce0c063b7f4`.
No restore was performed.

The route barrier took 4.37 seconds. Relay stop intent to start completion
took 143.65 seconds. All ten services were running after the switch.
`/clinic` and `/clinic/appointments` returned 200 through private HTTP,
host TLS and backend TLS. Each of the three transports served both shells
with the expected script and stylesheet references. Seven asset hashes
were checked once per transport, not separately for each shell.
The worker was idle, the scheduler process present and the site and common
configuration and owner marker unchanged. No migration or grant was made.

## Live calendar acceptance

Eight independent browser contexts passed: Reception and Doctor, each in
English and Thai at both 1440×960 and 390×844 CSS pixels. The operator
compared appointment IDs, dates and statuses against independent same-user,
date-by-date Frappe reads with document and Patient checks. The eight
contexts made 92 calendar reads in total, with one exact detail navigation
and return per context. The operator blocked unrelated reads. It did not
exercise their workflows, substitute responses or submit business writes.

| Inclusive dates | Reception | Doctor |
|---|---|---|
| Dec 29, 2026 (site Today) | Empty | Empty |
| Dec 29, 2026 – Jan 4, 2027 | One Checked In and one Cancelled | Empty |
| Dec 22–28, 2026 | Not tested in this matrix | Two assigned Closed appointments |

The cancelled appointment appeared in List but not Day or Week. Doctor
and appointment-type search, selection and reset were exercised. Reception
opened booking with the date only, without an availability request. Doctor
had no booking link. No fallback list request was observed. The 18 monitored
entries matched after the matrix. These small sets do not demonstrate
live operation above 200 appointments, full permission revocation or load
performance. The regrant and delayed-response cases were tested locally.

## Patient-bound availability

A separate English Reception browser check opened January 4, 2027 from
the calendar, a day with only a cancelled appointment. The booking form
retained the date. The patient and time were initially blank. Selecting
the authorized booking context without a patient did not request slots.
After staff selected the synthetic patient, the rendered time and service
unit matched the native Marley availability response. No slot was selected
and no appointment was submitted.

Earlier probes stopped because the operator cleared its verified session
before navigation and then blocked the app's second workspace discovery
after login. The correction was confined to the operator. It verified the
same account and epoch and required fresh explicit Reception discovery
before the calendar read. The six offline policy tests passed before the
successful browser check. No booking write was allowed.

After this check the controller repeated both shell and asset checks on
all three transports, checked the owner marker and both configuration
digests, and compared the 18 monitored entries to the fresh backup
baseline. All matched, including the digest of all 18 appointments and
the monitored financial and stock ledgers. All ten services were running.
