# Native schedule parity implementation plan

> For agentic workers: use subagent-driven-development. Track each check below.

**Goal:** Let authorized staff add weekly hours from Clinic UI using both Marley Add Time Slots modes.

**Architecture:** Extend the existing active practitioner schedule editor, not onboarding or patient booking. Prepare rows as the installed Desk form does, review them and append them in one native save.

**Tech Stack:** React, TypeScript, Zod, Frappe 16, Marley 16.6.1, Vitest and pytest.

**Spec:** [Active doctor hours](../specs/2026-12-23-active-doctor-hours-design.md) with the approved extension below.

## Global constraints

Keep existing permissions, revision, overlap protection, previous rows and appointments. No new roles, flags, DocTypes, core patches, retries or booking engine. The prior single-capacity-row scope expands to multi-day timed and check-in additions. The native form generates rows in Desk JavaScript, not a slot-generation RPC.

Each confirmation corresponds to one mode. `slot` retains the original single queue request. `slots` contains one or more timed rows or one or more queue rows. Existing schedules can contain both. Use the installed editable defaults (09:00–12:00, 15 minutes, Create Slots on), not a fixed start interval for booking.

## Review focus

- Timed rows store day/from/to only; expose zero capacity and zero duration when unset.
- Skip incomplete trailing intervals. Do not silently discard conflicts; review omissions before confirmation.
- Keep check-in duration and capacity distinct from the number of timed starts.
- Reject stale, unauthorized or overlapping writes as a unit.
- Verify the exact saved rows. Treat ambiguous results as uncertain, never resend.

### Task 1: Native append

- [ ] Add failing cases in `frappe-apps/clinic_ui/tests/unit/test_active_doctor_hours.py` for timed rows, multi-day append, stale changes, conflicts, malformed inputs and altered readback. Run `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_active_doctor_hours.py`.
- [ ] Extend `clinic_ui/endpoints/active_doctor_hours.py` and `clinic_ui/runtime/active_doctor_hours.py` under `frappe-apps/clinic_ui`. Accept exactly one of legacy `slot` or nonempty `slots` on `add_slot`. Keep the current five-field wire row; timed additions use `duration: 0, maximum_appointments: 0`. Validate all before mutation. Append in input order and verify prior identities and complete suffix.
- [ ] Repeat the test command, require green and review.

### Task 2: Browser contract

- [ ] Test `app/src/transport/native/active-doctor-hours.test.ts` for both payloads and missing, extra or reordered saved rows. Run `pnpm --filter @clinic/app test src/transport/native/active-doctor-hours.test.ts` for red.
- [ ] Extend `app/src/transport/native/active-doctor-hours.ts` with the Task 1 contract on `addActiveSlot`. Keep existing receipt and error semantics. Repeat tests for green.

### Task 3: Staff editor

- [ ] In `app/src/features/owner-staff/ActiveDoctorHours.test.tsx` test two weekdays, 09:00–10:05 at 15 minutes (eight complete rows), conflict review, queue capacity and single dispatch. Run `pnpm --filter @clinic/app test src/features/owner-staff/ActiveDoctorHours.test.tsx` for red.
- [ ] Update `ActiveDoctorHours.tsx`, `active-doctor-hours.css` and `app/src/i18n/catalog/{en,th}.json`. Default Create Slots on. Offer capacity mode, preview, edit and confirm. Do not hardcode duration. Repeat tests for green.
- [ ] Review the integrated changes, run typecheck and suites, commit by scope. Distinguish local checks from UAT.

### Task 4: Private UAT qualification

- [ ] Before deployment qualify the cumulative build, backup and recovery path. Use synthetic staff in Clinic UI. Compare prior schedule rows, appointments and resulting native rows. Check timed and queue modes separately, including a denied role.
- [ ] Check mixed-duration booking and rescheduling at a boundary, adjacent to another booking, across a conflict and at closing. Document offered vs saved times separately. Do not infer success from generated rows.
