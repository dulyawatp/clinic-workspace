# Reception shared patient profiles

## Confirmed behavior

Reception can find and open every Patient Profile the ordinary account is
authorized to read in the same clinic, regardless of the registration user or
native Patient ID format. The first supported deployment is one clinic per
site. Existing Reception field permissions still determine what a profile
displays. This is not a grant to read another clinic's Patients, clinical
notes, private staff data, or photos outside the authorized visit and consent.

The Patients directory and Profile keep their existing native permission
checks and opaque references. The scoped Reception queue, calendar, and
appointment detail must not drop a valid visit because its Patient ID looks
different from the pilot naming series.

## Approach

Keep the old naming-series profile exact and unchanged. The existing
`clinic_ui_production_reception_appointment_read` setting also accepts one
explicit shape: `site`, `company`, `service_units`, `role_bundles`, and
`patient_identity_mode: "native"`. A missing naming series without the new
mode, mixed mode/series, or extra keys is not an opt-in. The new shape keeps
the same site, company, leaf unit and role/session rules and requires normal
linked Patient Read. It does not change Patient naming configuration.

The new profile emits `patient_number: null` in the existing limited
appointment response. It displays the authorized patient name and appointment
information, not a raw native Patient ID, guessed medical record number, or
new URL parameter. Do not relax number validation to accept phone-like
identifiers. Keep the legacy number display. Roll out the compatible reader
before or together with the new response.

Use the exact native appointment and linked Patient generation privately for
detail/queue parity and locked action revalidation. Same names, null numbers
and unchanged versions are not proof of identical Patients. Preserve
action-specific permission and cohort checks, original uploader attribution
and the existing consent and witness behavior. No renaming, per-Patient grants,
new assignment requirement, or clock/date changes to force acceptance.

Keeping the pilot naming requirement would exclude valid existing patients.
Widening the display regex or fabricating a number would expose or mislabel
identifiers. This design changes neither.

## Acceptance boundary

Prove existing and newly registered Patients are readable across ordinary
Reception accounts in the supported clinic once the separate production Add
Patient lane is available. For this slice, existing synthetic Patients with
non-series IDs and the same display name must remain independently reachable
through the normal Patients and Reception UI. Check eligible same-day intake
and deny access after linked identity, consent, or native authority changes.
Use no mock, direct API substitute, UAT write, or multi-clinic readiness claim.
