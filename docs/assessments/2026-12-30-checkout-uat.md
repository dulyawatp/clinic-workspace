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
links or exercise live permissions. The replacement still requires
deployment and click-through acceptance on the private UAT.
