# Clinic UI development approach

## Native Frappe/ERPNext first

- Require native functional parity for every Clinic UI workflow across
  Reception, Doctor, Pharmacy, Cashier, Manager and Clinic Admin. Staff
  should complete authorized clinic tasks without switching to Desk.
- Compare the installed native forms, actions, defaults and modes as well
  as the APIs. Preserve the approved role boundaries. A supported option
  missing from Clinic UI is an implementation gap, not a native limitation.
  Verify allowed and denied paths and the resulting native records before
  claiming parity; matching the screen or calling the API is not enough.
- Check the installed Frappe, ERPNext and Marley Health versions for native
  configuration, permissions and APIs before implementing a clinic workflow.
- Use native DocTypes, Document ORM, validation, transactions and the document
  lifecycle. Do not modify core, bypass permissions, duplicate business rules,
  or add raw SQL or custom locks to business workflows.
- Do not add unnecessary restrictions, guards or hardcoded limits in the UI
  or backend. Resolve sites, hosts, companies, users and master data from
  native configuration and authorized records. Keep test fixtures and UAT
  assumptions out of application logic.
- Treat confirmed limitations of Frappe, ERPNext or Marley Health as known
  issues, not development blockers. Continue with supported native behavior
  in Clinic UI. Record the gap, user impact, evidence and available alternatives
  under `docs/assessments/`. Do not mark unsupported behavior as passed.
- Get approval before adding a custom rule or workaround. Test both allowed
  and denied cases.
- Before removing an existing guard, verify that the replacement preserves
  access controls, patient privacy, accounting and stock accuracy, and
  protection against duplicate transactions.

## Appointment scheduling through Clinic UI

- Keep practitioner working hours separate from appointment length. Use
  `Appointment Type.default_duration` for the selected service. For booking
  and rescheduling, use the slots Marley returns for that type, practitioner
  and date. Preserve existing appointments.
- Allow back-to-back visits when Marley offers the previous visit's end time
  as a valid start. If it does not, document the gap as a known issue and
  continue with native slots. Do not invent start times or require a buffer.
- Verify mixed durations through Clinic UI on private UAT. Check `Practitioner
  Schedule` and `Practitioner Availability` separately; compare offered starts
  with saved appointment times and durations. The [slot calculation example](docs/assessments/2027-01-02-native-recovery-and-access.md#known-issue-gaps-between-appointments-of-different-lengths)
  is not an end-to-end result or a rule to hardcode.

## Trace the active path

- `/clinic` and its deep links share `frappe-apps/clinic_ui/clinic_ui/www/clinic.py`.
  Trace React features through `app/src/transport/native/` to `clinic_ui/api/`
  (RPC), `endpoints/` (authorization and workflow), then `runtime/` (Frappe).
  Visit photos use the separate `clinic_photos.api` app. A proxy or legacy
  change alone does not fix the Frappe-hosted UI.
- For capability changes, check `contracts/capabilities.json`, the app and
  proxy consumers, and `clinic_ui`'s `test_capabilities.py` parity checks.
- `pnpm --filter @clinic/app build:native` selects native transport and replaces
  generated `frappe-apps/clinic_ui/clinic_ui/public/ui/`. The Frappe shell
  returns 503 without a valid manifest. Default `build` writes `app/dist/` instead.

## Verify from the repository root

- Use the Node range and pnpm version in `package.json`. `pnpm lint` (Biome),
  `pnpm typecheck` and `pnpm test` do not cover the Python apps.
- Focused Vitest paths are package-relative:
  `pnpm --filter @clinic/app test src/transport/native/visit-annotations.test.ts`.
- Run pytest separately for each app. To focus, replace all paths after `-q`
  with one test file or `file.py::test_name`. Photo tests import both apps and
  sibling test helpers; keep all three import paths.

```sh
PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests deploy/clinic-site-template
PYTHONPATH=frappe-apps/clinic_ui:frappe-apps/clinic_photos:frappe-apps/clinic_photos/tests/unit python3 -m pytest -q frappe-apps/clinic_photos/tests/unit
```

- `pnpm --filter @clinic/app e2e` uses fixtures, not a live site. For native
  acceptance use authorized staff accounts and synthetic data through Clinic UI
  on the approved private UAT. Verify document and ledger effects before
  declaring success. If a write result is uncertain, read back before any retry.
