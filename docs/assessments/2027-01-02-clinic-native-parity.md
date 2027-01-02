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

### Cumulative release preflight

The existing site's folder metadata matched `Home` and `Home/Lab Reports`
with no conflicting sibling. The bootstrap Guest session was denied a
File list; the check used only database metadata for these two paths,
not a staff authorization test. No hook, migration or folder creation
ran. The site had at most two positive Bin rows per item/company and
three Company permission rows per user. This does not exercise high
cardinality, prove fresh installation or qualify deployment. The
previous backup verification is not a fresh backup for another cutover.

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
