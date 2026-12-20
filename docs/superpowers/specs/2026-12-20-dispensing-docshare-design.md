# Outpatient dispensing: share individual documents

## Approaches

Selected A: use native DocShare for exact records. B, a separate dispensing
handoff DocType, would reduce exposed fields but add a new record type.
This refines the [delivery-first design](2026-12-20-outpatient-dispensing-design.md);
it does not authorize live sharing, role changes or stock movement.

## Proposed access lifecycle

- On explicit release, Doctor shares only the submitted Medication Request
  for the submitted encounter with each eligible named member of the same
  company's Pharmacy queue. This is a shared queue, not personal assignment.
  Require an authoritative recipient roster; do not infer one from Stock
  Manager alone. Show recipients and disclosure before confirmation.
- After confirmed delivery, Pharmacy shares only the submitted Delivery
  Note with the eligible same-company Cashier recipients. Never share Patient,
  Encounter or Medication Request with Cashier as a shortcut.
- Both shares are read-only, no everyone, write, submit, onward share or
  requested notification. Use the actual employee's native document rights.
  Check follower and notification side effects independently. No Core changes,
  permission bypass, privileged proxy or replacement permission engine.
- Retain Pharmacy read access to each shared request after handover and
  billing. Completion removes it from pending work, not from authorized
  history. Historical access is not permission to dispense again. Do not
  grant access to system User accounts, the Patient directory or unshared
  clinical records. Personnel changes remain a separate access review:
  a named share can outlive a role change.
- Cashier policy is separate: propose ending its workflow-created share
  after verified invoicing. Preserve unresolved handovers for authorized
  reconciliation. Never overwrite an existing share or delete a changed
  or independently owned one. Establish durable attribution before automating
  Cashier cleanup. Removing a share cannot revoke other rights.

## Decision B — native sharing with manual reconciliation

Keep native DocShare unchanged. The operator accepts that an independent
native writer can insert another row for the same request and recipient
after Clinic checks it. Do not add a unique index, change isolation, patch
Core or install a new permission layer. Clinic must still preserve existing
grants, including stronger grants, and must not retry an uncertain write.

Check the exact request and named recipients again in a fresh read. If a
recipient has multiple rows, even identical read-only rows, report the
conflict for manual review. Do not pick a row, merge rights, resend, delete,
or revoke. An authorized operator compares the native rows, owners, times,
permissions and Shared comments with the reviewed recipients. Record the
outcome and recheck actual access before resuming. A manual review does not
itself authorize changes to existing grants.

This exception covers duplicate **share rows only**. It never authorizes
duplicate handover, inventory movement, invoice or payment. A share alone
does not prove release or pending work.

## Disclosure and proof required

DocShare limits records, not fields. Medication Request includes level-zero
birth date, blood group, phone, email and comments alongside dosage. Delivery
Note can expose address, contact details and instructions. Hiding fields in
Clinic UI does not restrict Desk/API. Use only separate synthetic records
for positive and unrelated-record negative tests, including search, print,
export, direct reads, retained Pharmacy access after completion and a fresh
session after any authorized Cashier revocation. Stop on excessive
exposure. Do not test with real patient data.

At the initial 18093 baseline, sharing was enabled. Doctor had Medication Request read/share and
Pharmacy had Delivery Note read/share at DocType level. The later synthetic
order confirmed Doctor record-level Read and Share, not Pharmacy access
or revocation. `frappe/share.py` checks the actor, can update an existing
share and may follow the document even with notifications off.

Sharing does not unlock `custom_medication_request` at level 2. Keep it
inactive. Exact row linkage, durable recovery, quantity reconciliation and
combined billing still require independent proof before fulfillment.
