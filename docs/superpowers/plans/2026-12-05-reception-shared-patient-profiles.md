# Reception Shared Patient Profiles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Allow Reception to find and open every authorized Patient Profile in the clinic and keep existing non-series Patients eligible for Reception intake.

**Architecture:** Add an explicit naming-independent variant to the existing Reception appointment profile. Preserve native ACLs and use a private Patient identity for action parity; use the existing limited response with a nullable display-only number.

**Tech Stack:** Frappe/Marley Python endpoints, Clinic TypeScript/React native transport, native MariaDB-backed acceptance.

**Spec:** [Reception shared patient profiles](../specs/2026-12-05-reception-shared-patient-profiles-design.md)

## Global Constraints

- The first supported deployment is one clinic per site.
- Existing Reception field permissions still determine what a profile displays.
- No renaming, per-Patient grants, new assignment requirement, or clock/date changes to force acceptance.
- Use no mock, direct API substitute, UAT write, or multi-clinic readiness claim for native acceptance. Do not stage unrelated work or deploy.

## Review Focus

- Native ID resembles a phone number: the limited queue and detail expose no raw ID.
- Two Patients have the same name, appointment fields match and `patient_number` is null: a stale Patient binding is denied.
- A legacy profile is incomplete or mixed with the new profile mode: fail closed rather than default to the new behavior.
- Out-of-scope visits exceed the queue cap: discovery of eligible detail uses the same scope filter as queue discovery.
- Browser/backend versions are mixed: ship the compatible reader first or replace both together; new profile remains off until then.

### Task 1: Compatible limited appointment reader

**Files:** `app/src/transport/native/appointment.ts`, `app/src/features/reception/{NativeQueue,ReceptionTodaySchedule}.tsx`, `app/src/features/appointments/LiveAppointmentPage.tsx` and the adjacent focused tests.

- [ ] Add parser cases for required `patient_number: null` on the limited list and detail (including the existing intake witness). Reject missing or malformed keys as before; do not add new accepted string patterns. In queue/calendar/detail tests, assert old numbers still render and the null variant renders name and appointment information with no number string or broken link.
- [ ] Run `pnpm --dir app test src/transport/native/appointment.test.ts src/features/reception/native-queue.test.tsx src/features/reception/reception-today-schedule.test.tsx src/features/appointments/production-reception-intake.test.tsx` and capture the expected RED failures.
- [ ] Change `NativeLimitedAppointmentItem.patient_number` to `string | null` and limit rendering to real numbers (use an existing empty-cell convention for mixed queues). Keep field presence as the limited response discriminator. Re-run focused tests, record command, exits and output. Do not activate the server variant.

### Task 2: Naming-independent profile and private identity

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/appointments.py`, `frappe-apps/clinic_ui/clinic_ui/runtime/{frappe_gateway,production_checkin}.py`, and `frappe-apps/clinic_ui/tests/unit/{test_production_read_adapter,test_production_checkin,test_reception_checkin_endpoint,test_gateway_adapter}.py`.

- [ ] Add RED cases for the exact legacy and new profile shapes (mixed/missing mode must deny). For new mode, assert queue/detail accept a phone-like synthetic ID but return only a null number; deny inaccessible Patient, masked fields, and wrong company or unit. Compare detail discovery arguments to the existing queue company/unit filters. Add a paired same-name Patient test where the native link or creation changes without a display or version change; deny scope/check-in and do not return the private identity.
- [ ] Validate both exact shapes in `_reception_profile_for_roles`. In `native_reception_appointment_profile_valid`, skip only the pilot naming checks for explicit native mode, retaining Appointment field metadata and leaf/company checks. Require existing native linked Patient authority and generation for the native projection. Keep legacy shape, mask handling and behavior of other roles unchanged.
- [ ] Keep `_production_appointment`'s public return type limited. Carry exact Patient ID and creation privately with the source row for parity, current locked mutation and scoped check-in revalidation. Retain the existing `require_reception_mutation_scope` return tuple; do not compare nullable display number as proof of identity in native mode. In `production_checkin.qualify`, include the private identity in the server-only snapshot already consumed by `reception_checkin._digest` and compare it on requalification; do not return it to the browser. Do not alter legacy worker, After or consent policy.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q` with the four exact unit paths above. Capture RED/GREEN logs, confirm legacy behavior and both fresh authorization conditions, and request a scoped independent review before integrating with Task 1.

### Task 3: Restore Reception search beyond the initial Patients list

**Evidence:** `PatientDirectoryPage.tsx` filters the at-most-200 live rows in memory. `searchNativeDirectory` already calls the permission-filtered POST but is only used by global Search. Fix the Patients page separately from the appointment projection.

**Files:** `app/src/features/patients/PatientDirectoryPage.tsx` and `app/src/features/patients/live-directory.test.tsx`.

- [ ] RED: on live ordinary REC, a submitted/debounced name matching only a server result opens that Patient's existing opaque Profile link. Verify page requests, clearing, errors, and ignoring a stale response after input or session change. No change to empty browse, registration receipt, DOC/NUR, demo, or global search.
- [ ] Use the existing `searchNativeDirectory(query, page, signal)` POST for nonempty names in the live REC directory. Keep the query/results request-local and abort obsolete requests; do not add raw Patient IDs, URL parameters, persisted caches, grants, or an endpoint. Reuse the table/navigation; render the existing previous/next and current-page copy for server results, which do not have a known total.
- [ ] GREEN: run the focused underlying native search and directory/registration UI tests. A live Patients search can reach matches past the initial list; do not claim unlimited results: server search still bounds scans to 1,000 per query. Verify literal-ID Profile access and dense duplicate-name reachability separately before claiming every profile is reachable.

### Task 4: Installed synthetic proof and operator guidance

**Files:** `deploy/clinic-site-template/README.md`, `docs/assessments/2026-12-05-production-handover.md` and ignored run artifacts. Use the exact assembled candidate and reviewed input hashes, not the unattributable control.

- [ ] Document both exact profile shapes, frontend compatibility order and required site/role/clinic scope. Confirm existing Patients directory and `patients.view` path operate without a creator filter or raw-ID link; only change them if this concrete behavior fails, as a separate reviewed slice.
- [ ] On an isolated enrolled single-clinic site, use two ordinary accounts and two same-name synthetic Patients with different creators, one with a non-series native ID. Find and open both profiles; verify eligible visits appear in the correct day's queue/detail and cross-profile identifiers do not leak in payload or URLs. Check native denial and action revalidation after a changed linked identity using isolated test fixtures only. Prove one same-day check-in/witness and Doctor readback only with the required configuration and authorized synthetic writes. Preserve photo and consent behavior; no new photo entitlement.
- [ ] Reconcile the exact server/client changes, run settled focused checks plus the planned broad release checks only when assembling the actual release, and record unrun acceptance separately from passed claims.
