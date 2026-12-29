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

**Limits:** No proof yet of stale submission, a slot taken between selection
and save, direct wrong-role write denial, or live responsive TH/EN coverage.
The Checked In visit remains on the new date; Reception should not expect
Marley to issue a new queue number. These results do not establish production
readiness.
