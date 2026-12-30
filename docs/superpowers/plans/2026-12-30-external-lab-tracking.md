# External Lab Tracking Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Qualify an isolated external lab record before exposing patient data or changing a site.

**Architecture:** One `Clinic External Lab Request` links to the original native Service Request. Prove the permission and Workflow configuration offline first. Only a qualified definition moves into the app's synchronized DocType directory.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley Health 16.6.1, Python/pytest.

**Spec:** [External lab design](../specs/2026-12-30-external-lab-tracking-design.md)

## Global Constraints

- One DocType; no changes to shared Service Request, Lab Test, Observation or existing files.
- No added backend rules, permission bypass, SQL, locks, automatic grants or live schema writes in this pass.
- Do not save even an inactive Workflow on the shared clinical DocTypes.

## Review Focus

- Empty permissions may produce broad access; do not rely on an empty list.
- A procedure and a lab can share a visit; a Link alone cannot authorize either.
- Two lab orders on one visit must not share a report by inference.
- A user with multiple roles is not automatically the assigned physician.
- Receipt is not medical sign-off, and cancellation must not reverse the bill.

### Task 1: Qualify the native schema and permission model offline

**Files:** `frappe-apps/clinic_ui/tests/unit/test_external_lab_schema.py`, `docs/assessments/2026-12-30-external-lab-permissions.md`. Keep candidate metadata outside app sync until the permission decision.

- [ ] Verify installed `DocType.before_insert`, permission validation and actual sync/import path for both new and upgraded sites. Identify explicit least-privilege role candidates, conflicts with existing staff permissions and the provider data source. Record any missing decisions; do not create roles.
- [ ] Test `test_external_lab_identity`: assert `meta["name"] == "Clinic External Lab Request"`, `meta["track_changes"] == 1`, required Link `service_request` → `Service Request`, `workflow_state` → `Workflow State`, and no copied patient, invoice or order fields.
- [ ] Test `test_external_lab_permissions`: reject implicit System Manager defaults and unapproved export, share, print, delete or staff grants. Use a temporary offline candidate until a safe mapping is approved; do not commit a failing test.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_external_lab_schema.py` before and after the candidate. Record RED and GREEN separately from proof on installed Frappe.
- [ ] Independent review of permissions and exact proposed provider representation. Stop if native access is insufficient. Commit the reviewed assessment by path.

### Task 2: Package the qualified DocType only after the permission decision

**Approved amendment:** Include `clinic_ui/setup_external_lab_roles.py`,
`clinic_ui/hooks.py` and `tests/unit/test_external_lab_role_setup.py` in
the same package change. `before_install` and `before_migrate` provision
only the two optional no-Desk roles before Frappe imports DocPerm. Test
first adoption, conflicts before mutation, subsequent upgrades and no
staff assignment. No document lifecycle hooks or new clinical rules.
The clinic uses external labs only; do not create a global routing rule.

**Files:** `frappe-apps/clinic_ui/clinic_ui/clinic_ui/doctype/clinic_external_lab_request/{__init__.py,clinic_external_lab_request.json,clinic_external_lab_request.py}` and the Task 1 test.

- [ ] Point the contract tests at the actual package. Confirm missing metadata fails. Add only the qualified JSON, module initializer and empty `Document` subclass. No lifecycle hooks. Re-run the Task 1 command and check that the change introduces no unrelated synchronized files.
- [ ] Verify metadata and permission parity for install and upgrade. Independent review, then commit and push the scoped milestone. Do not deploy an unverified permission model.

### Task 3: Gate native Workflow and real Clinic UI integration

**Files:** `docs/assessments/2026-12-30-external-lab-workflow-qualification.md`; consult `app/src/features/clinical/LabWorkspacePage.tsx` and `frappe-apps/clinic_ui/clinic_ui/endpoints/lab_reports.py` without enabling sample actions.

- [ ] Map each state to native Role, editable fields, audit evidence and document status. Test denial of mismatched, cancelled or non-lab orders, wrong practitioner and wrong workspace. Test two orders on one visit, duplicate receipt, private original retention and correction. Identify what metadata alone cannot enforce.
- [ ] Before any live change, present the exact remaining gaps and seek separate approval for any new logic, access or schema beyond the approved DocType. Plan the UI/transport pass from that evidence. No synthetic status changes or mock data as acceptance.
- [ ] After those gates, use the existing private UAT only, fresh verified backup and approved deployment process. Through Clinic UI, verify one dispatch, receipt, Doctor interpretation, audit and authorized cancellation on separate synthetic cases. Compare original Service Requests, billing, stock and files; never replay an uncertain write. Review and push evidence.
