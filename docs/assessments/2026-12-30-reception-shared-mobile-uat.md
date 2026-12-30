# Reception: two patients sharing a mobile number

This test concerns **different patients** sharing a mobile, not [one
patient entering the same number twice](2026-12-30-reception-identical-phones-uat.md).
It uses the existing synthetic A2 patient's mobile and a new synthetic
identity. Optional telephone and email are blank for the new patient.
The earlier unconfirmed operation is not reused.

## Native and Clinic UI behavior

On private UAT `b1e9d87a229929271ab333cecb7d96ecf7746ec9`, neither the
installed field definitions nor single-column unique indexes required
unique numbers on Patient (`mobile`, `phone`), Contact (`mobile_no`,
`phone`) or Contact Phone (`phone`). This alone does not prove that an
insert will succeed.

Clinic UI checks for possible matches before dispatch. Reception can
review a masked match and confirm an intentional duplicate. The server
rechecks the acknowledgement against current matches
(`patient_registration_service.py:251–285,486–507`). This is distinct
from imposing a unique phone number.

The existing `phone == mobile` receipt check concerns two fields of
**one** Patient. Removing that expression alone would neither change
Marley's Contact creation nor remove the receipt's check for the actual
primary phone rows (`patient_registration_effects.py:128–141,186–188`).
It was left unchanged. No new validation, backend logic, permissions,
configuration or deployment was required.

## Preflight

The original active Patient had one primary mobile match and a Contact
linked to that Patient and Customer. The new surname was absent. All
18 committed and four pending registration operations were recorded
before the test. Private TLS and the existing release backup were
verified. A fresh database and site snapshot covered 894 tables, six
sequences and 70 archive members. The focused registration service and
effects tests passed 42 cases and the frontend registration flow passed
12 cases, separately from browser acceptance.

## Live result

Reception submitted the new identity, saw one masked mobile-only match
and selected **Continue for a different person** once. The two HTTP 200
registration requests were the review and its explicit confirmation.
They used the same payload and operation key, adding only the server's
acknowledgement on confirmation. There was no replay.

The browser operator recognized the committed response but exited 1 at
`committed-ui`. It did not establish that the final redirect and success
message completed. The cause of this verifier failure is unknown. No
success receipt was reconstructed. Instead, a separate read-only check
used the authorized Patient reference obtained from the persisted record.
In a fresh browser session, searching by the mobile showed exactly two
distinct patients. Reception opened the new profile and verified its
identity, mobile, date of birth and blank optional contacts.

The exact new operation was committed for the new Patient; the previous
22 operations retained their hashes (19 committed and four pending in
total after confirmation). Each patient had a separate Customer and
Contact, with the same primary mobile and the expected two links to its
own Patient and Customer. The original three records were unchanged.

Across 39 datasets the additions were one Patient, one Customer, one
Contact, one Contact Phone and two Dynamic Links. The only pre-existing
row changed was the Reception User. After the fresh login, substituting
its prior `last_active` and `last_login` in memory reproduced the original
hash. No other dataset changed between the two readbacks. No observed
change to email queue, SMS log, stock, invoices, payments or ledgers.

This confirms shared mobile registration and lookup for this pair, not
same-patient telephone equality or every possible duplicate scenario.
