# Clinic release: mandatory Owner doctor onboarding

**Design:** `docs/superpowers/specs/2026-12-10-clinic-release-doctor-onboarding-design.md`

## Goal

Implement one canonical read-only live-site readiness checker using the
private `{site, company, service_unit, owner}` bundle. Keep that check distinct
from offline manifest lint, installer configuration, and actual human Owner
doctor onboarding. Validate synthetic onboarding only in first-run UAT on an
isolated SIT; daily production configuration checks require no UAT-only slot
or synthetic actor.

## Scope and safety

Canonical planned entry point:
`deploy/clinic-site-template/check_release_readiness.py`. Focused tests:
`deploy/clinic-site-template/test_check_release_readiness.py`. Both paths are
present in the current working tree, but implementation and test behavior are
not yet verified against this contract. Treat the release contract as planned
until that verification is recorded. The checker is read-only: inspect actual
deployed source/hooks, installer configuration, and native readback. It does
not configure the site, write records, create accounts, or perform onboarding.

Keep the checker distinct from existing offline manifest lint:
`deploy/clinic-site-template/validate_manifest.py`. Lint does not establish
live-site readiness. Installer configuration readiness also does not prove
that a human user has completed onboarding. The ordinary named Owner performs
normal native User/Practitioner onboarding: profile → doctor-specific staged
hours → Finish. Never create synthetic accounts in production.

No invitations/email, production writes/actions/credentials, credential
cloning, impersonation, permission bypass, or per-feature toggle recipe. Use
native Frappe ACL. Installer setup must be idempotent and conflicts or partial
state fail closed with precise reasons.

## Verified repository references

Existing template paths: `deploy/clinic-site-template/README.md`,
`manifest.json`, `validate_manifest.py`,
`check_reception_registration.py`, `inspect_clinic_job_role_grants.py`,
`test_validate_manifest.py`, `test_check_reception_registration.py`, and
`test_inspect_clinic_job_role_grants.py`.

Related documented precedents:
`docs/superpowers/plans/2026-11-24-owner-staff-onboarding.md` and
`docs/superpowers/plans/2026-11-24-doctor-hours-react-view.md`. Existing
doctor-hours test command (run from `frappe-apps/clinic_ui`):

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_doctor_hours_self_read tests.unit.test_doctor_hours tests.unit.test_whitelist_surface -q
```

Run existing template tests from `deploy/clinic-site-template`:

```sh
PYTHONPATH=../../frappe-apps/clinic_ui python3 -m unittest -v \
  test_validate_manifest test_check_reception_registration test_inspect_clinic_job_role_grants
```

These are existing test precedents, not proof of the planned readiness checker.
Confirm current paths and behavior before treating any as release gates.

## Work sequence

1. **Specify checker contract.** Define safe input handling for exactly
   `{site, company, service_unit, owner}`. Confirm site binding, source/hook
   verification, expected installed configuration, native readback and
   precise safe diagnostics. Do not echo secrets. Checker performs no writes.
2. **RED — focused tests.** Add
   `test_check_release_readiness.py`. Cover missing/invalid bundle fields,
   wrong site/company/service-unit/Owner binding, deployed source/hooks not
   validated, incomplete/conflicting installer configuration, malformed
   native readback, and precise refusal reasons. Assert no write calls,
   account/email effects, or production endpoints. Assert offline manifest
   lint cannot substitute for live readiness. Missing UAT actors, appointments
   or slots are not daily configuration-readiness failures.
3. **GREEN — checker.** Add the single canonical read-only
   `check_release_readiness.py` entry point. Inspect real installed artifacts
   and native configuration/readback under the private bundle. Return exact
   ready/refusal state without modifying data. Preserve native ACL and do not
   impersonate Owner or create accounts.
4. **Fresh-install/first-run validation.** On a newly provisioned isolated
   synthetic SIT, run offline manifest lint, apply installer configuration
   with one private bundle, and run the checker. Capture native readback,
   successful readiness and a repeated read-only check. Inject invalid or
   incomplete configurations and verify precise refusal. This tests
   configuration, not human onboarding.
5. **Separate first-run UAT.** As the ordinary named Owner, onboard one
   synthetic night doctor with an independent schedule. Verify native
   profile/link/hours and that the doctor sees hours while Reception sees the
   intended available slot. Compare existing doctor/schedule snapshots.
   Synthetic actor and slot evidence is UAT-only and not a production
   configuration readiness requirement.
6. **Appointment authorization.** The scheduled 08:05 Bangkok preflight or
   continuation is not evidence of a morning appointment. Inspect actual
   native appointment status for the intended patient/date/doctor, coordinate
   one explicit appointment authorization, then verify availability and
   duplicate state. Make at most one appointment if authorized; if state or
   authorization is unclear, or a duplicate exists, do not book. Record the
   decision and reason. Never change existing doctor schedules.
7. **Rollback and evidence.** Back up the fresh SIT before installer apply.
   Exercise rollback only for exact installer-created records after checking
   dependencies; preserve pre-existing records. Keep detailed private
   evidence outside the repo and publish a sanitized summary.

## Acceptance

- [ ] Canonical checker and focused tests are verified against this contract;
      both are read-only and bundle-bound.
- [ ] Offline manifest lint is explicitly distinct from live readiness.
- [ ] First-run install/configuration validation is distinct from daily
      production configuration readiness and human onboarding.
- [ ] Daily readiness requires no synthetic actor or UAT-only slot.
- [ ] Ordinary Owner onboarding is separately proven in SIT; no synthetic
      production accounts are created.
- [ ] Actual source/hooks and native configuration are inspected; incomplete
      states fail with precise reasons and no writes.
- [ ] Doctor sees first-run synthetic hours; Reception sees intended slot;
      existing doctor schedules remain unchanged.
- [ ] 08:05 Bangkok preflight/continuation is not treated as appointment
      evidence. Native status and one explicit authorization precede at most
      one booking; ambiguous/duplicate cases do not book.
- [ ] SIT rollback preserves all pre-existing records; sanitized evidence is
      prepared for parent review.
