# A4 Reception calendar implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the enrolled native appointment list with day, week and agenda views for authorized Reception and Doctor users.

**Architecture:** Project authorized appointments for one site-local calendar window using Frappe ORM. Use the existing detail and patient-bound booking flows; calendar reads never reserve, move or cancel.

**Tech Stack:** Frappe 16, ERPNext 16, Marley Health 16, React, TypeScript, TanStack Query, Vitest, pytest.

**Spec:** [A4 approved design](../specs/2026-12-29-reception-calendar-design.md)

## Global Constraints

- No new grants, custom locks, business restrictions, SQL, migration, core edits or new dependency.
- No all-date fetch or fixed appointment count. Keep the queue's site-today contract separate.
- Respect existing REC and DOC projections. Only authorized synthetic data on the existing private UAT. No direct business writes, merge or production deployment.

## Review Focus

1. More than 200 readable appointments, including equal times, must remain reachable.
2. Workspace changes, masked fields and revoked permissions must not leak labels or stale rows.
3. Month, year and timezone boundaries must agree with the clinic date.
4. A failed calendar or availability read must never imply an empty or bookable interval.
5. Duplicate display names and mobile navigation must not select the wrong appointment.

---

### Task 1: Authorized calendar read

**Files:** Under `frappe-apps/clinic_ui/`, modify `clinic_ui/api/appointments.py`, `clinic_ui/endpoints/appointments.py`, `clinic_ui/endpoints/session.py`, `clinic_ui/runtime/frappe_gateway.py`; test `tests/unit/test_appointment_calendar.py` and `tests/unit/test_endpoints_session.py`.

**Interface:** `GET clinic_ui.api.appointments.calendar(view, date=None)` → `{view,site_today,start_date,end_date,items}` with inclusive ISO dates. Each item extends the existing role-safe appointment list row with nullable `practitioner` (`{id,label}`) and `appointment_type` (string). No arbitrary filter expressions or role from the caller.

- [ ] Add `test_calendar_complete_window` for 201 rows, equal-time IDs, and seven dates across New Year. Add `test_calendar_access` for invalid session, other role, outside REC unit/company, different DOC practitioner, masked fields, absent patient authority and a failed ORM read.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_appointment_calendar.py`; verify missing calendar behavior fails.
- [ ] Implement `calendar(gateway, view, date=None)` with `day|week|list`, server-derived site dates and authorized scope. Reuse the branch date-query pattern with `frappe.get_list`, date and scope filters before projection, no 200-row detector. Preserve native field checks, recheck dates/scope on projected documents, and sort by date, time, ID. Do not broaden existing DTOs.
- [ ] Test and expose optional `appointmentCalendar: true` only on authorized enrolled REC/DOC bootstrap with `read.appointment` enabled. Omit on chooser, anonymous and legacy paths. This indicates contract support, never authorization; recheck the request.
- [ ] Repeat tests including `test_endpoints_session.py`; require pass and independently review authorization and query cost. Commit the backend paths only.

### Task 2: Native client and scoped query

**Files:** Create `app/src/transport/native/appointment-calendar.ts`, `app/src/transport/native/appointment-calendar.test.ts`; reuse `app/src/transport/native/appointment.ts` validators. Map the optional discovery flag in `app/src/domain/session.ts`, `app/src/transport/native/session.ts` and `app/src/app/SessionProvider.tsx`; test `app/src/transport/native/session-bootstrap.test.ts`.

**Interface:** `fetchAppointmentCalendar(view, date, signal)` returns the Task 1 envelope for the selected native workspace. `date` is optional on initial load and Today.

- [ ] Test `rejects inconsistent windows and projections`: wrong view/date, duplicate IDs, out-of-range rows, extra private fields, invalid labels, mixed role shapes and denied reads. Test `accepts 201 distinct rows` and explicit workspace/epoch headers.
- [ ] Run `pnpm --filter @clinic/app test src/transport/native/appointment-calendar.test.ts`; verify RED.
- [ ] Validate exact shape and site-local dates, propagate cancellation and native auth errors, never translate errors to empty lists. Keep patient data and label searches out of URLs and storage.
- [ ] Test that missing discovery preserves the legacy path and a denied calendar request cannot fall back to a broader list. Repeat Vitest including `session-bootstrap.test.ts` and `pnpm --filter @clinic/app typecheck`; require pass, review and commit.

### Task 3: Calendar and availability handoff

**Files:** Under `app/src/`, modify `features/appointments/CalendarPage.tsx`, `features/reception/AppointmentBooking.tsx`, `i18n/catalog/{en,th}.json`; create `features/appointments/NativeCalendar.tsx`, `features/appointments/native-calendar.css`, `features/appointments/native-calendar.test.tsx`.

**Interface:** `NativeCalendar` consumes Task 2 for enrolled REC/DOC only. Preserve existing fixture calendar, Doctor home and Reception queue. Link eligible REC to `/clinic/reception?book=1&date=YYYY-MM-DD`; date is a suggestion, not a reservation.

- [ ] Test `navigates clinic dates`, `filters duplicate labels`, `clears previous workspace data`, `opens exact detail`, `never infers availability` and `waits for authorized booking inputs`. Include keyboard, empty/error, cancelled rows, same-time appointments, permission loss and stale responses.
- [ ] Run `pnpm --filter @clinic/app test src/features/appointments/native-calendar.test.tsx`; verify RED.
- [ ] Implement the design with auth-generation, role, view and date query isolation, no stale placeholder data, localized accessible controls and responsive day groups. Reuse the booking form and its existing native slot checks. No calendar-side mutation.
- [ ] Repeat the focused tests, existing calendar/booking/queue regressions and typecheck. Review Thai/English, desktop/mobile and commit.

### Task 4: Integrated and private UAT verification

**Files:** Record results in `docs/assessments/2026-12-29-reception-calendar-uat.md`.

- [ ] Compare the reviewed patch against deployed tree `56425e164533c44525081a8c0143bea862478905`. Include only required date-read dependencies, not unrelated branch changes. Verify both builds, scoped lint against baseline, app tests, typecheck and separate Clinic/Photos pytest suites as in `AGENTS.md`.
- [ ] Independently review the release, then repeat fresh UAT inventory, backup, drain, configuration-neutral cutover and recovery checks. Do not replay earlier release intents.
- [ ] Use real REC and DOC logins. Check day/week/list against permission-filtered records, date boundaries, cancellations, assigned-only visibility, filters, detail links, patient-bound availability and TH/EN at 390 and 1440 pixels. Check role switching, queue and A3 regressions without replaying writes.
- [ ] Record actual row counts, >200 automated versus live evidence, gaps and unchanged ledger effects. Review, commit, push and verify the remote branch.
