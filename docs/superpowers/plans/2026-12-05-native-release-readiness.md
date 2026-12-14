# Native Release Readiness Implementation Plan

> **For agentic workers:** Use `subagent-driven-development` or `executing-plans`. Use focused verification per task and reconcile on the final source state before release checks.

**Goal:** Deliver a shared Reception workspace on a reproducible customer install profile and verify it on every release.

**Architecture:** Keep the existing Clinic UI → Frappe/Marley path and native clinic scope. Separate authorization to view a visit's Before photo from proof of the original uploader. Verify the customer install profile with independent ordinary Reception sessions; keep release checks outside the application runtime.

**Tech stack:** Existing TypeScript app, Vitest, Playwright, Frappe/Marley and Local SIT tooling.

**Spec:** [Native release readiness design](../specs/2026-12-05-native-release-readiness-design.md).

## Global Constraints

- No bypass, mocked native sign-off, special production test grants, or customer production mutation. No changes to prior UAT appointments or registrations. Separate approval for any further persistent UAT change or deployment; use a disposable site for repeatable writes.
- Preserve the unrelated changes already in the worktree; no staging, publishing or production rollout as part of this plan.
- Record commands, exits, artifact/profile identity and sanitized outcomes. No credentials, patient identifiers, raw payloads or captured medical images in reports.
- No per-creator Reception worklists, per-patient allowlists, new handover assignment, or generic `File` or `Clinic Photo` access. Clinic boundary, eligible visit, current consent, uploader attribution, and existing action-specific permissions remain in force.
- Clinic Add Patient on an ordinary customer profile requires its own approved production design. The one-operation U1 pilot and fixture seeding are not product sign-off. Do not change or re-enable U1 in this plan.

## Review Focus

- A newly created patient with no per-user grant becomes searchable by both Reception actors.
- Reception B sees the exact appointment and check-in from A, not just a renamed fixture or parallel copy.
- An actor who can find the patient but cannot handle the visit does not receive Before bytes, including by the direct photo route.
- Consent, session authority, or visit scope lost during image read still prevents a response containing the photo; tampering with creator metadata remains denied.
- Missing required workflow evidence or a candidate/profile mismatch blocks promotion rather than certifying an older run.

## Task 1 — Preserve the locally verified Booking fix

**Files:** `app/src/transport/native/appointment-booking.ts`, `app/src/features/reception/AppointmentBooking.tsx`, `app/src/i18n/catalog/{en,th}.json`, `app/src/features/appointments/live-appointment-write.test.tsx`.

- [x] Confirm the availability denial with the installed implementation under ordinary REC, and prove native permission-filtered search keeps the readable control. Read-only; no booking write.
- [x] Add RED/GREEN regressions for permission-filtered Patient search and distinct lookup/availability messages. Preserve Marley availability, CSRF and native appointment create, and ensure availability denial leaves no stale slot or enabled confirmation. Evidence: [local ledger](../../../.superpowers/sdd/2026-12-05-native-release-readiness/progress.md); this is not deployed acceptance.
- [ ] Before building a combined candidate, reconcile these changes against the existing dirty-worktree baseline. Run `pnpm --dir app exec vitest run src/features/appointments/live-appointment-write.test.tsx` if those sources changed after the last passing run.

## Task 2 — Verify the shared Reception customer install profile

**Files:** `deploy/clinic-site-template/{manifest.json,README.md}` for the install profile; reuse `deploy/local-sit/` tooling only where it does not substitute SIT-only identities or permissions. Inspect `frappe-apps/clinic_ui/clinic_ui/endpoints/appointments.py` for existing list/detail scope.

- [ ] On a disposable pinned native install, demonstrate where the current stock role fails through ordinary Reception search and Booking. Confirm the Patient and appointment boundary for the target clinic profile before proposing a grant; do not assume that an unscoped Patient grant is safe on shared sites.
- [ ] Measure only the missing native permissions required for the workflow, starting with Patient Read. Verify the effective permissions and unchanged unrelated grants. Document a repeatable install and readback for two ordinary Reception accounts with the same customer profile; never add special per-user exceptions to make the smoke pass.
- [ ] From unmodified browser sessions, have A and B independently find the same existing and new synthetic patients. A books once; B opens that exact appointment, sees it in the queue/calendar and checks it in; A sees the result after reload. Repeat install/readback on a clean profile. If using seeded patients, record Booking evidence only.
- [ ] Confirm the same clinic boundary applies to native responses; confirm no added access to employee private data, clinical notes or non-Reception financial data. If shared-site isolation is not proven, do not include shared sites in the supported profile.

## Task 3 — Share consented Before viewing across the team

**Files:** `frappe-apps/clinic_photos/clinic_photos/{api/visit_photos.py,visit/reception_read.py}`, `frappe-apps/clinic_photos/tests/unit/{test_visit_reception_read.py,test_visit_photos_api.py}`; check `app/src/features/clinical/NativeVisitPhotos.tsx` for caller assumptions.

- [ ] Add RED tests at the existing `read_own_before` entry point: authorized B can view A's published image; an actor who can read Patient but not handle the visit receives no bytes. Add denial cases for revoked consent, changed viewer authority during read, and original-file proof that no longer matches A. Keep current uploader-success and denial cases.
- [ ] From the repo root run `PYTHONPATH=frappe-apps/clinic_ui:frappe-apps/clinic_photos:frappe-apps/clinic_photos/tests/unit python3 -m pytest -q frappe-apps/clinic_photos/tests/unit/test_visit_reception_read.py frappe-apps/clinic_photos/tests/unit/test_visit_photos_api.py` in a photo-only test process. Observe B's failure for the existing uploader-only check before implementing.
- [ ] In the enrolled Reception path, resolve the viewer against the same server-side appointment scope as the normal Reception workflow, and revalidate current authority and consent before returning bytes. Bind journal, reservation and File ownership to the verified original uploader rather than the viewer. Retain the existing request shape, `no-store`, mutation controls and legacy viewer behavior. Change frontend controls only if they hide an otherwise authorized read from B.
- [ ] Run the focused tests GREEN. On the exact disposable candidate, A records consent and uploads through the UI; B opens the same Before photo in a separate normal session. Verify no re-upload, no public link, original attribution to A, denial for an actor out of visit scope, and denial for both after revocation. This scenario becomes a required release regression.

## Task 4 — Require evidence before every release

**Surfaces:** existing root checks and `app/playwright.config.ts`; `deploy/clinic-site-template/README.md` for candidate promotion. Keep native smoke evidence separate from mocked local tests and normal development bring-up.

- [ ] Capture exact running frontend/backend digests, source revision, native versions, supported profile and per-workflow outcomes. Add a reusable release-side verification command; test nonzero exit for missing evidence, artifact/profile mismatch or a failed required scenario. No claim of hosted enforcement unless wired into the actual promotion path.
- [ ] Run the shared Reception and Before scenarios from Tasks 2–3. Regression-test Visit Charges under its designated role. For bundles claiming Add Patient, exercise the real Clinic form and verify the new patient is immediately searchable and bookable by the second Reception account; keep promotion blocked until the separate production registration design is implemented and that scenario passes.
- [ ] Reconcile all changes, run existing typecheck, test and native build checks on the settled source, and record exact commands, exit codes and evidence. Independently review ordinary-role use, denial coverage and identity of the release candidate. Separate release verification from authorization to deploy to any customer.
