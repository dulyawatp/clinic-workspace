# Reception Patient Edit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Allow authorized Reception staff to edit a patient and verify linked effects on the existing UAT.

**Architecture:** Reuse the production profile, capability, gender lookup and patient update RPC. Preserve opaque generation-bound identity and original revision through native Document.save.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1, React, Vitest, pytest.

**Spec:** docs/superpowers/specs/2026-12-28-reception-patient-edit-design.md

## Global Constraints

No core changes, bypass, raw SQL, custom locks, automatic retries, new business rules or implicit staff grants. No changes to dev authority, registration or duplicate policy. Keep wire response `{status:"updated",patient}` and existing flat request with `operation_key`, `workspace_patient_id`, `base_modified`, `first_name`, `last_name`, `sex`, `dob`. For enrolled edits last_name and dob may be empty strings when optional. No live access by implementers. TDD and focused checks only; report exact commands, exit status and evidence. Controller owns commits, push, broad checks and UAT.

## Review Focus

Native rights exceed UI fields; inherited permissions must not be widened.
Forged, stale or recreated identity must not mutate a patient.
Background refresh cannot attach a newer revision to old fields.
Nested hook failures and uncertain transport must not permit automatic replay.
Native messages must not disclose Customer/Contact identifiers.

### Task 1: Provision and assign the Editor

- [ ] Add failing Python tests for role provisioning, catalog, registration compatibility, allowed and denied role combinations. Run focused pytest and capture RED.
- [ ] Own only deploy/clinic-site-template role manifest, validators, provisioning, registration checks and their tests; clinic_ui core patient_registration_roles.py, policy.py, owner_clinic_role_assignment.py, staff role runtime helpers, staff catalog sections only of frappe_gateway.py, and matching Python role/staff tests. Use `REC_PATIENT_EDITOR` = `Clinic Reception Patient Editor`, level 0 Patient Write and only native prerequisite Read if necessary. No Create/Delete/Export or changes to existing Reader/Creator, no broad base role changes. Keep selection separate, idempotent install and upgrade. Preserve existing check-only behavior for staff without Editor. No session.py or React edits.
- [ ] Run focused tests GREEN and report exact permissions, role parity and upgrade steps.

### Task 2: Enrolled native update

- [ ] Add failing focused pytest for active REC bootstrap/profile/gender/update, denial and stale identity, permissions, masked fields, linked effects, rollback and message privacy. Capture RED.
- [ ] Own clinic_ui endpoints/session.py, patients.py, patients_write.py, api/patients.py, core/patient_write.py and new narrowly scoped Python modules plus related tests, not staff/role files or frappe_gateway.py. Reuse existing `write.patient.update` capability with current native permissions, profile `editable` per document and sealed reference generation recheck on POST. Strict selected enrolled REC, session epoch, fresh role authority, CSRF, JSON only. No raw ID fallback. Validate Gender via accessible records. Preserve dev validation and authority. Support full enrolled ref length. Honor native optionality, field Read/Write and masks. Use native `frappe.get_doc`, compare original revision before mutation, then `save()` and verify authorized persisted fields and identity in transaction. Do not call synthetic update. Strip messages, rollback failures, distinguish stale Patient from uncertain nested effects. No suppressed hooks, new locks or permissions.
- [ ] Run GREEN focused pytest including production read and dev regressions; report client contract and exact results.

### Task 3: Clinic UI

- [ ] Own app/src only. Add failing Vitest coverage for Editor selection, version drift, cross-patient isolation, stale and uncertain recovery, missing optional data and enrolled response. Capture RED.
- [ ] Update StaffRoleEditor for `REC_PATIENT_EDITOR` supplemental option. In PatientWriteForm and PatientProfilePage bind original fields, reference and revision together. Never post a stale draft with refreshed version. Require fresh review after stale/unknown, avoid replay. Keep create/dev semantics; recognize enrolled `cpr1_` reference for edit-only copy/optionality. Existing capability `write.patient.update` and `editable` govern visibility. Check native transport supports full reference and verifies exact enrolled success identity. Preserve optional last name/DOB, native gender options and TH/EN accessible responsive layout. Use Impeccable.
- [ ] Run focused Vitest and typecheck with supported Node, record visual checks and gaps. No generated bundles.

### Task 4: Integration

- [ ] Independent spec and quality review, broad Python and app tests, typecheck, native build, scoped lint; commit and push reviewed paths only.
- [ ] Backup and checksum before private UAT cutover. Verify roles and permissions, grant via Admin UI only. Use synthetic Clinic UI read/create/edit and check denial, stale handling, Customer/Contact, version audit, mail, ledger and registration behavior. Recheck cashier PDF headers. No production, no replay. Document unverified cases separately.
