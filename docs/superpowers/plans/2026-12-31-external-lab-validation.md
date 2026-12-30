# External Lab Validation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bind each external result to the correct order and let only its assigned physician finalize an interpretation.

**Architecture:** Validate ordinary saves on `Clinic External Lab Request` only. Native Workflow controls transitions; the controller checks clinical evidence and attributes actions to the session. Keep native permissions, Version and private File. No activation in this pass.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley Health 16.6.1, pytest.

**Spec:** [Tracking design](../specs/2026-12-30-external-lab-tracking-design.md), [transition boundaries](../../assessments/2026-12-31-external-lab-transition-boundaries.md). The user approved order validation and immutable linkage, assigned physician review, transition evidence and post-review protection.

## Global Constraints

- No core changes, SQL, locks, permission bypass, role grants, Submit, File hooks or automatic transmission.
- No writes to clinical orders, appointments, billing or stock. No use of existing appointment files as request results.
- Use the existing UAT only. No site migration or staff exposure. This pass does not prove original-file retention.

## Review Focus

- A procedure and lab on one visit must never be interchangeable.
- A prescriber can review their own order; document ownership alone proves nothing.
- Reception must not need access to Encounter or Practitioner.
- A same-state edit must not replace evidence or forge reviewer metadata.
- A result from a second order on the same visit must fail validation.

## Task 1: Bind the order

**Files:** Under `frappe-apps/clinic_ui/`, modify `clinic_ui/clinic_ui/doctype/clinic_external_lab_request/clinic_external_lab_request.{json,py}` and `tests/unit/test_external_lab_schema.py`; add `tests/unit/test_external_lab_validation.py`.

**Interface:** `ClinicExternalLabRequest.validate(self) -> None` uses `self.get_doc_before_save()` and the native session. Replace the empty-controller test with scope checks, not a blanket exception for writes.

- [ ] Write tests for creation against a submitted active lab order, denied read, wrong template, missing or mismatched Encounter child, inactive or different prescriber, changed request, and a Reception save with no Encounter or Practitioner read.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_external_lab*.py`; confirm missing validation fails.
- [ ] Mark `service_request` set-once. Require exact readable submitted `Service Request`, `Lab Test Template`, `active-Request Status`, `Patient Encounter` source and order group. Reject changed binding or inconsistent fetched practitioner. On creation and review check the Doctor role, active linked practitioner matching the session, readable submitted Encounter with appointment, matching patient/company/practitioner and exactly one matching `lab_test_prescription` row by request and `lab_test_code`. Never fetch those restricted documents as Reception.
- [ ] Re-run the focused command; require green, independent review and commit by path. Do not deploy a partial controller.

## Task 2: Validate evidence and protect sign-off

**Files:** Same controller, metadata and tests as Task 1. Extend `validate` without introducing another write path.

**Interface:** `provider_reference` is Data; `report_category` is a
site-configured Select and must match a configured choice at receipt;
`report_file` links to File; `interpretation` is plain Small Text.
Use Datetime for `*_at` and read-only User Links for `*_by`. The actual
dispatch time is staff-entered; receipt and review times are read-only.
All evidence comparisons include same-state saves. Preserve the original
role matrix; use no client-only enforcement.

- [ ] Test valid preparation and transition saves, missing Workflow, skipped steps, forged actors, wrong-role same-state edits, unconfigured or invalid provider, public or wrong-parent file, blank interpretation, revoked practitioner, terminal edits and reopened review.
- [ ] Run the Task 1 command and confirm new behavior fails before implementation.
- [ ] Use `Ordered → Sent → Received → Reviewed` with native Workflow permission checks. Require an active Workflow for this DocType; accept only an initial Ordered record. Do not invent a cancellation or correction path while authorization and original retention are unresolved.
- [ ] Allow `Clinic External Lab Reception` to prepare `provider`, optional `provider_reference` and `sent_at` before dispatch. Require a configured destination and actual sent time at Sent. Freeze those fields and stamp `sent_by` from the session.
- [ ] Before Received, Reception prepares `report_category` and `report_file` (File Link). Require a readable private report attached to this exact persisted tracking document, not merely its appointment. Stamp `received_by` and `received_at` server-side. Freeze the reference; recheck it at review. This does not prevent independent File operations.
- [ ] Only the assigned `Clinic External Lab Doctor` may prepare `interpretation` after receipt and review with nonblank text. Set `reviewed_by` and `reviewed_at` from the session and server clock. Reject client-supplied audit changes, premature data, changes to finalized evidence and saves after review. Check the persisted inputs used by `apply_workflow`, not only incoming values.
- [ ] Run the focused command, then `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests deploy/clinic-site-template`. Independent review and push the tested milestone.

## UAT evidence and release gate

On `64bc271`, all four inspected lab requests matched exactly one native
prescription row and a submitted Encounter with appointment. The tested
Doctor could read one matching request, Encounter and Practitioner;
Reception could read four requests but zero related Encounters or
Practitioners. None of the inspected binding fields allowed updates after
submission. No records were written.

Before deployment, separately qualify the provider list, native Workflow
configuration, original-file protection from receipt, retries, cancellation,
corrections and record isolation. Test through Clinic UI with approved
synthetic staff after a fresh backup. Do not infer live acceptance from
controller tests or enable staff access in this pass.
