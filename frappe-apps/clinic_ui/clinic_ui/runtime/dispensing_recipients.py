"""Resolve the exact native roster for an outpatient dispensing release."""

from clinic_ui.core import config, policy
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError


def pharmacy_recipients(gateway, company: str) -> tuple[str, ...]:
    """Return the whole enrolled roster or refuse the release."""
    try:
        bindings = gateway.setting("clinic_ui_dispensing_pharmacy_groups")
        group_name = bindings.get(company) if isinstance(bindings, dict) else None
        if (
            not isinstance(group_name, str) or not group_name.strip()
            or any(key != company and value == group_name for key, value in bindings.items())
        ):
            raise ValueError()
        role_map = dict(config._role_map(gateway.setting("clinic_ui_production_role_map")) or ())
        if "PHA" not in role_map:
            raise ValueError()

        frappe = gateway.frappe
        actor = frappe.session.user
        has_permission = frappe.permissions.has_permission
        group = frappe.get_doc("User Group", group_name)
        if (
            group.name != group_name
            or not has_permission("User Group", ptype="read", doc=group, user=actor, print_logs=False)
            or not gateway._fields_readable(frappe.get_meta("User Group"), ("user_group_members",))
            or not gateway._fields_readable(
                frappe.get_meta("User Group Member"), ("user",), parenttype="User Group",
            )
        ):
            raise ValueError()
        members = tuple(row.user for row in group.user_group_members)
        if (
            not members or any(policy._is_denied_identity(user) for user in members)
            or len(set(members)) != len(members)
        ):
            raise ValueError()

        company_doc = frappe.get_doc("Company", company)
        if company_doc.name != company:
            raise ValueError()
        for user in members:
            account = frappe.get_doc("User", user)
            # Select is enough for eligibility; no User profile leaves this helper.
            if (
                account.name != user
                or not has_permission("User", ptype="select", doc=account, user=actor, print_logs=False)
                or account.enabled != 1
                or account.user_type != "System User"
                or not has_permission(
                    "Company", ptype="select", doc=company_doc, user=user, print_logs=False,
                )
            ):
                raise ValueError()
            fresh_roles = gateway.fresh_user_roles(user)
            if fresh_roles is None or "PHA" not in policy._matching_codes(set(fresh_roles), role_map):
                raise ValueError()
        return tuple(sorted(members))
    except Exception:
        raise LinkedEncounterError("dispensing pharmacy recipients unavailable") from None
