# A7 — External report attachments on private UAT

## Before provisioning

On release tree `cd98ffb842075d1fed65d0a00f72dc1420e47380`, the assigned
doctor opened the [A6 synthetic visit](2026-12-29-visit-annotations-uat.md)
twice in English desktop Chrome (1440×900) and twice in Thai mobile
emulation (390×844), each time in a fresh browser context.

Appointment detail and the linked draft returned an authorized empty
report list in all four sessions. Both exposed an unfilled upload form.
In the second session for each locale the same draft in Patient History
also returned an empty list, without an upload form. None of the ten
list reads was a permission denial. The 18 monitored entries still
matched the post-drawing baseline.

The native File root `Home` existed, but neither `Home/Lab Reports` nor a
same-named child under `Home` existed. The upload path looks up that folder
before inserting a private appointment attachment
(`clinic_ui/endpoints/lab_reports.py:107–123`). No upload was attempted
during this check.

These lists are distinct from prescribing a lab test via Service Request.
They do not establish a send, receive or clinical review workflow. The
sample rows in `LabWorkspacePage.tsx` are not UAT evidence.

## Pre-change backup

The first archive check expected only two new files since the A6 draft
backup. There were four: two published drawing JSON files and two
private staging copies. Both pairs matched the two published operations'
SHA-256 values, and both staging names matched their journal keys.
No file was removed. All prior file contents matched.

The verified online backup contained 894 tables, six sequences and 69
site archive members. The five-artifact manifest SHA-256 was
`843a15841c13c35fe6ed5eb9793cb8c8e680946c8664e7ffad29b2ecff9f323a`.
This was not a restore test.

## Portable setup

Commit `6887383` wires the same setup function to `after_install` and
`after_migrate`. It checks the native Home root, rejects conflicting
paths or sibling names, preserves an existing canonical folder, and
rechecks the persisted folder after native creation. The function does
not commit, grant permissions or change the upload endpoint.

The Clinic UI and site-template Python suite passed 11,498 tests with
41 skipped. These tests cover hook wiring and simulated lifecycle cases;
they are not an installation or migration of the deployed release.

## Site-scoped setup

The approved maintenance run executed only the committed helper, not a
site migration or deployment. The private intent and acknowledgement
matched the helper digest and pre-change receipt. The precommit snapshot
and independent readback found one new folder and no other File changes.
The other monitored entries matched the backup.

The first browser attempt stopped at login. The operator recorded a
transport error, zero completed logins and zero uploads. An independent
recheck still found an empty report folder.

## Doctor upload

The next session confirmed empty report lists on both the appointment
and the linked draft before upload.
The assigned physician attached one synthetic `report.pdf` through the
linked draft in Clinic UI. The browser acknowledgement and independent
readback matched the File ID, appointment and submitted bytes. The
single private report belonged to the doctor and was attached to the
Patient Appointment, not directly to a Service Request.

Only File changed among the 18 monitored entries: one folder and one
report. The site still had four Service Requests, zero Lab Tests and
zero Diagnostic Reports. All ten services were running and the worker
and queues were idle at the checkpoint.

The first read-only reopen verified the PDF bytes in the appointment
and linked draft, but blocked internal Chrome PDF viewer resources.
That run did not establish successful rendering or History access.

## Reopen and preview

The operator allowed the built-in viewer's 11 local resources only within
the verified PDF preview and limited its locale initialization to the
top-level Clinic page. These were test-tool changes, not application or
site permission changes.

In fresh English desktop and Thai mobile-emulation sessions, the assigned
doctor reopened the same report in appointment detail, the linked draft
and Patient History. All six previews matched the synthetic PDF bytes
both in the private response and the browser blob. Chrome reported a
successful one-page load at 100% in each case. Neither session submitted
an upload or reported blocked requests or browser errors. The final
independent readback passed.

The Download links referenced the expected private File ID. The native
download action and saved file were not tested. This result does not
cover another user's access, another visit, physical phones or visual
accuracy of every rendered PDF element.
