# Native recovery and access checks on private UAT

Release `4335c5f4fda0b35f8c3f0d6df5a80cad854d3559`. These follow-up
checks are separate from the previous day's stopped upgrade. The release
receipts and backup were not rewritten or replayed.

## Reconcile the day boundary

The historical 45-dataset comparison no longer matched after reopening.
The deployed package, tracking schema, permissions, Service Requests and
Patient Encounters still matched. Of 45 datasets, 43 were identical.
For the other two, comparing with the verified database dump and replacing
only these values **in memory** reproduced both original full digests:

- Three Patient Appointment `modified` timestamps advanced to the next
  day. Their statuses did not change. The three matched the eligibility
  filter in installed Marley `update_appointment_status`, which calls
  `save()` even if `set_status()` keeps the same value.
- One Purchase Invoice changed from Partly Paid to Overdue. Outstanding
  stayed THB 3. No repayment, ledger change or stock change.

This establishes the changed fields, not the identity of the executing
job. Use fresh pre-action backups rather than waiving these comparisons.

## Same number in two fields

The active patient directory uses `LivePatientRegistrationFlow` with
`patients.registration_status`, not the legacy registration component.
The two-field case is distinct from two different patients sharing a mobile.

In a read-only transaction an unsaved Contact exercised the installed
`add_phone` and `set_primary` methods in the sequence used by Marley's
`Patient.update_contact` (`patient.py:269–279`). `add_phone` checks persisted
rows, not the pending list. With equal numbers, the loop first marked the
mobile row as primary phone, then `add_phone` appended another primary phone.
Two primary flags caused `ValidationError`. Distinct numbers produced one
primary phone and passed. Database writes: zero.

This reproduces a native failure mode, not the exact exception from the
earlier uncertain registration. The Clinic receipt verifier independently
rejects equal values and expects separate primary rows
(`runtime/patient_registration_effects.py:112–145,185–188`). Removing a
single comparison would not resolve the native error. No pending operation
was cleared or retried. Do not silently discard a supplied phone field.

## External lab original

With an enabled synthetic Reception identity denied tracking DocType read,
the installed `File.has_permission` module function returned true for
read, write and delete on an **unsaved private File** owned by that identity
and referencing a nonexistent tracking record. The owner branch precedes
the parent permission check (`core/doctype/file/file.py:1026–1063`).
No File was created, read from storage, altered or deleted. This is not an
HTTP authorization or role-revocation test. In particular it does not
negate the separate protection on deletion of a submitted parent's files.

File change tracking was enabled. The installed `validate_file_on_disk`
(`file.py:469–477`) checks local existence, not equality with the bytes
shown to the reviewer. `validate_attachment_references` (`:196–214`)
returns immediately without an attached DocType. Neither method by itself
proves retention. This source inspection did not attempt detachment.

Do not rely on parent-role withdrawal alone to secure an uploader's copy.
Keep Workflow and staff grants inactive until original retention and review
of the exact displayed evidence are demonstrated. No site-wide File rule,
permission expansion or clinical correction policy was introduced.

## Certificate letterhead

Both enabled UAT Letter Heads had template markers in their content,
including the default. Neither had a footer or separate header/footer image.
Without share permissions the synthetic Clinic Admin had native read,
create and write; Doctor, Reception, Cashier and Pharmacy had read only.
These are DocType permission checks, not evidence of a Clinic UI editor.

The installed `frappe/www/printview.py:302–305,590–591` resolves and renders
letterhead content with document context unless disabled. Clinical Note has
no Letter Head link on this site. The current certificate renderer uses
`no_letterhead=1` (`runtime/certificate_layout_render.py:205`), consistent
with the [certificate design](../superpowers/specs/2026-12-22-certificate-queue-design.md)
excluding both dynamic UAT letterheads. No template was rendered, modified
or substituted. The existing preview watermark is not a clinic footer.
An approved static header, footer and signature are still needed to qualify
branded output; do not automatically select the site's dynamic default.

## Staff and documents: live read-only matrix

Four fresh Chrome profiles used Clinic UI on the original private UAT
with CA-verified upstream connections: Thai at 390 CSS pixels and English
at 1440, each with synthetic Clinic Admin and Reception sessions.

- Clinic Admin selected the correct workspace and opened the staff list
  and clinical administration lists (note types and certificate formats).
- Reception was denied staff, clinical administration, management reports
  and payments. Staff used its own denial screen; the other three showed
  the corresponding route guard. No protected business request was
  forwarded in those Reception checks. These are navigation denials,
  **not** proof of a backend RPC 403.
- All 12 route checks passed without document-level horizontal overflow.
  Initial operator attempts stopped on staff navigation: the read allowlist
  omitted the native doctor hours lookup. After unchanged-data readback,
  only that parameterless GET was added for the admin staff page.
  No application permissions were changed.

The four-file online backup verified before testing. The 51 monitored
entries matched afterward. Authentication sessions are not part of that
comparison. This was not an edit, a role change or a certificate issue.

## Registration: genuine committed response lost

A separate four-file online backup covered the fresh scope including a
seal over row-level evidence. The controller checked the synthetic name
and mobile were unused before a new Reception submission. The browser
relay recorded the genuine committed HTTP 200 result privately and dropped
delivery once. Clinic UI showed uncertainty. The same tab and session
used **Check registration status** once with the original operation key,
received the same workspace reference and returned to the directory with
the success notice. Web logs showed one `register` POST and one
`registration_status` POST, both 200.

Independent native readback matched the upstream Patient ID, site, actor,
key and timestamps. There was one new Patient, one Customer, one primary
Contact, two exact Dynamic Links, one primary mobile row and one committed
operation. Committed operations increased from 19 to 20; the four pending
operations and all prior monitored rows remained unchanged. Checks included
User identity/access fields, portal users, addresses, Contact Email,
communications, the email queue and SMS log, appointments, orders, clinical records,
finance and stock. No second submission or pending-record cleanup occurred.

This establishes recovery for a lost committed response in the same
session only, not recovery after browser restart, revocation, uncommitted
outcomes or concurrent submissions.

## Cross-workspace navigation

After reconciling registration, another verified four-file backup anchored
the following read-only checks. Each role used a single-workspace staff
account and fresh Chrome sessions in Thai at 390 and English at 1440.

| Workspace | Denied routes in both profiles | Checks |
| --- | --- | ---: |
| Doctor | Staff, clinical administration, Manager reports, patient payments | 8 |
| Cashier | Staff, clinical administration, Manager reports, Pharmacy receiving | 8 |
| Pharmacy only | Staff, clinical administration, Manager reports, patient payments | 8 |
| Manager | Staff, clinical administration, Pharmacy receiving, Doctor home | 8 |

All 32 showed the expected route-specific denials without a business
request. No staff route was skipped. No horizontal page overflow was
observed. All 51 monitored entries matched afterward. Together with the
earlier 12 checks, this covers six workspaces, **not** every permission
combination. In particular the Pharmacy account had native Payment Entry
read and Manager had native Purchase Receipt read at DocType level.
Navigation restrictions do not revoke those native permissions.

Each of the six enabled test users had one Contact linked by User and
exactly one matching primary Contact Email at inspection. That is not
proof of safe deferred contact synchronization. Profile editing still
lacks release qualification and was not enabled.

The site had 13 submitted appointment-linked encounters for 13 distinct
patients. No one patient provided two eligible visits for a multi-visit or
cross-practitioner history test. No historical appointment was repurposed.

## Manager appointment report and schedule coverage

The Manager's company permission for Patient Appointment matched the
configured reporting company. Independent native counts agreed with
the browser response, displayed status buckets and table row counts in the DOM
in English at 1440 and Thai at 390:

| Selection | All appointments | Matching rows |
| --- | ---: | ---: |
| 28 Dec 2026 – 3 Jan 2027 | 4 Closed | 4 |
| January 2027 | 3 Scheduled, 1 Closed, 1 Cancelled | 5 |
| January 2027, Scheduled | Same monthly breakdown | 3 |

All three filters had labels and were reachable by Tab. Neither viewport
showed document overflow. The smallest measured target dimension was
18 CSS pixels; size alone does not establish a spacing violation. The
report used GETs, with no business write. A separate verified online
backup preceded this check and all 51 monitored entries matched afterward.

As of 2 January, all three Scheduled appointments dated that day or later
fit exactly one enabled schedule interval for the same practitioner, service
unit and weekday, including their full duration. This compares times, not
stored slot identities. Installed Patient Appointment has no schedule or
slot field. `PractitionerSchedule.validate` checks maximum appointments
against interval duration, not the impact of removing an existing interval.
No schedule was edited. Shortening or removing booked hours remains untested.

## Known issue: gaps between appointments of different lengths

For a single Practitioner Availability window, Marley Health 16.6.1
starts at the window opening and advances by the selected Appointment
Type's default duration **before** reading existing bookings
(`patient_appointment.py:918–963`, `build_availability_data`). It does
not restart the sequence at the end of each existing appointment.

For example, with overlap disabled and a 09:00–12:00 window, a booking
from 09:00 to 09:15 blocks the 09:00–09:30 candidate. The next 30-minute
candidate starts at 09:30, not 09:15. A 15-minute appointment can still
start at 09:15 if otherwise eligible. Back-to-back bookings are allowed
when the previous end coincides with an available start.

Decision: keep the native starts for Clinic UI booking and rescheduling.
Do not synthesize off-grid times, introduce a mandatory break or modify
existing schedules. The selection logic in
`app/src/transport/native/appointment-booking.ts:154–201` filters native
candidates rather than generating replacements.

Evidence: the isolated installed slot loop produced 12 and 6 candidates
respectively for 15 and 30 minutes. This was a read-only calculation,
not a live mixed-duration booking. UAT had one 30-minute Appointment Type
and no Practitioner Availability records. Existing Practitioner Schedule
rows are a separate source of times.

## Manager payables

In both profiles the Manager followed the Payables link from appointment
reports. Five submitted non-return Purchase Invoices matched the authorized
company: THB 191 gross, THB 3 outstanding. The outstanding amount was not
paid. No business write was sent. All 52 monitored entries, including the
payables projection, matched after this separately backed-up check.

The comparison preserved duplicate rows and covered posting date, due date,
currency, gross and outstanding amounts. It excluded invoice and supplier
identifiers, so it does not prove their mapping. Payables is a separate
permissioned report, not the aggregate-only customer finance dashboard.
Five rows did not exercise pagination.

On the appointment report the only measured control under 24 CSS pixels
in either dimension was the breadcrumb back to the Manager home page.
It was 18 pixels tall with approximately 209 pixels of clearance from
other measured report controls on desktop and 57 on mobile. This was a
geometry check, not a full accessibility audit or a physical touch test.

### Company permission scope (branch only)

The Manager on UAT had three Company rules, one applicable to Purchase
Invoice. The old and unbounded native reads returned the same three.
That site does not exercise the old 1,000-rule rejection. The branch
now reads all Company rules for the current actor and still requires
exactly one applicable rule. Invoice pagination and native read checks
are unchanged. Cost scales with this actor's Company rules, not with
the number of invoices.

Automated tests exercised a valid rule after 1,001 unrelated rules and
denied a late conflict, duplicate or malformed rule before Company or
invoice lookup. A test-only in-memory truncation to 1,001 rules caused
both regressions to be detected. No permission was granted or removed.

## Dispensing identity reads: installed API qualification

On the installed Frappe release, `db.get_values` with a scalar name
filter, `as_dict=False`, `cache=False`, `order_by=None` and `limit=2`
generated parameterized name equality. Five field selections, ten input
strings (including operator-like text) and both locking modes yielded
100 matching SQL shapes with `run=False`. Only the locking variants
included `FOR UPDATE`. The installed tables all had `name` as the sole
primary key column. No locking statement was executed by the probe.

Unlocked lookups agreed with the independently listed native tuples:
14 Medication Requests and 16 Pick Lists with modification times,
16 Pick List Items and 6 Bins by name, and the same 16 child rows with
their stored parent, parent type, parent field and medication request.
These are 68 comparisons, not 68 distinct records. The probe wrote nothing.
These database reads do not provide document authorization.

The separate Bin ambiguity check needs only evidence of a second match,
including one the actor cannot view. Passing `["1"]` to `get_values`
compiled a quoted column named `1`, not the literal constant `1`.
The existing anonymous check was retained rather than retrieving hidden
Bin names or checking only the actor's visible balances.

This qualifies the API shape, not a deployment, pick confirmation,
concurrent stock reservation or ledger outcome. Cashier issue admission
is a separate path: `wait=False` generated `NOWAIT`, but the tested
`get_values` calls did not preserve the explicit index hints in
`runtime/cashier_source_locks.py`. A query builder example compiled with
an index hint; that alone does not establish equivalent lock behavior.
