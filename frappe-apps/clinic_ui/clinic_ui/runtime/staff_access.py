"""Fail-closed native Frappe authority for staff actions."""

_ACTIONS = {
    "list": ("User", "read"),
    "create": ("User", "create"),
    "edit": ("User", "write"),
    "roles": ("User", "write"),
    "activation": ("User", "write"),
    "reset": ("User", "write"),
    "practitioner": ("Healthcare Practitioner", "write"),
    "schedule": ("Practitioner Schedule", "write"),
}
_PROTECTED = {"Administrator", "Guest"}
_UNVERIFIED_ROLE_GRANTS = {"System Manager", "Administrator", "Guest"}
_SENSITIVE_FIELDS = {
    "api_key", "api_secret", "block_modules", "enabled", "module_profile",
    "new_password", "password", "reset_password_key", "role_profile_name",
    "role_profiles", "roles", "user_type",
}
_PROFILE_FIELDS = {
    "email", "first_name", "full_name", "last_name", "language", "mobile_no",
    "phone",
}


def staff_allowed(gateway, action: str, *, target=None, fields=(), roles=()) -> bool:
    """Evaluate current-session native permission; errors and unverified paths deny."""
    if action not in _ACTIONS or action in {"activation", "reset"}:
        return False
    try:
        frappe = gateway.frappe
        session = frappe.session
        actor = session.user
        if (not isinstance(actor, str) or not actor or not isinstance(session.sid, str)
                or not session.sid or not gateway._staff_active_actor()):
            return False
        doctype, permission = _ACTIONS[action]
        if action != "roles" and not frappe.has_permission(doctype, ptype=permission, user=actor):
            return False
        if action == "list":
            return not roles and not _SENSITIVE_FIELDS.intersection(fields) and gateway._staff_fields_authorized(
                "User", "read", fields, user=actor
            )
        if action == "create":
            # User creation does not establish authority to assign roles.
            if roles or not set(fields).issubset(_PROFILE_FIELDS):
                return False
            return gateway._staff_fields_authorized(
                "User", "create", fields, user=actor
            )
        if not isinstance(target, str) or not target:
            return False
        if action == "roles":
            if (not roles or tuple(fields) != ("roles",)
                    or target in _PROTECTED or target == actor):
                return False
            if not frappe.has_permission(
                "User", ptype="write", user=actor, doc=target
            ):
                return False
            if not frappe.has_permission(
                "Has Role", ptype="write", user=actor, parent_doctype="User"
            ):
                return False
            if not gateway._staff_fields_authorized(
                "User", "write", ("roles",), user=actor
            ) or not gateway._staff_fields_authorized(
                "Has Role", "write", ("role",), user=actor, parenttype="User"
            ):
                return False
            if not gateway.staff_target("User", target):
                return False
            for role in roles:
                if not isinstance(role, str) or not role or role in _UNVERIFIED_ROLE_GRANTS:
                    return False
                role_doc = frappe.get_doc("Role", role)
                role_doc.check_permission("read")
                if role_doc.name != role or getattr(role_doc, "disabled", None) != 0:
                    return False
            # Frappe has no native "may assign this role" permission. Role
            # read plus Has Role write cannot prove the grant is non-escalating.
            return False
        if action == "edit" and (
            _SENSITIVE_FIELDS.intersection(fields) or not set(fields).issubset(_PROFILE_FIELDS)
        ):
            return False
        if not frappe.has_permission(
            doctype, ptype=permission, user=actor, doc=target
        ):
            return False
        return gateway.staff_target(doctype, target) and gateway._staff_fields_authorized(
            doctype, "write", fields, user=actor
        )
    except Exception:
        return False
