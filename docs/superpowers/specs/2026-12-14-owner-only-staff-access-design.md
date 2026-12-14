# Owner-only staff access: first permission change

Decision: the clinic Owner alone manages employee accounts through Clinic
UI. Manager reports and Clinic Admin master data work must not confer staff
management. A single staff directory avoids conflicting authorization rules.

## Approaches

The user chose Owner only over delegation of basic account changes to
selected Clinic Admins. Keeping the legacy Admin form would also leave two
entry points with different checks. Retire its user action, not its unrelated
master data forms. Preserve the existing Owner screen and workspace selector.

## First change

- Use the same server-side Owner decision for staff capability discovery,
  directory, creation, role actions and doctor onboarding. Require a current
  enabled Frappe session, verified Owner designation and applicable native
  permissions. Neither Manager workspace nor System Manager alone proves
  ownership. Never trust a client role or self-declared identity. Deny if
  the designation is missing or ambiguous. No hardcoded owner email.
- Keep CSRF, company and document scope, actor attribution and current
  role checks. Do not grant or revoke any existing Frappe roles as part of
  this change. Reject self-escalation and changes to protected accounts.
- Remove the legacy Clinic Admin account creation entry from presentation
  and capability advertisement; reject its direct Clinic UI RPC as well.
  Inventory consumers before removal. Do not modify Frappe Desk permissions.
- Prove an ordinary Manager, Clinic Admin, unassigned System Manager and
  revoked Owner cannot access staff operations, including stale tabs and
  direct calls. Prove the designated Owner still needs native permission.
  Retain previous deployment safeguards until replacement checks are verified.

## Subsequent work

Extend the same Thai/English directory with identity edits, role removal,
disable/re-enable and secure reset links. Preserve history instead of hard
deletion. Confirm changes against fresh server state and distinguish denial,
conflict and unknown outcomes. Never automatically replay uncertain writes.
Use Impeccable for workflow and UI decisions. Verify real staff operations on
the existing 18093 UAT only; no Production change or automatic privilege grant.
