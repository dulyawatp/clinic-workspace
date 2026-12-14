# Ordinary Add Patient Browser Recovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Let a Reception operator resolve an uncertain registration after write access is withdrawn without ever re-enabling submission.

**Architecture:** Keep the unresolved key only in the existing session-owned memory scope. Separate read-only recovery and verified handoff from the capability that opens Add Patient, using the existing registration route, status endpoint and presentation.

**Tech Stack:** Existing Clinic UI session provider, registration components and focused frontend unit test harness; no new dependencies.

**Spec:** [Ordinary Reception registration design, Browser and acceptance](../specs/2026-12-06-add-patient-ordinary-reception-design.md#browser-and-acceptance-later-slice).

## Global Constraints

- “Allow only the in-memory status path across write capability loss in the **same valid actor/session/site/REC scope**; never reopen the form or submit from it.”
- “Drop context on logout, actor/role/site/session change. No storage, URL or log of new Patient data.”
- No new API, capability, native role, deployment, or UAT action in this task. Run only added or changed unit cases; no full unit suite or commits.

## Review Focus

- Loss of write capability is not loss of the same REC identity; a different actor, role, epoch or site is. The server-issued epoch binds the site.
- An uncertain operation never unlocks the form, retries create, fetches Genders, exposes a raw native ID, or adds an Add Patient entry point while writing is off.
- A confirmed result can show the existing authorized handoff even after the write capability disappears.

### Task 1: Keep the existing status-only flow on write capability loss

**Files:** `app/src/app/SessionProvider.tsx:269–340`, `app/src/features/patients/PatientCreatePage.tsx:133–202`, `app/src/features/patients/LivePatientRegistrationFlow.tsx:143–178,303–348`, `app/src/features/patients/PatientDirectoryPage.tsx:432–449,567–603`, and `app/src/features/patients/live-patient-registration-route.test.tsx`.

- [ ] Add focused `ordinary status after write capability loss` route cases. Lose the response to one create POST, refresh to the same REC actor/epoch with registration write absent, verify the same pending key can only use status, no form/Genders/second POST, and the authorized handoff does not show a native ID. Cover a changed scope control that cannot pass that key to status. Capture RED for the same-scope loss.
- [ ] In `SessionProvider.commit`, restore the carried operation key by existing same authenticated native REC actor and epoch checks, not by the write capability. Keep all context clearing and the existing API transport context.
- [ ] In `CreateGate` and `StrictLiveCreate`, distinguish write-enabled and status-only rendering. Allow recovery-only for an active scope with a key even with write disabled. On transition, discard any editable draft, hide rather than enable the form, skip Genders, and ensure `submit` cannot call the write port even if invoked. Reuse the existing status UI and completion path. With write disabled and no unresolved key, preserve the current gate.
- [ ] Separate the authorized verified handoff on Patients from Add Patient visibility. Keep the existing Add Patient links tied to the write capability; any pending-key re-entry uses the existing route and a status label, not an Add Patient action. Do not change layout, add persistent navigation, or start a second operation.
- [ ] Targeted RED/GREEN: `pnpm --dir app test src/features/patients/live-patient-registration-route.test.tsx -t 'ordinary status after write capability loss'`. Capture command, exit, assertions, before/final pins and exact diff for source review. No integration until the single approved settled UAT session.
