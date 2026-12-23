# Active doctor hours Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add weekly availability to an active doctor's existing schedule without changing appointments.

**Architecture:** Use a separate staff action and native appointment-independent schedule operations. Keep draft onboarding unchanged. Separate the rights rollout from the business edit.

**Tech Stack:** Frappe 16.54.0, Marley 16.6.1, Python, React/TypeScript, Vitest.

**Spec:** `docs/superpowers/specs/2026-12-23-active-doctor-hours-design.md`

## Global Constraints

Only 127.0.0.1:18093. No Core changes, SQL, custom locks or permission bypass. Only approved existing roles for the named admin. No automatic resend.

## Review Focus

1. Same-name doctors require explicit selection.
2. Shared schedules cannot affect another clinician.
3. Overlap checks include other attachments.
4. Stale revisions and uncertain writes do not overwrite or retry.
5. Native permissions do not expand other staff's access.

---

### Task 1: Schedule authority and persistence

**Files:** `frappe-apps/clinic_ui/clinic_ui/{api,endpoints,runtime}/active_doctor_hours.py`, `endpoints/session.py` under the same package, `frappe-apps/clinic_ui/tests/unit/test_active_doctor_hours.py` and `test_whitelist_surface.py`.

- [ ] Add failing tests for unauthorized actors, shared attachments, stale revisions, overlaps, invalid capacity and exact preservation of Friday 17:00–18:00 (duration 30, maximum 2). Verify the native Reception path, not the separate zero-maximum restricted path.
- [ ] Run `python3 -m pytest -q tests/unit/test_active_doctor_hours.py` from `frappe-apps/clinic_ui`; confirm RED.
- [ ] Implement scoped `search`, `detail` and `add_slot` POSTs. Return only readable practitioner choices and schedule fields. Accept exact selection, revision and one slot; reuse `core/doctor_hours.py` minute and capacity checks. Verify native readback and roll back on mismatch.
- [ ] Run the focused suite including whitelist tests; require GREEN before review.

### Task 2: Staff controls and transport

**Files:** `app/src/features/owner-staff/{OwnerStaffPage,ActiveDoctorHours,ActiveDoctorHours.test}.tsx`, `app/src/transport/native/{session,active-doctor-hours,active-doctor-hours.test}.ts`, `app/src/i18n/catalog/{th,en}.json`.

- [ ] Test ambiguous names, no automatic choice, explicit review, stale results, and one request after double-click.
- [ ] Run `npm test -- --run src/features/owner-staff/ActiveDoctorHours.test.tsx src/transport/native/active-doctor-hours.test.ts` from `app`; verify RED.
- [ ] Implement the distinct action with workspace, epoch and CSRF. Show weekly recurrence, selected unit, current times, duration in minutes and maximum appointments. Confirm before save.
- [ ] Rerun focused tests; verify GREEN and inspect TH390/EN1440.

### Task 3: Provision and verify

**Files:** `app/src/features/owner-staff/{OwnerStaffPage,GenericStaffRoleEditor,GenericStaffMaintainer.test}.tsx`, `app/src/transport/native/{owner-staff,owner-staff-maintainer.test}.ts`, `frappe-apps/clinic_ui/clinic_ui/endpoints/owner_staff.py`, `runtime/{staff_access,frappe_gateway,staff_creation_freshness}.py` under the same package; no new provisioner.

- [ ] Test and implement independent `clinicalMasterMaintainer` expected/desired intent in the elevated generic role editor. The reviewed assignment flow excludes mixed System Manager targets; do not loosen that flow. Require fresh elevated authority, exact native role evidence and explicit selection. Test removal and unrelated-role preservation.
- [ ] Inspect the exact role choices as Owner. Require only Healthcare Administrator and Clinic Clinical Master Maintainer added, no removals, no unrelated supplements, no role-map changes.
- [ ] Verify the new direct role set, audit, effective permissions, ADM and REC workspace access, and denied unrelated workspaces after a fresh login.
- [ ] Reconcile the complete diff, run backend and frontend suites, typecheck, build and independent review. Commit and push only reviewed changes on `feat/reception-add-patient`.
- [ ] Verify cold backup including the certificate key; use the prior File-grant baseline. Apply only approved rights and check Patient access separately from appointment access. Add Wednesday through Clinic Admin, compare the Friday row and all appointment revisions, and verify booking availability without changing existing appointments.
