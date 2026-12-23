"""Current, bounded database corroboration for native staff creation."""

import pickle
import pickletools
import re
from collections.abc import Mapping, MutableMapping
from datetime import datetime
from io import BytesIO

from clinic_ui.core.owner_clinic_role_assignment import KNOWN_PERMISSION_FLAGS, native_permission_mapping
from clinic_ui.core.policy import AUTOMATIC_FRAMEWORK_ROLES
from clinic_ui.core.text import is_valid_text, is_wire_safe_text
from clinic_ui.runtime.owner_assignment_freshness import (
    _fetch_dicts, _quoted, _require_repeatable_read_transaction, lock_bounded_primary_rows,
)

TABLES = ("tabUser", "tabHas Role", "tabRole", "tabDocPerm", "tabCustom DocPerm", "tabPermission Type")
_IMPLICIT_ROLES = {"All", "Guest", "Desk User"}
_ACL_PARENTS = {"User", "Role", "Company"}
_PRACTITIONER_ACL_PARENTS = ("Healthcare Practitioner", "Medical Department")
_SCHEDULE_ACL_PARENTS = (
    "Company", "Healthcare Practitioner", "Healthcare Service Unit", "Medical Department",
    "Practitioner Schedule",
)
_FINISH_ONLY_PARENTS = ("User Permission", "Practitioner Availability")
_PROTECTED_PARENTS = {
    "User", "Role", "Role Profile", "User Permission", "DocPerm",
    "Custom DocPerm", "Server Script", "System Settings", "Customize Form",
    "Property Setter", "Custom Field", "Client Script", "Web Form",
}
_MUTATIONS = ("write", "create", "delete", "share", "submit", "cancel", "amend")
REVIEWED_ADMIN_PARENTS = _PROTECTED_PARENTS | {"DocType", "Module Def", "Installed Application"}
STAFF_ADMIN_PARENTS = REVIEWED_ADMIN_PARENTS | {
    "Workspace", "Dock",
    "Custom Sidebar", "Custom Workspace", "Custom HTML Block",
}
STAFF_ADMIN_RIGHTS = frozenset((*_MUTATIONS, "import", "set_user_permissions"))
# Stock Meta.process skips special doctypes; Meta.set_custom_permissions
# separately skips the remaining exemptions and all child tables.
_NO_CUSTOM_OVERLAY = {
    "DocType", "DocField", "DocPerm", "Custom DocPerm", "Module Def",
    "DocType Action", "DocType Link", "DocType State",
}
_ACL_FLAGS = ("if_owner", "read", "create", "write", "mask", "select")
_PERMISSION_TYPE_FIELDS = ("name", "doc_type", "perm_type", "docstatus")
_STOCK_IMPERSONATE = (("user_impersonate", "User", "impersonate", 0),)
_ROLE_FIELDS = ("disabled", "desk_access", "is_custom", "restrict_to_domain")
_MAX_ROLES = 128
_MAX_PARENT_ROWS = 256
_MAX_SHARE_ROWS = 64
_MAX_USER_PERMISSION_ROWS = 128
_MAX_COMPANY_ROWS = 256
_MAX_TREE_ROWS = 256
_USER_PERMISSION_FIELDS = "name, allow, for_value, applicable_for, is_default, hide_descendants"
_SHARE_RIGHTS = ("read", "write", "share", "submit")


_TREE_TABLE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?: [A-Za-z0-9_]+)*$")


def _tree_table(doctype):
    """Quote a doctype table name; doctype names may contain single spaces."""
    if (not isinstance(doctype, str) or _TREE_TABLE.fullmatch(doctype) is None
            or doctype != doctype.strip()):
        raise ValueError("unsafe table identifier")
    return f"`tab{doctype}`"


def _lock_index(cursor, table, column):
    return _verified_index(cursor, _quoted(table), table, column)


def _tree_index(cursor, doctype, column):
    return _verified_index(cursor, _tree_table(doctype), f"tab{doctype}", column)


def _require_innodb(cursor, table_name):
    cursor.execute(
        "SELECT ENGINE FROM information_schema.tables "
        "WHERE table_schema = DATABASE() AND table_name = %s", (table_name,),
    )
    if cursor.fetchone() != ("InnoDB",):
        raise ValueError("unsupported staff evidence table")


def _verified_index(cursor, table_sql, table_name, column, *, single_column=False, missing_ok=False):
    _require_innodb(cursor, table_name)
    cursor.execute(f"SHOW INDEX FROM {table_sql}")
    rows = _fetch_dicts(cursor)
    if column == "name":
        rows = [row for row in rows if row["Key_name"] == "PRIMARY"]
        if len(rows) != 1 or rows[0]["Non_unique"] != 0:
            raise ValueError("unsupported staff evidence primary key")
    for row in rows:
        if (
            row["Column_name"] == column and row["Seq_in_index"] == 1
            and row["Sub_part"] is None and row["Index_type"] == "BTREE"
            and row.get("Ignored", "NO") == "NO"
            and (not single_column or sum(other["Key_name"] == row["Key_name"] for other in rows) == 1)
        ):
            return _quoted(row["Key_name"])
    if missing_ok:
        return None
    raise ValueError("staff evidence index unavailable")


def _parent_rows(cursor, table, index, parent, fields, *, field_params=()):
    cursor.execute(
        f"SELECT {fields} FROM {_quoted(table)} FORCE INDEX ({index}) "
        f"WHERE parent = %s LIMIT {_MAX_PARENT_ROWS + 1} LOCK IN SHARE MODE",
        (*field_params, parent),
    )
    rows = _fetch_dicts(cursor)
    if len(rows) > _MAX_PARENT_ROWS or any(row["parent"] != parent for row in rows):
        raise ValueError("staff evidence parent range unavailable")
    return rows


def staff_direct_role_count_valid(names):
    """Keep proposed direct roles within the bound used by the next writer."""
    return 0 < len(names) <= _MAX_ROLES


def _role_set(names):
    if (
        not isinstance(names, (tuple, list)) or not staff_direct_role_count_valid(names)
        or any(not isinstance(name, str) or not name or name.strip() != name for name in names)
        or len(names) != len(set(names))
    ):
        raise ValueError("malformed staff role set")
    return set(names)


def _acl_projection(rows, native_roles):
    projected = []
    for row in rows:
        role = row["role"]
        if not isinstance(role, str) or not role:
            raise ValueError("missing permission role")
        if role in native_roles:
            level = row["permlevel"]
            flags = tuple(row[flag] for flag in _ACL_FLAGS)
            if type(level) is not int or level < 0 or any(
                type(flag) is not int or flag not in (0, 1) for flag in flags
            ):
                raise ValueError("malformed permission projection")
            projected.append((role, level, *flags))
    return sorted(projected)


def existing_user_role_levels(acl, *, owns_target):
    """Require applicable parent read/write grants at levels 0 and 1."""
    return _existing_user_levels(acl, (0, 1), owns_target=owns_target)


def _existing_user_levels(acl, levels, *, owns_target):
    for level in levels:
        grants = [(read, write) for _, permlevel, conditional, read, _, write, *_ in acl
                  if permlevel == level and (not conditional or owns_target)]
        if not any(read for read, _ in grants) or not any(write for _, write in grants):
            return False
    return True


def _lock_actor_roles(cursor, actor, native_roles, assigned, tables, *, role_fields=_ROLE_FIELDS):
    user, grants, roles = tables[:3]
    user_key = _lock_index(cursor, user, "name")
    cursor.execute(
        f"SELECT name, enabled, user_type FROM {_quoted(user)} FORCE INDEX ({user_key}) "
        "WHERE name = %s LOCK IN SHARE MODE", (actor,),
    )
    if _fetch_dicts(cursor) != [{"name": actor, "enabled": 1, "user_type": "System User"}]:
        return None
    role_grants = _parent_rows(
        cursor, grants, _lock_index(cursor, grants, "parent"), actor,
        "parent, parenttype, parentfield, role, parenttype = %s AS user_grant",
        field_params=("User",),
    )
    # Cap the complete indexed parent range before classifying User rows.
    # The SQL comparison preserves native collation without hiding rows
    # from the cap; ambiguous variants of User do not count as evidence.
    actor_grants = []
    for row in role_grants:
        user_grant = row["user_grant"]
        if user_grant not in (0, 1) or (user_grant == 1) != (row["parenttype"] == "User"):
            return None
        if user_grant:
            if row["parentfield"] != "roles":
                return None
            actor_grants.append(row["role"])
    if _role_set(actor_grants) != native_roles - _IMPLICIT_ROLES:
        return None
    names = tuple(sorted((native_roles - _IMPLICIT_ROLES).union(assigned)))
    if not names:
        return None
    return _lock_exact_role_rows(cursor, roles, names, role_fields)


def _lock_exact_role_rows(cursor, roles, names, role_fields):
    role_key = _lock_index(cursor, roles, "name")
    cursor.execute(
        f"SELECT name, {', '.join(role_fields)} FROM {_quoted(roles)} FORCE INDEX ({role_key}) "
        f"WHERE name IN ({', '.join(['%s'] * len(names))}) ORDER BY name LOCK IN SHARE MODE",
        names,
    )
    role_rows = {row["name"]: row for row in _fetch_dicts(cursor)}
    if set(role_rows) != set(names) or any(row["disabled"] != 0 for row in role_rows.values()):
        return None
    return role_rows


def _native_role_rows_match(frappe, role_rows, *, require_read=False):
    for name, row in role_rows.items():
        doc = frappe.get_doc("Role", name)
        if doc.name != name or any(getattr(doc, field) != value for field, value in row.items()):
            return False
        if require_read:
            doc.check_permission("read")
    return True


def _active_role_domains_current(frappe, cursor, required):
    if not required:
        return True
    rows = _parent_rows(
        cursor, "tabHas Domain", _lock_index(cursor, "tabHas Domain", "parent"),
        "Domain Settings", "parent, domain",
    )
    current = {row["domain"] for row in rows}
    return (
        all(isinstance(domain, str) and domain for domain in current)
        and required.issubset(current)
        and current | {""} == set(frappe.get_active_domains())
    )


def _refresh_staff_role_permission_cache(frappe, actor, parents):
    cache = frappe.local.role_permissions
    if not isinstance(cache, dict):
        return False
    for parent in parents:
        for is_owner in (False, True):
            cache.pop((parent, actor, is_owner), None)
    return True


def _impersonation_defined(frappe, rows):
    definitions = tuple(tuple(row[field] for field in _PERMISSION_TYPE_FIELDS) for row in rows)
    if definitions not in ((), _STOCK_IMPERSONATE):
        raise ValueError("unsupported staff Permission Type")
    defined = bool(definitions)
    if frappe.permissions.get_doctype_ptype_map() != ({"User": ["impersonate"]} if defined else {}):
        raise ValueError("stale staff Permission Type")
    return defined


def _no_impersonation(rows, *, defined):
    missing = None if defined else 0
    return all(type(flag := row.get("impersonate", missing)) is int and flag == 0 for row in rows)


def _native_candidate_impersonation_safe(frappe, candidates, *, defined):
    return _no_impersonation(
        (row for item in frappe.get_meta("User").permissions
         if (row := native_permission_mapping(item))["role"] in candidates),
        defined=defined,
    )


def _native_admin_effects_safe(meta, roles, rights=STAFF_ADMIN_RIGHTS):
    for item in meta.permissions:
        row = native_permission_mapping(item)
        if row["role"] in roles and any(
            type(flag := row.get(right, 0)) not in (int, bool) or flag != 0
            for right in rights
        ):
            return False
    return True


def _supports_custom_overlay(frappe, parent, meta):
    flags = getattr(frappe, "flags", None)
    return (
        parent not in _NO_CUSTOM_OVERLAY
        and type(meta.istable) in (int, bool) and meta.istable == 0
        and not getattr(flags, "in_patch", False) and not getattr(flags, "in_install", False)
    )


def _lock_custom_overlay_shape(frappe, cursor, parent, meta, index):
    """Corroborate a supported overlay on just its protected DocType row."""
    if not _supports_custom_overlay(frappe, parent, meta):
        return None
    index = index or _lock_index(cursor, "tabDocType", "name")
    cursor.execute(
        f"SELECT name, istable FROM `tabDocType` FORCE INDEX ({index}) "
        "WHERE name = %s LOCK IN SHARE MODE", (parent,),
    )
    return index if _fetch_dicts(cursor) == [{"name": parent, "istable": 0}] else None


def _locked_admin_flags_safe(rows):
    return all(
        type(flag := row.get(right, 0) if right == "set_user_permissions" else row[right]) is int
        and flag == 0 for row in rows for right in STAFF_ADMIN_RIGHTS
    )


def staff_reviewed_target_locked_effects_safe(frappe, cursor, roles, permission_rows):
    """Apply reviewed target protection to already-locked effective DocPerms."""
    protected = {parent.casefold(): parent for parent in STAFF_ADMIN_PARENTS}
    observed = {role.casefold() for role in roles}
    standard, custom = {}, {}
    for rows, groups in zip(permission_rows, (standard, custom), strict=True):
        for row in rows:
            parent = row["parent"]
            if parent.casefold() not in protected:
                continue
            if parent != protected[parent.casefold()]:
                return False
            if groups is custom or (row["parenttype"], row["parentfield"]) == ("DocType", "permissions"):
                groups.setdefault(parent, []).append(row)
    index = None
    for parent in sorted(standard.keys() | custom.keys()):
        if parent in custom:
            index = _lock_custom_overlay_shape(frappe, cursor, parent, frappe.get_meta(parent), index)
            if index is None:
                return False
        effective = custom.get(parent, standard.get(parent, ()))
        screened = [row for row in effective if row["role"].casefold() in observed]
        if not _locked_admin_flags_safe(screened):
            return False
        if parent in REVIEWED_ADMIN_PARENTS and any(
            type(flag := row.get(right, 0)) is not int or flag != 0
            for row in screened for right in KNOWN_PERMISSION_FLAGS
        ):
            return False
    return True


def staff_reviewed_assignment_access_current(frappe, cursor, actor, company, facts):
    """Corroborate current Company/Role access without relocking permission tables."""
    roles = facts["role_rows"]
    native_roles = _role_set(frappe.get_roles(actor))
    target_roles = set(facts["target_roles"])
    reviewed_roles = {role for bundle in facts["catalog"].values() for role in bundle}
    if (
        set(roles) != set(facts["actor_roles"]) | target_roles | reviewed_roles
        or native_roles != set(facts["actor_roles"]) | _IMPLICIT_ROLES
        or not _native_role_rows_match(frappe, roles)
        or not _active_role_domains_current(
            frappe, cursor, {row["restrict_to_domain"] for row in roles.values()} - {"", None},
        )
    ):
        return False

    standard, custom = facts["permission_rows"]
    for parent in _ACL_PARENTS:
        effective = [row for row in custom if row["parent"] == parent] or [
            row for row in standard if row["parent"] == parent
            and (row["parenttype"], row["parentfield"]) == ("DocType", "permissions")
        ]
        native = [native_permission_mapping(row) for row in frappe.get_meta(parent).permissions]
        if _acl_projection(effective, native_roles) != _acl_projection(native, native_roles):
            return False
    return (
        _company_scope_current(cursor, company)
        and _share_evidence(cursor, actor, "Company", company)
        and all(_share_evidence(cursor, actor, "Role", role)
                for role in sorted(target_roles | reviewed_roles))
        and _refresh_staff_role_permission_cache(frappe, actor, _ACL_PARENTS)
    )


def staff_role_edit_native_effects_safe(frappe, roles, *, reviewed=False):
    """Check protected native Meta, not just the raw get_all_perms overlay."""
    try:
        for parent in sorted(STAFF_ADMIN_PARENTS):
            meta = frappe.get_meta(parent)
            rights = (
                KNOWN_PERMISSION_FLAGS if reviewed and parent in REVIEWED_ADMIN_PARENTS else STAFF_ADMIN_RIGHTS
            )
            if not _native_admin_effects_safe(meta, roles, rights):
                return False
            if frappe.db.exists("Custom DocPerm", {"parent": parent}):
                if not _supports_custom_overlay(frappe, parent, meta):
                    return False
                istable = frappe.db.get_value("DocType", parent, "istable", cache=False)
                if type(istable) not in (int, bool) or istable != 0:
                    return False
        return True
    except Exception:
        return False


def staff_role_catalog_impersonation_safe(frappe, candidates, *, snapshot=None):
    """Refuse unsafe candidate grants in both snapshot rows and native metadata."""
    try:
        if not candidates:
            return True
        definitions = frappe.db.get_all(
            "Permission Type", fields=list(_PERMISSION_TYPE_FIELDS), limit=129,
        )
        defined = _impersonation_defined(frappe, definitions)
        if not _native_candidate_impersonation_safe(frappe, candidates, defined=defined):
            return False
        for role in candidates:
            rows = frappe.permissions.get_all_perms(role) if snapshot is None else snapshot[role]
            if not isinstance(rows, (list, tuple)) or len(rows) > 1000:
                return False
            mapped = [native_permission_mapping(row) for row in rows]
            if any(row["role"] != role for row in mapped) or not _no_impersonation(
                (row for row in mapped if row["parent"] == "User"), defined=defined,
            ):
                return False
        return True
    except Exception:
        return False


def _lock_evidence(frappe, connection, actor, native_roles, assigned, tables, *, observed=None,
                   system_manager=False):
    from clinic_ui.runtime.staff_access import SYSTEM_MANAGER

    standard, custom, types = tables[3:]
    edit = observed is not None
    candidates = assigned.union(observed or ())
    # System Manager's native administrative grants are the point of this
    # explicit lane. Keep all other candidates and impersonation checks intact.
    protected_candidates = candidates - {SYSTEM_MANAGER} if system_manager else candidates
    if system_manager and (SYSTEM_MANAGER not in native_roles or SYSTEM_MANAGER not in candidates):
        return None
    cursor = connection.cursor()
    try:
        _require_repeatable_read_transaction(cursor)
        role_rows = _lock_actor_roles(
            cursor, actor, native_roles, candidates, tables,
            role_fields=(*_ROLE_FIELDS, "owner") if edit else _ROLE_FIELDS,
        )
        if role_rows is None:
            return None

        _lock_index(cursor, types, "name")
        defined = _impersonation_defined(frappe, lock_bounded_primary_rows(cursor, types, cap=128))
        if not _native_candidate_impersonation_safe(frappe, candidates, defined=defined):
            return None
        indexes = {table: _lock_index(cursor, table, "parent") for table in (standard, custom)}
        assigned = tuple(sorted(candidates))
        requested = f"role IN ({', '.join(['%s'] * len(assigned))}) AS requested"
        fields = f"parent, role, permlevel, {requested}, " + ", ".join(
            _quoted(flag) for flag in sorted(_ACL_FLAGS)
        )
        acl = {}
        doctype_index = None
        protected = STAFF_ADMIN_PARENTS
        for parent in sorted(_ACL_PARENTS | protected):
            if parent in protected:
                # Optional custom flags may exist even with no definition.
                # Read only bounded relevant parent ranges.
                base = _parent_rows(cursor, standard, indexes[standard], parent,
                                    f"*, {requested}", field_params=assigned)
                override = _parent_rows(cursor, custom, indexes[custom], parent,
                                        f"*, {requested}", field_params=assigned)
            else:
                base = _parent_rows(cursor, standard, indexes[standard], parent,
                                    fields + ", parenttype, parentfield", field_params=assigned)
                override = _parent_rows(cursor, custom, indexes[custom], parent,
                                        fields, field_params=assigned)
            if not edit and parent in protected and any(
                row["requested"] is None
                or (row["requested"] == 1 and (not system_manager or row["role"] != SYSTEM_MANAGER)
                    and not _locked_admin_flags_safe((row,)))
                for row in (*base, *override)
            ):
                return None
            if edit and parent in protected:
                meta = frappe.get_meta(parent)
                if not _native_admin_effects_safe(meta, protected_candidates):
                    return None
                if override:
                    doctype_index = _lock_custom_overlay_shape(frappe, cursor, parent, meta, doctype_index)
                    if doctype_index is None:
                        return None
            # Any Custom DocPerm for a parent replaces that whole set, even
            # when none of its rows are for the candidates, on supported Meta.
            effective = override or [row for row in base if
                                     (row["parenttype"], row["parentfield"]) == ("DocType", "permissions")]
            screened = [row for row in effective if row["requested"]]
            if parent == "User" and not _no_impersonation(screened, defined=defined):
                return None
            if edit and parent in protected and (
                any(row["requested"] is None for row in effective)
                or not _locked_admin_flags_safe(
                    row for row in screened if not system_manager or row["role"] != SYSTEM_MANAGER
                )
            ):
                return None
            if parent in _ACL_PARENTS:
                acl[parent] = _acl_projection(effective, native_roles)
        return role_rows, acl
    finally:
        cursor.close()


def staff_creation_current(gateway, connection, actor, assigned_roles, *, tables=TABLES, system_manager=False):
    """Corroborate native inputs without granting rights or refreshing caches."""
    try:
        frappe = gateway.frappe
        native_roles = _role_set(frappe.get_roles(actor))
        if (
            native_roles.intersection(AUTOMATIC_FRAMEWORK_ROLES) != _IMPLICIT_ROLES
            or actor in ("Administrator", "Guest")
        ):
            return False
        evidence = _lock_evidence(
            frappe, connection, actor, native_roles, _role_set(assigned_roles), tables,
            system_manager=system_manager,
        )
        if evidence is None:
            return False
        role_rows, acl = evidence
        if not _native_role_rows_match(frappe, role_rows):
            return False
        for parent, locked in acl.items():
            native = [native_permission_mapping(row) for row in frappe.get_meta(parent).permissions]
            if locked != _acl_projection(native, native_roles):
                return False
            # Native create is not owner-gated. The new User is owned by the
            # caller; native readback still checks ownership and all other
            # read restrictions. Do not extend owner-only evidence to Role
            # or Company, which are existing documents.
            base_grants = [(read, create) for _, level, owner, read, create, *_ in locked
                           if level == 0 and (parent == "User" or owner == 0)]
            if not any(read for read, _ in base_grants) or (
                parent == "User" and not any(create for _, create in base_grants)
            ):
                return False
        return True
    except Exception:
        return False


def staff_role_edit_current(gateway, connection, actor, doc, before, choices, company, *,
                            system_manager=False, clinical_master_maintainer_add=False, accounting_setup_add=False):
    """Corroborate native authority on the generic role writer, without User Create."""
    return _staff_user_edit_current(
        gateway, connection, actor, doc, before, company, operation="roles", choices=choices,
        system_manager=system_manager, clinical_master_maintainer_add=clinical_master_maintainer_add,
        accounting_setup_add=accounting_setup_add,
    )


def _supplement_permissions_current(frappe, cursor, key):
    from clinic_ui.core.owner_clinic_role_assignment import REVIEWED_CATALOG
    from clinic_ui.runtime.owner_assignment_freshness import MAX_DOCPERM_ROWS, _resolved_verified_catalog

    # Use the same complete bounded reads as reviewed assignment: a new
    # permission on any parent must be fenced, not just on the expected ones.
    definition = REVIEWED_CATALOG[key]
    standard, custom = TABLES[3:5]
    for table in (standard, custom):
        _lock_index(cursor, table, "name")
    standard_rows, custom_rows = (
        lock_bounded_primary_rows(cursor, table, cap=MAX_DOCPERM_ROWS) for table in (standard, custom)
    )
    if _resolved_verified_catalog(
        standard_rows, custom_rows, (key,),
    ) != {key: (definition["role"],)}:
        return False
    index = None
    for parent in sorted({row["parent"] for row in custom_rows} & definition["permissions"].keys()):
        index = _lock_custom_overlay_shape(frappe, cursor, parent, frappe.get_meta(parent), index)
        if index is None:
            return False
    return True


def staff_profile_edit_current(gateway, connection, actor, doc, before, company):
    """Veto a name-only edit when current native evidence cannot be corroborated."""
    return _staff_user_edit_current(gateway, connection, actor, doc, before, company, operation="profile")


def staff_activation_current(gateway, connection, actor, doc, before, company, *, enabled):
    """Check unmodified User evidence; exact target and authorization are separate."""
    return _staff_user_edit_current(
        gateway, connection, actor, doc, before, company, operation="activation", enabled=enabled,
    )


def _user_edit_levels_current(gateway, meta, actor, acl, *, owns_target, operation):
    masked = gateway._staff_user_masked_fieldnames(meta)
    levels = {0}
    mask_levels = set()
    fields = ("enabled",) if operation == "activation" else ("first_name", "last_name")
    for name in fields:
        field = meta.get_field(name)
        if (field is None or field.fieldname != name or name in masked
                or type(field.permlevel) is not int or field.permlevel < 0
                or type(field.mask) not in (int, bool) or field.mask not in (0, 1)):
            return False
        if operation == "activation" and (
            field.fieldtype != "Check" or field.options not in (None, "")
            or type(field.read_only) not in (int, bool) or field.read_only != 1
        ):
            return False
        levels.add(field.permlevel)
        if field.mask:
            mask_levels.add(field.permlevel)
    required = {"read": levels, "write": levels}
    if mask_levels:
        # The native mask list can be cached, and native levels omit if_owner.
        locked_unmask = {level for _, level, conditional, _, _, _, mask, _ in acl
                         if mask and (not conditional or owns_target)}
        if not mask_levels.issubset(locked_unmask):
            return False
        required["mask"] = mask_levels
    for permission, required_levels in required.items():
        native = meta.get_permlevel_access(permission, user=actor)
        if (not isinstance(native, (list, tuple, set))
                or any(type(level) is not int or level < 0 for level in native)
                or not required_levels.issubset(native)):
            return False
        if operation == "activation" and permission == "write" and not any(
            level > 0 and level in native and write and (not conditional or owns_target)
            for _, level, conditional, _, _, write, *_ in acl
        ):
            # Pinned Desk unlocks enabled with elevated User write, not Has Role write.
            return False
    return _existing_user_levels(acl, levels, owns_target=owns_target)


def _staff_user_edit_current(
    gateway, connection, actor, doc, before, company, *, operation, choices=(), enabled=None,
    system_manager=False, clinical_master_maintainer_add=False, accounting_setup_add=False,
):
    from clinic_ui.runtime.owner_assignment_freshness import lock_assignment_native_policy_facts
    from clinic_ui.runtime import staff_maintainer
    from clinic_ui.runtime.staff_access import SYSTEM_MANAGER

    try:
        frappe = gateway.frappe
        target = doc.name
        if frappe.db._conn is not connection or frappe.session.user != actor or target == actor:
            return False
        if operation != "roles" and (doc.doctype != "User" or not is_valid_text(target) or doc.email != target):
            return False
        if operation == "activation":
            modified = str(doc.modified) if isinstance(doc.modified, datetime) else doc.modified
            if (
                type(enabled) is not bool or type(doc.enabled) is not int or doc.enabled != int(not enabled)
                or not is_wire_safe_text(target, 140) or not is_valid_text(doc.owner)
                or doc.user_type != "System User" or not is_wire_safe_text(modified, 64)
                or _role_set([row.role for row in doc.roles]) != before
            ):
                return False
        native_roles = _role_set(frappe.get_roles(actor))
        if native_roles.intersection(AUTOMATIC_FRAMEWORK_ROLES) != _IMPLICIT_ROLES:
            return False
        candidates = _role_set(choices) if operation == "roles" else set()
        if system_manager:
            if SYSTEM_MANAGER in candidates:
                return False
            candidates.add(SYSTEM_MANAGER)
        supplements = {
            key: role for adding, key, role in (
                (clinical_master_maintainer_add, staff_maintainer.KEY, staff_maintainer.ROLE),
                (accounting_setup_add, staff_maintainer.ACCOUNTING_KEY, staff_maintainer.ACCOUNTING_ROLE),
            ) if adding
        }
        for role in supplements.values():
            if not system_manager or role in candidates:
                return False
            candidates.add(role)
        evidence = _lock_evidence(
            frappe, connection, actor, native_roles, candidates, TABLES,
            observed=_role_set(tuple(before)), system_manager=system_manager,
        )
        if evidence is None:
            return False
        roles, acl = evidence
        if not _native_role_rows_match(frappe, roles):
            return False
        for parent, locked in acl.items():
            meta = frappe.get_meta(parent)
            if parent == "User":
                user_meta = meta
            native = [native_permission_mapping(row) for row in meta.permissions]
            if locked != _acl_projection(native, native_roles):
                return False
        if operation == "roles" and not existing_user_role_levels(acl["User"], owns_target=doc.owner == actor):
            return False
        cursor = connection.cursor()
        try:
            required_domains = {roles[name]["restrict_to_domain"] for name in candidates} - {"", None}
            if not _active_role_domains_current(frappe, cursor, required_domains):
                return False
            user_key = _lock_index(cursor, TABLES[0], "name")
            fields = ("name", "email", "enabled", "user_type", "owner", "modified")
            if operation == "profile":
                fields += ("first_name", "middle_name", "last_name", "full_name", "creation")
            cursor.execute(
                f"SELECT {', '.join(fields)} FROM `tabUser` FORCE INDEX ({user_key}) "
                "WHERE name = %s FOR UPDATE", (target,),
            )
            locked_user = _fetch_dicts(cursor)
            if locked_user != [{field: getattr(doc, field) for field in fields}]:
                return False
            if operation == "activation" and (
                type(locked_user[0]["enabled"]) is not int or locked_user[0]["enabled"] != int(not enabled)
            ):
                return False
            if operation != "roles" and not _user_edit_levels_current(
                gateway, user_meta, actor, acl["User"],
                owns_target=locked_user[0]["owner"] == actor, operation=operation,
            ):
                return False
            rows = _parent_rows(
                cursor, TABLES[1], _lock_index(cursor, TABLES[1], "parent"), target,
                "parent, parenttype, parentfield, role, parenttype = %s AS user_grant",
                field_params=("User",),
            )
            if any(
                row["user_grant"] not in (0, 1)
                or bool(row["user_grant"]) != (row["parenttype"] == "User")
                or (row["user_grant"] and row["parentfield"] != "roles")
                for row in rows
            ) or _role_set([row["role"] for row in rows if row["user_grant"]]) != before:
                return False
            scopes = {parent: _permission_doctypes(frappe, (parent,)) for parent in _ACL_PARENTS}
            if (
                not _company_scope_current(cursor, company)
                or not _share_evidence(cursor, actor, "Company", company)
                or not all(_share_evidence(cursor, actor, "Role", role)
                           for role in sorted(candidates | before))
                or not _user_permissions_current(
                    frappe, cursor, actor, set().union(*scopes.values()), scopes=scopes,
                )
            ):
                return False
            if not all(_supplement_permissions_current(frappe, cursor, key) for key in supplements):
                return False
        finally:
            cursor.close()

        policy = lock_assignment_native_policy_facts(connection, actor=actor, target=target)
        if (
            policy["role_fields_match"] is not True
            or policy["employee_linked"] or policy["portal_linked"]
            or not gateway._owner_assignment_native_link_snapshot_safe(target)
            or policy["custom_permission_types"] not in ((), (("user_impersonate", "User", "impersonate", 0),))
            or frappe.permissions.get_doctype_ptype_map()
                != ({"User": ["impersonate"]} if policy["custom_permission_types"] else {})
            or frappe.db._conn is not connection
            or (operation != "roles" and frappe.session.user != actor)
        ):
            return False
        return _refresh_staff_role_permission_cache(frappe, actor, acl)
    except Exception:
        return False


def practitioner_creation_current(gateway, connection, actor):
    """Fence current actor and draft ACL evidence on the native write transaction."""
    return _staff_permissions_current(
        gateway, connection, actor, _PRACTITIONER_ACL_PARENTS, practitioner_create=True,
    )


def schedule_staging_current(gateway, connection, actor, *, practitioner, department, service_unit, company):
    """Fence schedule ACLs, without requiring User or practitioner Create."""
    if not _staff_permissions_current(gateway, connection, actor, _SCHEDULE_ACL_PARENTS):
        return False
    try:
        cursor = connection.cursor()
        try:
            _require_repeatable_read_transaction(cursor)
            targets = (
                ("Healthcare Practitioner", practitioner),
                ("Medical Department", department),
                ("Healthcare Service Unit", service_unit),
                ("Company", company),
            )
            return (
                _schedule_sharing_current(gateway, cursor, actor, targets)
                and _company_scope_current(cursor, company)
                and gateway.frappe.db._conn is connection
            )
        finally:
            cursor.close()
    except Exception:
        return False


def doctor_finish_current(gateway, connection, actor, sid, *, practitioner, department,
                          service_unit, schedule, company):
    """Veto stale authority for the exact completion targets on the writer."""
    frappe = gateway.frappe
    try:
        if (frappe.session.user, frappe.session.sid) != (actor, sid) or not sid:
            return False
        if not _staff_permissions_current(
            gateway, connection, actor, _SCHEDULE_ACL_PARENTS + _FINISH_ONLY_PARENTS,
        ):
            return False
        targets = (
            ("Healthcare Practitioner", practitioner),
            ("Medical Department", department),
            ("Healthcare Service Unit", service_unit),
            ("Practitioner Schedule", schedule),
            ("Company", company),
        )
        cursor = connection.cursor()
        try:
            _require_repeatable_read_transaction(cursor)
            return (
                _schedule_sharing_current(
                    gateway, cursor, actor, targets, extra_doctypes=(*_FINISH_ONLY_PARENTS, "User", "Role"),
                )
                and _company_scope_current(cursor, company)
                and (frappe.session.user, frappe.session.sid) == (actor, sid)
                and frappe.db._conn is connection
            )
        finally:
            cursor.close()
    except Exception:
        return False


def _paired_rows(cursor, table, index, fields, where, params, cap):
    """Compare the snapshot view with a locking read of the same bounded range."""
    query = (
        f"SELECT {fields} FROM {_quoted(table)} FORCE INDEX ({index}) "
        f"WHERE {where} LIMIT {cap + 1}"
    )
    cursor.execute(query, params)
    snapshot = _fetch_dicts(cursor)
    cursor.execute(query + " LOCK IN SHARE MODE", params)
    current = _fetch_dicts(cursor)
    if len(snapshot) > cap or len(current) > cap:
        raise ValueError("schedule evidence range unavailable")
    return snapshot, current


def _index_rows(cursor, table):
    cursor.execute(f"SHOW INDEX FROM {_quoted(table)}")
    rows = _fetch_dicts(cursor)
    if not isinstance(rows, list) or not rows:
        raise ValueError("share index metadata unavailable")
    for row in rows:
        key, column, seq = row["Key_name"], row["Column_name"], row["Seq_in_index"]
        if (not isinstance(key, str) or not key or key != key.strip()
                or not isinstance(column, str) or not column
                or type(seq) is not int or seq < 1):
            raise ValueError("malformed index metadata")
    return rows


def _compound_index(cursor, table, columns):
    """Return a verified BTREE index whose leading columns are ``columns``."""
    _require_innodb(cursor, table)
    indexes = {}
    for row in _index_rows(cursor, table):
        indexes.setdefault(row["Key_name"], []).append(row)
    for key, key_rows in indexes.items():
        ordered = sorted(key_rows, key=lambda row: row["Seq_in_index"])
        if len(ordered) < len(columns):
            continue
        if [row["Column_name"] for row in ordered[:len(columns)]] != list(columns):
            continue
        if any(row["Seq_in_index"] != position + 1 for position, row in enumerate(ordered)):
            continue
        if any(row["Sub_part"] is not None or row["Index_type"] != "BTREE"
               or row.get("Ignored", "NO") != "NO" for row in ordered):
            continue
        return _quoted(key)
    raise ValueError("share evidence compound index unavailable")


def _optional_index(cursor, table, column):
    """Return a usable index, or None only when the column carries no index.

    Storage or primary-key problems raise instead of silently degrading.
    """
    try:
        return _lock_index(cursor, table, column)
    except ValueError as exc:
        if str(exc) == "staff evidence index unavailable":
            return None
        raise


def _share_projection(rows):
    """Project only this actor's and everyone's shares, rejecting odd shapes."""
    projected = []
    for row in rows:
        user, everyone, is_actor = row["user"], row["everyone"], row["is_actor"]
        if type(everyone) is not int or everyone not in (0, 1):
            raise ValueError("malformed share")
        rights = tuple(row[right] for right in _SHARE_RIGHTS)
        if any(type(right) is not int or right not in (0, 1) for right in rights):
            raise ValueError("malformed share rights")
        if everyone == 1:
            # Stock DocShare.validate_user stores no user for everyone shares.
            if user is not None or is_actor is not None:
                raise ValueError("malformed everyone share")
            projected.append((1, 0, *rights))
            continue
        if not isinstance(user, str) or not user or is_actor is None:
            raise ValueError("malformed individual share")
        if type(is_actor) is not int or is_actor not in (0, 1):
            raise ValueError("malformed share actor")
        if is_actor:
            projected.append((0, 1, *rights))
    return sorted(projected)


def _share_evidence(cursor, actor, doctype, name):
    index = _compound_index(cursor, "tabDocShare", ("share_doctype", "share_name"))
    fields = (
        "name, user, everyone, user = %s AS is_actor, "
        + ", ".join(map(_quoted, _SHARE_RIGHTS))
    )
    snapshot, current = _paired_rows(
        cursor, "tabDocShare", index, fields,
        "share_doctype = %s AND share_name = %s", (actor, doctype, name), _MAX_SHARE_ROWS,
    )
    return _share_projection(snapshot) == _share_projection(current)


def _user_permission_projection(rows):
    projected = set()
    for row in rows:
        allow, value, applicable = row["allow"], row["for_value"], row["applicable_for"]
        default, hidden = row["is_default"], row["hide_descendants"]
        if (not isinstance(allow, str) or not allow or not isinstance(value, str) or not value
                or (applicable is not None and not isinstance(applicable, str))
                or type(default) is not int or default not in (0, 1)
                or type(hidden) is not int or hidden not in (0, 1)):
            raise ValueError("malformed user permission")
        projected.add((allow, value, applicable, default, hidden))
    return projected


def _permission_scope_matches(allow, applicable, scopes):
    return scopes is None or not applicable or allow in scopes.get(applicable, ())


def _cached_user_permission_projection(cached, relevant, *, scopes=None):
    if not isinstance(cached, MutableMapping):
        raise ValueError("unreadable user permission cache")
    projected = set()
    for allow, entries in cached.items():
        if allow not in relevant or not entries:
            continue
        if not isinstance(entries, (list, tuple)):
            raise ValueError("malformed user permission cache")
        for entry in entries:
            doc, applicable = entry.get("doc"), entry.get("applicable_for")
            default, hidden = entry.get("is_default"), entry.get("hide_descendants")
            if (not isinstance(doc, str) or not doc
                    or (applicable is not None and not isinstance(applicable, str))
                    or default not in (0, 1, None) or hidden not in (0, 1, None)):
                raise ValueError("malformed user permission cache")
            if _permission_scope_matches(allow, applicable, scopes):
                projected.add((allow, doc, applicable, int(default or 0), int(hidden or 0)))
    return projected


_SCHEDULE_DOCUMENT = "Practitioner Schedule"


def _field_values(meta):
    fields = meta.fields
    if isinstance(fields, MutableMapping):
        return list(fields.values())
    if isinstance(fields, (list, tuple)):
        return list(fields)
    raise ValueError("unreadable doctype metadata")


def _field_definition(field):
    if isinstance(field, MutableMapping):
        return field.get("fieldtype"), field.get("options")
    if isinstance(field, (list, tuple)) and len(field) == 2:
        return field
    return getattr(field, "fieldtype", None), getattr(field, "options", None)


def _link_options(meta):
    options = set()
    for field in _field_values(meta):
        fieldtype, target = _field_definition(field)
        if fieldtype != "Link":
            continue
        if not isinstance(target, str) or not target:
            raise ValueError("malformed link field")
        options.add(target)
    return options


def _table_options(meta, *, omit_field=None):
    """Direct child tables from native metadata, including computed rows."""
    getter = getattr(meta, "get_table_fields", None)
    if not callable(getter):
        raise ValueError("unreadable child metadata")
    children = getter(include_computed=True)
    if not isinstance(children, (list, tuple)):
        raise ValueError("malformed child metadata")
    options = set()
    for field in children:
        if omit_field is not None and getattr(field, "fieldname", None) == omit_field:
            continue
        _, target = _field_definition(field)
        if not isinstance(target, str) or not target:
            raise ValueError("malformed child field")
        options.add(target)
    return options


def _permission_doctypes(frappe, doctypes, *, omit_table=None):
    """Every User Permission DocType native consults for these documents.

    Native checks the exact document and every populated child row, so include
    each parent's own Link fields and one level of its child schema. Metadata
    only: no unrelated or recursive doctype traversal.
    """
    relevant = set()
    for doctype in dict.fromkeys(doctypes):
        relevant.add(doctype)
        meta = frappe.get_meta(doctype)
        relevant |= _link_options(meta)
        omit_field = omit_table[1] if omit_table and omit_table[0] == doctype else None
        for child in _table_options(meta, omit_field=omit_field):
            relevant.add(child)
            relevant |= _link_options(frappe.get_meta(child))
    return relevant


def _tree_root(rows):
    if len(rows) != 1:
        raise ValueError("tree root unavailable")
    row = rows[0]
    lft, rgt = row["lft"], row["rgt"]
    if (not isinstance(row["name"], str) or not row["name"]
            or type(lft) is not int or type(rgt) is not int or lft < 1 or rgt <= lft):
        raise ValueError("malformed tree root")
    return lft, rgt


def _tree_descendants(frappe, cursor, doctype, name):
    """Bounded, same-transaction proof of one nested-set expansion."""
    meta = frappe.get_meta(doctype)
    nested = getattr(meta, "is_nested_set", None)
    if not callable(nested) or not isinstance(nested(), bool):
        raise ValueError("unproven nesting")
    if not nested():
        return []
    table = _tree_table(doctype)
    primary = _tree_index(cursor, doctype, "name")
    range_index = _tree_index(cursor, doctype, "lft")
    root_query = (
        f"SELECT name, lft, rgt FROM {table} FORCE INDEX ({primary}) "
        "WHERE name = %s LIMIT 2"
    )
    cursor.execute(root_query, (name,))
    snapshot = _fetch_dicts(cursor)
    cursor.execute(root_query + " LOCK IN SHARE MODE", (name,))
    current = _fetch_dicts(cursor)
    if snapshot != current:
        raise ValueError("tree root changed")
    lft, rgt = _tree_root(current)
    if rgt - lft <= 1:
        # Pinned get_descendants_of returns [] for a leaf.
        return []
    # Bound the scan on the verified ``lft`` index alone: filtering on ``rgt``
    # would not stop the range scan and the LIMIT follows the filter.
    range_query = (
        f"SELECT name, lft, rgt FROM {table} FORCE INDEX ({range_index}) "
        f"WHERE `lft` > %s AND `lft` < %s ORDER BY `lft` DESC LIMIT {_MAX_TREE_ROWS + 1}"
    )
    cursor.execute(range_query, (lft, rgt))
    snapshot = _fetch_dicts(cursor)
    cursor.execute(range_query + " LOCK IN SHARE MODE", (lft, rgt))
    current = _fetch_dicts(cursor)
    # Cap the raw in-range rows before validating any of them.
    if len(snapshot) > _MAX_TREE_ROWS or len(current) > _MAX_TREE_ROWS:
        raise ValueError("tree range unavailable")
    if snapshot != current:
        raise ValueError("tree range changed")
    names = [_descendant(row, lft, rgt) for row in current]
    if len(set(names)) != len(names):
        raise ValueError("ambiguous descendants")
    return names


def _descendant(row, root_lft, root_rgt):
    """A row inside the window must also fit the parent's closed boundary."""
    name, node_lft, node_rgt = row["name"], row["lft"], row["rgt"]
    if (not isinstance(name, str) or not name
            or type(node_lft) is not int or type(node_rgt) is not int
            or not root_lft < node_lft < root_rgt
            or not node_lft < node_rgt < root_rgt):
        raise ValueError("malformed descendant")
    return name


def _current_user_permission_projection(frappe, cursor, rows, relevant):
    projected = set()
    for row in rows:
        allow, value, applicable, default, hidden = row
        if allow not in relevant:
            continue
        projected.add(row)
        if hidden:
            continue
        for doc in _tree_descendants(frappe, cursor, allow, value):
            projected.add((allow, doc, applicable, 0, 0))
    return projected


def _user_permissions_current(frappe, cursor, actor, relevant, *, scopes=None, reviewed=False):
    """Corroborate native rules against bounded snapshot, current and cached views."""
    index = _lock_index(cursor, "tabUser Permission", "user")
    snapshot, current = _paired_rows(
        cursor, "tabUser Permission", index, _USER_PERMISSION_FIELDS,
        "`user` = %s", (actor,), _MAX_USER_PERMISSION_ROWS,
    )
    if reviewed:
        from clinic_ui.runtime.staff_access import reviewed_user_rules_unrestricted

        if not all(reviewed_user_rules_unrestricted(rows) for rows in (snapshot, current)):
            return False
    return _user_permission_views_match(frappe, cursor, actor, relevant, snapshot, current, scopes=scopes)


def _user_permission_views_match(frappe, cursor, actor, relevant, snapshot, current, *, scopes=None):
    snapshot, current = map(_user_permission_projection, (snapshot, current))
    if scopes is not None:
        def scoped(rows):
            return {row for row in rows if row[0] in relevant
                    and _permission_scope_matches(row[0], row[2], scopes)}

        snapshot, current = scoped(snapshot), scoped(current)
    if snapshot != current:
        return False
    current_projection = _current_user_permission_projection(frappe, cursor, current, relevant)
    if scopes is None:
        cached = frappe.cache.hget("user_permissions", actor)
        if cached is None:
            # An empty cache is rebuilt from the fenced rows by the native check.
            return True
    else:
        # Materialize the same native request cache used by proposed-document
        # checks. A cache miss is not itself proof of the effective permissions.
        cached = frappe.permissions.get_user_permissions(actor)
    return _cached_user_permission_projection(cached, relevant, scopes=scopes) == current_projection


def staff_reviewed_assignment_user_permissions_current(frappe, cursor, actor, locked_rules):
    """Reuse the already-locked actor rules and compare snapshot and native cache."""
    index = _lock_index(cursor, "tabUser Permission", "user")
    cursor.execute(
        f"SELECT {_USER_PERMISSION_FIELDS} FROM `tabUser Permission` FORCE INDEX ({index}) "
        f"WHERE `user` = %s LIMIT {_MAX_USER_PERMISSION_ROWS + 1}", (actor,),
    )
    snapshot = _fetch_dicts(cursor)
    if max(len(snapshot), len(locked_rules)) > _MAX_USER_PERMISSION_ROWS:
        return False
    scopes = {parent: _permission_doctypes(frappe, (parent,)) for parent in _ACL_PARENTS}
    return _user_permission_views_match(
        frappe, cursor, actor, set().union(*scopes.values()), snapshot, locked_rules, scopes=scopes,
    )


def staff_reviewed_receipt_actor_current(gateway, connection, actor, company):
    """Fence the current actor and scoped authority before a receipt mutation."""
    from clinic_ui.runtime.owner_assignment_freshness import _locked_native_role_fields_match

    try:
        if not _staff_permissions_current(
            gateway, connection, actor, sorted(_ACL_PARENTS), active_roles=True,
        ):
            return False
        frappe = gateway.frappe
        cursor = connection.cursor()
        try:
            for table in ("tabDocField", "tabCustom Field", "tabProperty Setter"):
                _require_innodb(cursor, table)
            if not _locked_native_role_fields_match(cursor):
                return False
            scopes = {parent: _permission_doctypes(frappe, (parent,)) for parent in _ACL_PARENTS}
            return (
                _company_scope_current(cursor, company)
                and _share_evidence(cursor, actor, "Company", company)
                and _user_permissions_current(
                    frappe, cursor, actor, set().union(*scopes.values()), scopes=scopes, reviewed=True,
                )
                and frappe.db._conn is connection
            )
        finally:
            cursor.close()
    except Exception:
        return False


def staff_reviewed_receipt_roles_current(frappe, connection, actor, roles):
    """Fence exactly the current target and live catalog Role owners and shares."""
    try:
        if frappe.db._conn is not connection or frappe.session.user != actor:
            return False
        names = tuple(sorted(_role_set(tuple(roles))))
        cursor = connection.cursor()
        try:
            _require_repeatable_read_transaction(cursor)
            locked = _lock_exact_role_rows(cursor, TABLES[2], names, (*_ROLE_FIELDS, "owner"))
            return (
                locked is not None
                and all(_share_evidence(cursor, actor, "Role", role) for role in names)
                and _native_role_rows_match(frappe, locked, require_read=True)
                and frappe.db._conn is connection
            )
        finally:
            cursor.close()
    except Exception:
        return False


def _schedule_sharing_current(gateway, cursor, actor, targets, *, extra_doctypes=()):
    for doctype, name in targets:
        if not _share_evidence(cursor, actor, doctype, name):
            return False
    frappe = gateway.frappe
    relevant = _permission_doctypes(
        frappe, (*[doctype for doctype, _ in targets], _SCHEDULE_DOCUMENT, *extra_doctypes),
    )
    return _user_permissions_current(frappe, cursor, actor, relevant)


def _link_writer_matches(frappe, connection, actor, sid):
    return (
        bool(sid) and connection is not None and frappe.db._conn is connection
        and (frappe.session.user, frappe.session.sid) == (actor, sid)
    )


def practitioner_link_writer_current(frappe, connection, actor, sid):
    """Verify the supplied writer is still active; caller owns continuity."""
    try:
        if not _link_writer_matches(frappe, connection, actor, sid):
            return False
        cursor = connection.cursor()
        try:
            _require_repeatable_read_transaction(cursor)
            return _link_writer_matches(frappe, connection, actor, sid)
        finally:
            cursor.close()
    except AssertionError:
        raise
    except Exception:
        return False


def practitioner_link_user_roles_current(frappe, connection, actor, sid, *, email, expected=None):
    """Corroborate empty or exact target User roles, including hidden parentfields."""
    try:
        if not _link_writer_matches(frappe, connection, actor, sid) or (
            not is_valid_text(email, 140) or email != email.strip()
        ):
            return False
        cursor = connection.cursor()
        try:
            _require_repeatable_read_transaction(cursor)
            rows = _parent_rows(
                cursor, TABLES[1], _tree_index(cursor, "Has Role", "parent"), email,
                "name, parent, parenttype, parentfield, role, parenttype = %s AS user_grant",
                field_params=("User",),
            )
            grants = []
            for row in rows:
                # Native role resolution uses the SQL collation for parenttype
                # and does not constrain parentfield. Do not trust hydration.
                user_grant = row["user_grant"]
                if type(user_grant) is not int or user_grant not in (0, 1) or (
                    bool(user_grant) != (row["parenttype"] == "User")
                ):
                    return False
                if user_grant:
                    if row["parentfield"] != "roles":
                        return False
                    grants.append((row["name"], row["role"]))
            _require_repeatable_read_transaction(cursor)
            return (
                grants == ([] if expected is None else [expected])
                and _link_writer_matches(frappe, connection, actor, sid)
            )
        finally:
            cursor.close()
    except AssertionError:
        raise
    except Exception:
        return False


def _practitioner_link_inverse_rows(cursor, table, column, fields, email, cap):
    index = _lock_index(cursor, table, column)
    snapshot, current = _paired_rows(cursor, table, index, fields, f"`{column}` = %s", (email,), cap)
    if snapshot != current or any(
        type(value) is not type(locked[key])
        for row, locked in zip(snapshot, current, strict=True) for key, value in row.items()
    ):
        raise ValueError("practitioner link evidence changed")
    return current


class _UserPermissionCacheDict(dict):
    def __setstate__(self, state):
        # Pinned Frappe _dict.__getstate__ returns self; entries are already loaded.
        if state is not self:
            raise pickle.UnpicklingError("invalid user permission cache state")


class _UserPermissionCacheUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        if (module, name) == ("frappe.types.frappedict", "_dict"):
            return _UserPermissionCacheDict
        raise pickle.UnpicklingError("unexpected user permission cache global")


class _DiscardCacheDisassembly:
    def write(self, _text):
        pass


def _decode_practitioner_link_cache(raw):
    # This lane expects only an empty mapping or one short permission entry.
    if type(raw) is not bytes or len(raw) > 4096 or raw[:2] not in (b"\x80\x04", b"\x80\x05"):
        raise ValueError("invalid user permission cache payload")
    # Limit to the stock container/scalar wire operations and _dict construction.
    # No REDUCE, extension registry lookup, persistent ID or external buffers.
    allowed = {
        "PROTO", "FRAME", "MEMOIZE", "BINGET", "SHORT_BINUNICODE", "BINUNICODE", "NONE", "BININT1",
        "EMPTY_TUPLE", "EMPTY_DICT", "EMPTY_LIST", "MARK", "SETITEM", "SETITEMS", "APPEND",
        "STACK_GLOBAL", "NEWOBJ", "BUILD", "STOP",
    }
    marks = 0
    for opcode, _, position in pickletools.genops(raw):
        if opcode.name not in allowed or (opcode.name == "STOP" and position != len(raw) - 1):
            raise ValueError("invalid user permission cache opcode")
        if opcode.name == "MARK":
            marks += 1
        elif opcode.name == "SETITEMS":  # Only allowed operation that consumes a MARK.
            marks -= 1
    if marks:  # A bare MARK must not count as the root popped by STOP.
        raise ValueError("unbalanced user permission cache marks")
    # Symbolic stack/memo validation rejects surplus roots without reconstructing objects.
    pickletools.dis(raw, out=_DiscardCacheDisassembly(), indentlevel=0)
    return _UserPermissionCacheUnpickler(BytesIO(raw), fix_imports=False).load()


def _practitioner_link_cache_matches(frappe, email, practitioner):
    # Native hget memoizes in frappe.local.cache; native get_user_permissions
    # can also populate Redis from this writer's uncommitted view.
    cache = frappe.cache
    key = cache.make_key("user_permissions")
    local = frappe.local.cache.get(key, {})
    if not isinstance(local, Mapping):
        return False
    observed = [local[email]] if email in local else []
    raw = cache.execute_command("HGET", key, email)
    if raw is not None:
        observed.append(_decode_practitioner_link_cache(raw))
    for cached in observed:
        if not isinstance(cached, Mapping):
            return False
        if practitioner is None:
            if cached:
                return False
            continue
        if set(cached) != {"Healthcare Practitioner"}:
            return False
        entries = cached["Healthcare Practitioner"]
        if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], Mapping):
            return False
        entry = entries[0]
        if (
            set(entry) != {"doc", "applicable_for", "is_default", "hide_descendants"}
            or entry["doc"] != practitioner or entry["applicable_for"] not in (None, "")
            or any(type(entry[field]) is not int or entry[field] != 0
                   for field in ("is_default", "hide_descendants"))
        ):
            return False
    return True


def _practitioner_link_inverse_current(frappe, connection, actor, sid, email, practitioner):
    try:
        if (
            not is_valid_text(actor) or actor.casefold() in ("administrator", "guest")
            or not is_valid_text(sid) or not _link_writer_matches(frappe, connection, actor, sid)
            or not is_valid_text(email, 140) or email != email.strip() or email != email.lower()
            or email.count("@") != 1 or "," in email
            or email.casefold() in (actor.casefold(), "administrator", "guest")
            or frappe.utils.validate_email_address(email) != email
        ):
            return False
        cursor = connection.cursor()
        try:
            _require_repeatable_read_transaction(cursor)
            cap = 0 if practitioner is None else 1
            links = _practitioner_link_inverse_rows(
                cursor, "tabHealthcare Practitioner", "user_id", "name, user_id, status, docstatus", email, cap,
            )
            permissions = _practitioner_link_inverse_rows(
                cursor, "tabUser Permission", "user",
                "name, `user`, allow, for_value, docstatus, is_default, hide_descendants, "
                "apply_to_all_doctypes, applicable_for", email, cap,
            )
            evidence = True
            if practitioner is not None:
                if len(links) != 1 or len(permissions) != 1:
                    return False
                link, permission = links[0], permissions[0]
                if (
                    link != dict(name=practitioner, user_id=email, status="Active", docstatus=0)
                    or type(link["docstatus"]) is not int
                    or (permission["user"], permission["allow"], permission["for_value"])
                    != (email, "Healthcare Practitioner", practitioner)
                    or permission["applicable_for"] not in (None, "")
                    or any(type(permission[field]) is not int or permission[field] != expected
                           for field, expected in (("docstatus", 0), ("is_default", 0),
                                                   ("hide_descendants", 0), ("apply_to_all_doctypes", 1)))
                ):
                    return False
                evidence = permission["name"]
                if not is_valid_text(evidence, 140) or evidence != evidence.strip():
                    return False
            if not _practitioner_link_cache_matches(frappe, email, practitioner):
                return False
            _require_repeatable_read_transaction(cursor)
            return evidence if _link_writer_matches(frappe, connection, actor, sid) else False
        finally:
            cursor.close()
    except AssertionError:
        raise
    except Exception:
        return False


def practitioner_link_empty_current(frappe, connection, actor, sid, *, email):
    """Require empty inverse ranges both before User insert and before practitioner save."""
    return _practitioner_link_inverse_current(frappe, connection, actor, sid, email, None) is True


def practitioner_link_saved_permission_current(frappe, connection, actor, sid, *, email, practitioner):
    """Return the exact permission name for mandatory native readback, or None on denial."""
    if not is_valid_text(practitioner, 140) or practitioner != practitioner.strip():
        return None
    return _practitioner_link_inverse_current(frappe, connection, actor, sid, email, practitioner) or None


def practitioner_link_attachment_rows(connection, practitioner):
    """Read exact raw attachment tuples without native child normalization."""
    child = "Practitioner Service Unit Schedule"
    cursor = connection.cursor()
    try:
        index = _tree_index(cursor, child, "parent")
        cursor.execute(
            "SELECT name, parent, parenttype, parentfield, schedule, service_unit "
            f"FROM {_tree_table(child)} FORCE INDEX ({index}) "
            f"WHERE parent = %s LIMIT {_MAX_PARENT_ROWS + 1} LOCK IN SHARE MODE",
            (practitioner,),
        )
        rows = _fetch_dicts(cursor)
        if len(rows) > _MAX_PARENT_ROWS:
            raise ValueError("practitioner attachment range unavailable")
        return rows
    finally:
        cursor.close()


def practitioner_link_current(gateway, connection, actor, sid, *, targets, company, attached, user_scope=None):
    """Corroborate scoped native decisions; never grant authority."""
    frappe = gateway.frappe
    try:
        if user_scope is not None:
            email, role = user_scope
            targets = (*targets, ("User", email), ("Role", role))
        parents = tuple(dict.fromkeys((*[doctype for doctype, _ in targets], "User Permission")))
        if not _link_writer_matches(frappe, connection, actor, sid) or not _staff_permissions_current(
            gateway, connection, actor, parents,
        ):
            return False
        cursor = connection.cursor()
        try:
            _require_repeatable_read_transaction(cursor)
            if user_scope is not None:
                candidate = _lock_exact_role_rows(cursor, TABLES[2], (role,), _ROLE_FIELDS)
                if candidate is None or not _native_role_rows_match(frappe, candidate):
                    return False
                domain = candidate[role]["restrict_to_domain"]
                if domain not in (None, "") and (
                    not is_valid_text(domain, 140) or domain != domain.strip()
                    or not _active_role_domains_current(frappe, cursor, {domain})
                ):
                    return False
            omit = None if attached else ("Healthcare Practitioner", "practitioner_schedules")
            scopes = {parent: _permission_doctypes(frappe, (parent,), omit_table=omit)
                      for parent in parents}
            if user_scope is not None and "Role" not in scopes["User"]:
                # Native evaluates Has Role.role under User's permission scope.
                return False
            return (
                all(_share_evidence(cursor, actor, doctype, name) for doctype, name in targets)
                and _user_permissions_current(
                    frappe, cursor, actor, set().union(*scopes.values()), scopes=scopes,
                )
                and _company_scope_current(cursor, company)
                and _link_writer_matches(frappe, connection, actor, sid)
            )
        finally:
            cursor.close()
    except AssertionError:
        raise
    except Exception:
        return False


def _company_scope_current(cursor, company):
    """Prove one non-group Company and that exact identifier on this connection."""
    index = _optional_index(cursor, "tabCompany", "is_group")
    if index is None:
        # No usable is_group index: fall back to the verified primary key so the
        # projection stays bounded. Overflow is rejected, not filtered away.
        primary = _lock_index(cursor, "tabCompany", "name")
        query = (
            f"SELECT name, is_group FROM {_quoted('tabCompany')} FORCE INDEX ({primary}) "
            f"ORDER BY name LIMIT {_MAX_COMPANY_ROWS + 1} LOCK IN SHARE MODE"
        )
        cursor.execute(query)
    else:
        query = (
            f"SELECT name, is_group FROM {_quoted('tabCompany')} FORCE INDEX ({index}) "
            f"WHERE is_group = 0 LIMIT {_MAX_COMPANY_ROWS + 1} LOCK IN SHARE MODE"
        )
        cursor.execute(query)
    rows = _fetch_dicts(cursor)
    if len(rows) > _MAX_COMPANY_ROWS:
        raise ValueError("company topology range unavailable")
    names = []
    for row in rows:
        if (not isinstance(row["name"], str) or not row["name"]
                or type(row["is_group"]) is not int or row["is_group"] not in (0, 1)):
            raise ValueError("malformed company row")
        if row["is_group"] == 0:
            names.append(row["name"])
    return names == [company]


def _staff_permissions_current(gateway, connection, actor, parents, *, practitioner_create=False, active_roles=False):
    try:
        frappe = gateway.frappe
        if frappe.db._conn is not connection or frappe.session.user != actor:
            return False
        native_roles = _role_set(frappe.get_roles(actor))
        if (
            native_roles.intersection(AUTOMATIC_FRAMEWORK_ROLES) != _IMPLICIT_ROLES
            or actor in ("Administrator", "Guest")
        ):
            return False
        standard, custom = TABLES[3:5]
        cursor = connection.cursor()
        try:
            _require_repeatable_read_transaction(cursor)
            role_rows = _lock_actor_roles(cursor, actor, native_roles, (), TABLES)
            if role_rows is None:
                return False
            if active_roles and not _active_role_domains_current(
                frappe, cursor, {row["restrict_to_domain"] for row in role_rows.values()} - {"", None},
            ):
                return False
            standard_index = _lock_index(cursor, standard, "parent")
            custom_index = _lock_index(cursor, custom, "parent")
            fields = "parent, role, permlevel, " + ", ".join(map(_quoted, _ACL_FLAGS))
            acl = {}
            for parent in parents:
                base = _parent_rows(
                    cursor, standard, standard_index, parent, fields + ", parenttype, parentfield",
                )
                override = _parent_rows(cursor, custom, custom_index, parent, fields)
                acl[parent] = _acl_projection(override or [
                    row for row in base
                    if (row["parenttype"], row["parentfield"]) == ("DocType", "permissions")
                ], native_roles)
        finally:
            cursor.close()
        if not _native_role_rows_match(frappe, role_rows):
            return False
        for parent, locked in acl.items():
            native = [native_permission_mapping(row) for row in frappe.get_meta(parent).permissions]
            if locked != _acl_projection(native, native_roles):
                return False
            # Department Read can come from a share. Final native document
            # permission decides it for the exact target; shares cannot grant Create.
            if practitioner_create and parent == "Healthcare Practitioner":
                base_grants = [(read, create) for _, level, _, read, create, *_ in locked if level == 0]
                if not any(read for read, _ in base_grants) or not any(create for _, create in base_grants):
                    return False
        if frappe.db._conn is not connection:
            return False
        # Pinned native permission cache is request-local and ownership-keyed.
        return _refresh_staff_role_permission_cache(frappe, actor, parents)
    except Exception:
        return False
