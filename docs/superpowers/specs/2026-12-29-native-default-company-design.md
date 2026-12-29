# Show the ERPNext user default company

Reception saw “Company Unavailable” because the native build rejects the
legacy profile request before sending it. The same path serves all six
workspaces. Show the signed-in user's ERPNext default company in the
authenticated header and Profile, not the company of a transaction.

## Approaches

Use the approved `erpnext.get_default_company()` with current-user native
Company Select authorization. A read-only check on the installed UAT found
all six role accounts and the combined Pharmacy/Cashier account could
select the default. Requiring full Read would exclude Reception, Doctor
and Pharmacy. Inferring from the latest document or a workspace-specific
transaction setting would give a different meaning to the label.

Supply only the authorized Company name through the existing selected
workspace bootstrap. A separate request would add another authentication
and caching path. No company in the anonymous or workspace chooser response.
Use the localized unavailable state on missing, invalid or denied results;
do not prevent login or retain a previous user's value. Re-evaluate on
account and workspace changes. Preserve legacy profile behavior.

Display only: no new permission, role, field, hardcoded company, change
to document defaults, or change to workspace authorization. Verify both
surfaces on private UAT with all six roles and a multi-role switch.
