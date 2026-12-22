# System Manager staff access Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Allow authorized Clinic administrators to assign and remove System Manager on another staff account.

**Architecture:** Extend the generic staff create and checked-membership editor. Use Frappe User and direct roles as the authority; never map System Manager to a workspace.

**Tech Stack:** Frappe 16, Python, React, TypeScript, pytest, Vitest.

**Spec:** [Approved option B](../specs/2026-12-22-staff-system-manager-design.md)

## Global Constraints

No auto-grant, impersonation, permission bypass, SQL, Core changes or production operations. Preserve other roles, server-side authorization, CSRF, native audit and existing workspace selection.

## Review Focus

- A newly promoted staff account must remain discoverable for revocation.
- An old client without current membership evidence cannot strip privileges.
- A removed administrator must not retain access through a stale tab.
- Neither aliases nor a forged workspace mapping confer elevated access.
- Never change Owner, self, standard users or role profiles through this path.

### Task 1: Native authority, membership and discovery

Files under `frappe-apps/clinic_ui/`: `clinic_ui/endpoints/owner_staff.py`, `clinic_ui/runtime/{frappe_gateway,staff_access,staff_creation_freshness}.py`, `tests/unit/test_staff_{access,directory_native}.py`.

- [ ] Add failures for explicit creation, existing-user promotion and demotion, stale actor, omitted `expectedRoles` membership, protected targets and aliases. Run `python3 -m pytest -q tests/unit -k 'staff or owner_role'` from the app package; verify expected failures.
- [ ] Return optional `systemManager: {assigned: boolean}` separately from ordinary choices only for freshly authorized administrators. Require stock role eligibility and native User/Has Role authority. Never infer it from ADM. Preserve existing mapped role requirements on creation.
- [ ] Accept optional `systemManager: {expected: boolean, desired: boolean}` only for explicit changes; omission preserves membership. Keep `roles` and `expectedRoles` ordinary. Compare native direct membership, ordinary selections and version before save. Allow reopening eligible direct holders without opening unrelated privileged accounts or widening profile/reset paths. Preserve non-proposed assignments and verify native readback; return `systemManager: {assigned: boolean}` for explicit changes.
- [ ] Run focused tests to green; independent review, fix and commit.

### Task 2: Explicit bilingual checkbox

Files under `app/src/`: `transport/native/{owner-staff,owner-staff-create}.ts`, `features/owner-staff/{ClinicRoleChoices,GenericStaffRoleEditor,OwnerStaffPage,staff-access.test}.tsx`, `i18n/catalog/{th,en}.json`.

- [ ] Test the Task 1 choice in create/edit, absent authority, no preselection on creation, reopening checked, removal, wrong mapping and both languages. Run `npm test -- src/features/owner-staff` and check RED.
- [ ] Render the exact authorized supplemental choice separately with system-wide effect text. Preserve ordinary selections and show the proposed change before saving. Never infer authority from a label. Require returned identity and explicit membership to match before reporting success. Verify green tests and both screen sizes; review and commit.

### Task 3: UAT proof

- [ ] Verify full backend and frontend suites, typecheck, native build, review and push on `feat/reception-add-patient`. Verify cold backup before UAT changes.
- [ ] On 18093 use Owner in Clinic UI to promote the existing synthetic ADM. Verify new session capabilities; grant, reopen and revoke on separate synthetic staff via that ADM. Confirm roles, audit actor, revoked access and preserved existing privileges; no replay on uncertain results.
