# External lab: what the installed Workflow can enforce

Read-only inspection of private UAT `64bc271` after the
[targeted installation](2026-12-30-external-lab-targeted-uat.md).
There are no tracking records, Workflow definitions for this DocType
or assignments to either role. No transition or file write was attempted.

## Current boundaries

- The four fields are at permission level zero. The tracking DocType
  is not submittable. Both roles can write, only Doctor can create,
  and neither can submit, cancel or amend. There is no interpretation
  field or dispatch time yet.
- Frappe 16.54.0 `model/workflow.py:120–151` reloads the saved document
  before evaluating an action. Conditions must see the relevant saved
  values; passing unsaved form values with the action is insufficient.
  The selected transition checks role and condition. Self-approval
  compares the session user with the owner (`:302–303`), not with the
  practitioner. Disabling self-approval can block the ordering physician
  from reviewing their own request.
- In `validate_workflow` (`:277–291`), transition lookup runs only on a
  change of state and uses the prior document. A role allowed to perform
  a transition does not by itself limit same-state field edits.
  Higher permission levels can separate fields by role; `set_only_once`
  can protect an established link, not establish its initial eligibility
  (`model/document.py:821–837,1263–1275,3189–3193`).
- Private File is not equivalent to immutable File. The native File
  permission function has an owner branch and can consult parent write
  for deletion. `validate_protected_file` returns early for draft parents;
  a submitted parent with `protect_attached_files` can block deletion
  (`core/doctype/file/file.py:601–627,1026–1063`). This does not establish
  protection against replacement or access after revocation. No live
  deletion, permission denial or correction was tested.

## Decision before enabling staff

Keeping every state in draft preserves the current rights but does not
establish a final signed record. Native submission at review with
attachment protection would require making only the tracking DocType
submittable and granting its Doctor role Submit. That option still leaves
the interval between receipt and review unprotected by the submitted-file
rule. Submission at receipt would instead require Reception Submit and
an after-submit review path with Doctor Submit permission as well
(`model/document.py:1387–1389`); neither grant is currently approved.

Do not use a status label or UI-only restriction as evidence of sign-off.
Any additional rights or server validation require a separate decision.
Before acceptance test wrong-order and wrong-practitioner access, two
orders in one visit, same-state edits, private original retention from
receipt, retry, cancellation and correction history. Keep all changes
independent of clinical order status, invoicing and stock.
