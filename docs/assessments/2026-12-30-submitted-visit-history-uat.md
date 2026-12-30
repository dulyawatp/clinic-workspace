# Patient History after a submitted non-stock order — private UAT

## Scope

Use the existing synthetic visit from the [A10 billing run](2026-12-30-procedure-billing-uat.md),
not a new appointment. The installed tree is
`d6085013ce08d70a70bcb5fc64140adfec5f15d9`. The intended flow is to open
the submitted encounter as its assigned Doctor, follow Patient History,
locate the same visit and return to its issued procedure. A billed order
does not establish that a procedure was performed.

## Preflight

The private TLS check returned HTTP 200 with CA verification. All ten
services were running. The deployed package, owner, configuration and
database address matched the pinned release. The existing backup command
stopped because the booking and check-in intent files are not deployment
actions. Neither intent was removed or replayed. An independent read of
the pinned pre-deployment manifest matched all 14 artifact hashes. This
is not a post-billing backup or restore test.

The assigned Doctor could read one appointment and one submitted
encounter for the synthetic patient. One prescription linked to one
Service Request with invoiced quantity 1. The invoice remained unpaid
at THB 750. The 22 monitored datasets matched the post-issue baseline.
This single-visit case cannot demonstrate chronological navigation across
many visits or access by a different practitioner.

## What the deployed interface supports

`LinkedVisitWorkspace.tsx:711–713` links to Patient History using the
opaque patient reference from the appointment context. The native
timeline (`VisitTimeline.tsx:64–96`) renders encounter date, identifier,
status and practitioner, with separate lab report, photo and note
controls. `encounter-read.ts:8–22,47–55` consumes encounter summaries;
the deployed `frappe_gateway.py:4313–4337` checks Encounter read access.

The timeline does not project procedure orders or provide a direct link
from a visit card to its encounter. A successful browser Back navigation
would establish return to the original visit, not opening any historical
visit from the timeline. The linked visit shows an issued order, not a
record that a procedure was performed. No new fields or clinical access
are introduced in this check.

## Live result

The assigned Doctor followed the Patient History link from the submitted
visit in two fresh Chrome sessions. Both English at 1,440 px and Thai at
390 px showed the exact encounter on the first page for the same patient,
with submitted status and matching practitioner. Neither card exposed a
link back to that encounter. Browser Back returned to the original visit
in both sessions, where the issued order `UAT A10B ทำแผล + dressing / 10%`
was visible again. The history card itself did not show that order.

The operator permitted only login POSTs and used unmodified responses.
All four offline operator tests passed. The comparison after both
sessions matched the same 22 post-issue datasets. No new appointment,
order, invoice or payment was submitted. The mobile check was a Chrome
viewport, not a physical device.

## Navigation limitation

Someone starting from Patient History cannot use browser Back to open
an arbitrary visit. The existing linked workspace route needs both an
appointment reference and the encounter ID (`app/src/app/routes.ts:48–54`).
The current timeline summary does not carry that appointment reference.
The two identifiers are not interchangeable. Adding a link must not
expose appointment details to users who only have access to a history
summary. This assessment does not add a new permission or endpoint.
