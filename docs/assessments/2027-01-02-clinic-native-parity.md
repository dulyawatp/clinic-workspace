# Clinic UI native workflow parity

The standard applies to each authorized clinic workflow in all six
workspaces. It does not give one workspace the union of another user's
roles, or expose every Desk action. Check the installed form as well as
the server: a missing form option can be a Clinic UI gap even when the
correct API is already in use. A confirmed native limitation is a known
issue; an untested outcome is neither a limitation nor a pass.

## Six-workspace review

These are starting points for verification, not certification of whole roles.

| Workspace | What to compare next | Boundary |
| --- | --- | --- |
| Clinic Admin | Add Time Slots, both modes and multi-day review on an active doctor's attached schedule | Append only; no silent changes to existing visits or onboarding. |
| Reception | Compare timed vs check-in starts with saved duration for new, follow-up and rescheduled visits | [Checkout booking](2026-12-30-reception-stale-and-follow-up-uat.md) used one type. No inference about mixed durations. |
| Doctor | Verify new timed rows in the doctor's own hours. Check authorized history links with multiple visits | The [single-visit check](2026-12-30-submitted-visit-history-uat.md) does not qualify other practitioners or amendments. |
| Pharmacy | Check the native batch list against the requested warehouse, positive balance and 7/30/90-day expiry views | `NativeInventoryPage.tsx` and the fixture page differ. Verify installed stock sources and permissions before changing filters. |
| Cashier | Distinguish receipt history denial from denied print and evidence attachment | [Deferred cases](2027-01-01-native-receiving-and-cashier.md#remaining-receipt-and-no-charge-cases--819b874) stay unqualified. No new refund or cancellation authority. |
| Manager | Verify company isolation and pagination beyond the first page of appointments and payables | [Customer finance](../superpowers/specs/2026-12-22-manager-finance-design.md) stays aggregate only; no transaction exports. |

The optional scoped Doctor self-read path has a 512-row budget
(`endpoints/doctor_hours.py:107–130`); it was off on this site. The
ordinary permission-checked path does not use that budget. This is not a
Marley slot limit or a reason to cap all administrators' schedules.

## First comparison: adding weekly hours

Marley Health 16.6.1, `practitioner_schedule.js:7–61,90–166,218–224,288–320`
provides **Add Time Slots** on the Practitioner Schedule form. It prepares
child rows locally before the parent save. Its editable defaults are
09:00–12:00, 15 minutes and Create Slots selected.

| Mode | What the form adds per selected day |
| --- | --- |
| Create Slots | One row per complete interval with day, start and end. A trailing partial interval is not a slot. |
| Check-in capacity | One row for the whole window, with duration and maximum appointments. The suggested maximum is the number of complete intervals. |

The installed controller accepted an unsaved schedule with 24 timed rows
for two mornings. The omitted duration and maximum were `None` on the
children and `0.0` and `0` in Frappe's database projection. The same
controller accepted four 15-minute appointments in a one-hour capacity
row and rejected five. Database writes: zero. No existing schedule changed.

In the existing site data, a one-hour row with duration 15 and maximum
four returned one window, not four starts. There were no timed rows.
The installed patient appointment link check changed an unsaved 15-minute
input to the 30-minute type default; 09:15 then ended at 09:45.
This did not save a booking or prove that the longer visit fits. In
particular, the Reception UI checks the proposed slot when displaying
availability. Native validation of the resulting appointment is separate.

The equality check in `runtime/restricted_practitioner_booking.py` is not
the active Reception create path. The active path goes from
`AppointmentBooking.tsx` through `transport/native/appointment-booking.ts`
to native Patient Appointment creation. Do not remove a guard from an
unused path to address a discrepancy on that screen.

Before accepting mixed durations, compare offered starts and actual
appointment ends across consecutive slots, a later occupied slot, the
last slot before closing, and rescheduling. Check mixed timed and check-in
days: same-day bookings can count against queue capacity. Keep existing
appointments intact. [Practitioner Availability start times](2027-01-02-native-recovery-and-access.md#known-issue-gaps-between-appointments-of-different-lengths)
are a different feature.

### Known issue: the native slot picker checks the row, not the full visit

In the installed `patient_appointment.js:1046–1118`, the overlap test
compares an existing appointment's start and calculated end with the
schedule row's `from_time` and `to_time`. The booking action at lines
781–783 only copies the slot duration if the form has no duration.
An appointment type can already have supplied it at lines 502–505.

For example, a 09:15–09:30 row does not overlap a 09:30 booking, but a
30-minute visit starting at 09:15 would. A selectable start therefore
does not guarantee a successful save. This is a picker limitation,
not evidence that Marley permits double booking. Use a start with enough
available time and retain native save validation. Do not generate new
starts, silently shorten the visit or automatically retry a rejected
booking. Whether a visit may extend beyond a schedule boundary remains
unverified.

### Booking response format

The installed Frappe v1 list handler uses `frappe.client.get_list` and
the create handler returns the inserted Document. Both Appointment Type
`default_duration` and Patient Appointment `duration` are Int fields.
The latter fetches from `appointment_type.default_duration`.
Serializing two unsaved synthetic appointments through the installed
JSON handler returned `9:15:00` for 09:15 and numeric check-in flags
`0` and `1`. No database writes occurred. This checks the shape, not
field visibility for a staff session or the result of a real insertion.

### Existing appointments: duration can change during native validation

The Clinic UI practitioner move omits a replacement duration when the
appointment already has one. That alone does **not** preserve its value.
The installed Frappe `Document._save` calls `_validate_links`, which
calls `BaseDocument.get_invalid_links`. For draft documents that code
applies linked fields with `fetch_if_empty=0` even when the link has not
changed. Patient Appointment `duration` has that setting here.

On three existing scheduled draft documents, changing only the in-memory
start to 09:15 and duration to 15, then running native link validation and
`set_appointment_datetime`, yielded 30 minutes and 09:45 in all three
cases. The stored type default was 30. No save, database writes or
appointment changes occurred. This demonstrates a refetch, not a live
reschedule or a guarantee that the type stays unchanged before saving.
Use the native saved revision for the result. A clinic-specific duration
override would need a separate policy decision and is not implemented.

The offline reschedule check ran the browser transport against the Python
endpoint test harness with a synthetic checked-in appointment. In the
timed case, a 10:00–10:15 window produced a 10:30 estimate and a 10:30
end from the simulated saved document. A queue returned no promised
end. Stripping the optional timing header retained the old response
shape. Each case issued one availability request and one reschedule
request, with one simulated save. This checks interoperability, not
header forwarding on the private route or persistence on a site.

### Cumulative release preflight

The existing site's folder metadata matched `Home` and `Home/Lab Reports`
with no conflicting sibling. The bootstrap Guest session was denied a
File list; the check used only database metadata for these two paths,
not a staff authorization test. No hook, migration or folder creation
ran. The site had at most two positive Bin rows per item/company and
three Company permission rows per user. This does not exercise high
cardinality, prove fresh installation or qualify deployment. The
previous backup verification is not a fresh backup for another cutover.

The prior cutover mounted only `clinic_ui` on the backend, worker and
scheduler, and its generated assets on web. The installed `clinic_photos`
package matched all 89 non-test files of the selective tree `4335c5f4`
with no extras excluding bytecode. Compared to `607d1c6`, two files differ:
`visit/actor.py` and `visit/reception_read.py`. Both replace role SQL with
native `get_values`. Installed query compilation (`run=False`) retained
ordering, had no row limit and included `FOR UPDATE` only when requested.
This does not test lock behavior. A cumulative release must account for
the separate photo package and verify it on all serving processes; a
Clinic UI asset or package replacement alone is not that release.

### Candidate `44033a8` and post-upgrade source review

The build from the Git archive matched the tested native build byte for
byte across all ten generated files. The proposed packages contain 306
Clinic UI files (296 tracked plus the ten generated files) and 89 runtime
photo files. The changed source set includes 16 Clinic UI files and two
photo files relative to the running generation. There is no DocType or
patch change. The folder setup hooks do not justify a general migration.

Read-only inspection found the current Python package locations and file
inventories on backend, worker and scheduler, and verified the web assets
on the original site. All five current service images were still present
and their boot times and configuration fingerprints matched the earlier
observation. Four private HTTPS routes returned 200 and seven served
assets matched. This checks the **source**, not candidate deployment.

An online backup captured a transactional database dump and the site
archive. Both archive passes agreed. The 59 monitored values matched
before and after. Reopening with the original pinned checks found 895
base tables, six sequences and 71 archive members. The first independent
verification stopped on a truncated reference value in the verifier;
both archived configuration files independently matched the pre-existing
source pins. The backup was not regenerated or edited. The corrected
verifier checked its reference values against the original operator
sources. All 13 offline tests passed. Reopening the same archive set
without a database connection verified the two external digests, four
artifacts, 59 observation bindings, database inventory and complete
compressed streams, including all 71 site members. The observation
bindings do not prove that a restored database reproduces those values.

No writers were stopped. The capture does not freeze the queue, establish
a single consistency point across storage, or prove restoration. The
previous recovery kit predates the schema upgrade and must not be used.
Before any service interruption, qualify the current post-upgrade
generation as the only possible code fallback, including its timed startup
guard and isolated route, and review a fresh writer-excluded backup plan.
Any data drift or unknown write outcome requires reconciliation before
considering fallback. No replacement services were started.

### Offline recovery checks — not a recovery drill

The retained generation has five service roles, including the shared
relay. The proposed replacement has four; the relay is not duplicated.
The backup must be verified **before** detaching and stopping the
original backend, with other writers excluded. That is different from
the later incident state where both generations are stopped.

Ten synthetic recovery checks plus thirteen archive-verifier tests
passed. The revised model rejects an early network detach, missing or
additional routes, split default routes, an online backup identifier
relabeled as offline, and startup evidence at or beyond the single
90-second deadline. Its positive result means only that the supplied
observations are internally consistent. It cannot establish the origin
of those observations, enforce one-time use across incidents, or prove
that stopped services will restart within the deadline.

Separately, the running source had three empty queues, no intermediate
jobs, no entries in the checked started, scheduled, deferred or failed
registries and no pending deferred Access Log inserts at observation
time. This was not writer exclusion. No queue snapshot, backend stop,
restore, relaunch or candidate deployment took place.

### January 3 — source reconciliation and isolated package copies

On the next site day 58 of 59 monitored values matched the January 2
online backup. For Patient Appointment, all 21 keys matched. Three
Scheduled records had new modification timestamps. Substituting only
the old timestamps in memory reproduced the original full digest.
The installed daily status update saves eligible appointments even
if their status stays unchanged. This is consistent with that code,
not proof of the executing job. No values were written back.

The new observation uses the actual January 3 values. All 59 matched
on both sides of preparing a separate copy of each runtime package.
The private copies were reopened and compared with the original build
inventories: 306 Clinic UI files and 89 photo files. Python compilation
and JSON parsing passed. Neither copy includes a dependency tree, a test
directory or an active site configuration. The source services and their
mounts were not changed. The original private host continued to serve
four routes and seven verified web assets.

The existing Python roles have no mount covering or nested within the
proposed photo package path. That establishes path availability only;
it does not prove that the new packages are imported, permissions are
correct at runtime, or the candidate has passed UAT. The online backup
and this read-only observation cannot replace the writer-excluded
backup required for transition.

### January 3 — hook loading and writer exposure

The only hook registration changes are `after_install` and `after_migrate`
for the lab report folder. Installed Frappe uses `get_hooks(app_name=name)`
for installation and `get_hooks("after_migrate", app_name=app)` during
migration. Both take the app-specific loader, not the aggregate
`app_hooks` cache. Neither lifecycle action is part of this release.
No `.pyc` files were found under either running package on the three
Python roles. This is not a candidate import test. No cache was cleared.

Network inspection from the containers and bridges identified three
distinct networks. The old two-network check omits the relay's separate
bridge. The internal bridge had all five infrastructure and five source
roles. The two other bridges had only the backend and only the relay,
respectively. No unexpected running container held a writable mount of
the checked shared volumes. The relay itself had a writable sites mount.

The backend listened on all IPv4 interfaces inside its network namespace.
This does not establish external reachability, but stopping the relay
alone cannot prove writer exclusion. The revised offline model checks
all three bridges during normal service, drain, isolation and recovery.
Eleven recovery tests and thirteen archive tests passed. The model
does not measure incoming traffic or detect in-flight requests.

Frappe's native maintenance check precedes API dispatch. The maintenance
flag was absent and `allow_reads_during_maintenance` evaluated to false.
Request-time site configuration is cached for
60 seconds; changing a flag would not prove that every worker had seen
it or that earlier requests had finished. Prefer independently verified
network isolation and request draining. No configuration was changed.

One warm read-only check of the running source, 59 observations and
routes took 3.936 seconds. It did not measure a cold boot, isolation,
backup comparison, independent review or marker publication. It is not
evidence that recovery fits the 90-second deadline.

## Local verification — not a site acceptance run

Chrome exercised the editor against the Python endpoint test harness,
not a live Frappe session. For two weekdays from 09:00 to 10:05 with
15-minute intervals, the timed request contained eight complete rows.
The capacity request contained two whole windows with four appointments
each. Each confirmation sent one request and the response matched a
fresh detail read in the harness.

At 390 and 1440 CSS pixels in Thai and English, the form, preview and
saved states in both modes had no horizontal viewport overflow or scoped
axe violations after transitions settled (24 checks). The longer saved
list originally duplicated its parent landmark name; it now keeps a
focusable scroll group within the named section. An intermediate button
color contrast warning during the disabled-to-enabled transition was
not reproduced at rest. These checks do not certify the whole screen.

The Python tests also rejected an unauthorized role and an invalid
CSRF token before appending or saving a batch. Actual staff permissions,
persisted timed rows, unchanged appointment records and mixed-duration
booking still need private UAT.

## Private acceptance checklist — open, not executed

Use only new synthetic appointments through Clinic UI on the approved
site after a fresh verified backup. Keep the previous appointment-change
and interrupted-registration cases untouched.

| Check | Compare with native records |
| --- | --- |
| Admin adds two non-overlapping mornings | Existing schedule child identities, practitioners, appointments and linked events unchanged. Verify each complete timed row, then one capacity window on a different day. |
| New booking and Checkout | For each authorized type (15/30/45/60 minutes), compare start, estimate and receipt with the persisted appointment date, start, duration, end and check-in flag. |
| Practitioner move | Verify the same appointment and Event, revision change, retained patient and correct provider/unit. For a checked-in patient, compare queue position and status. |
| Back-to-back, later occupied interval, break and closing | Record what the picker offers separately from the outcome of one submission. Inspect native documents before taking any further action. Do not assume a hard closing-time constraint. |
| Legacy tab, restricted field and denied actor | Old response shape without opt-in; no inaccessible timing disclosed. Distinguish hidden controls from an actual permission rejection. |

The current site has only one Appointment Type. The installed native
form offers Practitioner, Department and Service Unit, optional duration,
color, price list, service items and codification. In Marley 16.6.1
`AppointmentType.validate` can create Item Prices from service items
and a price list. The fixture tab in `AdminClinicalPage.tsx` is not proof
of a native creation path. Do not change the existing type repeatedly
to simulate different durations or introduce pricing defaults to make
the matrix pass.

### ADM-03: missing Appointment Type management

This is a Clinic UI implementation gap, not an upstream limitation.
`Clinic_Functional_Requirements_v3.md:284,484` includes type and duration
management. The native branch of `AdminClinicalPage.tsx:82–93` does not
mount the fixture tab. Neither the dedicated clinical-master methods
nor the generic master contract includes an Appointment Type writer.
The supplemental role described in `deploy/clinic-site-template/README.md`
under “Clinic Admin: permanent clinical master permissions” does not
grant Appointment Type. A particular user can still have native access
through another role; the supplemental role must not be broadened to
make an acceptance test pass.

Use the enrolled ADM workspace and existing native document and field
permissions for any future type editor. Keep the pricing decision open:
should this editor be allowed to trigger native Item Price creation, and
under which already authorized pricing roles? Until resolved, do not
provision extra privileges, write master data through an unrelated
endpoint or use Desk to prepare test records. Single-type testing can
still exercise a 30-minute visit against a 15-minute grid; it cannot
certify selection among multiple types.
