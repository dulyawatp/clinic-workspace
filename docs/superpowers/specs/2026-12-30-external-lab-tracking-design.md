# External lab tracking without changing clinical orders

## Intent and authorization

One app-owned Frappe DocType, `Clinic External Lab Request`, tracks
manual external testing. This is the approved extension boundary, not
approval for additional custom backend rules, staff grants or a change to
Marley. The installed stack has order and result records, but no verified
end-to-end external dispatch, receipt and physician sign-off flow. See
[native qualification](../../assessments/2026-12-30-external-lab-workflow-qualification.md)
and F08 / AT-09 / V3-AT-05.

## Approaches

The selected approach isolates external tracking from the shared
Service Request. Putting Workflow directly on that DocType risks
initializing existing procedure orders. Reusing Observation completion
can change clinical status and does not establish external dispatch.
Appointment attachments alone cannot distinguish orders on one visit.

## Design

Use a required `service_request` Link, an opaque name, native Version
tracking and a declared `workflow_state` Link to Workflow State on the
new document only. The order remains authoritative for patient, visit,
ordering practitioner, test and company. Do not copy demographics,
financial status or order items. A link alone does not enforce eligibility.

The proposed manual sequence is Ordered → Sent → Received → Reviewed.
Dispatch needs the external provider, provider reference when available,
and actual sample sent time. Receipt needs a report category and private
File linked to the tracking document. Review needs interpretation, an
authorized physician and server evidence of actor and time. Keep original
files, audit corrections, and distinguish cancelling tracking from
cancelling a clinical order. No automatic transmission or billing changes.

Use native Workflow, Role permissions, private File and Version where
verified. Do not assume that Supplier represents a laboratory, that
the user who owns the document is its reviewer, or that Workflow role
membership alone proves assignment. Keep the existing appointment file
path separate. No new portal access, grants by default or sample actions
presented as live.

## Release boundary

Start with offline schema and permission qualification. In installed
Frappe 16.54.0 `DocType.before_insert` can add System Manager permissions
when permissions are empty; a zero-basic-rights row is invalid. Do not
ship either workaround. Do not import an executable schema or Workflow
until installation and upgrade permissions are reviewed. Any new role,
staff assignment, provider mapping or additional business rule needs an
explicit decision before activation. No edits to shared Workflow states
or to existing UAT records to demonstrate success.
