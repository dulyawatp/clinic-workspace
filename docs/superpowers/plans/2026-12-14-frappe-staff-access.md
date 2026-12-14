# Frappe staff permissions implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let authorized Clinic users manage staff without a special Owner identity or Manager workspace.

**Architecture:** Frappe decides each action as the current caller. Bootstrap advertises availability; every RPC rechecks permission, including the specific target and fields. One shared directory replaces duplicate user creation paths.

**Tech Stack:** Python, Frappe 16, React, TypeScript, pytest, Vitest.

**Spec:** [Approved design](../specs/2026-12-14-frappe-staff-access-design.md)

## Global Constraints

- Preserve session, CSRF, scope, attribution, protected-account, transaction and audit checks. No privilege grants, impersonation or Desk changes.
- No named role, workspace, email or Owner marker as staff authority. Keep unrelated deployment checks. Fail closed on unknown permissions.
- Thai and English; use Impeccable for workflow/UI. No automatic replay. Existing 18093 only, no Production changes.
- Backend paths below are relative to `frappe-apps/clinic_ui/clinic_ui/`; tests to `frappe-apps/clinic_ui/tests/unit/`. Run Python commands from repository root with `PYTHONPATH=frappe-apps/clinic_ui PYTHONDONTWRITEBYTECODE=1`; UI commands from `app/`.

## Review Focus

1. Create without directory read must not disclose other accounts.
2. User creation must not imply permission to assign roles or schedules.
3. A role revoked in another tab must take effect before mutation.
4. Direct and legacy RPCs must not bypass target or field restrictions.
5. Switching users must clear directory rows and pending reviews.

---

### Task 1: Establish native authority

**Files:** Create `runtime/staff_access.py`, `test_staff_access.py`; adapt `runtime/frappe_gateway.py`.

**Interface:** `staff_allowed(gateway, action: str, *, target=None, fields=(), roles=()) -> bool`. Actions: `list`, `create`, `edit`, `roles`, `activation`, `reset`, `practitioner`, `schedule`. An action without a verified native permission path stays unavailable.

- [ ] Pin the installed User controller, role-assignment and field permission behavior in a review record. Distinguish list from document read. Never substitute generic User write for a privileged operation.
- [ ] Write `test_native_authority_matrix`: `assert staff_allowed(create_only, "create") and not staff_allowed(create_only, "list")`. Repeat for Manager, Admin, custom role and Owner with identical permissions. Deny unknown actions, stale sessions, protected targets and self-escalation.
- [ ] Run `python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_staff_access.py`; expect missing policy, then implement and rerun to green. Keep authorization independent of existing source compatibility checks.
- [ ] Commit `feat(staff): resolve native permissions per action`.

### Task 2: Apply policy at entry points

**Files:** `endpoints/session.py`, `endpoints/owner_staff.py`, `endpoints/owner_doctor_access.py`, `runtime/owner_assignment_gateway.py`, `runtime/frappe_gateway.py`, `core/capabilities.py`; `test_endpoints_session.py`, `test_api_owner_staff_role_assignment_rpc.py`, `test_owner_doctor_access.py`.

**Interface:** Bootstrap `staffActions` is a list of supported action names from Task 1. Never advertise unimplemented actions. The existing coarse flag cannot authorize an RPC.

- [ ] Test `assert "create" in actions and "roles" not in actions` for create-only. Deny injected roles, disallowed fields, stale confirmations and direct calls after revocation before persistence. Assert no directory query for create-only and no practitioner/schedule authority from User create.
- [ ] Run `python3 -m pytest -q frappe-apps/clinic_ui/tests/unit -k 'staff_access or owner or endpoints_session'`; confirm role-based failures, then replace identity checks across options, execution and reconciliation with Task 1. Keep the existing review and version checks. Recheck before save. Rerun to green.
- [ ] Commit `feat(staff): authorize staff requests independently`.

### Task 3: Shared UI and legacy retirement

**Files:** `app/src/{domain/session.ts,transport/native/session.ts,features/shell/nav.ts,features/management/ManagementHomePage.tsx,features/owner-staff/{access.ts,OwnerStaffPage.tsx,AddStaffForm.tsx,StaffRoleEditor.tsx},features/admin/AdminUsersPage.tsx}`, `endpoints/admin_write.py`, `endpoints/session.py`. Add `app/src/features/owner-staff/staff-access.test.tsx` and extend `test_endpoints_admin_write.py`.

**Interface:** `canViewOwnerStaff(session: SessionDTO): boolean` requires a live native session with a recognized supported action. Individual controls require their action.

- [ ] Test navigation and direct route for each workspace, missing capabilities, create-only, read-only and session replacement. Assert `expect(listRequests).toHaveLength(0)` for create-only and no previous staff details or review after account change.
- [ ] Run `npm test -- src/features/owner-staff/ src/features/admin/`; compare against the existing admin create-button failure. Implement the shared route and per-control states with Impeccable. Never fetch directory data as a prerequisite for creating.
- [ ] Inventory legacy create and role-replacement callers. Test denial before mutation, then retire duplicate entry points after shared-route parity. Preserve unrelated master forms. Run `python3 -m pytest -q frappe-apps/clinic_ui/tests/unit -k 'admin_write or owner or staff_access'`, repeat UI tests and `npm run typecheck`; require green and inspect changed UI in both languages on mobile and desktop.
- [ ] Commit `feat(staff): share the directory across workspaces`. Push reviewed checkpoints and verify remote SHA.

### Task 4: Acceptance before rollout

- [ ] Record evidence in `docs/superpowers/plans/2026-12-10-18093-functional-integration-matrix.md`. First restore and verify the original environment without empty mounts or weakened checks. If unavailable, mark live tests blocked.
- [ ] Test granted and denied synthetic users through Clinic UI, including a stale tab, protected target and revoked access. Confirm native readback and no unintended role or account changes. No new account changes outside authorized fixtures.
- [ ] Commit sanitized results only. Separate future profile editing, role removal, activation and reset workflows from this permission migration.
