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
