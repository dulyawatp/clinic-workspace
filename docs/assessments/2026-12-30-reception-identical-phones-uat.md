# Reception registration with identical mobile and telephone

## Scope and preflight

One new synthetic identity on the existing private UAT, release
`b1e9d87a229929271ab333cecb7d96ecf7746ec9`. The Reception account had
native Patient create and read access. Both fields were populated with
the same previously unused number; optional email was left blank. No
application, permission, configuration or validation changes were made.

Private TLS and the existing 14-artifact backup verified. A fresh online
single-transaction database dump and site archive covered 894 base
tables, six sequences and 70 archive members. All four supplemental
checksums verified. This is not a restore drill. The new baseline covered
39 datasets plus the registration operation table (18 committed and three
pending). No matching Patient, Customer, Contact or Contact Phone was found.

Before this test, a later comparison to the [Checkout observation](2026-12-30-reception-stale-and-follow-up-uat.md)
found the previous synthetic booking patient's `idx` had changed from 1 to
3. Substituting 1 in memory reproduced the earlier full row hash. The
time and cause of this change are unknown. No correction was made.

## Installed behavior and evidence limits

Frappe 16.54.0, ERPNext 16.52.1 and Marley Health 16.6.1 were installed.
Healthcare Settings had Customer linking enabled. Both Patient fields
were native Data fields. Marley `Patient.update_contact` handles mobile
and telephone in separate steps. Frappe `Contact.add_phone` checks
persisted rows, not the unsaved rows already appended to the document.
With equal numbers, two in-memory rows can be marked primary telephone.
`Contact.set_primary` rejects multiple primaries.

There is also an **existing** Clinic UI receipt check:
`runtime/patient_registration_effects.py:186–188` rejects identical
numbers as proof of successful native effects. This is not a new input
restriction. The registration dispatch commits its pending claim separately
from the Patient and related records. A pending claim alone does not
prove where the second transaction stopped. The deployed-source
registration preparation and effects suites passed 36 tests; these
are separate from live acceptance.

## Live result: registration not completed

The ordinary Reception user submitted the new patient form once in
Chrome. The recorded request contained both fields with the same value.
The web log showed one registration POST, HTTP 200. The visible status
was “Registration is not confirmed. Check status before taking any further
action.” The operator exited 3 (uncertain), not success. No status button,
resubmission or duplicate acknowledgement was used.

Independent readback matched the new operation by site, Reception actor,
`create` kind and exact operation key. It was **pending**, without a
native Patient ID. Committed operations stayed at 18; pending increased
from three to four. All 21 pre-existing operations retained their hashes.
No matching Patient, Customer, Contact or Contact Phone was persisted.

All 39 monitored datasets were present in both snapshots. Of these, 38
matched exactly, including Patient, Customer, Contact, phone rows, links,
appointments, financial and stock records. Only the Reception User row
changed. Substituting the previous `last_active` and `last_login` values
in memory reproduced its full original hash. The separate operation
table was not counted among those 39 datasets.

The observed outcome does not identify the exact failing validation or
prove an exception occurred in Contact rather than another step. The
pending key was preserved. Do not retry this registration or treat HTTP
200 as a saved patient. No database repair, cleanup, redeployment or
additional Clinic UI guard was performed.
