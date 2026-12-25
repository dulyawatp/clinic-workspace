# Reception Today’s Schedule Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Put a compact arrivals strip and a pooled clinic-day schedule at the top of native Reception, with a chronological mobile layout and the existing path to appointment actions.

**Architecture:** Reuse `fetchNativeReceptionQueue` for an authenticated, single-role live REC session and the server’s `clinic_date`; its bounded, validated projection is the only data source for the new presentation. A small React/CSS time axis renders start-time markers rather than duration blocks. Appointment details, actions and their server authorization continue on the existing routes.

**Tech Stack:** React 18, TypeScript, TanStack Query, react-i18next, existing CSS, Vitest/MSW and Playwright. No new dependency in v1; [FullCalendar Standard v7](../../assessments/2026-12-04-reception-react-calendar-options.md) is reserved for a later phase if an approved read contract provides durations.

**Spec:** `docs/superpowers/specs/2026-12-04-reception-today-schedule-shape.md`

## Global Constraints

- Native live REC only. Keep non-native, sample and other-role behavior. Use authorized field projections and `clinic_date` without assuming browser-local day, timezone, or the clinic’s operating hours. The 26 December native-first revision supersedes the 200-item bound only for the complete authorized clinic day and its detail eligibility check, not general appointment history.
- Show start times only; no default duration, implied availability, provider filters, drag-and-drop, or automatic check-in. V1 omits the “now” line because the current queue projection provides a date, not an authoritative site time and timezone.
- Keep booking, patient lookup, Add Patient, queue, and all-appointments entry points. Existing details remain the gateway for check-in and reschedule; keep confirmation, conflict, version, authorization and private-photo behavior unchanged.
- Do not broaden reads, label a scheduled visit as arrived, promote appointment refs into patient refs, add patient data to URLs, or render cached rows from an earlier session/day while data is being verified.
- Preserve Thai/English, text statuses, chronological keyboard order, and phone/desktop usability. No UAT writes, activation, dependency install, push, or merge. Keep changes unstaged pending publication approval.

## Review Focus

1. Same-minute and closely spaced appointments remain individually selectable without overlap, tall fake event blocks, or a false conflict (Task 1).
2. A different browser timezone, a date change on refresh, and a late response from a previous actor cannot repaint the wrong clinic day or session (Task 1).
3. A failed, oversized, denied or expired projection is not presented as zero appointments and is never retried via an unscoped list (Task 1).
4. Users who can see limited rows never gain names, patient identifiers, photo controls, or write authority through the new schedule (Tasks 1–2).
5. At phone width with Thai text, and at desktop width with keyboard-only use, reading and opening simultaneous entries still works without horizontal page scroll (Task 3).

### Task 1: Render the authorized schedule

**Files:** Create `app/src/features/reception/ReceptionTodaySchedule.tsx` and `reception-today-schedule.test.tsx` next to it. Modify `app/src/features/reception/reception.css`, `app/src/i18n/catalog/{en,th}.json`.

**Interfaces:** Consume `fetchNativeReceptionQueue(signal: AbortSignal)` from `app/src/transport/native/appointment.ts`, `ROUTES.appointment(id)`, and the existing session and state panels. Produce `export function ReceptionTodaySchedule()` for an authenticated native live single-role REC caller.

- [ ] **RED:** Using native-shaped MSW fixtures, assert exactly one scoped GET, no extra row/detail fetch on mount, and authoritative date `2026-12-04`. Supply `D` at `09:15:30`, `C` at `09:15:00`, `B` at `09:15`, and `A` at `09:05`. Assert item order `A, B, C, D`, a shared `09:15` time marker for `B` and `C`, and a distinct `09:15:30` for `D`. Assert names only when present in the allowed projection, and no added patient ref, photo, duration, free-slot label, or direct write action. Refresh to `2026-12-05` with a distinct sentinel row; assert old date/rows are not shown during refresh and do not return when an earlier session’s response resolves. Assert a valid zero is empty, but 403, 401, malformed/oversized data and network errors are not empty and never fall back to a broad request.
- [ ] Run `pnpm --dir app exec vitest run src/features/reception/reception-today-schedule.test.tsx`; confirm the missing schedule behavior fails before implementing.
- [ ] **GREEN:** Use a session-generation query key specific to this screen and pass the query abort signal to the native transport. Keep no placeholder rows; block old data during mount/refresh like `NativeQueue`, and refresh on focus or an explicit localized Refresh control (no continuous poll in v1). Use normalized 24-hour site wall times without `Date` conversions; group by hour, show hour ticks including gaps between loaded appointment hours, and position start markers within the hour. If dense, give labels separate rows rather than allowing overlaps; use one semantic list of entries in chronological order for both layouts, with the time-ordered list as the default at phone width. Use only visible authorized labels and the existing appointment detail route. Keep clinical “today” tied to the displayed validated site date rather than computing it on the device.
- [ ] Rerun the same focused command; expect all cases pass. Run `pnpm --dir app typecheck`; expect exit 0.

### Task 2: Put arrivals and schedule first on Reception

**Files:** Modify `app/src/features/reception/ReceptionHomePage.tsx` and locale catalog as needed. Extend `app/src/features/reception/reception-today-schedule.test.tsx` for the integrated route and `app/src/features/reception/home.test.tsx` only if the sample baseline needs an explicit regression check.

**Interfaces:** Consume `ReceptionTodaySchedule()`. Reuse `ROUTES.queue`, `ROUTES.appointments`, `AppointmentBooking`, existing Add Patient checks, and `ROUTES.appointment` for detail handoff.

- [ ] **RED:** Mount `/clinic/reception` with an enrolled native REC bootstrap and a queue response. Assert the compact “Today’s arrivals / คิววันนี้” heading and existing full queue link precede “Today’s schedule / ตารางนัดวันนี้”; verify the schedule precedes the existing booking controls. An appointment marked `Scheduled` must not produce an “Arrived” indicator or inferred arrival count. Assert the existing Add Patient gate is unchanged for both enabled and off, and the all-appointments link is kept. Assert denied or ambiguous workspace sessions do not request the new projection; sample and non-native mounts keep prior content. Opening an appointment must go to `ROUTES.appointment(id)` with no patient URL value or write; the existing route's authorization, not the calendar, determines detail/actions.
- [ ] Run `pnpm --dir app exec vitest run src/features/reception/reception-today-schedule.test.tsx src/features/reception/home.test.tsx`; confirm the integrated order/route assertions fail before wiring.
- [ ] **GREEN:** On native live single-role authenticated REC only, place a shallow arrivals strip (full queue link, no new count/arrival heuristics) and the schedule immediately after it. Use the existing read gate for denied/upstream states and keep All appointments accessible. Leave the add, booking and registration gates intact; preserve the legacy `<LiveAppointments />` branch for existing non-native flows, not as a fallback from projection failure.
- [ ] Run the focused tests again and verify existing integrations with `pnpm --dir app exec vitest run src/features/reception/native-queue.test.tsx src/features/appointments/reception-checkin-integration.test.tsx src/features/appointments/reception-parity.test.tsx src/features/patients/live-patient-registration-route.test.tsx`; expect zero failures.

### Task 3: Browser acceptance and final checks

**Files:** Create `app/e2e/native-reception-today-schedule.spec.ts`, following the intercepted native fixture pattern in `app/e2e/native-patient-wrap.spec.ts`. Use no UAT endpoint, account or data.

- [ ] Pair synthetic `en` desktop (1280×800) and `th` mobile (390×844) sessions with fixture day `2026-12-04`; set the browser zone so its date differs from the fixture. Assert the arrivals heading and first schedule hour fit in the desktop viewport, and that title and authorized item text remain legible without horizontal page scroll on mobile. Use Tab and Enter to reach the same-time rows in order and open the existing appointment detail. Refuse any unstubbed live calls or writes. Assert the detail returns only its fixture-approved actions and that registration disabled still does not show an Add Patient action.
- [ ] Run `VITE_CLINIC_NATIVE=1 pnpm --dir app exec playwright test e2e/native-reception-today-schedule.spec.ts --config playwright.config.ts --project chromium` against loopback fixtures; review synthetic screenshots at both viewports for hierarchy, time markers, Thai wrapping and focus.
- [ ] Run the settled app suite, `pnpm --dir app test`, `pnpm --dir app typecheck`, `pnpm --dir app build:native`, and `git diff --check` after all writers reconcile. Before claiming done, verify changed artifacts fit the spec and these checks report exit 0. No UAT work or staging.
