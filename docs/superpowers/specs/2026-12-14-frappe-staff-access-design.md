# Frappe-authorized staff access: first permission change

Decision: use the signed-in user's effective Frappe permissions for each
staff action. This supersedes the earlier Owner-only proposal. Clinic
workspaces organize navigation; they neither grant nor veto native authority.

## Approaches

An Owner-only rule and a separate delegation list both duplicate Frappe
administration. Prefer one shared staff surface and server policy, reachable
from any authorized workspace. Retire the duplicate generic Admin creation
path only once the shared route supports authorized staff. Keep master data
forms and the workspace selector.

## First change

- Derive independent capabilities for directory read, user creation, profile
  edits, role changes, activation and reset. Check the current session,
  action, target document and fields server-side at request time. Use native
  operations as the caller. No Owner identity, Manager workspace, named
  System Manager role or specific email is required or sufficient by itself.
  Unknown authority denies the affected action. Do not require list access
  just to show an independently authorized create action.
- Check role grants separately, including roles supplied during creation.
  Do not allow a create-only user to grant arbitrary roles. Check practitioner
  and schedule operations independently of account creation.
- Keep CSRF, company and document scope, actor attribution and current
  role checks. Do not grant or revoke any existing Frappe roles as part of
  this change. Reject self-escalation and changes to protected accounts.
- Align navigation, route, session capabilities and RPCs. Inventory legacy
  consumers and close alternate paths that do not enforce the same checks.
  Do not modify Frappe Desk permissions.
- Test Manager and Clinic Admin with and without native authority, a permitted
  custom role, Owner without permission, read-only and create-only cases,
  denied role grants, stale tabs after revocation and direct calls. Verify
  against the installed version before rollout. Replace Owner-only checks
  without disabling unrelated deployment, transaction or audit safeguards.

## Subsequent work

Extend the same Thai/English directory with identity edits, role removal,
disable/re-enable and secure reset links. Preserve history instead of hard
deletion. Confirm changes against fresh server state and distinguish denial,
conflict and unknown outcomes. Never automatically replay uncertain writes.
Use Impeccable for workflow and UI decisions. Verify real staff operations on
the existing 18093 UAT only; no Production change or automatic privilege grant.
