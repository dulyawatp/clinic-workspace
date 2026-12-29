# Reception appointment changes — private UAT

## Release and verification

The deployed tree `e224b7512a96334c18d3ef7962be0ef42eac3294` contains
the reviewed appointment changes through `bd02117` on top of the previous
UAT tree `550a1402d73dc28504f6e283a1d8271309cf6d0e`. The 26 changed paths
are confined to `app/src` and `frappe-apps/clinic_ui`. This was not a
rollout of the rest of the branch. The photo app was not replaced.

| Check | Branch | UAT candidate |
|---|---:|---:|
| Clinic Python | 11,443 passed, 41 skipped | 11,220 passed, 41 skipped |
| Photo Python | 2,353 passed, 14 skipped | 2,352 passed, 14 skipped |
| App Vitest | 4,911 passed | 4,822 passed |
| Typecheck and native build | Passed | Passed |

The first full Clinic runs exposed a test fixture still using a previous
test's request module. Reproduced with a preloaded module; the test now
patches the actual request helper's binding and restores it. No production
CSRF handling was changed. Photo results were reused after that test-only
correction and a frontend formatting change. Scoped Biome still exited 1
with the same seven errors and one warning as the baseline. Both builds
reported a chunk-size warning. Local browser checks at 390 and 1440 px
with intercepted data are not live functional acceptance.

## Cutover

Verified 1,867 candidate source blobs, 297 deployed package files including
ten built UI files, and the Vite manifest SHA-256
`a13297063c8e3d5e8851157f650fedb0e5532be2d899ed905c955cf8b37e160c`.
Confirmed the 293-file A2 source inventory, effective mounts, pinned
database, sites and queue volumes, service DNS and both networks. The
four replacement services were created without opening ingress.

After stopping ingress, scheduler, web and worker, the site deferred
Redis queues and worker queues were empty. The old web process exited
137 without a reported OOM. Verified 14 backup artifacts, including
894 base tables, six sequences, 61 site archive members and queue Redis.
Backup manifest SHA-256:
`95cdcde952a8af98f310aa484d772caed24b8042cf0049b6e899f73ea04d7de7`.
This was not a restore drill. The empty deferred queue does not resolve
the two missing pre-restart PDF audit records from the previous assessment.

With traffic isolated, used Frappe's site configuration API once to
append a second Reception appointment profile bundle: the original
three roles plus `Clinic Reception Patient Editor`. Readback from the
read-only sites mount and the new backend matched the complete prior
configuration except for that append. Company, service units, the
29-entry owner catalog and its marker stayed unchanged. No staff
assignment, role provisioning, migration or database restore was performed.

The backend passed its route barrier in 4.37 seconds. The interval from
relay stop intent to relay start completion was 105.50 seconds. The
worker was idle and scheduler running. Private HTTP, host TLS and
backend TLS each returned 200 and matched seven served asset hashes.
All 17 monitored baseline entries matched before and after cutover.
The original 14 appointments were closed; neither of the two selected
synthetic Patients had an appointment, fee validity or encounter.

## Live Reception checks

The same Reception session initially had neither change capability, then
received both when the UI selected REC explicitly. A separate Cashier
login advertised neither. This checks discovery, not direct RPC denial.

Booked two synthetic Patients through Clinic UI. Each gained one appointment
and one linked Event: an Open visit on December 29 and a Scheduled visit
for January 4. The latter occupied a single-capacity 08:00 slot. For the
first visit, recorded consent once, uploaded one synthetic Before image,
then verified publication, private File linkage and absence of After before
checking in. Readback showed Checked In, position 1, one witness and one
consent audit. The occupied slot was absent from the reschedule selection;
this does not exercise a race after the slot list loads.

The first move attempt stopped locally before forwarding any write. The
operator checked booking and intake journals as if they were move intents.
The complete monitored snapshot still matched the post-check-in snapshot.
The operator now reserves the four booking and intake filenames, retaining
duplicate and uncertain-write checks for appointment changes. All eight
operator tests passed. No deployed application code changed.

| Action | Native readback and fresh UI detail |
|---|---|
| Change day and practitioner after check-in | December 29 at 10:00 → December 30 at 17:00. Same appointment and Event, still Checked In at position 1. Checked In counts on those dates changed from 1/0 to 0/1. Witness, consent, Before slot and private File metadata matched. |
| Change time on the same day | January 4 at 08:00 → 08:30. Same Scheduled appointment, practitioner and Event. Both moves retained 30-minute durations and updated the linked Event times. |
| Cancel the unbilled January 4 appointment | Appointment and Event both Cancelled, not deleted. Appointment modification time changed but the Version count remained two. A subsequent availability check from the other appointment included 08:30. |

Each action forwarded one UI write, returned HTTP 200 and matched its
receipt revision on a separate read. The 14 previously closed appointments
were unchanged. Neither synthetic visit gained an invoice item, fee validity
or encounter. The only change among the 17 baseline entries was File after
the Before upload. Sales and Purchase Invoices, Payment Entries, GL,
Payment Ledger and Stock Ledger matched the pre-test snapshots.

## Changes between selection and save

Before the next two bookings, the Patient digest changed. Comparing the
verified backup to live rows isolated one synthetic Patient's `idx` change
from 0 to 1. Substituting the old value in memory reproduced the exact
original digest. No site data was reverted. The installed Frappe
`model/utils/link_count.py:72–86` increments this field and the scheduled
job ran during the interval. This is consistent with link counting, not
proof of which request contributed the increment. Retained both snapshots
and used the verified post-change baseline for the following checks.

Two independent Reception browser contexts held a selection open across
another confirmed move. Each write was authorized separately, with fresh
readback before the held submission. These were ordered operations, not
simultaneous requests or a concurrency certification.

- **Stale revision:** On January 11 the second context moved 08:00 to
  09:30. The first context's pending 09:00 selection received HTTP 409
  `STALE_VERSION`. Save was absent and Reload was enabled. The
  appointment and Event remained at 09:30.
- **Slot taken:** Both selected January 25 at 10:00, maximum one. The
  January 18 appointment moved there first. A fresh availability read
  excluded that time. The held January 11 appointment received HTTP 409
  `SLOT_UNAVAILABLE`. The UI showed an alert, refreshed availability,
  cleared the selection and disabled Save. Exactly one appointment occupied
  the destination. Both monitored visit snapshots matched their respective
  pre-rejection states, including linked Event times and Version counts.

The appointments started on separate dates. A separate booking preflight
for January 11 at 08:30 stopped at availability after the 08:00 booking.
It did not establish why. The booking code counts appointments on the same
date in the returned group for this maximum check, not just overlapping
times (`app/src/transport/native/appointment-booking.ts:182–195`).
The 17 monitored baseline entries remained unchanged during both scenarios.

## Authorization evidence

A separate read-only check on the deployed site evaluated native Patient
Appointment DocType permissions, fresh role membership and the Reception
capability predicate for the two synthetic accounts. Reception matched
an exact bundle and both native permission checks returned true. Cashier
matched neither bundle, both checks returned false and the predicate
returned false even when evaluated for REC. The Read helper also returns
false on exceptions. No appointment document was requested by this check.

The focused `test_reception_appointment_changes.py` run passed 27 tests,
including exact-role mismatch and revoked Write cases. Those are unit tests,
not live requests. The ordinary Cashier UI did not advertise these actions;
no direct mutation request was sent to test denial.

## Live responsive and keyboard checks

In separate Thai and English Reception sessions at 1440 and 390 CSS pixels,
opened the scheduled appointment, selected an available time without saving,
closed the editor and opened the cancellation dialog. All four combinations
passed focus return and overflow checks. The dialog focused the keep action
first; Tab reached confirmation and Escape closed it without cancelling.
Scoped axe checks reported no violations in the tested change controls and
dialog. Reload confirmed the same revision, status, date and time each time.

Reviewed masked captures of all twelve states. The mobile detail mask also
covers part of the cancellation dialog, so the keyboard and visibility
checks, not the capture alone, establish the controls' behavior. The
workspace header displayed no company name in these sessions; that display
was not evaluated as part of the appointment controls.

**Limits:** Direct wrong-role write denial remains unverified. These were
browser viewports, not physical-device or full-page accessibility tests.
The Checked In visit remains on the new date; Reception should not expect
Marley to issue a new queue number. These results do not establish production
readiness.
