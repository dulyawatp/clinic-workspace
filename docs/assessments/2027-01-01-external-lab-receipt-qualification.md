# External lab receipt: pre-activation checks

**Hold activation.** Only the first backend increment of the
[option C design](../superpowers/specs/2027-01-01-external-lab-receipt-submission-design.md)
is implemented through `3db5c68` on the feature branch, not installed on
private UAT (`819b874`). These checks used the installed Frappe 16.54.0
source, metadata and unsaved documents in read-only transactions. No
staff assignment, Workflow activation, file operation or patient action.

## Workflow and installation order

The live four-field tracking DocType is not submittable. No tracking
records, Workflow definitions or staff assignments to its two dedicated
roles were present. Both roles had Desk access off. The provider Select
had no options. No custom permission, field or property override for the
tracking DocType was observed.

The candidate metadata passed native `validate_fields` and
`validate_permissions` in memory. `make_amendable()` appended a read-only
`amended_from` link to the 14 packaged fields, not an Amend grant. Neither
that check nor the 226 focused tests establish installed permissions.

An unsaved Workflow with Ordered/Sent = 0 and Received/Reviewed = 1 was
rejected at Received by `Workflow.validate_docstatus()` against the
**live** non-submittable schema. This is expected. Do not activate a
draft-only substitute. First qualify the DocType upgrade, effective
permissions and repeat sync. Check older sites for incompatible draft
receipts before upgrade. `model/workflow.py:444–458` can replace a
mismatched state after controller validation. The new controller rejects
incompatible state mappings before stamping receipt or review.

All four proposed Workflow State names were absent. Of the proposed action
labels Send, Receive and Review, only Review existed. These are global
links, not site-local Select values on the request. Do not alter shared
definitions. Qualify the needed state and action records, provider and
report categories, transition roles and creator approval before use.
`has_approval_access` checks ownership, not clinical assignment. The
prescribing creator must be able to review; a combined-role prescriber
must be able to receive as well. Verify these with actual staff sessions.

## What a confirmation proves

The controller checks saved evidence and forbids changes in the same
transition. This does not compare the saved evidence with an earlier
browser view. `apply_workflow` parses the submitted document and immediately
reloads it (`model/workflow.py:122–123`). `_save` subsequently calls
`check_if_latest` (`model/document.py:823–825,1330–1354`). A change made
before that reload can already be in the action's baseline.

Require a two-session test at both Sent and Received: A views the evidence,
B saves a different report or interpretation without advancing the state,
A confirms. Expect no transition or audit stamp until A sees the new
evidence and confirms again. Check changes to the referenced File separately:
the request timestamp alone cannot attest file bytes. Do not rely on a
client-side refresh or a separate preflight GET to close the race.

## Original report

`File.on_trash` calls `validate_protected_file` (`core/doctype/file/file.py:259–263,601–627`).
For a linked submitted request with protection enabled, that check rejects
deletion. It returns early for a draft. It is not a general immutability
check on File saves. Attachment references, URL and privacy changes have
separate validation (`:170–214,225–251,335–357`). The native File permission
function has an owner branch before its parent check (`:1026–1063`).
These facts do not demonstrate a successful replacement or unauthorized read.

Before opening staff access, verify the same private original, bytes and
parent link from receipt through review; test deletion, replacement,
detachment, publication, correction and access after role withdrawal,
including by the original uploader. Use two orders in one visit and verify
unchanged clinical orders, billing and stock. No File hook or additional
correction privilege is authorized by this assessment. Keep the workflow
closed where a required protection cannot be demonstrated.
