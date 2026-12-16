# Clinic Role Mapping Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let staff choose recognizable Clinic roles and see their Frappe role grants before using the existing create and edit workflows.

**Architecture:** Keep the existing workspace mapping and separate assignment controls. Annotate only already-authorized choices with Clinic codes. Native User insert/save remain the only writers; do not convert accounts to Role Profiles.

**Tech Stack:** Clinic custom app, Frappe, React/TypeScript, pytest, Vitest.

**Spec:** `docs/superpowers/specs/2026-12-14-frappe-staff-access-design.md`

## Global Constraints

- No permission editor, permission engine, new roles, configuration changes, new account grants, Core patches or live rollout.
- A role that opens a workspace is not necessarily grantable. Never turn all workspace matches into a grant. Preserve unrelated roles and reject stale membership. Preserve CSRF, target, company, native permissions, protected accounts, and reviewed grants.
- No changes to dedicated doctor, cashier or pharmacy controls, practitioner links, password, activation or Contact protections. Those remain separate milestones in the existing staff plan.
- Offline synthetic evidence only. No credentials, personal data or request bodies in logs.

## Review Focus

1. Multiple roles mapping to one workspace must never be selected as a bundle.
2. A role outside the assignable catalogue must not be exposed or removed.
3. A changed or ambiguous mapping must not silently select another native role.
4. Per-role permissions are not guaranteed document access; incomplete visibility is not zero permissions.
5. Losing actor, workspace or permission context clears the proposal; uncertain writes remain locked.

---

### Task 1: Annotate authorized choices without changing grants

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/owner_staff.py`, `frappe-apps/clinic_ui/tests/unit/test_staff_access.py`. Reference `core/policy.py:_matching_codes`, `runtime/staff_access.py:create_choices,role_edit_choices`.

**Interfaces:** `_mapped_choices(choices, role_map)` returns exact `{role, label, clinicRole}` rows in original order; retain `exclusive: true` for existing exclusive create choices only. Keep `label` equal to native role for compatibility. Use exact unique existing mapping, never array order. Unknown or ambiguous mapping fails closed for that proposal.

- [ ] Test synthetic `REC: ["Front A", "Front B", "Read only"]` with only the first two authorized. Assert `assert [row["role"] for row in rows] == ["Front A", "Front B"]` and `assert {row["clinicRole"] for row in rows} == {"REC"}`. Cover missing/duplicate mapping, exclusive choice, stale membership and preserved unrelated roles.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_staff_access.py` and verify new failures.
- [ ] Apply the annotation after existing create or target-specific role checks. Keep `checked-membership-v1`, existing POST keys and native readback. Never accept Clinic codes as role grants.
- [ ] Repeat tests and whitelist checks. Review then commit only scoped files.

### Task 2: Show existing role permissions without simulating effective access

**Files:** `frappe-apps/clinic_ui/clinic_ui/runtime/staff_role_summary.py`, `frappe-apps/clinic_ui/clinic_ui/endpoints/owner_staff.py`, `frappe-apps/clinic_ui/tests/unit/test_staff_role_summary.py`.

**Interfaces:** Add `permissionSummary` to authorized choice rows: `null` if the actor cannot inspect a complete summary; otherwise a list of `{doctype, level, ifOwner, actions}`. Actions are explicit native Read/Create/Write/Submit grants only. No permission rows for arbitrary caller-supplied roles. No new RPC.

- [ ] Write synthetic cases for native standard vs custom overrides, owner-only, higher levels, missing visibility, revoked role and partial results. Assert `assert restricted["permissionSummary"] is None` and preserve choice authorization independently.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_staff_role_summary.py` to see the failure.
- [ ] Verify the pinned native permission-report path and its authority before reuse. Return only permitted current rows from that path. No raw ACL fallback, cache invalidation or calculation of effective permissions. If the native path cannot prove scope, report the gap rather than simulating it.
- [ ] Repeat tests plus Task 1. Independently review before scoped commit.

### Task 3: Use the same choice presentation on create and edit

**Files:** `app/src/transport/native/{owner-staff,owner-staff-create}.ts`, `app/src/features/owner-staff/{AddStaffForm,GenericStaffRoleEditor,ClinicRoleChoices}.tsx`, `app/src/features/owner-staff/{owner-staff.css,staff-access.test.tsx}`, `app/src/i18n/catalog/{th,en}.json`.

**Interfaces:** `ClinicRoleChoices` renders authorized choice rows, selected native names and a selection callback. Preserve existing transport bodies, review and confirmation actions. Missing legacy annotations never infer a code.

- [ ] Test both languages, two choices under one Clinic role, multiple compatible roles, exclusivity, unchanged unrelated roles, unavailable permissions, account switch and stale version. Assert only the exact selected native role is submitted, once.
- [ ] In `app` run `npm test -- src/features/owner-staff/` and verify new failures.
- [ ] Use Impeccable with existing staff form controls. Show translated Clinic role first, explicit native role second. Group alternatives without a select-all control. Show additions/removals and read-only permission summary before saving. Explain owner and level restrictions and that Frappe decides actual access. Never clear existing selections silently.
- [ ] Repeat focused tests, typecheck and native build. Verify Thai/English keyboard flows at 390/768/1280 px using intercepted synthetic responses. Review combined changes, compare full suites with the recorded baseline, push reviewed milestones only. No merge or UAT.
