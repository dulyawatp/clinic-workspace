"""Reviewed supplements in the elevated generic staff editor."""

from collections.abc import Mapping

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.runtime import staff_access

KEY = "CLINICAL_MASTER_MAINTAINER"
DEFINITION = assignment.REVIEWED_CATALOG[KEY]
ROLE = DEFINITION["role"]
ACCOUNTING_KEY = "ACCOUNTING_SETUP"
ACCOUNTING_ROLE = assignment.REVIEWED_CATALOG[ACCOUNTING_KEY]["role"]


def target_allowed(gateway, doc, roles, role_map, *, adding):
    """Require direct ADM; only add if target already holds System Manager."""
    return (not adding or staff_access.SYSTEM_MANAGER in roles) and _adm_target_allowed(
        gateway, doc, roles, role_map, ROLE,
    )


def accounting_target_allowed(gateway, doc, roles, role_map):
    return _adm_target_allowed(gateway, doc, roles, role_map, ACCOUNTING_ROLE)


def _adm_target_allowed(gateway, doc, roles, role_map, supplement):
    folded = supplement.casefold()
    return (
        staff_access.MGR_ADM_GENERIC_ROLES["ADM"] in roles
        and not any(role != supplement and role.strip().casefold() == folded for role in roles)
        and gateway.staff_system_manager_target(doc, roles, role_map)
        and staff_access.mgr_adm_role_assignable(gateway, role_map, "ADM")
        and all(
            isinstance(mapping, Mapping)
            and all(
                isinstance(names, (list, tuple))
                and all(isinstance(name, str) and name.strip().casefold() != folded for name in names)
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
    return _grant_allowed(gateway, KEY, lock=lock)


def accounting_grant_allowed(gateway, *, lock=False):
    return _grant_allowed(gateway, ACCOUNTING_KEY, lock=lock)


def _grant_allowed(gateway, key, *, lock):
    frappe = gateway.frappe
    definition = assignment.REVIEWED_CATALOG[key]
    name = definition["role"]
    expected_permissions = definition["permissions"]
    catalog = gateway.setting("clinic_ui_owner_role_assignment_catalog")
    if (
        gateway.setting("clinic_ui_owner_role_assignment_enabled") is not True
        or gateway.setting("clinic_ui_owner_role_assignment_site") != gateway.site
        or not assignment.release_catalog_matches(catalog)
        or (key == ACCOUNTING_KEY and key not in catalog)
        or not staff_access.eligible_role(name)
    ):
        return False
    permissions = getattr(frappe, "permissions", None)
    if permissions is None:
        from frappe import permissions
    role = frappe.get_doc("Role", name, for_update=True) if lock else frappe.get_doc("Role", name)
    role.check_permission("read")
    if (
        role.name != name or role.disabled != 0 or role.desk_access != 0
        or role.two_factor_auth != 0 or role.restrict_to_domain not in (None, "")
        or (key == ACCOUNTING_KEY and role.is_custom != 1)
    ):
        return False

    def matches(rows):
        normalized = []
        for row in rows:
            values = assignment.native_permission_mapping(row)
            if not values or values.get("parent") not in expected_permissions:
                return False
            permission = assignment.normalize_native_permission_row(
                name, values, permissions.get_rights(values["parent"]),
            )
            if permission is None:
                return False
            normalized.append(permission)
        return (
            len(normalized) == len(expected_permissions)
            and assignment.reviewed_native_permissions_match(key, normalized)
        )

    rows = permissions.get_all_perms(name)
    if not isinstance(rows, (tuple, list)) or not matches(rows):
        return False
    # The role-wide snapshot and actually used Meta must agree on these grants.
    effective = []
    for parent in expected_permissions:
        for row in frappe.get_meta(parent).permissions:
            values = assignment.native_permission_mapping(row)
            if values is None:
                return False
            if values.get("role") == name:
                if values.get("parent") != parent:
                    return False
                effective.append(values)
    return matches(effective)
