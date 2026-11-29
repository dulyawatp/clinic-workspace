# Doctor Encounter Pickers Implementation Plan

> **For agentic workers:** Use subagent-driven-development or executing-plans; follow the test-first steps below.

**Goal:** Browse Doctor picker choices without typing and stage several medication additions in one save.

**Architecture:** Keep picker results native, bounded and session-scoped. Translate independent UI drafts into the existing linked encounter save payload.

**Tech Stack:** React, TanStack Query, TypeScript, Vitest, MSW.

**Spec:** `docs/superpowers/specs/2026-11-29-doctor-encounter-pickers-design.md`

## Global constraints and review focus

- Keep role and server write checks unchanged; no fixture-only fallback, live writes or deployment.
- Verify open/close, keyboard access, denied lookups, stale search results, incomplete rows, row removal, and uncertain-save recovery.
- Respect the endpoint's existing maximum of 100 entries per medication operation.

## Task 1: Browseable native pickers

- [ ] In `app/src/features/clinical/linked-encounter-router.test.tsx`, exercise click/focus, zero-input options, typed refinement, keyboard dismissal, and denial. Observe the regression fail.
- [ ] In `app/src/features/clinical/LinkedVisitWorkspace.tsx`, `LinkedPrescriptions.tsx`, and `app/src/transport/native/linked-encounter.ts`, request the bounded first page on open with no text filter. Preserve permission and stock filters, use existing typed search, hide stale results, and retain accessible labels and statuses.

## Task 2: Multiple new medication rows

- [ ] In the same router test suite, add two complete rows and a removable third row. Check incomplete staging blocks save; remove the third row and assert one save sends two independent medication additions. Observe the regression fail.
- [ ] In `LinkedPrescriptions.tsx` and `LinkedVisitWorkspace.tsx`, hold stable independent new-row drafts, combine them with existing save/dirty/recovery behavior, and keep saved-row editing and submission guarded.
- [ ] Run `pnpm --filter @clinic/app test src/features/clinical/linked-encounter-router.test.tsx` and `pnpm typecheck`. Review and commit only this slice after verification.
