# Staff administration: System Manager

The approved option B supersedes the former blanket prohibition on assigning `System Manager` through Clinic UI. Clinic Admin can hold the native role, and authorized administrators can grant and revoke it on other staff using the existing create/edit forms. Do not confer it on all Clinic Admin users.

## Approaches

Keeping assignment outside Clinic UI prevents staff administrators from doing their job. Mapping this role to a workspace would conflate access to the screen and system-wide authority. Instead, use an explicit supplemental checkbox in the shared staff form. Keep the six workspaces and the existing role assignments.

## Behaviour

Show the exact native name and explain in Thai and English that it gives system-wide administration, including management of other users and roles. Start unchecked for new staff; on edit show current membership. The permission preview must show the proposed grant/removal. An unrelated edit or an older client that does not send the choice must never strip the role.

Use the signed-in actor, current native System Manager membership and actual User/Has Role permissions. Recheck at save. Existing generic staff operations do not newly require System Manager. Limit this change to direct assignments for eligible Clinic staff, including reopening a staff member who already has the role. Preserve unrelated roles. No self-edit, protected Owner, built-in accounts or role profile rewrites. Use native User.insert/save, CSRF, existing version checks and Version history. Never accept a workspace mapping or role-name alias as proof. Do not broaden other workspaces' business permissions.

## Evidence

Test explicit create, grant, reopen, revoke, stale or revoked actor, omitted checkbox, protected targets and mismatched spellings; verify existing Thai and English flows. On the backed-up UAT site only, use the authorized Owner to grant the existing synthetic Clinic Admin the role. From that account verify a reversible grant and removal on a separate synthetic staff account through Clinic UI. Confirm the native actor, preserved roles and loss of authority. Do not change production.
