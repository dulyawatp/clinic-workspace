# Reception appointment changes implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let authorized Reception staff reschedule and cancel existing appointments, including Checked In, through Clinic UI.

**Architecture:** Extend the enrolled limited-detail path. Reuse native availability and ORM save for moves and Marley's status action for cancellations. Keep synthetic handlers separate.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1, React, pytest, Vitest.

**Spec:** `docs/superpowers/specs/2026-12-29-reception-appointment-changes-design.md`

## Global Constraints

No core edits, raw SQL, custom locks, new clinic status restrictions, automatic replay or permission bypass. Keep existing site, staff assignments, company and service-unit scope. Use synthetic data and approved private UAT only. Python paths below are relative to `frappe-apps/clinic_ui/clinic_ui/` except tests under `frappe-apps/clinic_ui/tests/unit/`.

## Review Focus

- Adding Editor must not break intake or broaden another workspace.
- A stale page or revoked role must not authorize a change.
- An overlapping slot must not expose another patient's identity.
- A moved Checked In visit may retain status and position.
- A failed linked cancellation must not leave a partial change or cause a replay.

---

### Task 1: Reception scope and discovery

**Files:** `endpoints/session.py`, `endpoints/appointments.py`, `runtime/production_appointment_changes.py`, `test_production_appointment_changes.py`, `test_production_read_adapter.py`.

- [ ] Write `test_editor_bundle_preserves_intake_and_scope`: original and explicit Editor bundle qualify; extra unrelated roles, implicit workspace, mismatched company or unit do not gain actions. Check revoked Write leaves detail readable. Run focused pytest and capture RED.
- [ ] Reuse the production profile and fresh native permissions. Enable existing `write.appointment.reschedule` and `write.appointment.cancel` capabilities for eligible REC. Extend only its authorized detail with `can_reschedule` and `can_cancel` booleans plus readable `appointment_for` and selected link labels for the form; keep queue eligibility independent. Verify Desk action visibility against installed source.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_{production_appointment_changes,production_read_adapter,capabilities}.py`. Require PASS. Review before enabling writes.

### Task 2: Native actions and slot lookup

**Files:** `api/reception_appointment_changes.py`, `endpoints/reception_appointment_changes.py`, `runtime/production_appointment_changes.py`, `test_production_appointment_changes.py`, `test_whitelist_surface.py`.

- [ ] Write negative tests for wrong session/epoch/CSRF, changed revision, role loss, target substitution, unavailable slot, masked links and nested cancellation failure. Prove no dispatch or rollback as applicable; record RED.
- [ ] Implement POST `availability`, `reschedule`, `cancel` in `clinic_ui.api.reception_appointment_changes`. Bind `appointment_id` and `base_modified` on all calls. Read current appointment type and patient from the authorized document. For practitioner availability use date and practitioner with Marley's `get_availability_data` on that document. Account for the target's own occupancy by exact identity only; never return other patients or booked appointment IDs. Use checked link options for Department and Service Unit.
- [ ] Accept a move date and type-specific selection only: practitioner and selected native slot, department, or service unit. Recheck scope and native slot data at submission. Apply only the installed form's fields; call `doc.save()` once. Do not assign status or queue fields. Test a moved Checked In appointment preserves the controller's actual result.
- [ ] Cancellation accepts only the target and original revision. Use native document loading for update and recheck access before `update_status(appointment_id, "Cancelled")`. Do not separately save or cancel linked documents. Prove one dispatch, sanitized rollback on error and no misleading success.
- [ ] Read back `{appointment_id, modified, status, appointment_date, appointment_time}` under authorization. Distinguish stale from uncertain results. Run Task 1 pytest plus `test_whitelist_surface.py` and the existing appointment write/cancel suites. Require PASS with mutation confinement intact.

### Task 3: Reception detail UI

**Files:** `app/src/transport/native/{appointment,appointment-booking,reception-appointment-changes}.ts`, `app/src/features/reception/AppointmentBooking.tsx`, `app/src/features/appointments/{LiveAppointmentPage,ReceptionAppointmentChanges}.tsx`, `app/src/i18n/catalog/{th,en}.json`, `app/src/features/appointments/reception-appointment-changes.test.tsx`.

- [ ] Write route tests for Checked In, read-only and closed detail, stale version, changed slot, explicit cancellation, double click and lost response. Verify failure before implementation.
- [ ] Render controls on the limited detail using Task 1 permissions and Task 2 responses. Reuse booking selectors and slot presentation. Bind drafts to original identity/revision. Refresh detail, old/new schedule and intake after success. On uncertainty require readback, not resubmission. Preserve the existing check-in and photo controls.
- [ ] Run `pnpm --filter @clinic/app test src/features/appointments src/features/reception src/transport/native/appointment` and `pnpm --filter @clinic/app typecheck`. Check Thai/English mobile and desktop. Require review and passing checks before commit/push.

### Task 4: Integration and native acceptance

**File:** `docs/assessments/2026-12-29-reception-appointment-changes-uat.md`.

- [ ] Reconcile all writers. Run both Python suites in `AGENTS.md`, app tests, typecheck, scoped Biome and `pnpm --filter @clinic/app build:native`. Independently review and verify the targeted candidate against live tree `550a1402d73dc28504f6e283a1d8271309cf6d0e`, not the full branch.
- [ ] Revalidate the running site after OrbStack recovery. Verify backup and hashes before cutover or configuration changes. Add only the approved role bundle to `clinic_ui_production_reception_appointment_read`; compare the prior settings and check staff, intake, photo access and unrelated-role denial.
- [ ] Book fresh appointments in Clinic UI. Move across time, practitioner and day, exercise conflicts, check in then move and inspect queue, cancel separate eligible appointments. Verify native identity, linked documents, versions where emitted, invoices and GL/stock/payment ledger deltas. No invoiced fixture cancellation without reviewing its exact effects. Stop on uncertain writes.
- [ ] Record actual outcomes, missing evidence and native limitations, obtain independent review and commit/push the milestone. No merge or production rollout.
