# External lab: submit on receipt, review after submission

This adds the selected option C to the [tracking design](2026-12-30-external-lab-tracking-design.md).
Only `Clinic External Lab Request` changes. Reception confirms receipt of
the original report, not clinical approval. Only the prescribing Doctor
may interpret it and confirm review.

## Approaches

Keeping everything in draft leaves the original outside native submitted
attachment protection. Submitting at Doctor review leaves that same gap
between receipt and review. **Submit at receipt** closes the deletion
gap earlier, at the cost of requiring both dedicated roles to have Submit
on this DocType and a carefully limited after-submit update.

## Approved path and proposed implementation

| State | Native status | Permitted work |
| --- | --- | --- |
| Ordered | Draft | Doctor creates the exact order link. Reception prepares dispatch. |
| Sent | Draft | Reception records the category and private original against that request. |
| Received | Submitted | Reception confirms saved receipt evidence. The prescribing Doctor can then save interpretation. |
| Reviewed | Submitted | The prescribing Doctor confirms the saved interpretation. No further edits. |

Use native Workflow, document permissions, private File, Version and
`protect_attached_files`. Only the receipt transition can submit. Give
Submit to the two existing dedicated roles only; do not assign them to
staff automatically. Keep current create/read/write boundaries. No
Cancel, Amend, Delete, new Desk access or changes to shared orders,
billing, stock or appointment attachments.

Proposed `Allow on Submit` fields: `interpretation`, `workflow_state`,
`reviewed_by`, `reviewed_at` only. Derive reviewer and time on the
server, never from user input. Keep order, practitioner, dispatch,
receipt, report reference and prior audit fields fixed. Apply existing
order, prescriber, evidence and terminal checks on both save/submit and
`before_update_after_submit`: Frappe 16.54.0 calls the latter instead of
controller `validate` for submitted edits (`model/document.py:1655–1664`;
`model/workflow.py:211–219`). Check the prior and proposed state/status
pair, including direct saves and submits. Native owner checks must not
substitute for prescriber identity. The prescribing Doctor normally creates
the request, so the review transition must allow the creator to act while
still requiring the exact prescriber. Frappe checks the document owner,
not who received the file (`model/workflow.py:137,303`). Verify combined
roles separately. Proposed default: a person with both roles may receive
and review the same report only when they are the exact prescriber for
review. Check each action separately; do not infer one role from another
or introduce a separate-person rule. Use synchronous submission and read back `docstatus`
and state together; do not report receipt from a queued action.

Proposed confirmation rule: confirm only the evidence the actor saw.
If the saved report or interpretation changed, even in the same state,
show the latest evidence and require fresh confirmation. Native
`apply_workflow` reloads the saved document, so qualifying this requires
checking the confirmation path, not just the controller. Verify native
version handling before release. If insufficient, get approval for a
separate implementation before adding a custom concurrency mechanism.

## First increment and release gates

The first increment covers the app-owned DocType, controller and tests
only. It does not install or enable a Workflow or deploy to a site.

Test allowed transitions and denials: wrong role or prescriber, two
orders in one visit, changed or missing evidence, forged audit fields,
direct submission bypass, edits after review, stale actions and interrupted
responses. Read back before any retry. Verify effective permissions and
metadata on new and upgraded sites, including existing overrides.

Native deletion protection does **not** prove the original cannot be
replaced, detached, made public or accessed after revocation. Verify those
separately from Received onward, including the uploader. If native controls
fall short, stop before activation and present the gap; no File hook is
approved. Preserve originals and audit history for corrections. Correction
and cancellation authority still require a decision before staff use.

Do not activate a Workflow, grant staff roles or assume provider/category
options. Require site-specific configuration and synthetic Clinic UI UAT
on the approved site with fresh backups, document and file readback and
unchanged financial and stock records before acceptance.
