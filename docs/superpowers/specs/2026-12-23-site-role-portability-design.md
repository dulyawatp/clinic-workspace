# Site role portability and Clinic Accounting Setup

Every new and upgraded clinic site must get the approved clinic role definitions and effective permissions. This is distinct from workspace eligibility, owner-assignable supplements and assignment to actual staff. A role's presence is not sufficient for release acceptance.

## Inventory and authority

Read-only inventory on 2026-12-23: 36 Clinic-prefixed roles on the reference UAT. The 27 owner catalog entries match the installed catalog, desk access and effective permission rows checked. Only 25 of those 27 have `is_custom=1`. Neither the prefix nor the custom flag alone defines deployment scope.

| Outside the 27-entry catalog | Observed source or capability | Treatment |
| --- | --- | --- |
| Clinic Finance Reader / Clinic Finance Publisher | App DocPerm on Clinic Financial Summary | Verify after app migration; not an automatic assignment |
| Clinic UI Handoff Internal | Internal app role | Verify app definition; never offer in staff editor |
| Clinic Cashier | Company and Sales Invoice read | Preserve approved CAS workspace mapping separately |
| Clinic Doctor Lab Template Reader | Lab Test Template read | Verify supplemental grant |
| Clinic Owner Practitioner Creator / Clinic Owner Practitioner Editor | Healthcare Practitioner create / read and write | Preserve separate owner provisioning and workspace policy |
| Clinic Payment Settings Maintainer | Account read/create, Mode of Payment read/write | Legacy UAT-only per site-template README; explicit rollout decision needed |
| Clinic Pharmacy Batch PO Reader | Batch read plus read/create/write/submit on Purchase Order, Purchase Invoice and Payment Entry | Legacy: never derive grants from the name; explicit rollout decision needed |

UAT is evidence, not the policy source. Avoid cloning site settings or importing all roles indiscriminately. A reviewed deployment inventory should reference existing definitions rather than copying them into an independently maintained permissions table. Check native-role overlays too, including Physician read on Item, Medication and UOM and owner-only File read/share.

## New supplement

Proposed `ACCOUNTING_SETUP` → `Clinic Accounting Setup`, no Desk access, no workspace, level 0. Company read, Account read/create, Mode of Payment read/write, Bank read/create and Bank Account read/create/write. Do not grant delete, submit, cancel, amend, journal or ledger rights. No implied System Manager, Accounts User or Accounts Manager. Validate installed native controller requirements before any grant. Do not expand rights to make a failed test pass.

These native grants can cover other records of the same DocType beyond the setup screen. Verify Company/User Permission scope on the target site. No automatic grants to staff. Keep any existing staff assignments untouched. Cashier destination visibility and Manager totals are separate from this supplement.

## Deployment and verification

Use a versioned deployment step with read-only plan, explicit application and post-migration readback. Site-template validation alone cannot install metadata. Preserve unrelated native grants when introducing the first Custom DocPerm overlay. Verify enabled role, role classification, Desk access, DocType, permlevel, if_owner, all rights, field restrictions, app-defined permissions and workspace mapping separately. Detect excess rights as well as missing ones. Report mismatch; never silently delete or broaden an existing grant. Repeat application must be a no-op on a compliant site.

Do not copy site identifiers, secrets, staff memberships, DocShare, bank records, Company links or business data. Validate local dependencies and owner-assignment catalog pins on each site. No Production change or new site is authorized by this design.
