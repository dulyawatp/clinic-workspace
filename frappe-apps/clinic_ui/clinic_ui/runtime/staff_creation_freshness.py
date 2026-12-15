"""Current, bounded database corroboration for native staff creation."""

from clinic_ui.core.owner_clinic_role_assignment import native_permission_mapping
from clinic_ui.core.policy import AUTOMATIC_FRAMEWORK_ROLES
from clinic_ui.runtime.owner_assignment_freshness import (
    _fetch_dicts, _quoted, _require_repeatable_read_transaction,
)

TABLES = ("tabUser", "tabHas Role", "tabRole", "tabDocPerm", "tabCustom DocPerm")
_IMPLICIT_ROLES = {"All", "Guest", "Desk User"}
_ACL_PARENTS = {"User", "Role", "Company"}
_PRACTITIONER_ACL_PARENTS = ("Healthcare Practitioner", "Medical Department")
_SCHEDULE_ACL_PARENTS = (
    "Company", "Healthcare Practitioner", "Healthcare Service Unit", "Medical Department",
    "Practitioner Schedule",
)
_PROTECTED_PARENTS = {
    "User", "Role", "Role Profile", "User Permission", "DocPerm",
    "Custom DocPerm", "Server Script", "System Settings", "Customize Form",
    "Property Setter", "Custom Field", "Client Script", "Web Form",
}
_MUTATIONS = ("write", "create", "delete", "share", "submit", "cancel", "amend")
_ACL_FLAGS = ("if_owner", "read", "create", "write", "mask", "select")
_ROLE_FIELDS = ("disabled", "desk_access", "is_custom", "restrict_to_domain")
_MAX_ROLES = 128
_MAX_PARENT_ROWS = 256


def _lock_index(cursor, table, column):
    cursor.execute(
        "SELECT ENGINE FROM information_schema.tables "
        "WHERE table_schema = DATABASE() AND table_name = %s", (table,),
    )
    engine = cursor.fetchone()
    if engine != ("InnoDB",):
        raise ValueError("unsupported staff evidence table")
    cursor.execute(f"SHOW INDEX FROM {_quoted(table)}")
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
        ):
            return _quoted(row["Key_name"])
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


def _role_set(names):
    if (
        not isinstance(names, (tuple, list)) or not 0 < len(names) <= _MAX_ROLES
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


def _lock_actor_roles(cursor, actor, native_roles, assigned, tables):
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
    role_key = _lock_index(cursor, roles, "name")
    cursor.execute(
        f"SELECT name, {', '.join(_ROLE_FIELDS)} FROM {_quoted(roles)} FORCE INDEX ({role_key}) "
        f"WHERE name IN ({', '.join(['%s'] * len(names))}) ORDER BY name LOCK IN SHARE MODE",
        names,
    )
    role_rows = {row["name"]: row for row in _fetch_dicts(cursor)}
    if set(role_rows) != set(names) or any(row["disabled"] != 0 for row in role_rows.values()):
        return None
    return role_rows


def _native_role_rows_match(frappe, role_rows):
    for name, row in role_rows.items():
        doc = frappe.get_doc("Role", name)
        if doc.name != name or any(getattr(doc, field) != row[field] for field in _ROLE_FIELDS):
            return False
    return True


def _lock_evidence(connection, actor, native_roles, assigned, tables):
    standard, custom = tables[3:]
    cursor = connection.cursor()
    try:
        _require_repeatable_read_transaction(cursor)
        role_rows = _lock_actor_roles(cursor, actor, native_roles, assigned, tables)
        if role_rows is None:
            return None

        indexes = {table: _lock_index(cursor, table, "parent") for table in (standard, custom)}
        assigned = tuple(sorted(assigned))
        requested = f"role IN ({', '.join(['%s'] * len(assigned))}) AS requested"
        fields = f"parent, role, permlevel, {requested}, " + ", ".join(
            _quoted(flag) for flag in sorted(set(_ACL_FLAGS) | set(_MUTATIONS))
        )
        acl = {}
        for parent in sorted(_ACL_PARENTS | _PROTECTED_PARENTS):
            base = _parent_rows(cursor, standard, indexes[standard], parent,
                                fields + ", parenttype, parentfield", field_params=assigned)
            override = _parent_rows(cursor, custom, indexes[custom], parent,
                                    fields, field_params=assigned)
            if parent in _PROTECTED_PARENTS and any(
                row["requested"] is None
                or (row["requested"] == 1 and any(row[flag] != 0 for flag in _MUTATIONS))
                for row in (*base, *override)
            ):
                return None
            if parent in _ACL_PARENTS:
                # Standard permissions are children of DocType.permissions;
                # any Custom DocPerm for the parent replaces that whole set.
                standard_acl = [row for row in base if
                                (row["parenttype"], row["parentfield"]) == ("DocType", "permissions")]
                acl[parent] = _acl_projection(override or standard_acl, native_roles)
        return role_rows, acl
    finally:
        cursor.close()


def staff_creation_current(gateway, connection, actor, assigned_roles, *, tables=TABLES):
    """Corroborate native inputs without granting rights or refreshing caches."""
    try:
        frappe = gateway.frappe
        native_roles = _role_set(frappe.get_roles(actor))
        if (
            native_roles.intersection(AUTOMATIC_FRAMEWORK_ROLES) != _IMPLICIT_ROLES
            or actor in ("Administrator", "Guest")
        ):
            return False
        evidence = _lock_evidence(connection, actor, native_roles, _role_set(assigned_roles), tables)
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


def practitioner_creation_current(gateway, connection, actor):
    """Fence current actor and draft ACL evidence on the native write transaction."""
    return _practitioner_permissions_current(
        gateway, connection, actor, _PRACTITIONER_ACL_PARENTS, practitioner_create=True,
    )


def schedule_staging_current(gateway, connection, actor):
    """Fence schedule ACLs, without requiring User or practitioner Create."""
    return _practitioner_permissions_current(gateway, connection, actor, _SCHEDULE_ACL_PARENTS)


def _practitioner_permissions_current(gateway, connection, actor, parents, *, practitioner_create=False):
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
        standard, custom = TABLES[3:]
        cursor = connection.cursor()
        try:
            _require_repeatable_read_transaction(cursor)
            role_rows = _lock_actor_roles(cursor, actor, native_roles, (), TABLES)
            if role_rows is None:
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
        cache = frappe.local.role_permissions
        if not isinstance(cache, dict):
            return False
        for parent in parents:
            for is_owner in (False, True):
                cache.pop((parent, actor, is_owner), None)
        return True
    except Exception:
        return False
