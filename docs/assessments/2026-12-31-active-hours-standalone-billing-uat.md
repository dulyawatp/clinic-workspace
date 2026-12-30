# Active schedules and standalone receipt billing — private UAT

## Selective release

The existing private UAT moved from tree `64bc271` to
`647cec9c86a6f669d781fc41553bebed1ce22fd1`. The candidate applied the
`app/src` and `frappe-apps/clinic_ui` changes from `2b32dc1`, `9f7de1a`
and `e80cd1e` only. It is not branch HEAD. External Lab validation, the
linked Encounter lookup refactor and changes to Clinic Photos were not
included. No migration, site creation, permission change or proxy
configuration change.

Candidate checks: app typecheck and native build succeeded; 5,060 app
tests, 11,483 Clinic tests (41 skipped) and 2,352 Photos tests (14
skipped) passed. Package manifest SHA-256 (302 files)
`2428af8aad991c16c37669df93cf476cb6c200f020f0fc3a0ec280d8cac87940`;
UI manifest of hashes (10 files)
`7c20aa443499c5a6bb6a2bcb59c9fd7e765491b86a8ed80baaf2d4517e48165b`.

After stopping the private relay, scheduler, web and worker, the operator
verified empty job and deferred queues, no other site DB connections,
and a fresh offline backup. It covered 895 tables, six sequences, 70 site
archive members and a checked queue snapshot. All 14 artifacts verified
against manifest SHA-256
`279d7efe25200c9864303f1a540a4c4c3f19f2f99371cf99dc11f5ced9cebfef`.
The previous web and scheduler exited 137 and 143 respectively; neither
reported OOM or a runtime error. The previous backend exited 0. Retained
the stopped source for recovery; no restore was performed.

The replacement backend started behind the route barrier. Private checks
preceded relay restoration. The interval from relay stop intent to start
completion was 145 seconds. All ten services were running, with an idle
worker, scheduler process and empty queues. Three shell routes returned
HTTP 200, with seven asset hashes matching per check, over the internal
route and through private HTTPS from the host and backend. All 28 baseline
fields matched before shutdown, in the backup and after restoration.
External Lab remained empty without a Workflow or role assignments.

## Pharmacy — receipt discovery only

After a separate verified online backup, the synthetic Pharmacy user
opened six distinct submitted, unbilled, standalone Purchase Receipts in
Chrome through Clinic UI. Native line read access and Purchase Invoice
read/create permission were confirmed. Each detail supplied its exact
receipt name and revision as the invoice source and displayed the preview
action. The operator did not invoke preview, save, submit or payment.
All six remained unbilled and the 28 baseline fields were unchanged.

This closes the [deployed action gap](2026-12-31-native-functional-checkpoint.md)
for these six single-line sources only. It is not proof of mapping,
posting, payment, multi-line behavior or schedule changes.
