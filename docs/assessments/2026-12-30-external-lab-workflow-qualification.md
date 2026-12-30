# External lab: qualifying native result and workflow options

Read-only follow-up to the [native preflight](2026-12-30-external-lab-native-preflight.md).
Private UAT `b1e9d87`, Frappe 16.54.0, ERPNext 16.52.1, Marley Health
16.6.1. No Workflow was saved, including as inactive. No schema, grant,
template, order, file or clinical record was changed. This is not a
successful dispatch, upload or sign-off test.

## What can be reused

- **Order identity:** keep the native submitted Service Request and the
  original Encounter. The current Doctor order uses a Lab Test Template;
  the billing catalogue also distinguishes that type
  (`runtime/doctor_billing_handoff_source.py:26`). Do not switch paid or
  invoiced sources to another template type to support an attachment.
- **Results:** Lab Test and Observation each have a read-only Link to
  Service Request. Their submit hooks can complete that request; cancellation
  can reactivate it (`lab_test.py:21–35`, `observation.py:51–57`). Neither
  is a neutral way to record receipt of a PDF. All four Lab Test Templates
  use No Result. All six Observation Templates use Quantity. The native
  `result_attach` display condition requires Attach. Creating an Attach
  template alone would not establish an authorized mapping from the
  existing Lab Test orders to that template.
- **Interpretation:** Observation supports `result_interpretation`, but
  `time_of_approval` depends on Final and the existing timestamp. The
  installed `set_result_time` clears it in the other branch. Status is
  also set by the controller (`observation.py:65–84`). Neither this field
  nor an assigned practitioner is an independent signed review record.
- **Files:** Frappe File can reference a document by type and name. The
  installed base `File.validate_duplicate_entry` checks content hash,
  privacy and attachment identity when supplied, and can reuse a file URL
  (`file.py:501–530`). This does not prove one receipt per request,
  immutability or correction history. The current upload binds to an
  appointment and has no request argument (`api/lab_reports.py:32–50`).
  Its browser pending marker is session-local (`NativeLabReports.tsx:19–40`).
  Existing appointment files must not be reassigned by inference.

## Why not activate Workflow on the shared request

The installed `frappe.model.workflow` selects active Workflow by DocType
(`:35–38`). Transition lookup checks read access, current state, Role and
condition (`:44–79`). `apply_workflow` uses document save, submit or cancel
and adds a Workflow comment (`:119–229`). Self-approval handling compares
the actor to the document owner (`:302–303`), not the practitioner who
clinically reviewed the result.

None of Service Request, Lab Test, Sample Collection, Observation or
Diagnostic Report had a `workflow_state` field. The installed Workflow
controller's `on_update` calls `create_custom_field_for_workflow_state`
and `update_default_workflow_status` (`workflow.py:40–89`). With a missing
state field, saving can create a Workflow State Link and fill empty states
on existing documents by docstatus. These calls are not conditional on
activation. Four lab orders and one procedure already share submitted
Service Request docstatus. A transition condition alone does not scope
that initialization to external labs. Reusing Marley's `status` instead
would mix clinical request codes with transport and review states.

## Roles and remaining gap

The tested Doctor held Physician and had one active practitioner; Reception
did not. Their Service Request list queries returned one and four lab
requests respectively. Both accounts had DocType-level Observation
submit rights. Neither had Workflow configuration rights. The tested
Clinic Admin account also held broader privileges; its access is not
proof for Clinic Admin alone. File access and authorization to act on
each exact request must still be verified. No access was inferred from
the sample DOC-04 controls.

## Recommendation for approval, not implemented

Retain native clinical and billing documents. For full F08, evaluate an
**isolated external-lab tracking DocType** using Frappe Workflow rather
than initializing shared Service Requests. Link to the exact native lab
order; keep the provider, reference, dispatch and receipt facts, report
category and physician interpretation on the tracking record. Use private
File references and preserve original reports. Qualify authenticated
actors, transition timestamps, authorized Reception dispatch/receipt,
Physician review, cancellation, correction and retry behavior before
acceptance. Do not assume a role check alone proves clinical assignment.

This is a custom schema decision. No new controller rules, permission
expansion, automatic external transmission or changes to existing orders
are authorized by this assessment. If no extension is approved, retain
ordering and appointment attachments only; F08 / AT-09 / V3-AT-05 stay
open. A narrower alternative is a dedicated native Observation Template
for future structured results, but it does not solve dispatch and receipt
of existing external lab orders.
