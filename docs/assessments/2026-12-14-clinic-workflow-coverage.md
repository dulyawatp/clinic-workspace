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

## Follow-up: staff lifecycle, visits and purchasing

| Area | Available path and limitations | Evidence |
| --- | --- | --- |
| Owner creates staff | Server choices restrict roles. Cashier creation requires exactly Clinic Cashier. The shared insert checks two source file hashes and the User controller identity. A code upgrade can block new accounts despite unchanged permissions. The insert suppresses welcome mail and rejects existing contact email links. Verify first login separately. | `endpoints/owner_staff.py:16-96`, `runtime/frappe_gateway.py:11601-11710` |
| Existing staff | The visible role editor confirms additions only. A legacy replacement API is not the same as a linked revoke action. No general identity edit, disable/re-enable, delete or password reset action found in the Owner directory flow. Doctor invitations are separate. | `app/src/features/owner-staff/StaffRoleEditor.tsx:70-117`, `endpoints/owner_staff.py:370-421`, `api/owner_staff.py:64-143` |
| Doctor schedule | Stage requires a disabled practitioner without a user or schedules and a bookable unit in the same company. Accepts 1–56 ordered nonoverlapping intervals; an interval cannot cross midnight. Removing a row before saving does not remove a persisted shift. Finish can reuse a schedule. No general update/remove action for active schedules found. | `core/doctor_hours.py:120-171`, `api/owner_doctor_hours.py:11-16`, `api/owner_doctor_finish.py:11-26` |
| Patients and appointments | Patient update, reschedule, cancel and no-show have handlers but default to read-only in the inspected enrolled bootstrap. Registration and check-in have separate paths. No native patient delete method found. | `api/patients.py:104-146`, `app/src/features/appointments/LiveAppointmentPage.tsx:367-402`, `endpoints/session.py:524-552` |
| Doctor and Lab | Generic encounter and lab-order flags remain read-only. Do not infer that linked encounters cannot issue Lab orders: linked completion handles these separately. Report upload is separate from sample lab processing screens. | `core/capabilities.py:190-197`, `app/src/features/clinical/LinkedVisitWorkspace.tsx:538,663-665`, `app/src/features/clinical/LabWorkspacePage.tsx:44-107`, `api/lab_reports.py` |
| Items and suppliers | Product update accepts name/group or a separate price rate with version. Supplier search/create is available in purchasing. No general supplier edit/retire action found in the inspected receipt API. | `endpoints/inventory.py:129-152`, `api/purchase_receipts.py:31-36` |
| Orders, receipts and lots | PO draft edit/submit and receipt draft/submit exist. No general PO or receipt cancellation found in these APIs. Lot deletion requires permission, version, matching item and no blocking links. No supplier-payment flow found in the Pharmacy screens or corresponding APIs. Customer receipt is not supplier payment. | `api/purchase_order_actions.py:15-25`, `api/purchase_receipts.py:11-89`, `endpoints/receipt_batch_master.py:426-460` |

### Follow-up checks from the repository root

- Backend: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -p no:cacheprovider -q frappe-apps/clinic_ui/tests/unit -k 'owner or purchase or inventory or appointment or clinical_master or admin_write or patient_write or linked_encounter'`
  exited 0 (1,485 passed, 39 skipped). This overlaps the earlier selection.
- In `app/`, `npm test -- src/features/owner-staff/ src/features/pharmacy/ src/features/clinical/ src/features/admin/`
  exited 1 (819 passed, 5 failed). Running each affected file separately
  reproduced the generic admin create-button failure, the clinical note
  read-order assertion and two receipt draft button checks after batch creation.
  The changed-actor supplier test passed on file rerun. These are unresolved
  test results, not proof of actual data corruption or production behavior.

## Release checks

- Test with ordinary employees created through Owner, not pre-seeded staff.
  Include first sign-in, role change and removal, disabled-account denial,
  and changing an existing schedule with a future booking.
- For each master, verify create, reread after restart, correction, retirement
  and reuse prevention. Verify that linked history remains readable.
- For posted transactions test authorized cancellation, amendment, return
  or refund as appropriate, with stock/ledger reconciliation. Do not add
  generic hard delete for clinical or accounting records.
