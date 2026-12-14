# Clinic Reception Primary Job Role

**Status:** Approved bounded design; native grant definition remains blocked on review.

## Decision

Add a non-admin native **Clinic Reception** job role as an additional eligible native role for the existing `REC` workspace. The role is an Owner-assigned grant with a named, stable catalog key. After assignment, the recipient must obtain a fresh server session and enter the existing Reception workspace; do not add a workspace, clinic role code, or workspace choice.

Its only intended operations are patient registration, appointment booking, and appointment check-in. Grant only the native rights that those three operations demonstrably require. Do not inherit or infer permissions from `REC`, `Healthcare Administrator`, Reader, installed-role enumeration, or UI visibility. The role must not delegate, assign roles, or grant Owner/staff-management authority.

## Compatibility and safety boundaries

- Preserve the existing REC native-role binding and account behavior. On enrolled sites only, propose adding the new native role alongside the existing REC binding in the existing `REC` role-map entry; never replace or broaden the legacy binding. Verify the live production resolver accepts that additional mapping and rejects mapping drift or ambiguity.
- Do not assign the new role to a recipient who also carries the legacy REC native role (`Healthcare Administrator`); that membership already grants unrelated elevated native effects. Do not remove or rewrite that role on existing accounts.
- `REC_PATIENT_READER` remains a supplemental Patient-Read-only grant and is not a workspace or a substitute for this primary job role.
- The current role resolver uses `_matching_codes` in `frappe-apps/clinic_ui/clinic_ui/core/policy.py`: a code matches when **any** mapped native role is present; multiple matching codes are ambiguous and refused. Do not treat a mapping list as an all-of bundle. Adding the new native role to the `REC` mapping means its membership matches the existing REC workspace; no second code is introduced.
- Existing REC gates may authorize broader behavior than the new primary role permits. Add role-specific server authorization/capabilities based on freshly verified native roles; do not grant the legacy role's extra effects to the new role. If a gate cannot safely distinguish the restricted native role while preserving current REC behavior, stop rather than widening authority.
- No patient records, historical write replay, or production-site changes. UAT must use fresh, uniquely named synthetic identities and nonduplicating synthetic operations.

## Native grant gate — unresolved

The exact native `DocPerm`/`Custom DocPerm` and any non-DocType rights needed for registration, booking, and check-in have not been approved. Native permissions are broader than Clinic UI capabilities (including framework-derived rights and linked DocTypes); do not guess a right matrix or provisioner. Before implementation can enable the role, inspect the actual registration, booking, and check-in server gates and effective permissions on the pinned Frappe/ERPNext version. Define and independently review the complete effective grant, including all rights, levels, owner scope, desk access, and indirect/automatic privileges. Any excess or unknown right blocks provisioning and hides the Owner catalog entry.

## Acceptance

1. A non-admin recipient with the new native role enters the existing REC workspace after a fresh session and can complete only registration, booking, and check-in using synthetic test data.
2. A legacy REC account retains its existing REC binding and behavior; a Reader-only user and an ordinary non-recipient gain no primary-role authority.
3. The live production resolver accepts the enrolled site's additional REC native role, fails closed on drift and cross-code ambiguity, and never relies on list all-of semantics.
4. Role-specific gates deny every existing REC operation outside registration, booking, and check-in to the new role; legacy REC authority is not copied to it.
5. Attempts to delegate, edit staff/roles, grant Owner access, or use any other write surface are denied server-side; UI omission alone is insufficient.
6. Provisioning and Owner assignment preserve existing memberships, refuse drift/ambiguous grants, and never modify production implicitly. UAT never replays or rewrites prior writes.
