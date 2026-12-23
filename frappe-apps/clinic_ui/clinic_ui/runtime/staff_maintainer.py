"""Clinical Master Maintainer supplement in the elevated generic staff editor."""

from collections.abc import Mapping

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.runtime import staff_access

KEY = "CLINICAL_MASTER_MAINTAINER"
DEFINITION = assignment.REVIEWED_CATALOG[KEY]
ROLE = DEFINITION["role"]


def target_allowed(gateway, doc, roles, role_map, *, adding):
    """Require direct ADM; only add if target already holds System Manager."""
    return (
        staff_access.MGR_ADM_GENERIC_ROLES["ADM"] in roles
        and (not adding or staff_access.SYSTEM_MANAGER in roles)
        and not any(role != ROLE and role.strip().casefold() == ROLE.casefold() for role in roles)
        and gateway.staff_system_manager_target(doc, roles, role_map)
        and staff_access.mgr_adm_role_assignable(gateway, role_map, "ADM")
        and all(
            isinstance(mapping, Mapping)
            and all(
                isinstance(names, (list, tuple))
                and all(isinstance(name, str) and name.strip().casefold() != ROLE.casefold() for name in names)
                for names in mapping.values()
            )
            for mapping in (
                role_map, gateway.setting("clinic_ui_production_role_map"),
                gateway.setting("clinic_ui_owner_assignable_roles"),
            )
        )
    )


def grant_allowed(gateway, *, lock=False):
    """Check the approved site catalog and native role, not the receipt actor."""
    frappe = gateway.frappe
    if (
        gateway.setting("clinic_ui_owner_role_assignment_enabled") is not True
        or gateway.setting("clinic_ui_owner_role_assignment_site") != gateway.site
        or not assignment.release_catalog_matches(gateway.setting("clinic_ui_owner_role_assignment_catalog"))
        or not staff_access.eligible_role(ROLE)
    ):
        return False
    permissions = getattr(frappe, "permissions", None)
    if permissions is None:
        from frappe import permissions
    role = frappe.get_doc("Role", ROLE, for_update=True) if lock else frappe.get_doc("Role", ROLE)
    role.check_permission("read")
    if (
        role.name != ROLE or role.disabled != 0 or role.desk_access != 0
        or role.two_factor_auth != 0 or role.restrict_to_domain not in (None, "")
    ):
        return False

    def matches(rows):
        normalized = []
        for row in rows:
            values = assignment.native_permission_mapping(row)
            if not values or values.get("parent") not in DEFINITION["permissions"]:
                return False
            permission = assignment.normalize_native_permission_row(
                ROLE, values, permissions.get_rights(values["parent"]),
            )
            if permission is None:
                return False
            normalized.append(permission)
        return (
            len(normalized) == len(DEFINITION["permissions"])
            and assignment.reviewed_native_permissions_match(KEY, normalized)
        )

    rows = permissions.get_all_perms(ROLE)
    if not isinstance(rows, (tuple, list)) or not matches(rows):
        return False
    # The role-wide snapshot and actually used Meta must agree on these grants.
    effective = []
    for parent in DEFINITION["permissions"]:
        for row in frappe.get_meta(parent).permissions:
            values = assignment.native_permission_mapping(row)
            if values is None:
                return False
            if values.get("role") == ROLE:
                if values.get("parent") != parent:
                    return False
                effective.append(values)
    return matches(effective)
