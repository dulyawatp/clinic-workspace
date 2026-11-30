"""Fresh native role checks solely for visit-photo actions."""


def require_visit_actor(*, doctor=False, for_update=True, enrolled_doctor=False):
    """Check fresh native roles; writers lock User then Has Role rows."""
    import frappe

    user = frappe.session.user
    if not isinstance(user, str) or not user or user in ("Guest", "Administrator"):
        frappe.throw("Not permitted", frappe.PermissionError)
    if enrolled_doctor:
        account = frappe.db.get_value(
            "User", user, ["name", "enabled", "user_type"], as_dict=True, for_update=for_update,
        )
        if not account or account.get("name") != user or account.get("user_type") != "System User":
            frappe.throw("Not permitted", frappe.PermissionError)
        enabled = account.get("enabled")
    else:
        enabled = frappe.db.get_value("User", user, "enabled", for_update=for_update)
    if enabled != 1:
        frappe.throw("Not permitted", frappe.PermissionError)
    rows = frappe.db.sql(
        """select role from `tabHas Role`
           where parent = %s and parenttype = 'User'
           order by name""" + (" for update" if for_update else ""),
        (user,),
    )
    roles = {row[0] for row in rows}
    allowed = {"Physician"} if doctor else {"Physician", "Healthcare Administrator", "Receptionist"}
    if not roles.intersection(allowed):
        frappe.throw("Not permitted", frappe.PermissionError)
    if enrolled_doctor:
        from clinic_ui.core import config, policy
        from clinic_ui.runtime import production_site
        from clinic_ui.runtime.frappe_gateway import Gateway

        gateway = Gateway(frappe)
        enrollment = {key: gateway.setting(key) for key in (
            "clinic_ui_production_site", "clinic_ui_production_marker_sha256",
        )}
        role_map = config._role_map(gateway.setting("clinic_ui_production_role_map"))
        if (gateway.setting("clinic_ui_production_read_enabled") is not True or
            production_site.enrolled(frappe, gateway.site, enrollment) is not True or
            role_map is None or roles.intersection({"System Manager", "Administrator"}) or
            any(name.casefold() in {"all", "guest", "desk user", "administrator"}
                for _, names in role_map for name in names) or
            "DOC" not in policy._matching_codes(roles.difference(policy.AUTOMATIC_FRAMEWORK_ROLES),
                                               dict(role_map))):
            frappe.throw("Not permitted", frappe.PermissionError)
    return user
