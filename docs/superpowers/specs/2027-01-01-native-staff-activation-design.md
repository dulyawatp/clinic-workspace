# Native staff account status

Addendum to the staff access design. Clinic Admin can disable or re-enable
an eligible staff User without deleting history, changing roles or taking
ownership of that person's receipts.

## Approaches

The approved approach uses native User.save and accepts that logout may
commit before the account update. A failed save may therefore mean
“logged out but still enabled”. Do not describe this as atomic. Neither
pre-logout nor direct database updates are substitutes: the former still
has a race, the latter bypasses native validation and audit.

## Interaction and checks

Review the exact account and desired state with current native authority.
Explain the logout risk and native notification preference changes before
confirmation. Send one explicit transition against the reviewed revision.
Recheck freshness after any logout and before persistence. Reject stale or
unauthorized changes. Preserve native permission checks and document hooks.
Read the account independently after the request. Show the observed state
separately from an uncertain operation result. If verification fails, offer
read-only status checking, never an automatic repeat or inverse operation.

Use only the approved private UAT, verified backups and synthetic accounts.
Check actual sessions, account state, audit, roles, and prior receipts and
ledger balances. Confirm another authorized cashier can work with the
original receipt while its collector is disabled. No production change,
new privilege, custom lock or core modification.

## Native lifecycle boundary

Use native lifecycle boundaries, not Python stack inspection, caller
identity or an empty callback queue, to distinguish the logout interval
from protected persistence. Normal Activity Log cache and realtime work
must still run. Verify authority and the original revision on current
records immediately after native validation, before the User write.
Bind transaction checks to the concrete request database and connection.
Never mistake the request proxy for the database instance. Keep an
uncertain result separate from a fresh observation of account status.

## Native authority for activation

For activation only, evaluate actual User permissions and role effects
instead of rejecting a role because its name contains `admin` or
`manager`. Do not make a `Stock Manager` exception or grant a role.
Keep protected identities, protected roles, mapped management roles,
and field, session and revision checks. Profile editing and assignment
are separate operations. Disabling a User is not proof of session removal.
