# Owner Clinic Role Assignment Implementation Plan

> **For agentic workers:** Use subagent-driven-development or executing-plans. Steps are checkboxes. Do not stage, commit, deploy, or change accounts as part of implementation.

**Goal:** Let an authenticated Owner add reviewed clinic job and supplemental roles to existing staff through Clinic UI, without delegating Owner authority.

**Architecture:** The server resolves stable clinic role keys to approved native role sets per site. Preview and confirmation use the existing Owner staff surface; the server computes the additive change and checks the version and effective role set, never trusting a replacement permission list from the browser.

**Tech stack:** Clinic React/TypeScript, enrolled Frappe/ERPNext, Vitest and pytest.

**Spec:** [Approved design](../specs/2026-12-08-owner-clinic-role-assignment-design.md).

## Global constraints

2026-12-09 scope clarification: omit Nurse (NUR) from the assignment UI and acceptance targets for this release. Do not create a native role, infer a mapping or remove an existing user's membership. This supersedes the NUR catalog requirement below; the six other job roles and reviewed supplements remain in scope.

No role removal, staff creation changes, workspace remapping, personal DocPerms, or Owner/System Manager grants. No production or pilot writes. Do not change the shared staff creation catalog to enable assignment.

## Review focus

- Manager uses the same workspace as Owner: check actual Owner authority on every request.
- A configured job bundle includes a privileged native role: reject the entire bundle.
- A pre-existing profile supplies some roles: preserve the profile and verify effective roles after save.
- A second operator changes membership after review: refuse stale changes, do not overwrite.
- Lost response: read native membership for the same target before offering a new confirmation.

### 1. Catalog and authority

- [ ] In `deploy/clinic-site-template/` document the assignment-only catalog and its validation; inspect actual workspace and supplemental role definitions. Use a separate stable key for each of REC, DOC, NUR, PHA, CAS, MGR, ADM and each reviewed supplemental role. Do not guess missing native mappings or expose all installed roles. If a job bundle would confer site administration directly or indirectly, mark it unavailable rather than fulfilling it partially.
- [ ] Add `frappe-apps/clinic_ui/tests/unit/test_owner_clinic_role_assignment.py`: test each supported key, a supplemental role that grants no workspace, protected or unreviewed bundle members, a missing native role, self, protected target, and a non-Owner in MGR. Run the focused file red first.
- [ ] Implement assignment-only catalog resolution alongside `clinic_ui/core/owner_staff_contract.py` and the `owner_role_choices`/`owner_role_target` gateway seams. Keep existing create/invite constraints unchanged. Ordinary Manager and ADM users may be targets; their job titles alone must neither identify a protected account nor confer actor authority.

### 2. Additive save through native Frappe

- [ ] Extend tests with existing unrelated roles, profile-backed membership, duplicate grant/no save, changed version, revoked actor authority, and a response lost after commit.
- [ ] Update `clinic_ui/endpoints/owner_staff.py::{role_options,update_roles}`, `clinic_ui/api/owner_staff.py` and the corresponding runtime methods. Review returns target identity, version, current memberships and allowed additions. Confirmation accepts only the target, reviewed version, and requested additions by catalog key. Under lock revalidate actor/session/CSRF, target eligibility, version and catalog; preserve unrelated roles and profiles. Use the native User lifecycle and permission checks. If profile-backed preservation cannot be proven, refuse before writing. Verify the exact membership delta on readback; never accept an arbitrary native role name or a list that replaces existing roles.
- [ ] Check `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_owner_clinic_role_assignment.py`; require success and check existing staff onboarding tests remain unaffected.

### 3. Owner staff UI and acceptance

- [ ] Test `app/src/features/owner-staff/StaffRoleEditor.tsx` via a focused `StaffRoleEditor.test.tsx`: Manager has no grant action, current roles are read-only, additions require review, switching target clears the review, stale data requires refresh, and uncertainty offers reconciliation rather than automatic retry.
- [ ] Update the editor, `app/src/transport/native/owner-staff.ts` and Thai/English catalog. Display native-confirmed additions, no permission checkboxes per DocType. Reuse the directory; do not add a separate action per job. Run `pnpm --dir app exec vitest run src/features/owner-staff` and `pnpm --dir app typecheck`.
- [ ] Reconcile backend/UI and run the backend unit suite before proposing an isolated release. On an authorized `18093` release, use Owner → staff → existing ordinary Admin → `Clinic Clinical Master Maintainer` → confirm; verify exactly one native addition, no other role/profile change, and fresh sign-in. Verify both clinical-master forms, other job roles on designated synthetic targets, and refusal of protected grants. Record tested, blocked and not-run cases separately. No Production rollout implied.
