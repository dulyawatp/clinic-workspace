# Reception: stale Patient edits and scheduling from Checkout

## Scope and starting evidence

Private UAT, tree `b1e9d87a229929271ab333cecb7d96ecf7746ec9`, Frappe
16.54.0, ERPNext 16.52.1 and Marley Health 16.6.1. The two scenarios
use different existing synthetic patients and the ordinary Reception
account. No new grants or application changes are part of this check.

- **Patient edit:** The [A2 record](2026-12-28-reception-contacts-uat.md)
  has an empty Patient telephone and email. Its one readable Contact
  retains the prior primary telephone and four phone rows. Its links
  point only to that Patient and Customer. Reception can write the
  Patient telephone. Two editors must start with the same revision.
  A local refusal after a refresh is distinct from the server rejecting
  an old `base_modified` with `409 STALE_VERSION`. This is a sequential
  stale-form test, not a simultaneous-write test.
- **Checkout:** The [A10 patient](2026-12-30-procedure-billing-uat.md)
  has one closed appointment. Reception can create appointments and read
  the chosen appointment type. [Checkout](2026-12-30-checkout-uat.md)
  opens the ordinary booking form. Staff must reselect the patient.
  A new booking does not establish a native follow-up relationship,
  fee exemption or checkout status change.

Private TLS verification succeeded. The release backup still matched all
14 checksums. A supplemental online snapshot used a single-transaction
database dump and site archive, with 894 base tables, six sequences and
70 site archive members. The archive bytes and monitored database baseline
were stable across capture. All four supplemental artifacts passed
checksum verification. This is not a restore test. Native appointment
confirmation and reminder settings were off, no outgoing Email Account or
SMS gateway was configured, and the site mail server pointed to Mailpit.

## Focused automated coverage

On the deployed candidate source, `test_production_patient_edit.py` and
`test_endpoints_patient_write.py` passed 108 tests. The patient write
gates, booking return and Checkout UI suites passed 50 tests. These
results do not establish live browser behavior.

## Live stale edit

Two independent Chrome sessions of the same Reception user opened the
same Patient revision before either save. Only the telephone field was
edited; unchanged demographics were checked in each request. The first
save restored the telephone already primary on the linked Contact. HTTP
200 `updated` and a separate fresh profile read confirmed that telephone
and an advanced revision. The second editor submitted a different
synthetic telephone against the old revision once. The server returned
HTTP 409 `STALE_VERSION`, not just a local refusal. No retry was made.

A separate browser verification and native readback found the first
telephone and its exact new revision, not the stale value. Across the
two attempts, the Patient gained one Version and only `phone` and
`modified` changed on that Patient. Its Customer and Contact each changed
only `modified`. Four Contact Phone, two Contact Email and two Dynamic
Link rows also changed. All belonged to the same Contact. Substituting
their pre-test timestamps **in memory only** reproduced their original
row hashes. No rows were added or removed in these tables.

The other 29 of 35 monitored datasets, including appointments, orders,
invoices, payments, stock and financial ledgers, matched the pre-edit
baseline. The successful change was retained. This case does not cover
shared Contacts, identical mobile and telephone numbers, mid-edit permission
revocation or a lost response.

## Live Checkout discovery

The browser operator clicked the follow-up action as Reception, searched by patient **name** and
selected the matching synthetic record. Company, department, practitioner
and appointment type matched the original visit. The authorized slot
lookup for 6 January 2027 offered 17:00–18:00 and 22:30–23:30. The
appointment type specifies 30 minutes; an availability window is not the
booked duration. Reception could select the practitioner through the
existing lookup but could not read the full Healthcare Practitioner
document. No extra permission was granted. A separate native comparison
matched all 35 datasets to the initial snapshot after discovery. No slot was booked by
this read-only check.

## Live Checkout booking

After the stale edit, a fresh online database and site snapshot passed
the same four checksum checks. Native `Patient Appointment.duration` was
configured to fetch `appointment_type.default_duration`, not only when
empty. The operator repeated the Checkout selection in English, selected
the 17:00 window and confirmed once. An exclusive intent was recorded
before the click. Both the unmodified UI request and returned document
specified **30 minutes**. The success message contained a visible link
whose text and URL matched the returned appointment ID. No retry or
check-in followed.

Independent readback found exactly one new **Scheduled** appointment for
6 January 2027, 17:00–17:30, with the expected patient, practitioner,
department, company, type, service unit and Reception owner. Video and
invoicing were off. The original appointment stayed Closed. All
pre-existing rows in the 35 monitored datasets retained their hashes.
The only additions in that set were one Patient Appointment, one linked
Event for the same half hour, and one Communication referencing that
Event. The other 32 datasets, including the original orders, invoices,
payments, stock and financial ledgers, were unchanged.

The Communication had medium `Event`, status `Linked`, direction `Sent`
and no recipients. That direction is not a delivery receipt. Email Queue,
SMS Log and Notification Log had no observed delta. Google Calendar had
no configured records and the Event's sync flag was off. These are
database observations, not an external delivery or network test.

This verifies one ordinary new appointment reached from Checkout. It
does not verify free follow-up terms, automatic linkage to the previous
visit, parallel booking, or a second device or locale for this write.
