# Clinic site-template evidence inventory

**Status: evidence inventory and reviewed defaults.** This is not a complete
site configuration, a deployment, or a sign-off. The reference site remains
interactive and blockers remain open. No production parity is claimed.

## Site role deployment

### External lab baseline for every site

Install the same `clinic_ui` package on every new site after ERPNext and
Marley Health. Do not copy a reference site's database, Role assignments
or Workflow. The app's `before_install` and `before_migrate` hooks prepare
`Clinic External Lab Doctor` and `Clinic External Lab Reception` before
native schema sync. The app-owned `Clinic External Lab Request` JSON is
the source of field and permission defaults, not a manual UAT patch.

On an existing site, inventory records, Workflow state mappings, role
conflicts, Custom DocPerm, Custom Field and Property Setter overrides
before upgrade. Resolve incompatible records or definitions explicitly;
do not reset overrides, change existing staff assignments or convert
draft receipts automatically. Back up before a change.

After installation or upgrade, and again after a repeat sync, verify:

- Both dedicated roles are enabled, custom, without Desk access. The
  Doctor has read/write/create/submit, Reception read/write/submit only.
  Compare the packaged rows, stored DocPerm and effective permissions.
  Neither role gets Cancel, Amend, Delete or Share from this DocType.
- The tracking document is submittable with change tracking, attachment
  protection and synchronous submission. Compare its 14 packaged fields
  with installed metadata, accounting for native `amended_from` if
  generated. Only `interpretation`, `reviewed_by`, `reviewed_at` and
  `workflow_state` allow updates after submit; the last three are read-only.
- New site initialization does not assign these roles to staff or activate
  a Workflow. Configure the site's own providers and report categories
  separately. The approved state mapping is Ordered/Sent = draft and
  Received/Reviewed = submitted. Do not modify shared Workflow definitions.

An installed schema is not clinical acceptance. Keep staff access closed
until the [receipt release checks](../../docs/assessments/2027-01-01-external-lab-receipt-qualification.md)
pass. A targeted upgrade on an existing site does not prove a fresh install.

### General clinic role deployment

After migration on each new or upgraded site, run the following from the
Bench root with its own interpreter and this release's template directory.

```sh
env/bin/python /absolute/path/to/provision_clinic_roles.py --site EXACT_SITE
```

Review missing roles and grants separately from conflicting definitions.
Check that the site is backed up, that the target and mappings are correct,
and that metadata changes are approved. Only then repeat with `--apply`.
Run the read-only command again and require `release_ready: true` and no
pending changes before accepting this role check. A successful metadata
update alone is insufficient. Reconcile site-specific workspace mappings
and reviewed catalog pins separately; do not overwrite the site's config.
Never replay an uncertain write before checking the site's actual state.

Verify staff workflows and company restrictions with the site's own users.
This metadata check neither provisions employees nor qualifies the whole
release. Retain approval and readback evidence outside the repository.

### Optional Reception Patient Editor (29-key release)

Use the same role provisioner on new and upgraded sites. Confirm the plan
adds `Clinic Reception Patient Editor` with Desk off and one unconditional
level-0 Patient Write grant. Verify no other changes to Patient permissions
or staff assignments. Reader and Creator remain separate. Write is a native
Patient permission, not restricted to the fields offered by Clinic UI.

For enrolled Reception, registration still requires mobile. Telephone
and email are optional. Leave telephone blank when it is the same as
mobile: the installed native Contact controller can reject duplicate
primary phone rows during registration. The duplicate review uses mobile
and email, not a shared telephone number.

The profile reads contact values from Patient under the selected Reception
workspace and native field permissions. Directory search can match permitted
contact fields without returning the values in the result list. Editing a
Patient runs the native Customer and Contact hooks. Replacing a value may
leave historical Contact rows; clearing a Patient value does not remove
the corresponding Contact value. Check linked records before relying on
their contact information.

The previous 28-key assignment catalog remains valid and does not offer
Editor. To opt in, an authorized operator must separately add the exact
`REC_PATIENT_EDITOR` definition from `manifest.json` to the site's current
reviewed 28-key `clinic_ui_owner_role_assignment_catalog` **and** matching private
release marker, keeping the existing entries unchanged. Update
`clinic_ui_owner_assignment_marker_sha256` to match the approved marker.
Smaller pins still work without Editor. New sites must first qualify the
complete catalog; provisioning alone does not enable Owner assignment. Review and
resolve outstanding assignment reviews before changing the pin. Do not put
Editor in a workspace mapping or Role Profile. After readback, explicitly
select Editor for each intended, eligible existing Reception account in
Clinic UI and verify its effective rights. Do not assign a broader base role
to make a target eligible.

### Cashier customer read

The base `Clinic Cashier` role grants all current and future holders native
Customer Read at permission level 0, without an owner or visit restriction
on the grant. Existing native restrictions still apply. This adds no other
Customer permission and does not change staff memberships, the Owner
assignment catalog, or the optional Customer Select supplement.

Deploy the backend that accepts both Cashier definitions before applying
the grant. Rolling back the backend does not revoke Customer Read.

For an installed Cashier role, the planner reports `upgrade` and adds only
Customer Read when both existing grants (Company Read and Sales Invoice
Read) are the exact previous, effective custom rows. Hidden, duplicate,
extra, foreign, or modified Cashier permissions block apply. Inspect the
plan, approve `--apply`, then require a ready readback with no pending grants.
Stock permissions and existing custom overlays are preserved.

### Cashier bank selection

`Clinic Cashier Bank Selector` is a separate non-Desk supplement: Bank
Account Select at level zero only. It is not a workspace or a grant of
Accounts User. On each site configure native User Permissions for the
named cashier and each approved company Bank Account **before** assigning
the selector. Validate the account search and receipt workflow with that
cashier, including a disallowed destination. Do not derive the list from
the default payment method or import another site's account names.

Remove the selector before removing the last account restriction: absence
of User Permissions need not mean denial in native searches. Verify other
roles separately and retest supplier payments for dual-role staff. Check
native search as well as Clinic UI. Do not use bank numbers in aliases.

## Default Pharmacy stock setup

On a new Clinic site, run `env/bin/python
/absolute/path/to/provision_pharmacy_purchasing.py --site EXACT_SITE` from the
bench root to inspect status. Add `--apply` only for approved site setup. The
installer creates the non-Desk `Clinic Pharmacy Purchasing` role and the
`Clinic Pharmacy` Role Profile, containing exactly `Stock Manager`,
`Purchase Master Manager`, and `Clinic Pharmacy Purchasing`. The supplemental
role grants only Read, Create, Write, and Submit on Purchase Order, Purchase
Invoice, and Payment Entry. The installer requires the
two baseline roles to exist, preserves existing DocType permissions, refuses
conflicts, and is idempotent. Select the `Clinic Pharmacy` Role Profile for
new Pharmacy staff during native User onboarding; this is the standard
onboarding default, not automatic user assignment. It does not edit users,
existing profiles, or `Stock Manager`, and does not backfill existing staff.

Native roles do not activate Clinic writes. On a verified enrolled release,
the operator must explicitly enable `clinic_ui_production_purchase_write_enabled`
for Clinic PO actions and `clinic_ui_production_stock_transfer_enabled` for
Pharmacy transfers. Neither switch activates PO receipt, supplier settlement,
stock adjustment, or a legacy SIT route.

For a clean reviewed site, use literal JSON `true` for
`clinic_ui_purchase_stock_item_create_enabled` and
`clinic_ui_receipt_batch_create_enabled`. These are independent. Leave
`clinic_ui_receipt_batch_master_write_enabled` absent or false; the Batch
create setting does not grant expiry edits or deletion. Flags do not confer
native access: before rollout, verify existing reviewed native **Item Create**
and **Batch Read** for the intended Pharmacy actor, plus the required field
and link access. Vanilla pinned ERPNext is not sufficient: `Stock Manager`
does not get Item Create by default, and `Purchase Master Manager` has Batch
Select, not Read. This template grants neither of those missing permissions.

Provision `Clinic Pharmacy Batch Creator` as a dedicated enabled Role with
`desk_access=0` and one unconditional level-zero **Batch Create** permission.
It grants no Read, Select, Write, Delete, other DocType, or workspace access.
Never map it in `clinic_ui_production_role_map` or use it as a primary native
role. Do not change any user's other roles or Desk state.

The existing generic admin User-create contract can append this role only
for an opted-in PHA enrollment mapped exactly to `Stock Manager`, after
checking the installed native Role and permissions. It does not install
metadata, and still refuses `Purchase Master Manager` and other unapproved
native roles. Where that contract does not apply (including sites requiring
the additional `Purchase Master Manager` role), the approved native
operator enrolls the exact staff member with the site's existing vetted
native roles, then adds only the validated supplemental Role.

For separately approved Batch Read, use `--reader` with the Batch provisioning
script below, first without `--apply`. This metadata-only mode never assigns
users. The reviewed Owner editor can add `Clinic Pharmacy Batch Reader`
independently of Creator. Neither role supplies the other's permission.

### Operator status, apply and exact UAT reconciliation

Run only with separate change approval, in the pinned bench environment
(Frappe 16.54.0 / ERPNext 16.52.1), with the Clinic app installed. From the
bench root, invoke `env/bin/python /absolute/path/to/provision_pharmacy_batch_create.py
--site EXACT_SITE`. Status is a dry run by default: `pending` means the role
or permission is not installed; `ready` means validated native metadata, not
that any user is assigned or can use the feature.

- For approved metadata provisioning, append `--apply` during a maintenance
  window with no concurrent role, permission, or enrollment edits. This
  creates the Role and Batch rule only; no user assignments or configuration
  changes. It refuses conflicting role metadata or grants and verifies that
  all effective prior Batch rules are unchanged before committing. On Frappe
  16.54.0 a nonempty `Custom DocPerm` overlay replaces all standard `DocPerm`
  rows for the DocType. The procedure uses Frappe's native first-overlay copy
  and preserves any existing overlay as-is. After committing a changed
  overlay, it clears the Batch permission cache to evict stale pre-commit
  metadata. Dry runs and unchanged applies do not schedule this
  cache clear. Recheck after upstream upgrades.
- For existing enrolled UAT, append `--target EXACT_ENROLLED_PHA_USER`, save
  the private `proposal` report, and review the exact site, user, roles, and
  native DocType-level Batch permissions (including existing Batch Read).
  Re-run the proposal immediately before the approved native assignment;
  stop on drift. Role-profile targets are refused because a native User save
  can replace direct roles. Do not use this for a cohort or role sync.
- Once metadata is `ready`, apply the one approved native User-role addition
  separately, without changing anything else. Re-run `--target ... --before
  /private/path/to/approved-proposal.json` to compare native readback to the
  proposal. Both target modes are read-only. Stop if verification fails;
  investigate through the approved operator access path. Reports include an
  account identifier and roles; keep them private. DocType checks do not
  replace React acceptance or native document and field-permission checks.

## Required Reception Patient Profile read setup

On a fresh, enrolled single-clinic site, provision `Clinic Reception Patient
Reader` before onboarding ordinary Reception staff. This is a required initial
setup step, not part of User creation and not an Owner preset. Do not run it on
shared UAT, a multi-clinic site, or any site whose single-clinic layout the
operator cannot confirm. Complete enrollment and verify that layout first.

The role carries exactly one unconditional level-zero **Patient Read** rule. It
stores no Select bit and grants no Create, Write, Delete, Share, Export, other
DocType, or workspace access; Frappe can still derive effective `select` from
Read, which is framework behavior rather than a stored grant. Level-zero native
Read applies site-wide unless separate native restrictions exist; it is not a
multi-clinic or Clinic-UI-only boundary. Keep the existing REC workspace mapping
on `Healthcare Administrator`, and do not add the supplemental role as a
workspace by itself. Do not map it as a primary role in
`clinic_ui_production_role_map`.

Run only in the pinned Bench environment (Frappe 16.54.0 / ERPNext 16.52.1)
with the Clinic app installed and that site's protected enrollment configured.
Run both status and apply from the Bench `sites` directory and set `PYTHONPATH`
to the absolute Bench `apps` path. Starting from the Bench root can fail before
any database work when Frappe resolves its log directory outside the site tree.
Status is a read-only dry run:

```sh
cd /absolute/path/to/frappe-bench/sites
PYTHONPATH=/absolute/path/to/frappe-bench/apps ../env/bin/python \
  /absolute/path/to/provision_reception_patient_read.py \
  --site EXACT_SITE --sites-path .
```

`pending` means both installer-owned rows (the Role and its Patient rule) are
absent; if only one exists, the command refuses instead of reporting `pending`.
`pending` is not site readiness, enrollment proof, or evidence of effective
Patient permissions. `ready` means valid native metadata was inspected and is
already correct. Neither means a user is assigned or can read Patients. On an
approved enrolled site, apply from that same directory with the same
environment, adding only the explicit single-clinic confirmation:

```sh
PYTHONPATH=/absolute/path/to/frappe-bench/apps ../env/bin/python \
  /absolute/path/to/provision_reception_patient_read.py \
  --site EXACT_SITE --sites-path . --apply --confirm-single-clinic
```

Apply refuses without enrollment or that confirmation, and on any same-name
Role or grant with unexpected metadata, extra rights, another DocType, or a
foreign reference. A pre-existing Role without the exact installer grant is
refused rather than adopted. Standard Patient rules are preserved on the first
custom overlay, an existing overlay is kept as-is apart from the new rule, and
the whole effective Patient set must match before commit. The command writes no
User, role assignment, or site setting. When it changes the overlay it clears
the Patient permission cache after commit; dry runs and repeated applies do not.
Recheck after upstream upgrades.

After metadata is `ready`, assign the role separately and only to the named
designated Reception (REC) staff, in addition to `Healthcare Administrator`. Do
not add it to every holder of the base role, and do not attach it to Owners by
default. Where the native appointment profile is activated, configure and
document its exact role bundle separately, including this supplemental role as
appropriate for the site's ordinary REC accounts. The installer never assigns
users.

## Default for every site: Physician clinical notes

For existing and new sites in every environment, including UAT and production,
grant `Physician` standard Frappe `Clinical Note` Read, Create and Write at
permission level 0. Add no other privileges (explicitly disable Export on a
new rule) and preserve existing rules and native user restrictions. Do not
add a custom encounter-assignment permission hook or claim the native grant
restricts all access to assigned visits.

Gate rollout beyond UAT on an ordinary Doctor adding, reopening and editing
a fictional note in Clinic on UAT. For each subsequent site, review existing
rules before applying the grant and verify the effective permissions for an
ordinary Doctor. Record results separately; this checklist does not apply
permissions or create clinical records.

## Required for UAT and production: Physician catalog reads

For each new or upgraded site, apply `manifest.json` → `required_custom_docperms.DOC`
separately from the workspace mapping. The offline validator checks the
manifest, not the live site. Mapping `DOC` to `Physician` alone grants no reads.

1. Before rollout, back up the site and review existing rules and Physician
   memberships. Item Read can expose non-medication items too.
2. In Frappe Role Permission Manager, ensure `Physician` has level 0 Read on
   `Medication`, `Item`, and `UOM`. Add only missing Read access. Do not add
   Export, Share or write privileges, replace existing rules, or change users.
3. Verify the effective permissions using an ordinary Physician without
   supplemental Reader roles. Confirm a synthetic medication and linked item
   can be selected in Clinic UI and the linked UOM can be read. Compare other
   permissions with the pre-deploy snapshot and record the result for each site
   before sign-off.

## Doctor review and confirmation of Pharmacy access

`clinic_ui_dispensing_pharmacy_groups` is an optional site configuration
mapping from the exact Company document name to the exact User Group name.
For example, `{"Example Clinic": "Example Clinic Pharmacy"}` names one
roster. A Role Profile with the same name is not this roster. Do not reuse
a group across companies. Review membership with the site owner before
enrollment; no default or Stock Manager fallback is provided.

An assigned Doctor can request a preview for a submitted medication order
on a closed visit. An absent binding or an unreadable or ineligible roster
does not yield a partial recipient list. Verify the exact order, medication,
item and complete named roster using synthetic records only. Check that
opening the visit and requesting a preview leave DocShare and billing
unchanged. Preview does not create or revoke a share.

Confirmation is a separate action by the actual signed-in Doctor, under
their own native permissions. Review the full list of named Pharmacy
users before confirming. Each named user receives read access to the
Medication Request document, not just the fields in the preview. That
access is retained after handover or billing; removing a user from the
roster does not revoke historical shares. Neither confirmation nor
readback records delivery, submits the Encounter, or publishes billing.
No new setting or role is required, and this workflow does not grant
access to the level-2 Delivery Note Item link.

An independent native action can create a duplicate share. After
confirmation, check access in a separate request. A positive readback
shows matching access at the time of the check. It does not attribute
that access to a particular confirmation, certify ongoing eligibility,
or prove medication delivery. If confirmation is uncertain or readback
cannot verify one exact grant per reviewed user, do not resend, merge,
delete or revoke shares. Have an authorized operator reconcile the
native rows against the reviewed names and recheck access.

## Reference identity and provenance

The existing isolated SIT instructions pin the base image
`frappe/erpnext:v16.52.1@sha256:88654c9f5fb8e47266b492932270239d4d7c3edd4af3966d0768616c0cd20a42`,
MariaDB `11.8@sha256:d36f18d65a0459510b8b0f643b226a6d299e3206486e2b64ff20754a6d291707`,
Redis `6.2-alpine@sha256:3f9c6e23ed6bea3b41d0ef709fc164c1a0b7c00d5a21a60e0e9c33ada5496881`,
and Marley Healthcare tag `v16.6.1`, enforced at commit
`dda107b26e3a0fe1dbd65c7257371235de054a04`. The running reference stack
reported Frappe **16.54.0**, ERPNext **16.52.1**, Healthcare **16.6.1**,
`clinic_ui` **0.0.1**, and `clinic_photos` **0.0.1**. The image tag alone does
not establish the Frappe version; the stack readback is the evidence.

For the later installed `18093` evidence described below, the current image
digest is
`sha256:738ae2f892caf1c0e448316dc5843e96dcc8b39ea2c57ad0f140b6f4fdb587c2`.
The reference lineage is layered: earlier installed observations use
`3c1332f` and `a3f438a`; the later queue/photo base uses `68be689` /
`d17bfd286…`; and Manager report evidence is on commit `5801976` over that
Reception queue/photo base. Do not collapse these into a claim that every
observation came from one identical build. Existing evidence is dated and
artifact-scoped; verify exact deployed identity before reusing it.

## Reusable, bounded evidence

| Area | Evidence and exact scope | Not established |
| --- | --- | --- |
| REC booking / queue | On installed synthetic `18093`, build `3c1332f`, one approved synthetic booking created one native appointment; later same-day check-in UI returned HTTP 200 and native readback confirmed `Checked In`. On the later queue candidate (`68be689`, image `d17bfd286…`), a guarded ordinary browser retest returned HTTP 200 and showed a truthful empty queue; no appointment was rewritten. | The 2026-11-29 empty queue is not a positive queue/workflow pass. The future-date booking and historical same-day check-in are separate dated checks. No complete six-role acceptance. |
| CAS settlement | On installed synthetic `18093`, later candidate described in the 2026-11-29 evidence update, an existing THB 100 invoice and THB 100 payment reconciled to native allocation/GL/PLE and zero outstanding. | The standard print format has mixed currency symbols. The private receipt route from `23ee0da` is packaged but not deployed or verified as the final route; receipt acceptance, print/download, and full CAS workflow remain open. |
| MGR report | Installed `18093`, image `738ae2f8…`, commit `5801976` on the Reception queue/photo base: one applicable non-default Company User Permission scoped to Patient Appointment plus the server-side served-company setting, with no role-level grant. Browser and independent native totals matched for 23–29 Nov (4: Scheduled 1, Open 2, Checked In 1), month (5: Scheduled 1, Open 2, Checked In 2), and Open filter (2 of 5); rows exposed reference/date/status only. Raw Appointment GET/report and Company report remained denied. | This is a bounded report slice, not all Manager reports or Manager/six-role sign-off. Other/unsupported Manager reports remain open. |
| ADM Warehouse read | Installed `18093`, candidate `a3f438a`: ordinary ADM received Warehouse GET HTTP 200 and saw four enabled native leaf Warehouses. | Presentation/read evidence only; no broader admin setup workflow or native authority claim. Other Administrator screens remain unavailable. |

Private run records and screenshots remain outside this repository. The
assessment is the public summary; do not copy private evidence or site data into
the template.

## Reception registration diagnostics

After the site and its ordinary Reception accounts are enrolled, run the
read-only diagnostic with that site's Bench Python and existing, protected
enrollment marker environment. Run it from the Bench directory, using the
exact site and an existing Reception account:

```sh
./env/bin/python /path/to/check_reception_registration.py \
  --site EXACT_SITE --sites-path ./sites --target EXACT_RECEPTION_USER
```

The checker reports only named checks and `pass`, `fail`, or `unavailable`.
It exits nonzero if a prerequisite cannot be verified. It checks the pinned
version tuple, site/account enrollment, effective Patient access, naming and
nickname, duplicate-search indexes, Healthcare settings, hook attestation and
receipt schema. It does not grant permissions, install metadata, run
migrations, or enable registration. A diagnostic pass does not prove the
installed source identity or a successful native registration. In particular,
do not set an arbitrary receipt digest or manually alter the legacy ledger to
make this check pass.

The Booking probe and the Registration profile intentionally differ: a
Patient Read-only account can book on a compatible site but cannot register a
Patient. Complete the production Registration design and its native commit,
rollback and Customer-link verification before advertising the feature.

### Dedicated receipt storage (does not enable registration)

Run the storage status check from the Bench `sites` directory. Use the
existing enrollment marker environment and normal Bench and site log
directories. The schema-scoped database account must be able to read the
table definition and prove direct `TRIGGER` visibility; applying also
requires `CREATE`.

```sh
cd /path/to/frappe-bench/sites
../env/bin/python /path/to/install_reception_registration_store.py \
  --sites-path . --site EXACT_SITE
```

`absent` exits 1 and makes no database changes. On an approved site, rerun
with `--apply` to create only the dedicated table. `installed` and `ready`
exit 0. An exact match is a no-op; on `mismatch` or `unavailable`, stop and
diagnose rather than altering or replacing the table. This command does not
change the legacy ledger, enable Add Patient, or satisfy the pilot schema
check in the diagnostic above.

## Gaps and blockers

### Site setup and configuration

- Company and Warehouse choices, Practitioner/user links, required native
  settings, fresh site identity/secrets/enrollment, and clean-site
  apply/readback are unresolved operator/site decisions.
- Six observed native role mappings are evidence-backed **UAT assumptions
  only**, not assignments or entitlements: REC `Healthcare Administrator`,
  DOC `Physician`, PHA `Stock Manager`, CAS `Accounts User`, MGR `Purchase
  User`, ADM `Item Manager`. No observed reference-site Role Profiles or
  permission rows are shipped.
  Existing `Healthcare Administrator` provisioning fences still apply.
- For future explicit Pharmacy (PHA) enrollments, the manifest requires
  `Stock Manager` as the primary native role, with `Purchase Master Manager`
  and `Clinic Pharmacy Purchasing` supplied by the default `Clinic Pharmacy`
  Role Profile. Those native roles do not establish Clinic enrollment or
  workspace access. The manifest and offline validator do not provision users
  or grant roles.
- Owner is not provisioned. Do not conflate Owner with Manager or built-in
  Administrator.

### Code/deployment gaps and separately gated work

- Doctor candidate `4e791042` is not installed. Do not treat it as deployed or
  reuse its behavior as installed evidence.
- The private Cashier receipt route is a separate unverified deliverable; it is
  not final-route acceptance.
- Unsupported Manager reports remain unsupported/open. A bounded report pass
  does not imply that remaining reports exist or work.
- The REC mapping is not authority to provision an REC user through a generic
  path. No bypass of existing site/write gates.

### Workflow evidence still open

- PHA Batch was empty; Stock Ledger had positive rows. These are read-only
  observations, not batch workflow, stock mutation, procurement, or write
  acceptance.
- DOC encounter/charge handoff remains blocked by the missing genuine native
  check-in witness: zero matching `Clinic Visit Checkin Witness` rows were
  found for the checked appointment, and `production_linked.read_context`
  returned `LinkedEncounterError` / HTTP 417. No witness was fabricated.
  Isolated charge/read evidence does not close clinical handoff.
- Owner workflows/provisioning, unsupported reports, full ordinary-role
  workflows, clinical handoff, and Cashier receipt acceptance remain open.
  No six-role sign-off is established.

## Boundary

This inventory records historical evidence and gaps; it does not authorize site
access, role/permission changes, deployment, writes, or evidence collection.
Keep optional fictional data generation separate and fresh. Do not copy records,
users, sessions, queues, secrets, or permission rows from the reference site.
The next template stages must retain closed-world configuration validation,
fresh identities/secrets, exact build matching, and independent native
readback. Stop on drift or an unresolved selector.

## Sources

- [`deploy/local-sit/README.md`](../local-sit/README.md) — pinned stack,
  installed versions, synthetic-only boundary, and what verification means.
- [`deploy/local-sit/provision.py`](../local-sit/provision.py) — explicit
  synthetic site configuration and role map; SIT-only, not production
  authority.
- [`docs/assessments/2026-11-25-seven-role-native-uat-matrix.md`](../../docs/assessments/2026-11-25-seven-role-native-uat-matrix.md)
  — dated evidence classes, provenance, bounded results, and open workflows.
- [`docs/superpowers/specs/2026-11-29-clinic-site-template-design.md`](../../docs/superpowers/specs/2026-11-29-clinic-site-template-design.md)
  — intended boundaries and stage gates.
### Company payment accounts

Open **Management → Cash/card accounts** or **Clinic Admin → Settings**.
Choose an existing company ledger or create a child under an enabled Cash
or Bank group in the company currency. Review the company, method and account
before confirming. Creating an account and setting its default on the
Mode of Payment are one native transaction. Reload after a stale or uncertain
result; do not repeat the write without checking the current mapping.

Workspace access does not grant accounting permissions. The operator needs
native Company Read and Account Read, Mode of Payment Read for inspection,
Mode of Payment Write to change the mapping, and Account Create only for
new accounts. Field and company restrictions still apply. The UAT-only
`Clinic Payment Settings Maintainer` supplement adds Account Read/Create and
Mode of Payment Read/Write at level 0, not Company access or a workspace.
These are DocType permissions, not limited to the two modes shown in the UI.
No Production grant or assignment is implied. Do not grant Accounts Manager
or ledger access just to configure payment defaults.

### Clinic Admin: accounting setup (optional)

The `ACCOUNTING_SETUP` supplement is a distinct role, not a seventh
workspace or a replacement for Pharmacy Purchasing. Its level-zero grants
are Company Read, Account and Bank Read/Create, Mode of Payment Read/Write,
and Bank Account Read/Create/Write. It grants no posting, cancellation,
journal, or ledger permissions. These are native DocType grants, not row
filters: check company restrictions and other effective grants separately.
Never attach this supplement to all Clinic Admin users on installation.

Keep `Clinic Pharmacy Purchasing` for Pharmacy staff who purchase and pay
suppliers. Check their effective Purchase Receipt access separately. The
legacy `Clinic Pharmacy Batch PO Reader` is **not read-only**: in addition
to Batch Read it grants Read/Create/Write/Submit on Purchase Order, Purchase
Invoice and Payment Entry. Preserve existing assignments; for Batch Read
alone choose `Clinic Pharmacy Batch Reader`. A Payment Entry grant by itself
does not limit transactions to supplier payments.

### Clinic Admin: permanent clinical master permissions

Use the site-local Frappe Role `Clinic Clinical Master Maintainer` for the two
clinical-master forms. Use the same permission definition in UAT and in an
approved production rollout, including the UAT role classification
`is_custom=0`. A differing role definition is refused, not silently migrated.
Do not extend the shared `Item Manager` role or
use a per-user document permission as a substitute.

| Native DocType | Supplemental permissions (level 0) |
| --- | --- |
| Healthcare Practitioner | Read, Write |
| Lab Test Template | Read, Create |
| Item Price | Read, Create |
| Medical Department | Read |
| Price List | Read |

These permissions supplement an existing Clinic Admin's access: verify Item
Read/Create, Item Group Read, and UOM Read separately. This role neither grants
the `ADM` workspace nor changes Owner access. Practitioner Write is native
document-level authority, not a restriction to two fields on other native
surfaces. Assign the role only to designated maintainers; keep the role
definition when an assignee changes. Do not add Delete, Submit, Export,
System Manager, or finance-posting authority. Test the same account after a
fresh sign-in, and retain a separate ordinary denial control.

### Staff creation and editing on an enrolled site

Check the **workspace map** and the **assignable roles** separately. An
existing receptionist being able to sign in proves only the former. For a
site that uses `Healthcare Administrator` for Reception, review its actual
native permissions before selecting it: this is a broad healthcare role,
not a Reception-only permission set. Do not change existing memberships.

For that mapping, retain all existing entries and check these individual
settings in the private site configuration:

| Setting | Expected value |
| --- | --- |
| `clinic_ui_production_role_map.REC` | Includes `Healthcare Administrator` exactly once, in no other workspace |
| `clinic_ui_owner_assignable_roles.REC` | Includes that same exact name when explicitly authorized for delegation |
| `clinic_ui_owner_assignable_roles.CAS` | `["Clinic Cashier"]` for the dedicated Cashier form |
| `clinic_ui_owner_staff_create_enabled` | JSON `true` |
| `clinic_ui_owner_staff_create_site` | Exact site name |
| `clinic_ui_owner_staff_create_hooks_reviewed_site` | Exact site name after installed User hook review |
| `clinic_ui_owner_role_edit_enabled` | JSON `true` |
| `clinic_ui_owner_role_edit_site` | Exact site name |

These are keys inside the two existing maps, not dotted keys to write
literally. Do not copy the workspace map into the assignment catalog.
Do not include `System Manager`. The reviewed supplemental catalog below
is not a prerequisite for the generic form.

Before accepting a release, sign in through Clinic UI as an authorized
staff member. Verify Reception appears independently of Cashier, check
the exact native role at review, submit once, and check the committed
User and role membership. Verify first sign-in with the site's actual
password setup path. On a disposable test account with another retained
Desk role, add then remove Reception and check that other memberships
survive. Confirm an unauthorized account cannot manage staff. A successful
directory read alone is insufficient. If a result is uncertain, reconcile
before any further write.

### Owner assignment-only role catalog

Owner role assignment is a closed, site-reviewed add-only catalog; it is not
the staff-creation role list and must never be derived by enumerating installed
Roles. Each catalog entry uses a stable clinic key and resolves to the complete
native bundle below only after checking every native Role exists, is enabled,
and the site-specific permission definition is the reviewed one. Resolution
uses the pinned Frappe `get_all_perms(role)` path across all DocTypes, which
applies the installed Custom DocPerm-over-DocPerm selection; it compares every
effective native right (including cancel/amend, print/email, report/import,
export/share and user-permission flags), permission level and owner scope.
`owner_assignment_catalog` is the full inventory, not a site setting.
The default release still contains only `CLINICAL_MASTER_MAINTAINER` and
`REC_PATIENT_READER`. A site can opt in to a third entry, `REC_PATIENT_CREATOR`,
after verifying all three installed definitions. The five-key release adds
`PHA_PURCHASING` and `PHA_BATCH_CREATOR` together to that catalog. The six-key
release adds `PHA_BATCH_READER`. The seven-key release adds
`PHA_PAYMENT_METHOD_SELECTOR` as a separate choice. Provision its native
role with `provision_pharmacy_payment_selector.py` before switching the
catalog. Selecting a payment method does not grant access to edit methods
or authorize a funding account. The eight-key release adds the separate
`PHA_ACCOUNT_READER` choice. Load the same provisioner and call
`reconcile(frappe, account_reader=True)` to report Account Reader status, or
pass `apply=True` to provision its native role and grant. The caller commits
or rolls back. Omitting `account_reader` still targets only Payment Method
Selector when `customer_selector` is also omitted. Account Reader grants native Account Read, not Account Share,
write rights, or per-document shares. Only the exact Stock Manager base uniquely
mapped to PHA, with optional reviewed Pharmacy supplements, gets Pharmacy
choices. Select each addition explicitly; do not attach a Role Profile.

The optional nine-key release adds `CAS_CUSTOMER_SELECTOR` for the dedicated
`Clinic Cashier` base. Run `reconcile(frappe, customer_selector=True)` to
inspect the role, or add `apply=True` to provision it separately from Account
Reader. Provisioning does not assign it. Customer Select can expose customer
names in native link searches beyond the current visit, subject to existing
native permissions. It grants neither Customer Read nor invoice or payment
posting rights. Do not add this supplement to workspace mappings.

The ten-key release adds `CAS_ITEM_READER` as an independent choice. Use
`reconcile(frappe, item_reader=True)` to inspect it and add `apply=True` to
provision only that role. Item Read applies to the native catalogue, not just
items in a handoff. It can expose cost fields allowed by native permissions.
It does not grant Item Price Read, stock writes, or billing permissions.
The eleven-key release adds `CAS_ACCOUNT_SELECTOR` for native receivable
account selection. Use `reconcile(frappe, account_selector=True)` to inspect
it or add `apply=True` to provision it. This preserves the existing Pharmacy
Account Reader grant without assigning it to Cashiers. Account Select does
not confer Account Read, ledger access or posting rights. Each Cashier
supplement is selected independently.

The optional thirteen-key release adds two separate posting roles. Inspect
each with `reconcile(frappe, invoice_poster=True)` or
`reconcile(frappe, payment_poster=True)`. Add `apply=True` to provision the
selected role, not its membership. Preserve all existing permission rows
including Pharmacy Purchasing. In the Owner editor, select only the roles
intended for the target user and verify the additions before confirming.
These are native DocType permissions: they do not restrict invoices to a
particular appointment or Payment Entries to Customer Receive. They do not
grant cancel, amend, delete, export, share, or ledger access.

The optional 23-key medication catalog release retains the thirteen keys
above. It adds ten independent level-zero roles without Desk access. Use
`reconcile(frappe, medication_catalog_key="PHA_ITEM_CREATOR")` to inspect
one key, and `apply=True` only to provision its role and permission. Verify
the existing effective permissions before and after each overlay. Provisioning
does not assign a user. Select only the required additions in the Owner editor.
The two optional Doctor Reader roles remain for compatibility. Do not assign
them per user to satisfy the required Physician catalog reads above.
These native grants are not limited to synthetic items. They do not authorize
Pharmacy to read encounters or fulfill prescriptions.

**Optional Pharmacy Dispensing Link (24-key release)**

Keep PHA mapped to its reviewed native `Stock Manager` base in
`clinic_ui_production_role_map`. Never put `Clinic Pharmacy Dispensing Link`
in any workspace mapping or Role Profile. This helper does not change site
settings, schema, or users. After separate approval, use all 23 previous
definitions plus the exact `PHA_DISPENSING_LINK` entry from
`manifest.json` in both the site catalog JSON and matching release marker.
Do not auto-enable or assign it. Select only named Pharmacy staff through
the reviewed Owner editor; no Cashier choice or Medication Request grant.

Use a dedicated `bench --site "$REVIEWED_SITE" console` on pinned
Frappe 16.54.0 / ERPNext 16.52.1 after approval. Do not run migrations or edit
permissions or fields concurrently. Load the helper from the reviewed
checkout, then run status only:

```python
from runpy import run_path
import frappe
import frappe.permissions

reconcile_dispensing_link = run_path(
    "/absolute/path/to/reviewed/checkout/deploy/clinic-site-template/provision_pharmacy_payment_selector.py"
)["reconcile_dispensing_link"]
reconcile_dispensing_link(frappe)
```

If status is `pending`, run `reconcile_dispensing_link(frappe, apply=True)`
in a fresh dedicated transaction. Commit explicitly with `frappe.db.commit()`
only after `ready`; on failure, roll back and investigate, never repair
partial or conflicting rows automatically. Recheck `ready` in a fresh
console after commit. The helper requires the six native level-zero roles,
the Stock Manager level-one row, and exactly one level-two field across
Delivery Note and its child tables:
`Delivery Note Item.custom_medication_request` (Link to `Medication Request`).
It copies standard rows through permission-checked inserts only when first
creating the Custom DocPerm overlay and adds only owner-scoped level-zero
Read and non-owner-scoped level-two
Read/Write. With existing Stock Manager rights, this grants access to the
prescription link across accessible Delivery Notes, not just one visit.

**Optional Doctor Own Medication Submitter (25-key release)**

After separate approval, add exact `DOC_OWN_MEDICATION_SUBMITTER` definition
from `manifest.json` to both complete 24-key site catalog JSON and its
matching release marker. Leave historical releases and DOC's `Physician`
workspace mapping unchanged. Never place this supplement in a workspace
mapping or Role Profile. Provisioning changes neither settings nor users.
Use reviewed Owner editor to select only approved Physicians.

In a dedicated `bench --site "$REVIEWED_SITE" console` on the pinned versions,
with no concurrent permission edits, run:

```python
from runpy import run_path
import frappe
import frappe.permissions

reconcile_own_medication_submitter = run_path(
    "/absolute/path/to/reviewed/checkout/deploy/clinic-site-template/provision_pharmacy_payment_selector.py"
)["reconcile_own_medication_submitter"]
reconcile_own_medication_submitter(frappe)
```

If `pending`, run `reconcile_own_medication_submitter(frappe, apply=True)` in
a fresh dedicated transaction. Commit explicitly only after `ready`; on
failure, roll back and investigate. Recheck `ready` in a fresh console.
The helper preserves all four native Medication Request permission rows
and adds only owner-scoped level-zero Read/Write/Submit. Read/Write already
exist for Physician; Submit requires Write. Selected Physicians can submit
their own Medication Requests and update permitted fields after submission.
This applies beyond this workflow. It grants no Cancel or Amend.

**Optional Pharmacy Pick List Link (26-key release)**

Back up the site and verify the current Pick List and child permissions
before changing the schema. Add only `Pick List Item.custom_medication_request`
as an optional Link to `Medication Request` at level 2, with `no_copy`,
`print_hide` and `report_hide` enabled. No default, automatic fetch or
backfill. Verify the `locations` table and that no other Pick List or child
field uses level 2. Do not change the Delivery Note link.

Use the dedicated console procedure above with `reconcile_pick_list_link`
from `provision_pharmacy_payment_selector.py`. Run the default dry run first.
For `pending`, run `reconcile_pick_list_link(frappe, apply=True)` in a fresh
transaction. Before committing on `ready`, verify four retained level-zero
permission rows and exactly two grants to `Clinic Pharmacy Pick List Link`:
owner-only Read at level 0, and Read/Write at level 2. Verify Desk access
is off and no users were enrolled. Roll back on mismatch. Confirm `ready`
again in a fresh session.

Extend the complete 25-key catalog and matching marker with the exact
`PHA_PICK_LIST_LINK` entry from `manifest.json`. Do not use it as a
workspace role. Assign separately through Owner review only to approved
Pharmacy staff with Stock Manager. They can read and edit this link on
all Pick Lists their existing rights allow, not just a particular visit.
This adds no Patient, Medication Request or invoice access. Verify field
visibility for eligible and unrelated users before enabling preparation.
Picking is not handover: only the Delivery Note should issue stock.

**Optional Cashier receipt printing (27-key release)**

Keep the existing `Clinic Cashier Payment Poster` grants unchanged. After
backup, run `reconcile_own_payment_printer(frappe)` from
`provision_pharmacy_payment_selector.py` in a dedicated setup transaction.
For `pending`, repeat with `apply=True`. Before committing `ready`, compare
the complete Payment Entry permission set against the baseline: the only
addition must be one level-zero `if_owner=1` Read and Print row for
`Clinic Cashier Own Payment Printer` (Desk off, no assignments). Roll back
on mismatch and recheck in a fresh session after commit. Native validation
requires a basic right alongside Print. The existing poster already has Read.

Extend the 26-key catalog and matching marker with `CAS_OWN_PAYMENT_PRINTER`.
Do not add it to workspace mappings or grant it by default. Use Owner review
for a selected Cashier who already has Payment Poster. Verify that the
Cashier can print their own submitted patient receipt but cannot use this
grant to print another user's entry. Verify GL and Payment Ledger rights
are unchanged. No other Payment Entry rights are added.

Ownership is not a filter on payment type or status. Native permissions
are additive: other roles or shares may independently allow printing.
The Clinic receipt endpoint checks native non-share Read and Print and
validates the submitted Customer Receive; this is not a restriction on
other native interfaces. Do not certify the workflow from role rows alone.

**Optional Clinic Accounting Setup (28-key release)**

Add only `ACCOUNTING_SETUP` to the complete 27-key catalog when preparing a
new reviewed site setting and corresponding marker. The 27-key configuration
remains valid without this option. A role definition in the deployment
inventory is not a staff assignment. Never use the accounting supplement
as a workspace mapping, or automatically add the other 27 roles to a user.

The site setting and private
read-only release marker must contain the same complete definitions, never
just role names. Unknown rights, inaccessible metadata or grant drift in
any required role make the release unavailable.

Before switching catalogs, reconcile outstanding reviews and unresolved
writes. This rollout is authorized only on the existing 18093 UAT site;
the template does not authorize activation elsewhere. Verify the supplemental
roles are absent from workspace mappings.
Keep the previous marker and matching settings together for rollback.
Verify native hooks, source pins and enrollment before issuing a new marker.
The marker is not a grant. Open the reviewed editor for the intended existing
Reception account and explicitly select each addition. An account with only
`Healthcare Administrator` uniquely mapped to REC and optional Patient
supplements must not be offered Clinical Master Maintainer. Creator does not
grant Read. Confirm exact saved memberships and recheck in a fresh session.
Assignment preserves existing memberships and does not edit Role Profiles or
DocPerms. The catalog does not authorize any site write by itself.

| Stable key | Reviewed native bundle | Status / boundary |
| --- | --- | --- |
| `REC` | — | Unavailable: `Healthcare Administrator` is an administrator-equivalent native grant. |
| `DOC` | — | Unavailable: `Physician` is observed in UAT, but its exact effective role boundary is not reviewed here. |
| `NUR` | — | Unavailable: no reviewed native mapping; do not guess `Nurse`. |
| `PHA` | — | Unavailable: observed PHA bundle lacks a reviewed exact assignment-effect boundary. |
| `CAS` | — | Unavailable: observed mapping does not establish an exact safe assignment boundary. |
| `MGR` | — | Unavailable as a grant: `Purchase User` identifies the ordinary Manager workspace, not Owner authority; exact effects are not reviewed here. |
| `ADM` | — | Unavailable as a grant: `Item Manager` mapping is not an exact permission-effect review. Ordinary ADM accounts remain eligible targets. |
| `PHA_BATCH_READER` | `Clinic Pharmacy Batch Reader` | Enabled, no Desk access, unconditional Batch Read only at level 0. |
| `PHA_PAYMENT_METHOD_SELECTOR` | `Clinic Pharmacy Payment Method Selector` | Optional, Desk off, unconditional Mode of Payment Select only at level 0. |
| `PHA_ACCOUNT_READER` | `Clinic Pharmacy Account Reader` | Optional, Desk off, unconditional Account Read only at level 0. |
| `CAS_CUSTOMER_SELECTOR` | `Clinic Cashier Customer Selector` | Optional, Desk off, unconditional Customer Select only at level 0. |
| `CAS_ITEM_READER` | `Clinic Cashier Item Reader` | Optional, Desk off, unconditional Item Read only at level 0. |
| `CAS_ACCOUNT_SELECTOR` | `Clinic Cashier Account Selector` | Optional, Desk off, unconditional Account Select only at level 0. |
| `CAS_INVOICE_POSTER` | `Clinic Cashier Invoice Poster` | Optional, Desk off, Sales Invoice Read/Create/Write/Submit only at level 0. |
| `CAS_PAYMENT_POSTER` | `Clinic Cashier Payment Poster` | Optional, Desk off, Payment Entry Read/Create/Write/Submit only at level 0. |
| `CAS_OWN_PAYMENT_PRINTER` | `Clinic Cashier Own Payment Printer` | Optional, Desk off, owner-only Payment Entry Read/Print at level 0. |
| `ACCOUNTING_SETUP` | `Clinic Accounting Setup` | Optional, Desk off, company and bank setup only; no Payment Entry rights. |
| `PHA_ITEM_CREATOR` | `Clinic Pharmacy Item Creator` | Item Create |
| `PHA_ITEM_PRICE_CREATOR` | `Clinic Pharmacy Item Price Creator` | Item Price Create |
| `PHA_PRICE_LIST_READER` | `Clinic Pharmacy Price List Reader` | Price List Read |
| `PHA_MEDICATION_READER` | `Clinic Pharmacy Medication Reader` | Medication Read |
| `PHA_MEDICATION_CREATOR` | `Clinic Pharmacy Medication Creator` | Medication Create |
| `PHA_MEDICATION_WRITER` | `Clinic Pharmacy Medication Writer` | Medication Write |
| `PHA_MEDICATION_CLASS_READER` | `Clinic Pharmacy Medication Class Reader` | Medication Class Read |
| `PHA_DOSAGE_FORM_READER` | `Clinic Pharmacy Dosage Form Reader` | Dosage Form Read |
| `DOC_MEDICATION_READER` | `Clinic Doctor Medication Reader` | Medication Read |
| `DOC_ITEM_READER` | `Clinic Doctor Item Reader` | Item Read |
| `PHA_BATCH_CREATOR` | `Clinic Pharmacy Batch Creator` | Site-specific only when enabled, desk access is off, and its complete grant is exactly Batch Create at level 0. |
| `PHA_PURCHASING` | `Clinic Pharmacy Purchasing` | Site-specific only when enabled, desk access is off, and its complete grant is exactly Read/Create/Write/Submit on Purchase Order, Purchase Invoice, and Payment Entry at level 0. |
| `CLINICAL_MASTER_MAINTAINER` | `Clinic Clinical Master Maintainer` | Site-specific only when the native definition matches the exact supplemental matrix above; no workspace. |
| `REC_PATIENT_READER` | `Clinic Reception Patient Reader` | Site-specific only when enabled, desk access is off, and its complete grant is Patient Read only. |
| `REC_PATIENT_CREATOR` | `Clinic Reception Patient Creator` | Opt-in Reception supplement only. Enabled, Desk off, unconditional level-zero Patient Create only. |

Never include `Owner`, `System Manager`, `Administrator`, or any native role
that directly or indirectly grants site administration. If any member of a
bundle is protected, unreviewed, missing, or otherwise fails validation, hide
the entire key. Owner actor authorization is checked independently on every
request; a Manager sharing the Owner workspace is not an Owner.

### Offline Owner identity wiring

The task-1 catalog is not enabled by default on any site. The offline manifest
requires the four settings below to be absent before any future explicit
configuration: assignment enablement, the exact current site name, the named
Owner User ID, and the exact reviewed catalog JSON. A future operator must
supply the site identity and named Owner explicitly; no role marker (including
`Clinic Owner Practitioner Editor`) substitutes for that identity. Runtime
eligibility requires that exact site-bound User ID, enabled System User status,
fresh native `System Manager` and MGR-role membership, and native User/Has Role
read access. A Manager/editor-role account not named in the site-bound setting
is refused. The manifest validator is offline-only and performs no settings
write or account change.
