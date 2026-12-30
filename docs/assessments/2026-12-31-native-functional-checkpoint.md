# Native functional checkpoint — 31 December 2026

These are **read-only prerequisites**, not a new end-to-end pass. The
private UAT still serves tree `64bc271`. The branch contains changes
that were not deployed. The 10 December integration matrix is a checklist,
not a current record of all outcomes.

## A — clinical and reception

- [One lost Patient edit response](2026-12-31-reception-lost-response-uat.md)
  was recovered through explicit reload and a second session. This does
  not close registration recovery (R2) or the separate
  [identical telephone case](2026-12-30-reception-identical-phones-uat.md).
- `3aec45e` validates the tracking document on the branch only. The
  installed framework accepted its candidate permissions in memory
  (14 fields, two permission rows); no active Workflow was found. The
  installed File controller includes the Clinic Photos mixin. Native
  `File.validate_protected_file` still skips draft parents. No test
  establishes retention for a lab report by virtue of photo protection.
  Keep [the release gates](2026-12-31-external-lab-transition-boundaries.md)
  open, including independent File operations and revoked access.

## C — staff and scheduling

Five synthetic staff accounts each had exactly one Contact by user,
one matching primary Contact Email and one Contact by primary email,
all agreeing per account. The administrator could read those Contacts.
This does not prove the worker will still select the same Contact after
commit. Profile editing and synchronization remain unqualified.

The administrator could read nine Practitioner Schedules (largest: 24
slots). Installed Marley `PractitionerSchedule.validate` checks maximum
appointments against the interval and duration, not a 56-row ceiling.
`e80cd1e` removes the active read and append ceilings, not the onboarding
rules. The 56→57 append and final-row overlap rejection are automated
tests only. Verify existing appointment revisions across a real Clinic UI
append after deployment. This is not edit or cancellation support.

## B — payments and stock

All nine submitted Payment Entries (six Customer receipts, three Supplier
payments) had two GL rows each in the reconciliation. Debits and credits balanced
to the paid amount; the receiving debit or paying credit matched the
specified account and amount. Absolute net Payment Ledger
amounts by invoice matched the allocated references. No Stock Ledger
Entry used those Payment Entry vouchers. This checks existing postings,
not a new settlement, a bank transfer, or outstanding recovery.

Pharmacy could read eight submitted Purchase Receipts. Six were standalone,
entirely unbilled and single-line. Neither delivery receipt flag was on.
No submitted multi-line standalone fixture was found. The deployed tree
still resolves a Purchase Order at `endpoints/supplier_invoices.py:125`.
Its `NativeReceiptWorkspace.tsx` lacks the standalone invoice action.
The branch adds the action for eligible sources; changing the delivery
flags would not deploy it. Do not create another receipt to work around
the missing action.

Both Medication Linked Item rows were billable. A free-item field on an invoice or delivery
line does not prove a zero rate survives Marley pricing.

## D — certificates

The seven certificate fields are present. Both enabled Letter Heads had
template markers in their content and neither had a footer. Preview and
issue still use `no_letterhead=1` in `runtime/certificate_layout_render.py`
and `runtime/certificate_release.py`. Do not infer letterhead or signature
support from the [four successful PDF opens](2026-12-27-certificate-fields-uat.md).
Outside tests, installed `make_access_log` queues deferred inserts. The
cache uses temporary storage. The [two missing pre-restart records](2026-12-28-reception-contacts-uat.md)
are a separate case. Persistence across restarts remains unproven.

## E — linked visit lookup

Installed Frappe `db.get_values` with `run=False` generated an ascending
name lookup by appointment excluding cancelled Encounters, with `LIMIT 2
FOR UPDATE`. Non-locking reads returned matching one-column tuples for
eight linked Encounters. No locking
query was executed by this probe. This is not concurrency evidence.
