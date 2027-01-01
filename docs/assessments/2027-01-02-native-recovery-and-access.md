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
