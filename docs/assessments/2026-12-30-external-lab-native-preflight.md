# External laboratory lifecycle: native preflight

**Decision needed for F08 / AT-09 / V3-AT-05.** The current order and
appointment attachment paths do not establish external dispatch, receipt
or physician review. No sample state or billing status counts as clinical
acceptance. This was a read-only investigation, not a live transition test.

## Existing private UAT

Tree `b1e9d87a229929271ab333cecb7d96ecf7746ec9`, Frappe 16.54.0,
ERPNext 16.52.1, Marley Health 16.6.1. Site-level counts below are audit
evidence, not data exposed to staff.

- Four submitted, active Service Requests for Lab Test Templates were
  invoiced. The tested Doctor's permission-filtered query returned one.
  There were no Lab Tests, Sample Collections, Observations or Diagnostic
  Reports. The one private report under `Home/Lab Reports` was attached
  to Patient Appointment, not to a Service Request.
- All four Lab Test Templates used `No Result`. The installed
  `lab_test.py:413–421` skips saving a result in that branch of
  `load_result_format`. Automatic Lab Test and Observation creation on
  invoice submission, sample collection for Lab Test and required lab
  approval were off. There were no active Workflows or Custom Fields on
  the five inspected request/result DocTypes.
- `Lab Test.service_request` and `Sample Collection.service_request`
  are native Links. Lab Test submission sets Completed and can complete
  its Service Request (`lab_test.py:21–30`). Collection tracks collection,
  not handoff to an outside provider. Neither action proves physician
  review of an external report.
- Observation has `service_request`, `result_attach`,
  `result_interpretation` and `time_of_approval`. It requires an
  Observation Template, category, company and patient. The installed
  controller associates approval time with Final (`observation.py:74–84`).
  This does not prove a named physician signed off. No mapping from the
  existing Lab Test Templates to an appropriate Observation Template was
  established.
- At DocType level, the tested Doctor could read/write Lab Test but
  not create or submit it. Neither the Doctor nor Reception had read
  access to Sample Collection or Diagnostic Report. Both had Observation
  create/read/write/submit permission. Thus submit permission alone
  cannot represent Doctor-only review. These are not record-level grants.

## Deployed paths

Doctor orders in `LinkedVisitWorkspace.tsx:816–822` use the linked
Encounter and its Lab Prescription rows. The separate private attachment
RPC (`clinic_ui/endpoints/lab_reports.py:79–123`) resolves the appointment;
it does not accept a lab order identifier. See the [live attachment
test](2026-12-29-external-lab-uat.md). Multiple orders on a visit cannot
be distinguished by appointment alone.

`LabWorkspacePage.tsx:40–62,406–446` uses sample requests and unavailable
actions. The DOC-04 route is not evidence of a working external lab queue.
Focused deployed-source checks passed 130 catalogue/report Python tests,
41 native report UI tests and 14 sample lab workspace tests. No business write, grant, configuration
change, migration or deployment was made.

## Decision boundary

1. **Strict native scope:** retain Doctor orders and appointment-level
   attachments. Keep external tracking and physician sign-off explicitly
   open. Do not infer a request from a date, patient or single file.
2. **If full tracking is required:** first qualify a native Service
   Request and matching result document with request-bound private File,
   explicit provider reference, dispatch/receipt audit and Doctor review.
   Evaluate Frappe Workflow and scoped Custom Fields for missing facts
   before considering any new DocType. Confirm existing permissions,
   cancellation, original file retention and no duplicate effects on
   private UAT before accepting it. This is a proposal, not authorization
   to extend the schema, add guards or change the meaning of native states.
