# Native refactoring: qualification notes

Source inspection and synthetic renderer probes are not transaction acceptance.
The installed versions checked were Frappe 16.54.0, ERPNext 16.52.1 and
Marley Health 16.6.1. Use the existing private UAT after refactoring; do not
use Desk, direct writes or replay a previous uncertain attempt.

## Pharmacy: one receipt, multiple lines

ERPNext `stock/doctype/purchase_receipt/purchase_receipt.py:1551–1685`
maps selected child names, not item codes. The mapper subtracts invoiced and
returned quantities and can omit rows. Passing an empty selection means all
rows. A mapper response is not proof that every reviewed row was included.
`accounts/doctype/purchase_invoice/purchase_invoice.py:686` owns the PO
requirement. Do not substitute a locally cached Buying Settings value.

Acceptance through Clinic UI, using fresh synthetic identifiers:

1. Verify the authorized receipt workflow is available before testing. If
   unavailable, record the missing prerequisite, not a pass. Use a submitted
   standalone receipt with multiple separately identifiable lines. Include
   repeated SKU lines where native receipt validation permits them. Capture
   each child name, quantity, UOM, rate, bundle and current billed amount.
2. Preview all lines; check no write. Change the reviewed source in a
   separate authorized workflow and confirm stale review cannot insert.
   With a fresh review, save once. Match every `pr_detail` back to its
   original parent and line; compare native totals rather than summing
   displayed rates. A draft has no stock, GL or payment ledger effects.
3. Submit once. Check billed amounts individually, balanced GL and the
   payable in the payment ledger. The invoice must not move stock, create
   another bundle or imply payment. Reconcile a lost response by reading
   status; never remap to infer that a write succeeded.
4. Pay part, then the remaining native outstanding. Each payment references
   that one invoice, not its individual items. Check allocation and fresh
   balance after each step, final zero balance, balanced GL, payment ledger
   and no stock movement. ERPNext `accounts/utils.py:2154` recalculates
   outstanding from the payment ledger and updates the voucher.
5. Separately, after the concurrency pause ends, verify competing bill
   numbers for one receipt cannot overbill it. A duplicate bill-number test
   alone does not prove this. Reconcile any unresolved result before retry.

## No-charge medication

The installed Marley `healthcare/utils.py:1289` reads a Medication-level
billable flag, whereas the reviewed source is `Medication Linked Item`.
`healthcare/custom_doctype/sales_invoice.py:set_healthcare_services` does
not establish a corresponding ERPNext free line. A zero estimate is not
posting evidence. Keep the [explicit no-charge contract](../superpowers/specs/2026-12-21-invoice-based-handover-design.md#explicit-no-charge-items):
no forced rate, skipped line, implicit promotion or zero Payment Entry.

## Thai certificate rendering

Frappe `utils/data.py:2513` can add `!important` after a CSS data URL,
before the font format descriptor. The legacy print path calls this code
in `utils/pdf.py:113`. The installed backend also has Sarabun as a system
font. Synthetic wkhtmltopdf output used Sarabun with or without the embedded
declaration. A rasterized sample of the canonical template with the
rewritten CSS displayed `ตัวอย่างเท่านั้น ตั้งแต่วันนี้ ชำระเงิน` legibly.
Text extraction did not preserve that exact string. This probe used
synthetic values and the backend renderer, not the full Frappe print
wrapper or a previously issued File. It does not justify switching renderers.

Check both visual output and text extraction on a **new** synthetic issue,
not just the editor preview. Confirm actual renderer, glyphs, page breaks,
private access, recipient scope and audit. Never rewrite or re-sign an
existing certificate as a font fix.

## Layout versions and defaults

The editor loads a saved draft instead of the applied layout when one
exists (`runtime/print_layouts.py:_record`). Frappe 16.54.0
`printing/doctype/print_format/print_format.py:558–609` stores a shared
draft and clears it on Apply. Applying a Clinic layout keeps it disabled.
The Doctor's existing certificate path uses a different, canonical Jinja
format. Applying a layout is not a test of issuance.

`make_default` at line 700 changes the default for the entire DocType, not
just one certificate type or doctor. Do not use it to select a certificate.
Likewise, `model/document.py:3828` copies a document including `no_copy`
fields by default. Reusing visible layout data in a new disabled format
is distinct from cloning a Print Format with its settings and draft.

## Reception: identify the active write path

- Enrolled booking uses `AppointmentBooking.tsx` →
  `appointment-booking.ts:createPractitionerAppointment` → Frappe v1
  `POST /api/resource/Patient Appointment`. The separate
  `clinic_ui.api.appointments.book` wrapper is **not** this form's target.
- `endpoints/session.py:559` advertises enrolled booking, not the converted
  reschedule and cancel actions. `endpoints/appointments.py` returns a
  limited Reception detail with both action flags false. `LiveAppointmentPage.tsx`
  renders this detail before the converted actions and uses the separate
  `ReceptionCheckInController` → `clinic_ui.api.reception_checkin` flow.
  Tests of the dedicated development patient do not qualify those actions
  for enrolled staff.
- In installed Marley `patient_appointment.py:1057–1073`, cancellation
  invokes fee-validity checks, sets status and calls `cancel_appointment`.
  Lines 652–697 can affect coverage, service requests, fees, events and
  in some configurations a submitted single-line invoice. The status
  function also updates a linked procedure prescription. A successful
  screen refresh alone cannot prove correct cancellation. Before exposing
  this action verify native write authority and all applicable linked
  effects and rollback, including stock and accounting, on synthetic cases.

## Staff: Contact identity after worker startup

For one synthetic Pharmacy account on the existing UAT, a read-only
transaction found one matching Contact Email row, one Contact by user,
and one Contact by primary email, all referring to the same Contact.
This is a point-in-time observation, not a profile edit test.

Frappe 16.54.0 `core/doctype/user/user.py:329–343` queues `create_contact`
after commit. `contacts/doctype/contact/contact.py:480–486` returns the
first existing parent for an email, not proof that the match is unique.
`user.py:1484–1548` can create or update a Contact and retry a timestamp
conflict. A successful User save cannot certify the later Contact state.
The Clinic gateway's `_staff_profile_edit_deployment_ready` and
`_staff_profile_contact_trust` remain unqualified. Do not enable profile
editing on the strength of a running worker or this single match.

## Role reads and photo qualification

Frappe 16.54.0 `database/database.py:595–709` supports `get_values` with
ordering, uncached projection and optional blocking row locks. With
`run=False` the installed builder emitted the expected `role` projection
ordered by `name ASC FOR UPDATE` without a limit, `NOWAIT` or `SKIP LOCKED`.
Appointment and visit checks filter on `parent` and `parenttype`; the
dispensing recipient check additionally specifies `parentfield=roles`.
Separate nonlocking reads for the synthetic account returned one-element
tuples for both shapes. This matters for the Before reader's exact role
comparisons. No lock contention was exercised by these probes.

Requalify the photo package before release. Its native case runner binds
evidence to the package source digest (`clinic_photos/tests/run_isolated_cases.py`,
`source_inputs` and `source_digest`). Unit results do not replace native
evidence for the changed source. The annotation child and worker lifecycle
are outside this change.
