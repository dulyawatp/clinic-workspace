# A9 — Checkout and follow-up

## Existing release

The deployed tree `cd98ffb842075d1fed65d0a00f72dc1420e47380` maps
REC-05 to `CheckoutPage`. Its `frontdesk-checkouts` query uses the
legacy client (`app/src/transport/read/client.ts:61–70`), which refuses
native builds before making a request (`app/src/transport/native/legacy.ts:12–21`).
The fixture list does not establish a native checkout queue.

On the private UAT, the two selected staff accounts had different native
permissions. Reception could read, create and write appointments but not
read Sales Invoices. Cashier could read Sales Invoices but not read,
create or write appointments. Neither had general Patient Encounter
read access. These checks concern the selected accounts, not all staff.

Marley exposes `Checked Out` and `Closed` as distinct appointment
statuses. Its free-follow-up setting was disabled. Opening a scheduling
form is not evidence of checkout, eligibility for a fee waiver, or a
payment. A visit can already be Closed while its Encounter is a draft
as demonstrated in [A6](2026-12-29-visit-annotations-uat.md).

## Midnight reconciliation

Only the Patient Appointment digest differed from the post-A7 baseline.
Comparing all 18 appointment rows with the A7 backup identified two
Scheduled rows with changes limited to `modified`, `modified_by` and
`_seen`. The changes at 00:00:07–08 site time were consistent with the
completed daily `update_appointment_status` job starting at 00:00:07.
The installed Marley job saves the eligible appointments, and Frappe's
`Document.reset_seen` records the current user on tracked documents.
No appointment status changed. A separate baseline was retained before
the A9 browser checks.

## Reproduction on the deployed release

Using ordinary staff accounts, Reception in English at 1440×960 and
Cashier in Thai at 390×844 each reached the unsupported state by both
the Checkout navigation link and the direct URL. The successful
reproduction run recorded one login per account, no business POSTs,
and no legacy checkout request. All 18 monitored entries still matched
the separate baseline. This reproduces the defect, not acceptance of
the replacement.

## Branch scope

Native Checkout routes Reception to the existing appointment form only
when booking is enabled. Staff must search and confirm the patient;
the link carries neither patient nor visit identifiers. Cashier gets
the existing private billing handoff destination, not appointment booking.
The destination still authorizes its own reads and writes. The change
does not recreate the fixture queue, grant access to invoices, certify
a same-visit handoff, apply free follow-up terms, book automatically or
set the appointment to Checked Out.

The branch rendered in offline Chrome with synthetic bootstrap data
for REC and CAS in both English and Thai, each at 390×844 and 1440×960.
All eight checks verified the copy, expected link, visible focus,
44-pixel target and lack of horizontal overflow. They did not click the
links or exercise live permissions.

## Same-site deployment and live acceptance

The private UAT now runs `69f10d7f1f4e1064d310e51d9dec24cc8b6f4dd1`:
the deployed A4 tree plus six frontend, catalog and test paths from
`bd6a09f` and `34f7a84`. Typecheck, 4,924 tests and native build passed
on that candidate. All 1,873 source blobs and ten generated files were
checked; all 287 non-UI package files matched A4. No migration, role
change or site change. The new release stayed in service.

The old web process exited 137 after 60.17 seconds, without OOM or
restart. Only logs were writable. Queues and deferred cache were empty.
Before backend detach, 14 fresh backup artifacts passed integrity checks
(894 tables, six sequences, 70 site archive members). No restore was
performed. Backup manifest SHA-256:
`5d6828c6110c9fda3c26302738aa03a9c1eb535c039e690159c1cc223aae1899`.
Relay stop intent to start completion took 157.71 seconds.

Both roles opened Checkout via navigation and direct URL, then clicked
their own link in English at 1440×960 and Thai at 390×844. All four
sessions passed with one login each and no business POSTs.

- Reception reached booking with no patient selected and four master
  searches returned. No patient search or booking was submitted.
- Cashier reached the private billing queue's load button. No queue
  detail, invoice or payment action was requested.

Afterward all ten services ran, all 18 monitored entries matched, and
the clinic, appointments and checkout routes returned HTTP 200 through
all three checks with seven asset hashes verified per path to the server.
Annotation remained enabled, with two annotation versions and one private
lab file. A8 bilingual labels were present in the deployed bundle; the
Doctor and Pharmacy screens were not exercised in these sessions.
