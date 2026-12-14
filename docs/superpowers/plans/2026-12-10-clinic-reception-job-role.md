# Clinic Reception Primary Job Role Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an Owner-granted non-admin native Clinic Reception role to the existing `REC` workspace, restricted to registration, booking, and check-in while preserving legacy REC behavior.

**Architecture:** Add the new native role as an additional match for existing `REC`, distinct from the legacy REC native role and supplemental `Clinic Reception Patient Reader`. Keep the existing role code and workspace choice. Verify production resolution, then use freshly read native-role membership for role-specific server capabilities; legacy REC extras must not flow to the new role. Add a fail-closed Owner catalog entry only after complete native-grant review; do not enable a guessed grant.

**Tech Stack:** Frappe/ERPNext Python app and native DocPerm authorization; TypeScript/React session and workspace UI; pytest, Vitest, and Playwright/SIT UAT.

**Spec:** `docs/superpowers/specs/2026-12-10-clinic-reception-job-role-design.md`

## Global Constraints

- Keep the existing REC native-role binding and account behavior; only add the new native role as an additional REC match on enrolled sites after resolver verification.
- Do not add a clinic role code, workspace, or workspace choice.
- `Clinic Reception Patient Reader` remains supplemental Patient Read only, not a primary role/workspace.
- Workspace role-map lists match by any present native role; ambiguity is refused. Never assume all-of semantics.
- Permit registration, booking, and check-in only, using reviewed least-necessary native rights.
- If a legacy REC gate cannot distinguish the new native role without widening authority, stop implementation at that gate.
- Deny delegation, role assignment, Owner/staff-management authority, and all other writes server-side.
- Never touch production, patient records, or replay prior writes; use fresh, nonduplicating synthetic UAT only.
- Any unknown or excess native grant blocks enablement; do not hide permissions behind UI state.

## Review Focus

- Existing REC accounts retain current workspace and behavior: test the previous native-role binding and established capability behavior.
- The additional native role resolves to `REC` by any-match on an enrolled site, but mapping drift or another clinic-code match fails closed; test the live resolver.
- A new-role-only recipient uses existing REC workspace but receives only three role-specific writes; test denial of every legacy REC-only extra.
- Reader-only membership does not imply primary-role authority: test bootstrap and mutation denial.
- Native effective permissions may include indirect, framework-derived, or extra rights: test exact grant inventory and fail-closed drift refusal before catalog exposure.
- A stale session must not retain role-specific write capabilities after membership changes: verify fresh-session enrollment and reject stale authorization.

---

## Repository map and implementation boundary

- `frappe-apps/clinic_ui/clinic_ui/core/policy.py`: role resolution and `_matching_codes`; preserve ambiguity refusal.
- `frappe-apps/clinic_ui/clinic_ui/endpoints/production_read.py` and `endpoints/session.py`: live workspace eligibility/bootstrap and capabilities; verify fresh native roles reach role-specific capability decisions.
- `frappe-apps/clinic_ui/clinic_ui/core/config.py`: closed supported role codes and role-map parsing. Reuse `REC`; do not add a code.
- `frappe-apps/clinic_ui/clinic_ui/endpoints/appointments.py`, `frappe-apps/clinic_ui/tests/unit/test_patient_registration_gate.py`, `frappe-apps/clinic_ui/tests/unit/test_reception_mutation_scope.py`, and `app/src/transport/native/appointment-booking.ts`: existing mutation contracts to trace before defining rights.
- `deploy/clinic-site-template/provision_reception_patient_read.py` and its tests: fail-closed native-grant provisioning pattern; do not copy its Patient-only matrix.
- `deploy/clinic-site-template/inspect_clinic_job_role_grants.py` and `test_inspect_clinic_job_role_grants.py`: native grant inspection pattern.
- Owner catalog: `frappe-apps/clinic_ui/clinic_ui/core/owner_clinic_role_assignment.py` (`REVIEWED_CATALOG`, `OWNER_ASSIGNMENT_VERIFIED_KEYS`); site drift validation: `frappe-apps/clinic_ui/clinic_ui/runtime/owner_assignment_site_policy.py`. Tests: `frappe-apps/clinic_ui/tests/unit/test_owner_clinic_role_assignment.py` and `test_owner_assignment_site_policy.py`. Keep role grants out of ordinary staff choices in `app/src/features/owner-staff/StaffRoleEditor.tsx`; never enumerate installed Roles.
- Do not add frontend role/workspace choices or a new role code. Modify `app/src/domain/capability.ts` only if the existing three capability names are missing.

## Task 1: Establish the native permission contract (blocking gate)

**Files:**
- Inspect: `frappe-apps/clinic_ui/clinic_ui/endpoints/appointments.py`
- Inspect: `frappe-apps/clinic_ui/tests/unit/test_patient_registration_gate.py`
- Inspect: `frappe-apps/clinic_ui/tests/unit/test_reception_mutation_scope.py`
- Inspect: `deploy/clinic-site-template/inspect_clinic_job_role_grants.py`
- Test: add focused tests beside the actual registration/booking/check-in authorizers only after tracing their existing modules.

**Interfaces:**
- Consumes: existing role map and server mutation authorizers.
- Produces: reviewed exact native grant matrix and an explicit delegation-denial contract. No provisioner, catalog entry, or enablement proceeds without approval of this matrix.

- [ ] Trace registration, booking, and check-in end-to-end from endpoints through their authorization checks; record exact mutation surfaces and linked DocTypes, without invoking live writes.
- [ ] Write tests proving the proposed primary native role is accepted for the three intended operations and rejected for every other mutation, including staff/role assignment.
- [ ] Inspect complete effective rights with `get_all_perms`/effective metadata on the pinned site version; account for Custom DocPerm precedence, all rights, permission levels, owner scope, automatic roles, and framework-derived rights.
- [ ] Stop for review if any needed grant is broader than the three operations, if rights are unknown, or if this behavior cannot be isolated from existing REC grants. Do not invent a native right bundle.

## Task 2: Add role-aware authorization inside existing REC workspace

**Files:**
- Modify: enrolled-site `clinic_ui_production_role_map` and its release-marker counterpart only after resolver tests; preserve the pre-existing REC role name(s) and append the new native role.
- Modify: `frappe-apps/clinic_ui/clinic_ui/endpoints/production_read.py` and `endpoints/session.py` only as required to preserve fresh native-role evidence and set role-specific capabilities.
- Modify: actual registration, booking, and check-in server gates identified in Task 1; do not change legacy REC behavior.
- Test: `frappe-apps/clinic_ui/tests/unit/test_production_read_adapter.py`, `test_endpoints_session.py`, and focused registration/booking/check-in authorizer tests.

**Interfaces:**
- Consumes: Task 1 approved role identity and grant matrix.
- Produces: unchanged `REC` code/workspace, with an enrolled-site additional native-role match and verified role-specific capabilities.

- [ ] Test the production resolver with the legacy REC native role, new role alone, both roles together, Reader alone, new role also mapped to another clinic code, and changed/missing enrolled-site mapping. Expect only `REC` for the first three, no primary authority for Reader, and denial on drift/cross-code ambiguity.
- [ ] Test fresh bootstrap carries enough verified native-role evidence to distinguish the new role from legacy REC; stale sessions cannot retain a capability after grant changes.
- [ ] For registration, booking, and check-in, assert new-role allow; assert denial for every legacy REC-only extra; assert legacy REC baseline results remain unchanged.
- [ ] Implement role-specific server decisions using fresh native-role evidence. Do not change `_matching_codes`, add a role code, or expose a second workspace choice.
- [ ] If existing gates cannot distinguish roles without changing legacy behavior or widening the new grant, stop and report the blocker; do not proceed to provisioning or Owner assignment.
- [ ] Run: `PYTHONPATH=frappe-apps/clinic_ui python -m pytest frappe-apps/clinic_ui/tests/unit/test_production_read_adapter.py frappe-apps/clinic_ui/tests/unit/test_endpoints_session.py -q` plus focused authorizer tests from Task 1.
- [ ] If frontend session code must change, add a focused test and run it with `pnpm --filter @clinic/app test -- <test-path>`; no frontend workspace-choice changes are expected.

## Task 3: Provision only the reviewed native grant

**Files:**
- Create: `deploy/clinic-site-template/provision_clinic_reception.py` (or follow the exact established naming convention after inspecting sibling provisioners).
- Create: `deploy/clinic-site-template/test_provision_clinic_reception.py`
- Modify: `deploy/clinic-site-template/manifest.json` and `validate_manifest.py`/tests only if manifest validation is the established home for the reviewed grant.
- Modify: `deploy/clinic-site-template/README.md`

**Interfaces:**
- Consumes: Task 1 approved exact matrix and Task 2 primary native role identity.
- Produces: read-only status by default and explicit, guarded apply that owns only its exact native Role and permission rows.

- [ ] Write tests for absent/pending state, exact-ready state, and refusal on extra DocPerm/Custom DocPerm, altered rights/level/owner scope, extra custom fields, references, disabled role, missing rights metadata, and effective-permission drift.
- [ ] Write tests that status is read-only, apply requires explicit enrolled-site/operator confirmation, and failure rolls back without modifying users or the previous REC native-role binding.
- [ ] Implement exact role metadata and exact grant creation from the approved matrix only; compare before/after effective permission inventory and refuse any unexpected row/right.
- [ ] Run provisioner unit tests and manifest validation tests. Do not run apply against production or any shared/real-data site.

## Task 4: Add the named Owner grant with delegation denied

**Files:**
- Modify: `frappe-apps/clinic_ui/clinic_ui/core/owner_clinic_role_assignment.py`
- Modify: `frappe-apps/clinic_ui/clinic_ui/runtime/owner_assignment_site_policy.py`
- Test: `frappe-apps/clinic_ui/tests/unit/test_owner_clinic_role_assignment.py`
- Test: `frappe-apps/clinic_ui/tests/unit/test_owner_assignment_site_policy.py`
- Modify: `app/src/features/owner-staff/StaffRoleEditor.tsx` only if its explicit closed catalog needs the new named key; never add the grant to ordinary staff-role creation choices.
- Modify: Owner catalog/release documentation at `deploy/clinic-site-template/README.md`.

**Interfaces:**
- Consumes: exact provisioned grant readiness and Task 1 matrix.
- Produces: one named catalog key resolving to the complete reviewed native role; unavailable on any grant drift or incomplete setup.

- [ ] Test that the key is hidden until all exact grants are present and valid, and that unknown/extra effective rights hide the entire key.
- [ ] Test assignment is add-only, preserves existing memberships, does not change role profiles or DocPerms, and refuses ambiguous/ineligible Owner actor or recipient.
- [ ] Test Owner assignment refuses recipients who also carry the legacy REC native role; do not remove or rewrite that membership to make assignment pass.
- [ ] Test the new role cannot delegate or invoke Owner/staff assignment endpoints; maintain a distinct test for ordinary staff-role creation restrictions.
- [ ] Add the named key and exact native effect to `REVIEWED_CATALOG`, then `OWNER_ASSIGNMENT_VERIFIED_KEYS` and site-policy validation only after Task 1 approval; never infer the bundle by role enumeration.
- [ ] Run: `PYTHONPATH=frappe-apps/clinic_ui python -m pytest frappe-apps/clinic_ui/tests/unit/test_owner_clinic_role_assignment.py frappe-apps/clinic_ui/tests/unit/test_owner_assignment_site_policy.py frappe-apps/clinic_ui/tests/unit/test_owner_clinic_role_grant_confirmation.py -q`. No live assignment during unit verification.

## Task 5: Focused nonduplicating synthetic UAT

**Files:**
- Modify/create: focused UAT scripts or assessment under `docs/assessments/` and the relevant Playwright/SIT test, following `docs/superpowers/plans/2026-12-06-add-patient-ordinary-status.md` and existing reception UAT conventions.
- Test: existing reception registration, booking, and check-in UI tests plus a new role-boundary journey.

**Interfaces:**
- Consumes: Tasks 1–4 only after implementation and review.
- Produces: reproducible nonproduction UAT evidence; no production writes or reuse of previous synthetic identities/operations.

- [ ] Create a fresh uniquely named synthetic recipient and fresh synthetic patient/appointment identifiers in an isolated nonproduction site; confirm the site identity and dataset before each write.
- [ ] Test registration, booking, check-in exactly once per unique synthetic operation and verify native readback; do not retry/replay writes when outcome is uncertain.
- [ ] Verify fresh sign-in enters the existing REC workspace for the new role; test legacy REC, new-role-only, both-role, Reader-only, ordinary-user, and stale-session controls.
- [ ] Verify server-side denial for delegation, staff/role assignment, and unrelated mutation endpoints, even if a request bypasses UI.
- [ ] Verify the old REC native-role binding and legacy account behavior are unchanged using read-only comparison; do not alter that user. Confirm the new role maps only to REC on the enrolled site.
- [ ] Run focused Playwright/SIT and relevant Python/TypeScript suites; report evidence and any unmet native grant gate without claiming production readiness.
