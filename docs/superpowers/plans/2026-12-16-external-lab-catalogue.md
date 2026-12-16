# External Lab catalogue implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Find an existing external Lab test by partial name or item code and inspect its current configuration without creating another record.

**Architecture:** Two read-only POST operations share a native permission and template eligibility check. The existing clinical master page and a separate catalogue-only entry for other authorized workspaces share one Thai/English component. Discovery controls navigation, never RPC authority.

**Tech Stack:** Existing Clinic UI Python app, Frappe/ERPNext/Marley, React/TypeScript, pytest, Vitest.

**Spec:** `docs/superpowers/specs/2026-12-16-external-lab-catalogue-design.md`

## Global Constraints

- Clinic app only. No Frappe Core patches, new permissions, write-switch changes, catalogue mutations or live deployment.
- No patient, order or result data. No initial catalogue dump or live typeahead.
- Enforce session, workspace and CSRF checks. Recheck effective list, document, field, mask and company scope on every request. Do not require a named role or a write capability.
- Show up to 20 authorized matches per page in stable order. No hidden-field search or unauthorized counts.
- A matching record neither proves which request created it nor releases the existing write lock.
- Use synthetic offline data only. No UAT, Worker, database changes or Production access. Independent review for each task; push only reviewed work on `feat/reception-add-patient`, no merge.

## Review Focus

1. Thai substrings and literal `%`, `_` and backslash must not turn into a wildcard query.
2. Inaccessible or unsupported records between matches must not consume page slots or reveal another page.
3. A revoked grant or masked field between search and detail must prevent stale disclosure.
4. Overlapping, expired, wrong-unit or inaccessible prices must never produce an invented amount or currency.
5. An uncertain create followed by search must leave the original write locked, even after switching workspace.

---

### Task 1: Authorized catalogue reads

**Files:** Under `frappe-apps/clinic_ui/`: create `clinic_ui/runtime/lab_catalogue.py`, `clinic_ui/endpoints/lab_catalogue.py`, `tests/unit/test_lab_catalogue.py`; modify `clinic_ui/api/clinical_master_forms.py`, `clinic_ui/endpoints/session.py`, `tests/unit/test_whitelist_surface.py`. Reference `runtime/frappe_gateway.py:12641–12825` for native field relationships only.

**Interfaces:** Session `labCatalogueRead: true` only on affirmative discovery. `clinic_ui.api.clinical_master_forms.search_labs` POST `{query, page}` (trimmed nonempty one-to-140-character literal, positive integer page starting at 1) → `{items: [{name, itemCode}], hasNext: boolean}`. `lab_details` POST `{name}` → `{name, itemCode, department, disabled: boolean, referencePrice: {amount: number, currency: string} | null}`. Use native message envelope; no additional response fields.

- [ ] Write tests for review items 1–4, exact response shape, empty query, invalid page, extra fields, wrong method, invalid session/CSRF/workspace, custom-role access with writes off, denied admin, and no DML. Include `assert len(first["items"]) == 20`, `assert first["hasNext"] is True` only with a 21st visible match, and `assert ambiguous["referencePrice"] is None`.
- [ ] From repo root run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/{test_lab_catalogue,test_clinical_master_forms,test_whitelist_surface}.py`. Verify new tests fail for missing reads.
- [ ] Implement discovery and strict RPC checks before lookup. Use native permission-filtered bounded batches, stable name order, literal matching against readable name and item code only. Apply eligibility before pagination. Cap work per request and return unavailable rather than a misleading partial page on exhaustion.
- [ ] Confirm billable `No Result` template, exact linked non-stock sales Item and matching code. Reauthorize selected master and linked fields. Return disabled if template or item disabled. Use only a verified unique effective selling price for the current native date, selling list, currency and unit; ambiguous or unprovable pricing returns null. Missing and inaccessible detail share an opaque denial. No write retries, raw traces or caching.
- [ ] Rerun focused tests; require zero failures and only the two intended whitelist additions. Independently review before scoped commit `feat(labs): authorize external catalogue search and detail reads`.

### Task 2: Employee search and details

**Files:** Under `app/src/`: create `features/admin/LabCatalogue.tsx`, `features/admin/LabCatalogue.test.tsx`, `transport/native/lab-catalogue.ts`; modify `domain/session.ts`, `transport/native/session.ts`, `app/routes.ts`, `app/router.tsx`, `features/shell/nav.ts`, `features/shell/shell.test.tsx`, `features/admin/AdminClinicalPage.tsx`, `features/admin/clinical-master-forms.css`, `features/admin/ClinicalMasterForms.test.tsx`, `i18n/catalog/{th,en}.json`.

**Interfaces:** Consume Task 1 through `searchLabs(query: string, page: number, signal: AbortSignal)` and `labDetails(name: string, signal: AbortSignal)` with strict response decoders. Use `LabCatalogue` within native ADM-03 and `/clinic/management/labs` for catalogue-only access. No Admin form access via the new route.

- [ ] Add tests for 1–5, no fetch while typing, Enter/search button, explicit next/previous, blank results, denial, unavailable price, expired session, disabled item, late replies and permission changes. Assert `expect(createCalls).toBe(1)` after uncertain create, search and detail. Assert no sample records or staff controls appear via the read-only route.
- [ ] In `app`, run `npm test -- src/features/admin/ src/features/shell/shell.test.tsx`; confirm new tests fail before implementation.
- [ ] Implement discovery decoding, guarded navigation and transport without placing query or identity in URLs. Reject unexpected response fields, mismatched selected names and pages over 20. Abort and discard stale results on query, page, selection or session-context changes.
- [ ] Use Impeccable and existing clinical form patterns. Provide keyboard-accessible Thai/English results, status, details and reference-price labels distinct from patient charges. Keep search independently usable after an uncertain create. Do not alter create submission or unlock logic.
- [ ] Rerun focused tests and `npm run typecheck`; require zero failures. Independently review before scoped commit `feat(labs): search external tests from clinical masters`.

### Task 3: Offline acceptance

- [ ] At settled HEAD run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit` from root, then `npm test`, `npm run typecheck`, `VITE_CLINIC_NATIVE=1 npm run build` in `app`. Investigate failures; report skips separately.
- [ ] Use an isolated browser with intercepted synthetic responses only. Verify Thai/English at 390, 768 and 1280 px, keyboard navigation, long names, 21 visible results, hidden matches, missing prices, access revocation and uncertain-create recovery without replay.
- [ ] Review final diff against `adbd855`, verify `git diff --check` and excluded unrelated files. Push reviewed milestones only and verify remote SHA. Offline evidence does not establish installed acceptance.
