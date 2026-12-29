# Native default company implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show the authorized ERPNext default in Topbar and Profile.

**Architecture:** Add optional `defaultCompany` to selected native session bootstrap. Use the current session on both surfaces; keep the legacy profile query for proxy builds only.

**Tech Stack:** Frappe 16, ERPNext 16, Python, React, TypeScript, Vitest, pytest.

**Spec:** [Approved design](../specs/2026-12-29-native-default-company-design.md)

## Global Constraints

- Current-user Company Select only; no extra permissions, fields, hardcoding or transaction changes.
- No company on anonymous or workspace chooser responses. Missing data must not block login.
- Test on existing private UAT only. No production deployment.

## Review Focus

1. Select without full Read still displays the authorized default.
2. A default excluded by User Permissions is not disclosed.
3. Missing/invalid defaults and exceptions leave login usable.
4. Logout, role changes and refreshed permissions cannot reuse an old label.
5. Native never calls the proxy profile route; proxy fallback still works.

### Task 1: Authorized bootstrap projection

**Files:** Under `frappe-apps/clinic_ui/`, `clinic_ui/runtime/frappe_gateway.py`, `clinic_ui/endpoints/session.py`, `tests/unit/test_endpoints_session.py`.

**Interface:** `Gateway.native_default_company() -> str | None`; optional top-level `defaultCompany: string`.

- [ ] Add `test_default_company_select_only` for a selectable default without Read, and `test_default_company_hidden` for denied, unlisted, blank, exception and chooser cases. Assert that omitted labels leave capabilities intact.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_endpoints_session.py`; confirm missing projection fails.
- [ ] Resolve the current ERPNext default, check document Select and exact permission-filtered `frappe.get_list` name, return no other fields. Project only on successful selected bootstraps. No fallback to another company.
- [ ] Repeat pytest; require pass. Review and commit only backend files.

### Task 2: Shared display and refresh

**Files:** Under `app/src/`, `domain/session.ts`, `transport/native/session.ts`, `app/SessionProvider.tsx`, `transport/read/query.ts`, `features/shell/Topbar.tsx`, `features/profile/ProfilePage.tsx`. Tests: `transport/native/session-bootstrap.test.ts`, `features/shell/shell.test.tsx`, `features/profile/ProfilePage.test.tsx`, `app/session-recovery.test.tsx`.

**Interface:** `SessionDTO.defaultCompany?: string`, shared `useProfileCompany(): string | undefined`.

- [ ] Test `selected native company` on both surfaces and `clears prior company` on missing, malformed, account, refresh and workspace transitions. Assert no legacy profile request and retain proxy tests.
- [ ] Run `pnpm --filter @clinic/app test src/transport/native/session-bootstrap.test.ts src/features/shell/shell.test.tsx src/features/profile/ProfilePage.test.tsx src/app/session-recovery.test.tsx`; confirm new cases fail.
- [ ] Map only a nonblank authorized string for one selected role. Replace, never merge stale values on refresh. Use a shared display hook with the proxy query disabled in native mode and existing localized fallback.
- [ ] Repeat Vitest and `pnpm --filter @clinic/app typecheck`; require pass. Review and commit only frontend files.

### Task 3: Integrated acceptance

- [ ] Verify branch and targeted A3-based candidate with repository checks and native build. Compare source and asset hashes, isolate baseline lint issues, and independently review the diff.
- [ ] Back up and verify UAT before manual cutover. Verify service restoration, unchanged settings and data, then compare both labels with native defaults via synthetic REC, DOC, CAS, PHA, MGR, ADM and PHA → CAS → PHA. Check TH/EN and mobile layout.
- [ ] Record supported results and gaps in `docs/assessments/2026-12-29-native-default-company-uat.md`; review, commit and push. Never count local fixtures as live acceptance.
