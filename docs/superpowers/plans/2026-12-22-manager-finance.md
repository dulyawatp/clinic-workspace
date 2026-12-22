# Manager finance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give Manager a clickable, bilingual overview and day, channel and category details without transaction-level access.

**Architecture:** Publish a native company-scoped summary as an authorized cashier. Serve overview and drill-down from the same complete publication; never read source documents as Manager.

**Tech Stack:** Frappe 16, ERPNext 16, Python, React, TypeScript, existing Clinic UI native transport and styles.

**Spec:** [Manager finance design](../specs/2026-12-22-manager-finance-design.md)

## Global Constraints

Native permissions and audit, no grants by default, no SQL, no modified Core, no raw source rows in summary or UI. No external services, worker activation or production changes. Use synthetic UAT 18093 only after backup. No automatic replays.

## Review Focus

- A restricted source list must not appear complete.
- Invoice date and receipt date may differ.
- Multiple allocations must not multiply payment amounts.
- Overlapping publications must not double-count or mix revisions.
- A stale response or hidden DOM must not expose prior scope or identities.

### Task 1: Verify native publishing authority before building the UI

Files: `frappe-apps/clinic_ui/clinic_ui/runtime/manager_finance.py`, `frappe-apps/clinic_ui/tests/unit/test_manager_finance.py`.

- [ ] Write `test_restricted_publisher_cannot_publish_company_totals` and `test_mixed_scope_rejected`. Exercise native read/field, company, share-only and owner-only restrictions. Run `python3 -m pytest -q tests/unit/test_manager_finance.py` from `frappe-apps/clinic_ui`; confirm failure.
- [ ] Prove source completeness on the installed version with the authenticated publisher; compare against a separate, read-only UAT reconciliation. Runtime must not depend on privileged reads or the test oracle. If not provable, report the limitation before adding a mechanism.
- [ ] Implement `collect_summary(gateway, company, start, end)` with exact decimal amounts and complete permission-aware reads; reject unusable evidence. Verify tests, review and commit.

### Task 2: Publish an auditable summary

Files: `frappe-apps/clinic_ui/clinic_ui/clinic_ui/doctype/clinic_financial_summary/clinic_financial_summary.{json,py}`, `frappe-apps/clinic_ui/clinic_ui/{api,endpoints}/manager_finance.py`, `frappe-apps/clinic_ui/tests/unit/test_{manager_finance,whitelist_surface}.py`.

- [ ] Red tests: invoice on day 1 and payment on day 2, split allocation counted once, supplier exclusion, unsupported currency, cancellations, partial coverage and replacement. Assert the four-pair totals in the spec.
- [ ] Implement `publish` POST, binding authenticated CAS, explicit refresh, CSRF, authorized company, date range and current revision. Generate all buckets server-side. A generic native document write must not be able to supply invented aggregates. Keep prior revisions auditable; roll back failed refresh.
- [ ] Implement `report` GET for selected MGR with native summary read. Return only period, currency, publication timestamp, coverage, aggregate counts and amounts. Select one complete publication; never merge overlaps. Support consistent detail or explicit refresh if revision changed. Test forbidden scopes and response allowlist. Review and commit.

### Task 3: Build the existing Manager and Cashier surfaces

Files: `app/src/features/management/{ManagementHomePage,ManagementReportsPage,NativeManagerFinance,NativeManagerFinance.test}.tsx`, `app/src/features/management/native-manager-finance.css`, `app/src/transport/native/manager-finance.ts`, `app/src/features/finance/CashierPage.tsx`, `app/src/i18n/catalog/{en,th}.json`.

- [ ] Red tests for selected period, KPI → channel → day, invoice category, outstanding, browser Back, no publication versus confirmed zero, permission denial, stale results, and explicit refresh without replay. Run `npm test -- src/features/management src/features/finance`.
- [ ] Build Impeccable Operate layout per brief. Consume only server totals. Preserve existing appointment and payables flows. Add publication control only for authorized users. Verify both languages and keyboard/mobile behavior, review and commit.

### Task 4: Release evidence

- [ ] Full backend suite, frontend `npm run typecheck`, `npm test`, `npm run build:native`, independent permission and UI review, visual checks at 390/834/1440. Push only the feature branch.
- [ ] Review schema installation and exact role mapping before changing UAT. Back up and verify archives. Prove publish, refreshed totals, no direct MGR source access, route and response privacy, and regression of appointments/payables. Do not claim live success from fixture evidence.
