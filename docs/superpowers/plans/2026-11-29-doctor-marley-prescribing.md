# Marley Prescribing in Clinic Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development or executing-plans. Follow the test-first steps below.

**Goal:** Match the native Medication-first prescription workflow inside the Clinic Doctor encounter.

**Architecture:** Add an appointment-scoped catalog lookup using native Medication permissions and reviewed `Medication.linked_items[].item` links. Extend the linked-encounter draft contract without changing its authorization or Marley submission mechanism.

**Tech Stack:** Frappe/Marley, Python unittest, React, TypeScript, Vitest/MSW.

**Spec:** `docs/superpowers/specs/2026-11-29-doctor-marley-prescribing-design.md`

## Global constraints

- Keep Clinic styling, browse-on-open, multiple unsaved rows, and existing recovery/locking behavior from `9a78876`.
- No permission grants, privileged lookup fallback, live configuration changes, or deployment.
- Preserve incomplete-row guards, saved older Item-only rows, and the draft/issue distinction.
- Target the enrolled Doctor path in `runtime/production_linked_save.py`, not just legacy `Gateway.linked_save`. Enrolled `complete_linked` currently denies. Keep that boundary closed during draft implementation; treat native issuance as a separate reviewed lane, not a fallback to legacy.
- Hold deployment to `18093` until both order types are supported. Use automated verification; the user waived disposable-site and manual test gates. Any actual live permission or configuration change remains separate from deploying the implementation.

## Review focus

- Wrong actor or visit; unreadable Medication/link fields or Item; company eligibility.
- Missing or changed link, disabled/non-orderable Medication or ineligible Item; lookups and writes must agree.
- Zero, one, several, and truncated results; no autofill on an incomplete result.
- Switching medications or visits while requests are in flight; no stale auto-selection.
- Existing Item-only rows, issued prescriptions and uncertain save remain safe.

### Task 1: Authorize and validate the native workflow

- [ ] Add red tests in `frappe-apps/clinic_ui/tests/unit/test_linked_encounter.py` and the native gateway tests for the cases above, including two valid adds in one draft, invalid pair rejection without saving, link removal before submit, and unchanged Item-only row behavior.
- [ ] In `clinic_ui/api/encounters.py`, `endpoints/linked_encounter.py` and `runtime/frappe_gateway.py` (paths relative to `frappe-apps/clinic_ui/`), add `prescription_choices(appointment_ref, search="", medication=None)`. Without `medication`, return bounded permitted orderable Medication choices. With `medication`, return bounded eligible linked Item choices plus a boolean `complete`. Use the existing linked encounter authority and prove native field/document read and site/company eligibility; don't forward the browser through Marley's generic join. Return only `{items: [{id, label}], complete: bool}`.
- [ ] Project a readable `medication` reference for saved rows, and require Medication on new additions alongside Drug Code. Revalidate the current relation during the locked enrolled draft save. Keep edits to legacy and issued rows under existing rules, and do not synthesize a Medication link for old rows.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_linked_encounter -q` from `frappe-apps/clinic_ui` plus the touched gateway modules. Confirm green.

### Task 2: Integrate the Clinic picker

- [ ] Add red tests in `app/src/features/clinical/linked-encounter-router.test.tsx`: browse Medication on open, single-item autofill, multiple-item selection, no-item state, stale result on parent change, and one draft save with two distinct Medication–Item pairs. Preserve denied/read-only and save recovery coverage.
- [ ] Update `app/src/transport/native/linked-encounter.ts`, `app/src/features/clinical/LinkedPrescriptions.tsx`, `LinkedVisitWorkspace.tsx`, and the English/Thai catalogs. Scope linked options by visit, active session, and selected Medication. Preserve current Clinic controls and accessible keyboard behavior.
- [ ] Run the focused router/transport tests and `pnpm typecheck`. At settled state run the full app and Clinic backend suites. Commit only this slice after review; keep `18093` unchanged until issuance is ready.

### Task 3: Add native clinical procedure ordering

- [ ] Extend the linked encounter API and Python tests after the medication contract settles. Use a bounded appointment-scoped template lookup and native template document and field checks. Support append-only additions of existing enabled templates; set one session per new row. Persist native `procedure_prescription` rows and safely project authorized existing rows. Recheck template eligibility before draft save and native issuance. Preserve existing issued links and the permission checks on old rows. Exercise denial, disabled and removed templates, multiple additions, stale writes, and draft-vs-issued results.
- [ ] Extend the Clinic Doctor encounter and router tests with a browse-on-open **Add procedure** control, optional search, several independent draft rows, removal before save, and ordinary Save draft/Submit behavior. Keep procedure performance separate.
- [ ] Automate the assertion that the ordinary Doctor saves a draft without a Service Request.

### Task 4: Issue enrolled medication and procedure orders

- [ ] In `endpoints/linked_encounter.py` and the linked encounter runtime, use the exact locked enrolled encounter context, native submit permission and expected draft version. Revalidate Medication–Item pairs and eligible procedure templates before any order side effects. Refuse existing issued links or unreviewed order/insurance inputs. Verify exact attributable native Medication and Service Requests before transaction success. Keep draft saving independent of issuance.
- [ ] Use the existing explicitly confirmed Submit action in `LinkedVisitWorkspace.tsx`, with enrolled availability proven by the server and existing ambiguous-outcome recovery. Test mixed issuance, unauthorized/stale/repeated requests, unreviewed side effects, readback mismatch and no implicit issue on draft save.
- [ ] Rerun automated suites at the settled revision. Package for `18093` only when both order types are ready; do not substitute draft-only deployment.
