"""Provision the native no-Desk roles before external lab schema sync."""

DOCTYPE = "Clinic External Lab Request"
ROLES = ("Clinic External Lab Doctor", "Clinic External Lab Reception")


def ensure_external_lab_roles():
    import frappe

    doctype = frappe.db.get_value("DocType", DOCTYPE, ["name", "module", "custom"])
    if doctype is not None and doctype != (DOCTYPE, "Clinic UI", 0):
        raise RuntimeError(f"Cannot provision external lab roles: {DOCTYPE} conflicts with Clinic UI")

    first_adoption = doctype is None
    missing = []
    for name in ROLES:
        role = frappe.db.get_value(
            "Role", name, ["name", "role_name", "disabled", "is_custom", "desk_access"]
        )
        if role is not None and role != (name, name, 0, 1, 0):
            raise RuntimeError(f"Cannot provision {name}: conflicting Role definition")

        # Has Role is shared by Users and Role Profiles; do not filter by parenttype.
        if (first_adoption or role is None) and frappe.db.exists("Has Role", {"role": name}):
            raise RuntimeError(f"Cannot provision {name}: existing role assignments")
        if role is None:
            missing.append(name)

    for name in missing:
        role = frappe.new_doc("Role")
        role.role_name = name
        role.disabled = 0
        role.is_custom = 1
        role.desk_access = 0
        role.insert()
