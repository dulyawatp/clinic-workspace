# Doctor History linked visit implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Open the exact existing linked visit from an authorized Doctor history card.

**Architecture:** Enrich only eligible native list rows with an optional `appointmentRef` derived from the readable Encounter Link. Navigate using the existing exact-encounter route. Leave check-in witness and final authorization at the destination, not in a loop over history.

**Tech Stack:** Frappe 16, Marley Health, Python/pytest, React Router, Zod, Vitest.

**Spec:** [Approved design](../specs/2026-12-30-history-linked-visit-design.md)

## Global Constraints

- No new DocType, permissions, role grants or clinical data in the timeline.
- No new RPC, manual ID entry, guessed bindings, launch mode, locks or writes. Leave photo and note access independent.
- Preserve list shape when no reference is available. Only the active Doctor workspace may receive or display it.

## Review Focus

- A readable Encounter alone does not authorize the appointment.
- Unlinked, cancelled or mismatched records keep their summary, not a link.
- One inaccessible appointment must not remove other history rows or break pagination.
- Workspace switching must not expose a previously cached Doctor link.
- A stale link must not open a replacement encounter or create a draft.

### Task 1: Authorized history projection

**Files:** `frappe-apps/clinic_ui/clinic_ui/runtime/{frappe_gateway,production_linked}.py`, `frappe-apps/clinic_ui/tests/unit/test_encounter_read_api.py`.

- [ ] Add `test_doctor_history_links_exact_readable_visit`: assert `row["appointmentRef"] == "APT-1"` for exact readable draft and submitted cases. Assert `"appointmentRef" not in row` for non-DOC, non-production, missing/masked/unreadable Link, cancelled encounter, mismatched patient or practitioner, inactive assignment and inaccessible appointment. Check unchanged siblings and `nextOffset`.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_encounter_read_api.py`; confirm the positive assertion fails before implementation.
- [ ] Retain the selected workspace in `Gateway.list_patient_encounters`. Add `history_appointment_ref(gateway, encounter, actor) -> str | None` in `production_linked.py`; reuse existing field permissions and non-locking `_appointment_identity` for the exact native Link. Do not call `read_context` or acquire witness locks while listing. Omit the optional key if unavailable. Do not change detail or legacy payloads.
- [ ] Repeat focused tests, confirm green and inspect read counts. Review privacy and commit the scoped server change.

### Task 2: Doctor history action

**Files:** `app/src/transport/native/encounter-read.ts`, `app/src/features/patients/VisitTimeline.tsx`, `app/src/features/clinical/{native-saved-encounter,linked-encounter-router}.test.tsx`.

- [ ] Test authorized `getByRole("link", {name: "Open visit"})` targets `ROUTES.linkedVisit("APT-1", "ENC-1")` without `launch`. Test absent and malformed references, non-DOC and switched workspaces, paging, Thai rendering, and mismatched encounter or denied open without write or fallback.
- [ ] Run `pnpm --filter @clinic/app test src/features/clinical/native-saved-encounter.test.tsx src/features/clinical/linked-encounter-router.test.tsx`; confirm missing link fails.
- [ ] Parse `appointmentRef?: string` only on list rows using existing route validation; ignore an unusable optional reference rather than losing the page. Render a localized action using existing link styling and translations only in the current live Doctor session. Keep all existing card content and the destination's authorization checks.
- [ ] Repeat focused tests, run typecheck, review keyboard and mobile layouts, then commit the scoped UI change.

### Task 3: Integrated release and real acceptance

**Files:** update `docs/assessments/2026-12-30-submitted-visit-history-uat.md`.

- [ ] Run workspace lint, typecheck, tests, both Python suites per `AGENTS.md`, and `pnpm --filter @clinic/app build:native`. Separate known baseline failures. Review a selective candidate based on live `d6085013ce08d70a70bcb5fc64140adfec5f15d9`.
- [ ] Verify current services, pins and private TLS. Keep prior booking and check-in intents intact and separate from new release artifacts. Use the approved same-site manual cutover with a fresh verified backup; stop on drift.
- [ ] Using the authorized Doctor, enter History independently of browser Back. Click the new action at EN 1440 and TH 390, verify the same submitted A10 encounter and issued procedure. Confirm non-Doctor history has no link where permitted to test. Check no new documents, stock, payments or invoice changes. Independently review and push evidence; no production deployment.
