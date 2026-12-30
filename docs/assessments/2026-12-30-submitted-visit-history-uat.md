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

## Navigation limitation in the original release

Someone starting from Patient History cannot use browser Back to open
an arbitrary visit. The existing linked workspace route needs both an
appointment reference and the encounter ID (`app/src/app/routes.ts:48–54`).
The current timeline summary does not carry that appointment reference.
The two identifiers are not interchangeable. Adding a link must not
expose appointment details to users who only have access to a history
summary. This assessment does not add a new permission or endpoint.

## Follow-up: direct Doctor navigation on private UAT

The approved change (`81eb0c3`, `2cedc7a`) supersedes the navigation
limitation above for eligible Doctor visits. The same site now serves
`b1e9d87a229929271ab333cecb7d96ecf7746ec9`, a seven-file delta from the
original release, not the entire development branch. The server derives
the optional reference from the readable Encounter appointment Link.
The destination still checks current access and the check-in witness.
The link does not grant access, launch a draft or copy orders to History.

Before starting the replacement backend, the operator verified a fresh
14-artifact backup (894 tables, six sequences, 70 site archive members).
Manifest SHA-256:
`d3f7e2913c2d919c546eb7fa6ba3a99af931a91f9c6fed8ceb2b9ae36223a418`.
This was not a restore drill. After cutover all ten services were running;
private TLS, mounted package and database baseline checks passed.

In English at 1,440 px and Thai at 390 px, the assigned Doctor opened
History by fresh navigation using the patient reference from the original
visit. The matching card had the exact appointment/encounter URL. Keyboard
focus and Enter opened that submitted visit directly, without browser Back.
Both sessions showed the original issued procedure again. The History card
and timeline had no horizontal overflow. Neither session sent a business
POST. This is Chrome viewport coverage, not a physical phone test.

All 24 monitored datasets matched the pre-cutover snapshot after the
browser checks. Native readback confirmed one linked submitted Service
Request invoiced 1/1 and one unpaid THB 750 invoice with stock update off.
Reception could not read this Encounter under native permissions; the
same-row Reception browser check was therefore not run. Non-Doctor link
suppression, workspace switching and stale destinations have automated
coverage, not live acceptance in this case.

Candidate checks: native build and typecheck passed; 5,012 app tests,
11,357 Clinic tests (41 skipped), 2,352 Photos tests (14 skipped) and
37 offline cutover checks passed. Branch-wide validation still has three
pre-existing Proxy capability failures and nested Biome configurations.
An isolated comparison found the same 1,530 diagnostics by file and rule
as before the change.
