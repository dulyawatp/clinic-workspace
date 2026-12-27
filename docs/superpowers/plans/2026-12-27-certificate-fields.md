# Certificate fields and issuance implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Issue from an administrator-published visual layout and reprint the same private PDF on existing UAT.

**Architecture:** Provision optional native Clinical Note fields. Preserve the disabled editable source, expose only an explicitly published applied version, and reuse native rendering and the current certificate release transaction.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley Health 16.6.1, Python, React, TypeScript, Vitest, pytest, Chromium/Sarabun.

**Spec:** `docs/superpowers/specs/2026-12-27-certificate-fields-design.md`

## Global Constraints

- Clinic UI only for business writes. Same private UAT; fresh backup, checksum and independent release review before changes. No production.
- No new grants, core edits, raw SQL, custom locks, default change, Jinja replacement, automatic replay, backfill or edits to issued files.
- Native permissions, ORM, lifecycle and transaction. TH/EN desktop and mobile. Use the actual installed renderer and field metadata.
- Paths below: `C=frappe-apps/clinic_ui/clinic_ui`, `T=frappe-apps/clinic_ui/tests/unit`, `A=app/src`. Run Python tests from root with `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template`. App test paths are package-relative.
- Each task: record failing test first, implement, rerun and retain exit status, inspect diff, independent review, commit by listed paths and push branch only.

## Review Focus

1. Existing conflicting field or partial install: no destructive overwrite.
2. Blank leave dates and Thai text: no invented dates or corrupted labels.
3. Applied A with draft B: no B in published data, doctor access or PDF.
4. Changed format, encounter or revoked access after preview: no stale issue.
5. Recipient failure or lost response: no partial release, second issue or regenerated print.

---

### Task 1: Install and verify native metadata

**Files:** `deploy/clinic-site-template/{provision_certificate_fields,test_provision_certificate_fields}.py`, `C/runtime/certificate_fields.py`.

**Interface:** `reconcile(frappe, *, apply=False)` reports missing, matching and incompatible fields. `certificate_fields_ready(frappe) -> bool` checks effective metadata, not merely row count.

- [ ] Add `test_missing_then_repeat`, `test_conflict_before_first_insert`, `test_ordinary_note_unchanged` and `test_no_permission_delta`. Assert `second_run.created == []` and no changes in check-only mode.
- [ ] Run `python3 -m pytest -q deploy/clinic-site-template/test_provision_certificate_fields.py`; expect missing implementation.
- [ ] Use `custom_clinic_certificate_` plus `number` and `license` (Data), `opinion` (Small Text), `issued_on`, `visit_on`, `leave_from`, `leave_to` (Date). Optional, read-only, no copy, same permission level as note. Inspect existing system and custom metadata before creation. Use native Custom Field provisioning with updates disabled and validation enabled. Document new-site and upgrade commands; DDL is not a reversible issuance transaction.
- [ ] Repeat tests to green. Verify actual effective Physician/System Manager rights and no new Cashier note access. Stop if a field would expose more than the approved note scope.

### Task 2: Place values in the visual editor

**Files:** `C/core/print_layout.py`, `C/runtime/print_layouts.py`, `T/test_{print_layout,print_layouts,print_layout_preview}.py`, `A/features/admin/{print-layout.ts,PrintLayoutCanvas.tsx,PrintLayoutEditor.tsx,print-layout.test.ts,PrintLayoutEditor.test.tsx}`, `A/transport/native/print-layouts{,.test}.ts`.

**Interface:** Existing `format_data` field entries carry the verified native fieldname and fieldtype. No executable expressions. Existing Link and Static Text entries remain valid.

- [ ] Add `test_native_certificate_fields` and `test_fictional_preview`: round-trip seven fields, reject a mismatched type, render Thai opinion and empty leave range without saving. UI asserts `expect(duplicateTitle).toHaveValue("")`.
- [ ] Run `python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_print_layout*.py` and `pnpm --filter @clinic/app test src/features/admin/print-layout.test.ts src/features/admin/PrintLayoutEditor.test.tsx src/transport/native/print-layouts.test.ts`; expect new cases red.
- [ ] Extend validators, field picker, editor and fictional preview in sync. Only offer available fields. Preserve applied-only duplication and shared draft recovery. Verify native Link title rendering on installed version; report gaps rather than invent name mappings.
- [ ] Repeat to green; inspect TH/EN narrow and wide previews.

### Task 3: Publish, disable and share

**Files:** `C/{api,endpoints,runtime}/print_layouts.py`, `C/runtime/{certificate_access,doctor_certificates}.py`, `T/test_{whitelist_surface,print_layouts,certificate_access,doctor_certificates}.py`, `A/features/admin/{PrintLayoutEditor,CertificateAccess}.tsx` and adjacent tests, `A/transport/native/{print-layouts,certificate-access,doctor-certificates}.ts` and adjacent tests.

**Interface:** Proposed authenticated POST `publish_layout({name,modified,title})` and `disable_layout({name,modified})` return `{name,modified,disabled}`. Layout selection uses `{name,kind:"layout",modified}` alongside unchanged legacy `{name,config}`.

- [ ] Test `test_publish_applied_not_draft`, `test_disable_preserves_files`, `test_denied_without_native_authority`, stale revision, missing metadata, duplicate title and uncertain response. Assert `published.draft_data` empty, source unchanged, no implicit share or global default.
- [ ] Run `python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_{whitelist_surface,print_layouts,certificate_access,doctor_certificates}.py` and `pnpm --filter @clinic/app test CertificateAccess PrintLayoutEditor certificate-access doctor-certificates`; verify new failures.
- [ ] After approval of publication semantics, use native ORM to create a distinct enabled Clinical Note Print Format from validated applied content only. Verify the native renderer, settings and fresh actor. Reuse explicit read-only named Doctor sharing for format and note type. Do not expose source or draft. Disable by native Write with readback.
- [ ] Repeat tests to green. Prove existing certificate list, format sharing and disabling remain separate from layout editing.

### Task 4: Doctor preview, issue and cashier reprint

**Files:** `C/{api,endpoints}/doctor_certificates.py`, `C/runtime/{certificate_issue,certificate_release,doctor_certificates}.py`, `T/test_{doctor_certificates,certificate_issue,certificate_release,certificate_queue,whitelist_surface}.py`, `A/features/clinical/DoctorCertificateOptions{,.test}.tsx`, `A/transport/native/doctor-certificate-issue{,.test}.ts`, `A/features/finance/CertificateQueue.test.tsx`.

**Interface:** For visual layouts replace legacy `config` with `kind:"layout",modified` in the existing issue body. `preview` accepts this selection and clinical inputs, returns a clearly marked PDF without persistence and the authorized encounter revision in `X-Clinic-Encounter-Modified`. Include that value as `encounterModified` at issue. Clear the review when inputs change. Keep the existing issue result.

- [ ] Test `test_preview_no_writes`, `test_issue_native_readback`, `test_changed_selection_or_encounter`, `test_revoked_share`, `test_second_recipient_failure`, uncertain UI response and identical cashier reprint bytes. Assert `writes == 0` on preview and denied paths.
- [ ] Run `python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_{doctor_certificates,certificate_issue,certificate_release,certificate_queue,whitelist_surface}.py` and `pnpm --filter @clinic/app test DoctorCertificateOptions doctor-certificate-issue CertificateQueue`; verify failures.
- [ ] Reuse encounter authorization and existing payload validation. Bind preview to the reviewed encounter revision and format revision; recheck on issue. Derive number and dates on server, map license/opinion/leave dates from validated inputs. Read back native Date values, render via Frappe, verify private File and recipient shares. Preserve legacy issuance, rollback and uncertain-result handling.
- [ ] Repeat to green. Recheck no new permissions or release paths and no direct URL exposure.

### Task 5: Existing private UAT acceptance

**Files:** `docs/assessments/2026-12-27-certificate-fields-uat.md` (create only from observed results).

- [ ] Run `pnpm --filter @clinic/app typecheck`, `pnpm --filter @clinic/app test`, `pnpm --filter @clinic/app build:native`, `python3 -m pytest -q frappe-apps/clinic_ui/tests deploy/clinic-site-template`, scoped Biome against baseline and `git diff --check`. Record actual results and independent review.
- [ ] Verify actual live tree starting from `61144bdfbf537d9476b6b53b2bfcf7b83ecedc7e`, not branch HEAD. Verify same site, queues, private TLS, fresh backup and release hashes. Check-only then apply approved metadata and recheck; verify no unintended changes.
- [ ] Clinic Admin publishes A with saved draft B. Doctor previews and issues once on a fresh synthetic encounter. Cashier and dual-role Cashier open and reprint before payment. Compare stored PDF bytes, readable Thai and names, dates, Note, File, shares, audit, stock and accounting. Disable and verify original reprint still matches.
- [ ] Check denied actor, incomplete recipients, stale review and no second issue. Reconcile before any uncertain retry. Report untested cases separately; no production rollout.
