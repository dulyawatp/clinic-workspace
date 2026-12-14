# Clinic release: mandatory Owner doctor onboarding

## Decision

A clinic site-template release uses one private input bundle containing exactly
`{site, company, service_unit, owner}`. The canonical planned, read-only
readiness entry point is
`deploy/clinic-site-template/check_release_readiness.py`. It checks current
site configuration and release prerequisites, returning precise failure
reasons. It does not install/configure the template, create accounts, or
perform doctor onboarding. This checker is planned and is not currently
implemented.

Keep live-site readiness distinct from existing offline manifest lint,
`deploy/clinic-site-template/validate_manifest.py`. Lint validates manifest
input; it cannot establish live-site readiness.

Separate two stages:

1. **Fresh-install/first-run validation** proves a clean non-production site
   can receive reviewed installer configuration and that the readiness checker
   reports the expected state after native readback.
2. **Daily production configuration readiness** checks the configured site.
   It does not require a UAT-only slot, synthetic actor, or synthetic doctor
   on every run.

Installer configuration is not actual user onboarding. The ordinary named
Owner completes normal native onboarding: profile, doctor-specific staged
hours, then Finish. The installer never creates the doctor account, and
readiness does not claim onboarding is complete merely because installer
configuration is ready.

Use Frappe-native User, Healthcare Practitioner and schedule records with
native ACLs. No shadow permission system, impersonation, permission bypass, or
self-attested readiness. Validate deployed source/hooks and native readback.

## Boundaries and safety

- Use a fresh isolated synthetic SIT for installer and synthetic-account
  validation. No production actions/writes, production credentials, credential
  cloning, or synthetic accounts in production.
- No invitations or email. Account creation and enablement belong to the
  ordinary Owner onboarding workflow and occur only on Finish.
- One site input bundle; no manual per-feature toggles.
- Installer setup is idempotent. A read-only readiness recheck remains
  read-only. Conflicts, stale state, missing evidence, or partial configuration
  fail closed with actionable reasons.
- Create an independent schedule for the synthetic doctor. Never change an
  existing doctor's schedule.
- An 08:05 Bangkok scheduled preflight/continuation is workflow timing, not
  evidence that a morning appointment exists. Before any booking, inspect
  actual native appointment status for the intended patient/date/doctor and
  coordinate one explicit appointment authorization with the responsible
  operator. Proceed only if authorized and native availability/duplicate
  checks permit exactly one appointment. If state or authorization is unclear,
  do not book. Never infer appointment state from the scheduled process or a
  previous continuation.

## Fresh-install UAT

On a fresh isolated site, apply installer configuration with the private
bundle, verify native readback, then run the read-only readiness checker.
Separately, an ordinary named Owner completes onboarding for one synthetic
night practitioner with an independent schedule. Verify the account is linked
and active only after Finish, the schedule is native, the Doctor can see the
hours, and Reception sees the expected available night slot. Verify existing
doctor/schedule snapshots are unchanged. This synthetic journey is first-run
UAT evidence, not a recurring production readiness requirement.

Before any UAT booking, inspect native status for the intended morning
appointment. Coordinate one explicit authorization and check availability and
duplicates; create at most one appointment. Do not alter or duplicate an
existing visit to make the UAT pass. Record whether booking was authorized and
performed, or withheld with the reason.

## Evidence and rollback

Capture source revision and source/hook validation, redacted bundle identity,
offline lint result, fresh-install transcript, native configuration readback,
read-only checker result, and no-write repeat-check result. Capture synthetic
Owner onboarding, Doctor/Reception browser evidence, appointment status and
authorization, and before/after snapshots showing no existing doctor schedule
change. Keep private/site-specific evidence outside the repository; publish
only a non-sensitive summary. Daily production configuration readiness evidence
must not be conflated with synthetic first-run UAT evidence.

Take a fresh-SIT backup before applying. Rollback only in SIT, only for exact
records created by the installer after checking ownership and dependencies.
Preserve pre-existing records. If ownership or dependencies are uncertain,
leave data intact and escalate; no production rollback under this design.

## Repository context

Existing template paths include `deploy/clinic-site-template/README.md`,
`manifest.json`, `validate_manifest.py`, `check_reception_registration.py`,
and `inspect_clinic_job_role_grants.py`. The manifest has a required
`practitioner` selector; that selector does not authorize production account
creation or prove human onboarding.

The planned canonical checker and focused test are
`deploy/clinic-site-template/check_release_readiness.py` and
`deploy/clinic-site-template/test_check_release_readiness.py`. Both paths are
present in the current working tree, but this design has not verified their
implementation or test behavior; treat the release contract as planned until
that verification is recorded. Existing related plans are
`docs/superpowers/plans/2026-11-24-owner-staff-onboarding.md` and
`docs/superpowers/plans/2026-11-24-doctor-hours-react-view.md`. Verify their
implementation references against source before wiring release behavior.
