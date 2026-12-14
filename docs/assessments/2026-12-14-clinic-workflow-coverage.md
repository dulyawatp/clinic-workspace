# Clinic UI: what can staff create, correct and retire?

Static inspection of `c4ce3d0`, not a live acceptance result. Applies to the
enrolled native Clinic UI, not Desk. A Python method or a fixture button
alone does not establish that a signed-in employee can use a workflow.
Backend paths below are relative to `frappe-apps/clinic_ui/clinic_ui/`.
See also [access audit](2026-12-14-clinic-access-audit.md).

## Why a form can exist but never appear

1. `endpoints/session.py:524-552` returns the enrolled capabilities without
   passing either generic admin write flag. The legacy branch computes them
   separately (`:588,621-622`). `core/capabilities.py:162-163,236-239` defaults
   both to false. `app/src/features/admin/admin-write.tsx:140,301` hides both
   forms unless explicitly enabled. A native User Create grant by itself
   does not make the generic Admin form appear. Owner is a separate flow.
2. Generic Admin forms cover UOM, supplier group, warehouse, supplier,
   price list, item, payment mode, procedure template and practitioner.
   `app/src/features/admin/AdminSettingsPage.tsx:65-75` and
   `AdminClinicalPage.tsx:46-51` mount the forms. Dedicated Pharmacy and
   clinical forms may cover individual operations independently.
3. Despite its name, `endpoints/admin_write.py:420-493` **creates** a master
   rather than editing an existing record. Its legacy guard counts committed
   receipts against the master budget of 15 (`:139-153`,
   `core/write_budgets.py:34`). This is not a site-wide record limit.
   Do not infer a four-user limit: the generic user path explicitly omits
   the old budget (`endpoints/admin_write.py:301-345`). It still restricts
   assignable roles (`core/admin_contract.py:119-139`).

## Other business data

| Workflow | Observed boundary | Evidence |
| --- | --- | --- |
| Practitioner charges | Change service item/rate using the existing record and version. Not general profile editing. | `endpoints/clinical_master_forms.py:15-18,79-103` |
| Lab catalogue | Create an external lab with a positive price and existing links. No corresponding rename, retire or reprice operation in this API. | `api/clinical_master_forms.py`, `endpoints/clinical_master_forms.py:105-120` |
| Selling price list | Lab setup uses Selling Settings or a selling list lookup. Verify intended selection when several lists exist and no default is set. | `runtime/frappe_gateway.py:12035-12043` |
| Invoices and payments | `save_invoice_draft` only previews, not a resumable draft. Void/amend and refund capabilities remain read-only. Appointment billing review still returns unavailable. | `core/capabilities.py:229-233`, `endpoints/finance_write.py:719-745,901-925`, `endpoints/cashier_appointment_billing.py:102-119` |
| Manager | Appointment report supports week/month and requires exactly one matching company scope. A multi-company manager can be denied rather than offered a company selector. | `endpoints/manager_appointments.py:21-67` |

## Database tables versus business records

Staff adding a schedule, service or warehouse should not need database
schema privileges. The registration operation table is a separate install
prerequisite. `deploy/clinic-site-template/install_reception_registration_store.py:90-108`
checks a dedicated operator connection and only creates an absent table on
explicit apply. A mismatch is not auto-repaired. Check installation and
migrations outside staff requests; do not give employees schema access.

Owner assignment has a second prerequisite. `runtime/owner_assignment_site_policy.py:257-258`
checks the review table definition. `runtime/owner_assignment_writer.py:605-611`
checks but never installs it. `deploy/clinic-site-template/migrate_owner_role_assignment_review_v1.py:52-69`
is an upgrade of an existing table, not proof of first installation. Verify
fresh provisioning separately from migration; the existence of a schema
definition in source is not evidence that it ran.

## Verification and gaps

An offline probe using the fake gateway in `tests/unit/test_endpoints_session.py`
and substituting only the enrolled role-selection result returned `read_only`
for all eight keys below. This tests the capability map, not every endpoint.

| Active workspace | `write.` keys checked |
| --- | --- |
| ADM | `admin.user`, `admin.master` |
| REC | `patient.update`, `appointment.cancel`, `appointment.reschedule` |
| DOC | `encounter.amend` |
| CAS | `invoice.void_amend`, `payment.refund` |

Backend focused tests: 219 passed across admin contract, capabilities,
clinical master forms, admin write and session. `npm test -- src/features/admin/`
in `app/` returned exit 1: 48 passed and one failed. The mocked create-user
test could not find its button at `admin-write.test.tsx:84`; it passed in
isolation. The mock explicitly supplies enabled capabilities. This failure
does not establish that Owner creation fails on a real site.

## Release checks

- Test with ordinary employees created through Owner, not pre-seeded staff.
  Include first sign-in, role change and removal, disabled-account denial,
  and changing an existing schedule with a future booking.
- For each master, verify create, reread after restart, correction, retirement
  and reuse prevention. Verify that linked history remains readable.
- For posted transactions test authorized cancellation, amendment, return
  or refund as appropriate, with stock/ledger reconciliation. Do not add
  generic hard delete for clinical or accounting records.
