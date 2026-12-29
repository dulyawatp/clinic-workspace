# A5 — Doctor visit photos on private UAT

## Scope and preflight

The deployed release was A4 tree `cd98ffb842075d1fed65d0a00f72dc1420e47380`,
not the feature branch. This case follows the [A3 reschedule](2026-12-29-reception-appointment-changes-uat.md):
the synthetic visit was checked in on December 29, then reassigned to
another practitioner for December 30 at 17:00. The check-in witness
predates the transfer. This is not a same-day visit or a new check-in.

The appointment and Patient matched the original A3 fixture. The current
active practitioner resolved to an enabled System User with Physician and
native appointment access. The assigned doctor could read the pair.
In a separate read-only check under that account, the controller called
`frappe.has_permission(doctype, "create")`: File returned true and
Clinic Photo returned false. This was not a direct insert attempt.
This does not establish what the former practitioner can read.

There was one active attested grant, a check-in witness, a published
private Before and no After or non-cancelled encounter. The grant preceded
the Before, which preceded check-in. All 14 existing photo operations
were published. The Before digest matched the synthetic A3 image bytes,
which were also present in the private site archive.

The controller compared SHA-256 digests for 14 Clinic Photos source files
on both the backend and worker against the deployed Git tree. All matched.
The selection covered visit authority, intake, pairing, capture, API
handlers, publication, annotation authority and hooks, not the whole app.
The controller also verified the A4 mounts, backend and worker image, running
scheduler, idle worker, exact-site photo activation, managed-share check
and File and DocShare hooks. The installed versions were Frappe 16.54.0,
ERPNext 16.52.1, Marley Health 16.6.1 and Clinic Photos 0.0.1.
Separately from the browser tests, the controller ran the A4 cutover
`proof.serving` check for `private`, `host` and `backend` before capture
and again after comparison. `/clinic` and `/clinic/appointments` returned
HTTP 200 over private HTTP, host TLS and backend TLS. Seven served asset
hashes matched per transport, not per shell.

The fresh online backup included a single-transaction database dump
(894 tables and six sequences), site archive (63 members), owner marker
and 18-entry baseline. The site archive and monitored entries matched
before and after the dump. Manifest SHA-256:
`1e3eac5e45d718be987bb1a486d9b099fbf79093aaced9d0e614bf9995093ee5`.
This was not a restore test or an offline snapshot of the queue.

## Read-only browser check

The first attempt stopped before login because the operator expected
only two account fields. The corrected operator requires the site field
to match the approved UAT as well. No credential or site change was made.

In English at 1440×900, the assigned doctor opened the linked visit
without a draft encounter. The rendered Before bytes matched the native
image response. The native options reported active consent and allowed
After but not Before capture. The page showed the empty After slot,
framing guidance and file control, without comparison or drawing buttons.
No business write was submitted. The independent observer rechecked
the appointment, consent, original and monitored records after the visit.

## Appointment-only After publication

The assigned doctor submitted one visually distinct geometric PNG through
the linked visit. The operator rechecked the original appointment,
practitioner, consent and vacant slot before forwarding the capture.
It recorded the original request key privately. The initial `pending`
response was not treated as success. Independent readback verified the
published operation, After slot, Clinic Photo and private File against
the original key, expected doctor, framing and exact synthetic image
SHA-256. The same browser session then checked status through the UI
using that key and received `saved`. No capture was retried.

Published operations went from 14 to 15. The only change among the
18 monitored entries was one additional File. Previous File rows,
Before bytes, grant, check-in witness, appointment, encounter records,
annotations and monitored financial and stock ledgers were unchanged.

## Browser comparison

One capture startup and two comparison starts stopped during login.
The diagnostic comparison showed that the login input was visible before
guest bootstrap completed. The browser operator now waits for verified
guest status before entering credentials. No application change was made.

The doctor reopened the same visit in English at 1440×900 and Thai at
390×844. Both the grid and expanded dialog showed decoded images with
localized labels. Each displayed blob matched its slot's native response.
Before matched the A3 image and After matched the distinct submitted PNG.
The framing matched, neither upload nor drawing controls were offered,
and closing the dialog restored focus. These were browser viewports, not
physical devices. Neither comparison submitted a business write.

The observer repeated the publication and baseline checks after comparison.
All 18 post-publication entries matched. All ten services were running,
the worker was idle and the scheduler process present.

## Acceptance boundary

The annotation feature is off. Drawing also requires a single linked draft
encounter with the necessary native permissions. No activation, additional
grant or encounter creation was performed. This case does not qualify
annotation editing, revocation or history, or requalify another release.
