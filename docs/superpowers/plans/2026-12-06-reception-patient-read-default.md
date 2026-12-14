# Reception Patient Read Default Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Make same-clinic Patient Profiles readable to intended ordinary Reception staff on new enrolled sites.

**Architecture:** Provision an exact native supplemental permission in site setup, independently of user creation. Site operators pair the role with `Healthcare Administrator` only for designated Reception staff until Owner presets are implemented.

**Tech Stack:** Existing Python Bench operator tooling, native Frappe permissions, Clinic UI.

**Spec:** `docs/superpowers/specs/2026-12-06-reception-patient-read-default-design.md`

## Global constraints

- Exact enrolled single-clinic site, with explicit operator confirmation of the site layout. No live customer, shared UAT, Owner onboarding, registration activation, or Git staging/commit without separate approval.
- `Clinic Reception Patient Reader`: `Patient`, permission level 0, non-owner-only, `Read` and no other permission. Preserve existing roles, permission rules, masks, and user restrictions. No generic role provisioning bypass.

## Review focus

- First custom overlay must preserve stock Patient rules; an existing overlay must be preserved exactly apart from the new row.
- Same-name role or conflicting grants, including grants on another DocType, must not be adopted silently.
- Refusal, failed postcondition and repeated apply must not leave partial changes or invalidate unrelated permissions.
- The role must neither create a new Clinic workspace mapping nor implicitly attach to existing Owners.
- Level-0 native Read is site-wide; check field and related-data exclusions separately from a successful profile open.

### Task 1: Provision the native default and document initial setup

**Files:** Add `deploy/clinic-site-template/provision_reception_patient_read.py` and adjacent `test_provision_reception_patient_read.py`. Extend only the relevant sections of `deploy/clinic-site-template/README.md`.

**Interface:** `reconcile(frappe, *, apply=False, confirm_single_clinic=False) -> dict`; CLI `--site EXACT_SITE [--sites-path PATH] [--apply --confirm-single-clinic]`. Return `pending` or `ready` for valid inspected metadata; refuse conflict with a sanitized message. No assignment or site setting writes.

- [ ] Add focused tests for read-only status, exact first and existing overlay deltas, conflict/refusal, repeated apply, rollback and post-commit cache clearing. Confirm unenrolled, unconfirmed apply, extra rights and extra DocTypes refuse. Test that setup never writes a User or a setting.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=frappe-apps/clinic_ui python3 -m unittest discover -s deploy/clinic-site-template -p test_provision_reception_patient_read.py -v`; capture the expected RED before code.
- [ ] Reuse the enrollment, native first-overlay copy, exact permission comparison, transaction and cache patterns of `provision_pharmacy_batch_create.py`. Validate the whole effective Patient set before commit, not just the new row. No changing historical rules to conform.
- [ ] Document the default as a required step in initial supported Reception setup: provision only after enrollment and layout verification; assign separately to named REC staff; do not attach to Owners by default. Keep the existing REC workspace mapping on `Healthcare Administrator`; where activating the native appointment profile, document its separately configured exact role bundle with the supplemental role as appropriate for the site's ordinary REC accounts. Do not add the supplemental role as a workspace by itself.
- [ ] Run the focused command again and `git diff --check`; review exact file changes and logs.

### Task 2: Re-run the ordinary-role acceptance on isolated UAT

**Inputs:** Task 1 reviewed installer, `task-4-installed-profiles.md`, exact candidate image `sha256:b056605abf376c43d5a170138cdd7205234e7588367e559f7f8744501bedd569`.

- [ ] On synthetic UAT only, fingerprint metadata, run status, apply once, verify exact permission readback and reapply no-op; record exact commands/exit codes and confirm the rest of the rules and site settings did not change.
- [ ] Assign the supplemental role to the two designated staff accounts; retain a third ordinary control with only the base role. Do not touch the test Owner or add per-record rules. Confirm exact effective Read/other rights and ordinary workspace selection.
- [ ] In independent native browser sessions, test both same-name/different-owner Patients, non-series ID, exact opaque Profile navigation and no unauthorized fields or related data. Compare the no-supplemental control, sign-out, no-match, and registration-off behavior. Check beyond-initial-list reach where supported by the fixture; report any untested or still capped cases as open. Inspect a real failure before proposing any further change.
- [ ] Reconcile sanitized evidence with the installed image and actual native role/profile. Keep any independent Appointment/Photos/Add Patient workflows, multi-clinic claims, Owner presets and production deployment outside this acceptance.
