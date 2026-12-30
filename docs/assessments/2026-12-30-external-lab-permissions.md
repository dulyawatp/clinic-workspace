# External lab tracking: permission and provider decision

**Offline qualification only.** The proposed `Clinic External Lab Request`
does not exist on the inspected UAT. No document was imported, no new
roles were created or assigned, and no Workflow was saved. This assessment
does not establish installation, migration, record isolation or clinical
acceptance. See the [design](../superpowers/specs/2026-12-30-external-lab-tracking-design.md)
and [Workflow findings](2026-12-30-external-lab-workflow-qualification.md).

## What the installed framework would do

Read-only inspection on Frappe 16.54.0, ERPNext 16.52.1 and Marley Health
16.6.1, private UAT release `b1e9d87`:

- Installation calls `sync_for(..., reset_permissions=True)` after
  `before_install` and before fixtures (`installer.py:337–381`).
  Migration calls `sync_all()` after `before_migrate` and before fixtures
  (`migrate.py:131–179`); `model/sync.py:62–72` defaults permission reset
  to false. This flag alone is not a guarantee of preserving overrides.
  In this version `modules/import_file.py:38,267–285` does not list
  DocPerm in its ignored child tables. Custom DocPerm can replace effective
  permissions (`model/meta.py:637–647`). Compare both shipped and effective
  permissions on an upgrade; do not reset site overrides.
- The importer calls `doc.insert()` (`modules/import_file.py:213–250`).
  The installed `DocType.before_insert` can populate an empty permission
  table with extensive System Manager access. Ordinary permission validation
  rejects a row without a basic right (`doctype.py:186–201,1887–1888`).
  The importer sets `ignore_validate`, so do not depend on that rejection
  during sync. Neither is a safe way to stage an inaccessible clinical record.
- Some DocPerm checkbox metadata defaults are enabled, but
  `Document._set_defaults` returns early during import. The normal
  checkbox conversion in `BaseDocument.get_valid_dict` uses 0/1. Do not
  infer actual grants from field defaults. Specify rights explicitly.
- `DocType.on_update` calls `make_module_and_roles` (`doctype.py:563,
  1994–2033`). A missing Role referenced by DocPerm can be created with
  `desk_access=1`. This is not staff assignment, but it differs from
  the proposed role configuration. The existing clinic role provisioner
  runs **after** migration (`deploy/clinic-site-template/provision_clinic_roles.py:1`).
  Neither fixtures nor a post-migration check alone establish that role
  metadata was safe during synchronization.

## Proposed mapping, not a grant

Use two optional roles only on the new DocType. Neither role nor any
assignment to it existed on UAT. Do not extend Physician, Healthcare
Administrator or System Manager for this purpose.

| Proposed Role | Basic DocPerm ceiling | Intended action, subject to Workflow |
| --- | --- | --- |
| `Clinic External Lab Doctor` | read, write, create | Order against an eligible lab request and review its result |
| `Clinic External Lab Reception` | read, write | Dispatch and receive the report, not clinical review |

No delete, export, import, print, share, email, report, submit, cancel,
amend or impersonation right. These are proposed document rights, **not**
field restrictions or proof that Reception cannot change a clinical
interpretation. A Reviewed or Cancelled tracking state must not submit
or cancel the underlying Service Request. State permissions, corrections,
private files and transition audit still need qualification.

Proposed provisioning: create the two native roles with Desk access off
before the first schema sync on both install and upgrade, verify metadata
and assignments, then recheck after sync. Do not silently modify an
existing role. Keep provisioning separate from any later staff assignment.
No new site hook is included in this assessment.

## Record boundary

An offline candidate used native random naming (`hash`), change tracking,
a required Service Request Link and a Workflow State Link. This is a
metadata test, not the full application schema. All 20 offline checks
passed, including rejection of implicit or excessive grants, omitted
permission flags and boolean substitutes for integer flags in the draft.
The temporary candidate is outside the synchronized app tree.
A Service Request Link
does not guarantee a lab order or transfer every restriction on that order.

The tested Doctor's User Permission is on Healthcare Practitioner and
applies across DocTypes. The tested Reception account had no User
Permission rows. They could list one and four lab requests respectively.
Frappe checks direct Link fields against User Permissions and may skip
empty links when strict permissions are off (`permissions.py:426–445`).
The two-link draft therefore cannot be treated as safely scoped.

Before exposure, qualify a required read-only Healthcare Practitioner
Link fetched from `service_request.practitioner` by native metadata,
including denial of missing or substituted references. A fetched Link
alone is not evidence of authorization. Verify clinical fields and
attachments independently; test assigned and other doctors, Reception,
combined roles, revoked users, non-lab orders and cancelled orders.
If native controls cannot enforce the intended scope, stop for a separate
decision. Do not compensate with a client-only filter.

## Provider representation

The tested Doctor, Reception and Clinic Admin accounts had neither
read nor select access to Supplier or Supplier Group. No dedicated
external lab provider master was identified. A Healthcare Service Unit
is not evidence of an outside provider. Do not broaden purchasing access.

Propose a **site-configured Select** for the sending destination on the
new document, with a separate optional provider reference. Use the
clinic's approved names, not hardcoded examples or free-text aliases.
An authorized setup operator would configure the choices per site.
Native Select validates membership; removing an old value can break
later saves. Preserve historical choices and qualify retirement and
configuration access before using it. This does not yet provide Clinic
Admin self-service or a provider directory.

## Gate

Approve the role definitions, pre-sync provisioning approach and provider
representation before packaging. No automatic grants, patient data
migration or direct UAT schema edits. The next gate is actual permission
and workflow evidence, not a successful JSON parse.
