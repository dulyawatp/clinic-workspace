"""Native, action-specific staff authority. Unknown or unverified paths deny."""

_DIRECTORY_FIELDS = (
    "full_name", "enabled", "user_type", "role_profile_name", "roles",
)
_CREATE_FIELDS = (
    "email", "first_name", "last_name", "enabled", "user_type",
    "send_welcome_email", "roles",
)
_PROFILE_FIELDS = {"first_name", "last_name"}


def staff_allowed(gateway, action: str, *, target=None, fields=(), roles=()) -> bool:
    """Authorize discovery or a specifically evidenced native operation."""
    if action not in {"list", "create", "edit", "roles", "activation", "reset",
                      "practitioner", "schedule"}:
        return False
    # No verified, separate reset/activation grant exists; role changes are
    # intentionally not a generic User/Has Role write capability.
    if action in {"roles", "activation", "reset"}:
        return False
    try:
        frappe = gateway.frappe
        actor = frappe.session.user
        if (not isinstance(actor, str) or not actor or not isinstance(frappe.session.sid, str)
                or not frappe.session.sid or not gateway._staff_active_actor()):
            return False

        if action == "list":
            return (
                target is None and not roles and tuple(fields) == _DIRECTORY_FIELDS
                and frappe.has_permission("User", ptype="read", user=actor)
                and frappe.has_permission(
                    "Has Role", ptype="read", user=actor, parent_doctype="User"
                )
                and gateway._staff_fields_authorized(
                    "User", "read", _DIRECTORY_FIELDS, user=actor
                )
                and gateway._staff_fields_authorized(
                    "Has Role", "read", ("role",), user=actor, parenttype="User"
                )
            )

        if action == "create":
            # Discovery is independent of listing. Execution requires the
            # actual System User readback projection plus one safe role grant.
            if target is not None:
                return False
            if not roles and not fields:
                return frappe.has_permission("User", ptype="create", user=actor)
            if (not isinstance(roles, (tuple, list)) or not roles
                    or len(roles) != len(set(roles))
                    or tuple(fields) != _CREATE_FIELDS):
                return False
            if not gateway.owner_staff_create_authorized(actor):
                return False
            if not gateway._staff_fields_authorized(
                "User", "create", _CREATE_FIELDS, user=actor
            ) or not gateway._staff_create_fields_authorized(
                "User", _CREATE_FIELDS, user=actor
            ) or not gateway._staff_create_fields_authorized(
                "Has Role", ("role",), user=actor, parenttype="User"
            ):
                return False
            role_map = gateway._staff_role_map()
            if role_map is None:
                return False
            generic_choices = gateway.owner_role_choices(role_map, create=True)
            if generic_choices is None:
                return False
            if roles == ("Clinic Cashier",) or roles == ["Clinic Cashier"]:
                return (
                    gateway.owner_staff_cashier_assignment_allowed(
                        roles, strict_roles=("Clinic Cashier",)
                    )
                    and gateway.owner_cashier_create_role(role_map) == "Clinic Cashier"
                )
            return bool(roles) and all(
                isinstance(role, str) and role in generic_choices for role in roles
            )

        if action == "edit":
            if (not isinstance(target, str) or not target
                    or roles or not fields or not set(fields).issubset(_PROFILE_FIELDS)):
                return False
            if not frappe.has_permission("User", ptype="write", user=actor):
                return False
            if not frappe.has_permission("User", ptype="write", user=actor, doc=target):
                return False
            role_map = gateway._staff_role_map()
            if role_map is None:
                return False
            if not gateway.staff_user_target(target, actor, role_map):
                return False
            return gateway._staff_fields_authorized(
                "User", "write", fields, user=actor
            )

        from clinic_ui.core import doctor_hours, owner_doctor_profile

        if action == "practitioner":
            if target is not None or fields or roles:
                return False
            if not (
                frappe.has_permission("Healthcare Practitioner", ptype="read", user=actor)
                and frappe.has_permission("Medical Department", ptype="read", user=actor)
                and frappe.has_permission("Healthcare Practitioner", ptype="create", user=actor)
            ):
                return False
            owner_doctor_profile.check_field_authority(frappe, write=True)
            return True

        if action == "schedule":
            if (not isinstance(target, dict)
                    or set(target) != {"practitioner", "service_unit"}
                    or not all(isinstance(target[key], str) and target[key]
                               for key in ("practitioner", "service_unit"))
                    or fields or roles):
                return False
            practitioner, service_unit = target["practitioner"], target["service_unit"]
            if not (
                frappe.has_permission("Practitioner Schedule", ptype="create", user=actor)
                and frappe.has_permission(
                    "Healthcare Practitioner", ptype="write", user=actor, doc=practitioner
                )
                and frappe.has_permission(
                    "Healthcare Service Unit", ptype="read", user=actor, doc=service_unit
                )
            ):
                return False
            if not gateway.staff_target("Healthcare Practitioner", practitioner):
                return False
            if not gateway.staff_target("Healthcare Service Unit", service_unit):
                return False
            doctor_hours.check_field_authority(frappe, write=True)
            return True
        return False
    except Exception:
        return False
