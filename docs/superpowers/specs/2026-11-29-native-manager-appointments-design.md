# Native Manager appointments: first P0 slice

## Goal and scope

Deliver one bounded native MGR Home KPI and matching Reports drilldown over the same appointment cohort and period, grounded in the V3 manager dashboard/report requirements (Clinic Functional Requirements v3, lines 274–278 and 733–736). This is the first vertical slice only; it does not claim complete MGR reporting or six-role sign-off.

## Authorization contract

- Expose a dedicated Clinic MGR API route; do not expose a general Company report endpoint or grant Patient Appointment read/report permissions.
- Require an authenticated enrolled user, the exact same-session MGR role and workspace, and a current session epoch. Reject stale or mismatched identity/workspace.
- The server-maintained site setting `clinic_ui_manager_appointments_company` supplies the configured clinic company, not authorization by itself. Independently resolve exactly one applicable native Company User Permission for the current user to a readable Company leaf, and require that leaf to match the setting. Exclude DocShare/share grants. Require existing native Company Read authority. Missing, ambiguous, group/default/unrelated scope, unreadable leaf, or setting/scope mismatch denies; never infer access from a request parameter or fixture.
- Limit raw Patient Appointment access to the dedicated server route. Direct native reads/reports remain denied for the MGR actor. The route enforces the setting and matching native permission on every request; do not add broad Company, Patient Appointment, or report grants.

## Cohort and response

- Support only an explicit, bounded clinic-local week or month date anchor and supported appointment statuses. Preserve the exact anchor when navigating by the direct Reports breadcrumb. Reject unknown parameters, invalid dates, out-of-range periods, and unsupported statuses. Do not accept client-selected company, arbitrary date ranges, dynamic columns, or export requests.
- Define one SQL cohort and use it for both Home KPI counts and paged Reports rows; the count and page must come from the same SQL predicate/query so they cannot drift. Return exact totals and bounded paging metadata; never present a truncated page as the full report.
- Return only a non-link visit reference, date, and status. Practitioner is always `null`. No patient identifiers/names, clinical fields, financials, company identity, links, or export data.
- The actor sees only the authorized clinic scope; show no company identity or company selector. The drilldown must preserve the exact date anchor and reconcile to the KPI using the same period, statuses, and cohort.

## Data and permission boundary

The installed MGR mapping is `Purchase User`. The setting `clinic_ui_manager_appointments_company` and exactly one matching applicable native Company User Permission/readable leaf must agree; a share is not a substitute. Patient Appointment read/report is currently denied and must remain denied outside the dedicated server projection. Do not add general Company-report access or widen role permissions.

## Proposed implementation map

- Python API: `frappe-apps/clinic_ui/clinic_ui/api/manager_appointments.py` — dedicated authorized endpoint, setting/permission intersection, cohort query, safe DTO, capped pagination.
- Python tests: `frappe-apps/clinic_ui/tests/unit/test_manager_appointments.py` — site-setting and native-permission intersection, share exclusion, filter, cohort, projection, pagination, and denial cases.
- Native frontend adapter: `app/src/transport/native/manager-appointments.ts` — typed same-origin request and strict DTO validation.
- UI: `app/src/features/manager/` — Home KPI and Reports drilldown using the same API and period selection.
- Frontend tests: targeted adapter and manager view tests for reconciliation, empty/error states, and no patient-data leakage.

Paths are proposed seams; confirm repository conventions and existing authorization helpers before implementation.

## Acceptance

For an ordinary enrolled MGR, only the site-setting company with exactly one matching applicable native Company User Permission/readable leaf is in scope. The dedicated Home KPI and Reports drilldown reconcile exactly for the same supported period/status cohort, including when navigating through the direct Reports breadcrumb. Missing, ambiguous, share-only, mismatched, stale-session, unauthorized, malformed, and out-of-range requests fail closed. Direct native Patient Appointment read/report remains denied. Rows contain only nonlinked reference/date/status and `practitioner: null`; no company identity or selector is displayed.

## Verification status

A scratch MariaDB strict-mode query proof can establish SQL syntax/cohort behavior only; it does not establish installed authorization, scope intersection, or UI acceptance. This design is not deployed to `18093`; no installed-site acceptance or full MGR sign-off is claimed.

## Explicit non-goals

This slice does not deliver financial, inventory, arbitrary analytics, exports, patient drilldown, or all V3 reports. It does not make MGR an Administrator, grant Company-wide reporting, or constitute release sign-off.
