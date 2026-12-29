# Reception: native appointment changes

Reception needs to move an existing appointment or cancel it from Clinic UI
without using Desk. The user chose Marley behavior, including after check-in,
over a clinic prohibition. Do not reset status, check-in or queue position,
create a replacement appointment, require a reason or add a refund workflow.
Show the saved result, even if a moved visit remains Checked In.

## Approaches

Use the installed Marley form actions with Clinic UI authorization. The
alternative of blocking changes after check-in adds an unwanted rule.
Reusing the legacy synthetic handlers would also impose test-specific
restrictions. A generic status edit misses linked effects; an unmediated
call to Marley's status method does not first check appointment Write.

In the explicitly selected Reception detail, offer the same actions as the
installed form for Open, Scheduled, Confirmed and Checked In. Present the
existing date, practitioner or department/service unit and proposed change.
Use native availability and link searches, not typed internal identifiers.
Confirm cancellation separately. Explain that linked documents may be
affected; do not imply that cancellation is a refund.

Reschedule through one Patient Appointment save. For cancellation use
Marley's `update_status(id, "Cancelled")` once, not DocType cancellation.
Check current staff, native permissions, field access and existing clinic
scope against the original appointment and revision. Never retry a write
without reconciliation. Preserve existing roles and non-Reception behavior.

## UAT boundaries

The existing Reception read profile matches an exact role bundle. UAT's
synthetic Reception account now differs only by Patient Editor. Preserve
the original bundle and add its Editor-bearing counterpart through site
configuration after backup and approval. Do not wildcard role membership
or change company, service units, patient privacy or staff assignments.

Use only new synthetic appointments through Clinic UI on the approved site.
Check actual queue, Event, fee, insurance, procedure and accounting effects.
No changes to existing closed appointments, payment settings, core or
production. Report uncovered cases and native gaps before adding custom rules.
