# Doctor Encounter and Visit Charges Implementation Plan

> **For agentic workers:** Use subagent-driven development with test-first changes and a scoped final review.

**Goal:** Make the clinical encounter easier to navigate and move billing detail to a separate visit-scoped page.

**Architecture:** Preserve the linked encounter's existing query, mutations, and recovery controller. Separate visual sections and move billing queries to a Doctor-only route. Build any additional billing projections behind exact visit and native read authorization.

**Tech Stack:** React, TypeScript, React Router, TanStack Query, i18next, Vitest/MSW, Frappe.

**Spec:** `docs/superpowers/specs/2026-11-29-doctor-encounter-and-visit-charges-design.md`

## Constraints

- Keep Clinic styling, EN/TH, desktop/tablet and narrow layouts, and all existing clinical authorization and privacy.
- No automatic order issuance, invoice mutation, permission grants, demo fallback, or deployment.
- Preserve draft changes and recovery when switching sections, opening charges, or navigating back.
- Use fictional aesthetic/beauty-clinic examples only.

## Review focus

- Exact visit and Doctor authorization on direct navigation; no patient-wide finance lookup.
- Loading, denied, not-yet-billed, not-billable, and unavailable are distinct.
- Missing price or quantity, conflicting price lists, or incompatible currency never yields a false total.
- Assessment and order fields retain unsaved state and keyboard focus; no hidden disabled-submit reason.
- Submit review lists pending orders without changing existing uncertain-outcome recovery.

### Task 1: Reorganize the Doctor encounter and split out charges

- [ ] Add router tests in `app/src/features/clinical/linked-encounter-router.test.tsx` proving the charge content and request are absent on the encounter, Visit Charges opens without discarding dirty edits, clinical sections retain entered values, and Submit review preserves guard/recovery behavior.
- [ ] Update `app/src/features/clinical/LinkedVisitWorkspace.tsx` and add scoped styles/components. Keep the existing controller and pointers to `LinkedPrescriptions`, `LinkedProcedures`, and existing private attachments. Use semantic sections and a visible action area, and do not overwrite pre-existing `clinical.css` changes.
- [ ] Add `ROUTES.visitCharges(appointmentRef)` in `app/src/app/routes.ts`, a route in `app/src/app/router.tsx`, and a standalone `VisitChargesPage.tsx` under the linked clinical feature. Use existing Doctor-only `billing_preview_for_appointment` for the consultation. Include appropriate loading/denial and no-posted-details states; add English and Thai strings.
- [ ] Run the focused router and attachment tests, and verify the rendered desktop, tablet, and narrow states using aesthetic-clinic fixtures.

### Task 2: Add verified detail without broad finance access

- [ ] Establish exact, permission-checked native sources for medication prices and procedure rates or non-billable status before extending the read model. Project authorized saved order identities scoped to the visit. Show a verified unit price independently of quantity; never use a prescribed or ordered quantity as a billed quantity. Mark unsupported or unpriced lines explicitly.
- [ ] Use an invoice reference only when exactly linked to this visit and native permissions allow the submitted invoice and fields. Never infer an association from a patient match or grant general Invoice Read. If exact linkage or authorization is absent, show an unavailable state instead.
- [ ] Add Python and app tests for authorization, positive pricing, ambiguous/unavailable pricing, exact posted association and denial, and no double counting or currency mixing. Run clean backend and app suites, workspace typecheck, and native build after reconciliation.

## Implemented scope and verification

- Task 1: The encounter has three clinical sections, persistent draft actions, explicit submit review, and leave protection that includes pending attachments. Visit Charges opens separately and does not fetch billing while the doctor works in the encounter.
- Task 2: The consultation estimate is verified. The exact-visit detail endpoint adds saved medication and procedure identities, including for readable submitted encounters, and reports unavailable or incomplete data explicitly. Native catalog rates lack independently verified currency under the current Doctor read boundary; no monetary estimates, billed quantities, or non-billable status are inferred for those rows. Doctor lacks native invoice read, so posted details remain unavailable; no invoice access or association is inferred.
- Verification: the clean scoped snapshot passed 2,692 backend tests, 2,257 app tests, workspace typecheck, and native build. The focused Chromium journey passed at 1,440, 1,024, and 390 px using fictional intercepted data. No site writes or deployment.
