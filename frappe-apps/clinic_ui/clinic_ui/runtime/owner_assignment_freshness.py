"""Database-serialized evidence for the private Owner role-assignment path.

This module proves only the database facts it locks. It deliberately marks the
result incomplete because cached site configuration, non-database permission
hooks and native Frappe callback effects are not serialized by these row locks.
"""

from collections.abc import Mapping
import re

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.runtime.staff_access import REC_HEALTHCARE_ADMINISTRATOR


class AssignmentFreshnessUnavailable(Exception):
    """The current connection/schema cannot establish the required DB locks."""


class AssignmentFreshnessTables:
    """Fixed table names for production, replaceable only for isolated tests."""

    def __init__(
        self,
        *,
        users="tabUser",
        user_roles="tabHas Role",
        roles="tabRole",
        permissions="tabDocPerm",
        custom_permissions="tabCustom DocPerm",
    ):
        self.users = users
        self.user_roles = user_roles
        self.roles = roles
        self.permissions = permissions
        self.custom_permissions = custom_permissions


TABLES = AssignmentFreshnessTables()
MAX_DOCPERM_ROWS = 2048
MAX_CUSTOM_DOCPERM_ROWS = 128
UNPROVEN_SOURCES = (
    "site_config_cache_and_external_edits",
    "frappe_request_local_role_permission_cache",
    "permission_type_site_cache",
    "user_permission_redis_cache_and_post_commit_invalidation",
    "non_database_permission_hooks",
    "native_frappe_user_callback_effects",
)
_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9 _]*$")


def assignment_target_matches(actor, target, roles, site_catalog):
    """Check direct roles only; gateway separately checks live workspace mappings."""
    if not any(isinstance(role, str) and role.casefold() == REC_HEALTHCARE_ADMINISTRATOR.casefold()
               for role in roles):
        return assignment.target_eligible(actor, target, roles) and (
            not isinstance(site_catalog, Mapping)
            or set(site_catalog) not in (assignment.PHARMACY_RELEASE_KEYS, assignment.PHARMACY_READER_RELEASE_KEYS)
            or (
                assignment.release_catalog_matches(site_catalog)
                and bool(assignment.assignment_allowed_keys(roles, site_catalog))
            )
        )
    return (
        REC_HEALTHCARE_ADMINISTRATOR in roles
        and isinstance(actor, str) and bool(actor)
        and isinstance(target, str) and bool(target) and target == target.strip()
        and actor != target and target.casefold() not in {"administrator", "guest"}
        and bool(assignment.assignment_allowed_keys(roles, site_catalog))
    )


def lock_assignment_database_facts(
    connection,
    *,
    actor,
    target,
    target_version,
    site_catalog,
    tables=TABLES,
):
    """Lock and compare target, signed-in actor, role and permission-table facts.

    The caller owns the active transaction and must commit or roll it back.
    Locks remain held until then. A matching result is still *not* complete
    authorization: non-DB config and hooks require separate attestations.
    """
    if (
        not isinstance(actor, str) or not actor or actor != actor.strip()
        or not isinstance(target, str) or not target or target != target.strip()
        or actor == target
        or not isinstance(target_version, str) or not target_version
        or actor in ("Administrator", "Guest")
        or not isinstance(site_catalog, Mapping)
    ):
        raise AssignmentFreshnessUnavailable("assignment inputs are not reviewable")

    site_catalog = dict(site_catalog)
    if not assignment.release_catalog_matches(site_catalog):
        return _result(False, False, False, False, (), {}, False)
    permission_role_names = {definition["role"] for definition in site_catalog.values()}

    table_names = {
        key: getattr(tables, key, None)
        for key in ("users", "user_roles", "roles", "permissions", "custom_permissions")
    }
    if any(
        not isinstance(name, str) or _IDENTIFIER.fullmatch(name) is None
        for name in table_names.values()
    ):
        raise AssignmentFreshnessUnavailable("assignment table identity is invalid")

    cursor = None
    try:
        cursor = connection.cursor()
        _require_repeatable_read_transaction(cursor)

        for table in table_names.values():
            cursor.execute(
                "SELECT ENGINE FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name = %s",
                (table,),
            )
            engine = cursor.fetchone()
            if not engine or str(engine[0]).casefold() != "innodb":
                raise AssignmentFreshnessUnavailable(
                    "assignment table is missing or is not InnoDB"
                )

        users = _quoted(table_names["users"])
        user_roles = _quoted(table_names["user_roles"])
        roles = _quoted(table_names["roles"])
        permissions = _quoted(table_names["permissions"])
        custom_permissions = _quoted(table_names["custom_permissions"])

        _require_index(cursor, table_names["user_roles"], "parent")
        _require_primary(cursor, table_names["custom_permissions"])
        _require_primary(cursor, table_names["permissions"])

        principals = sorted((actor, target))
        cursor.execute(
            f"SELECT name, modified, enabled, user_type FROM {users} "
            "WHERE name IN (%s, %s) ORDER BY name FOR UPDATE",
            tuple(principals),
        )
        accounts = {
            row["name"]: row
            for row in _fetch_dicts(cursor)
        }
        if set(accounts) != set(principals):
            return _result(False, False, False, False, (), {}, False)

        cursor.execute(
            f"SELECT parent, parentfield, role FROM {user_roles} "
            "WHERE parent IN (%s, %s) AND parenttype = %s "
            "ORDER BY parent, role LIMIT 257 FOR UPDATE",
            (*principals, "User"),
        )
        grants = _fetch_dicts(cursor)
        if len(grants) > 256:
            raise AssignmentFreshnessUnavailable("User role rows crossed the lock budget")
        principal_roles = {name: [] for name in principals}
        for grant in grants:
            if (
                grant["parent"] not in principal_roles or grant["parentfield"] != "roles"
                or not isinstance(grant["role"], str) or not grant["role"]
                or grant["role"] != grant["role"].strip()
            ):
                raise AssignmentFreshnessUnavailable(
                    "unexpected User role row crossed the lock boundary"
                )
            principal_roles[grant["parent"]].append(grant["role"])

        target_account = accounts[target]
        target_roles = tuple(principal_roles[target])
        target_matches = (
            str(target_account["modified"]) == target_version
            and target_account["enabled"] == 1
            and target_account["user_type"] == "System User"
            and len(target_roles) == len(set(target_roles))
            and assignment_target_matches(actor, target, target_roles, site_catalog)
        )

        actor_account = accounts[actor]
        actor_roles = tuple(principal_roles[actor])
        actor_matches = (
            actor_account["enabled"] == 1
            and actor_account["user_type"] == "System User"
            and bool(actor_roles) and len(actor_roles) == len(set(actor_roles))
        )

        required_role_names = sorted(
            permission_role_names
            | set(actor_roles)
            | set(target_roles)
        )
        cursor.execute(
            f"SELECT name, disabled, desk_access, is_custom, restrict_to_domain, owner FROM {roles} "
            f"WHERE name IN ({', '.join(['%s'] * len(required_role_names))}) "
            "ORDER BY name FOR UPDATE",
            tuple(required_role_names),
        )
        role_rows = _fetch_dicts(cursor)
        role_state = {row["name"]: row for row in role_rows}
        if set(role_state) != set(required_role_names):
            return _result(
                target_matches, False, False, False, target_roles, {}, False,
            )
        if any(
            row["disabled"] != 0 or (
                row["name"] in permission_role_names and row["desk_access"] != 0
            )
            for row in role_rows
        ):
            role_catalog_matches = False
        else:
            role_catalog_matches = True

        # Bound and shared-lock the entire primary index of both permission
        # tables. Under REPEATABLE READ, verified next-key locks cover existing
        # rows and insertion gaps, including a currently empty/supremum range.
        # These caps are sized above the supplied UAT oracle (about 1,712
        # DocPerm / 79 Custom DocPerm rows); oversized tables fail closed.
        standard_rows = lock_bounded_primary_rows(
            cursor, table_names["permissions"], cap=MAX_DOCPERM_ROWS,
        )
        custom_rows = lock_bounded_primary_rows(
            cursor, table_names["custom_permissions"],
            cap=MAX_CUSTOM_DOCPERM_ROWS,
        )
        resolved_catalog = _resolved_verified_catalog(standard_rows, custom_rows, site_catalog)
        catalog_matches = bool(
            role_catalog_matches
            and resolved_catalog == {
                key: (definition["role"],) for key, definition in site_catalog.items()
            }
        )
        matches = target_matches and actor_matches and catalog_matches
        result = _result(
            target_matches, actor_matches, catalog_matches, matches,
            target_roles, resolved_catalog, True,
        )
        user_permissions = tuple(row for row in custom_rows if row["parent"] == "User")
        result.update(
            actor=actor, target=target, actor_roles=actor_roles,
            permission_rows=(standard_rows, custom_rows),
            role_rows=role_state,
            user_permissions=user_permissions or tuple(
                row for row in standard_rows if row["parent"] == "User"
            ),
        )
        return result
    except AssignmentFreshnessUnavailable:
        raise
    except Exception as exc:
        raise AssignmentFreshnessUnavailable(
            "database facts could not be locked and verified"
        ) from exc
    finally:
        if cursor is not None:
            cursor.close()


def lock_assignment_native_policy_facts(connection, *, actor, target):
    """Read scoped policy/hook facts with next-key locks on the same transaction."""
    with connection.cursor() as cursor:
        _require_repeatable_read_transaction(cursor)
        for table in (
            "tabUser Permission", "tabPermission Type", "tabEmployee",
            "tabContact", "tabDynamic Link", "tabDocField", "tabProperty Setter",
            "tabCustom Field",
        ):
            cursor.execute(
                "SELECT ENGINE FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name = %s",
                (table,),
            )
            engine = cursor.fetchone()
            if not engine or str(engine[0]).casefold() != "innodb":
                raise AssignmentFreshnessUnavailable("native policy table is not InnoDB")

        rules = _lock_native_policy_range(cursor, "tabUser Permission", "user", actor)
        _require_primary(cursor, "tabPermission Type")
        types = lock_bounded_primary_rows(cursor, "tabPermission Type", cap=128)
        # The pinned Employee definition does not guarantee a user_id index.
        # Project only the comparison, using the same collation as the hook.
        _require_primary(cursor, "tabEmployee")
        cursor.execute(
            "SELECT user_id = %s FROM `tabEmployee` FORCE INDEX (PRIMARY) "
            "ORDER BY name LIMIT 2049 LOCK IN SHARE MODE",
            (target,),
        )
        employees = cursor.fetchall()
        if len(employees) > 2048:
            raise AssignmentFreshnessUnavailable("Employee scan exceeds bound")
        contacts = _lock_native_policy_range(cursor, "tabContact", "email_id", target)
        portal_linked = False
        for contact in contacts:
            links = _lock_native_policy_range(
                cursor, "tabDynamic Link", "parent", contact["name"]
            )
            portal_linked |= any(
                link["parenttype"] == "Contact" and link["parentfield"] == "links"
                and link["link_doctype"] in ("Customer", "Supplier", "Student", "Guardian")
                for link in links
            )
        return {
            "user_permission_rules": rules,
            "custom_permission_types": tuple(
                (row["name"], row["doc_type"], row["perm_type"], row["docstatus"])
                for row in types
            ),
            "employee_linked": any(row[0] for row in employees),
            "portal_linked": portal_linked,
            "role_fields_match": _locked_native_role_fields_match(cursor),
        }


def _locked_native_role_fields_match(cursor):
    for doctype, fieldname, expected in (
        ("User", "roles", ("Table", "Has Role", 1, 1)),
        ("Has Role", "role", ("Link", "Role", 0, 0)),
    ):
        fields = _lock_native_policy_range(cursor, "tabDocField", "parent", doctype)
        if [
            (row["fieldtype"], row["options"], row["permlevel"], row["read_only"])
            for row in fields if row["fieldname"] == fieldname
        ] != [expected]:
            return False
        custom = _lock_native_policy_range(cursor, "tabCustom Field", "dt", doctype)
        setters = _lock_native_policy_range(cursor, "tabProperty Setter", "doc_type", doctype)
        if any(row["fieldname"] == fieldname for row in custom) or any(
            (row["doctype_or_field"] == "DocField" and row["field_name"] == fieldname
             and row["property"] in ("fieldname", "fieldtype", "options", "permlevel", "read_only"))
            or (row["doctype_or_field"] == "DocType"
                and row["property"] in ("fields", "permissions", "istable", "issingle"))
            for row in setters
        ):
            return False
    return True


def _lock_native_policy_range(cursor, table, column, value):
    index = _require_index(cursor, table, column)
    cursor.execute(
        f"SELECT * FROM {_quoted(table)} FORCE INDEX ({_quoted(index)}) "
        f"WHERE {_quoted(column)} = %s LIMIT 129 LOCK IN SHARE MODE",
        (value,),
    )
    rows = _fetch_dicts(cursor)
    if len(rows) > 128:
        raise AssignmentFreshnessUnavailable("native policy range exceeds bound")
    return rows


def lock_bounded_primary_rows(cursor, table, *, cap):
    """Shared-lock a complete bounded PRIMARY-index scan in active RR txn.

    MariaDB's real independent-connection tests cover record and gap locks.
    The scan holds shared locks until the caller ends its transaction, so
    competing permission writes may wait for the full Owner request.
    """
    quoted = _quoted(table)
    table_cap = (
        MAX_CUSTOM_DOCPERM_ROWS
        if (
            table == TABLES.custom_permissions
            or table.casefold().endswith("custom_docperm")
            or table.casefold().endswith("custom docperm")
        )
        else MAX_DOCPERM_ROWS
    )
    if (
        type(cap) is not int or cap <= 0 or cap > table_cap
    ):
        raise AssignmentFreshnessUnavailable("permission scan cap is invalid")
    _require_repeatable_read_transaction(cursor)
    cursor.execute(
        f"SELECT * FROM {quoted} FORCE INDEX (PRIMARY) "
        f"ORDER BY name LIMIT {cap + 1} LOCK IN SHARE MODE"
    )
    rows = _fetch_dicts(cursor)
    if len(rows) > cap:
        raise AssignmentFreshnessUnavailable(
            f"{table} exceeds bounded permission scan cap"
        )
    return rows


def _resolved_verified_catalog(standard_rows, custom_rows, site_catalog):
    custom_doctypes = {
        row.get("parent") for row in custom_rows
        if isinstance(row.get("parent"), str)
    }
    resolved = {}
    for key in sorted(site_catalog):
        role = assignment.REVIEWED_CATALOG[key]["role"]
        expected_doctypes = set(
            assignment.REVIEWED_CATALOG[key]["permissions"]
        )
        role_rows = [
            row for row in (*standard_rows, *custom_rows)
            if isinstance(row.get("role"), str) and row["role"].casefold() == role.casefold()
        ]
        if any(
            row["role"] != role or not isinstance(row.get("parent"), str)
            or row.get("parent") not in expected_doctypes
            for row in role_rows
        ):
            return {}
        current = [
            row for row in custom_rows if row.get("role") == role
        ] + [
            row for row in standard_rows
            if row.get("role") == role and row.get("parent") not in custom_doctypes
        ]
        normalized = []
        for row in current:
            permission = assignment.normalize_native_permission_row(
                role, row, tuple(sorted(assignment.KNOWN_PERMISSION_FLAGS)),
            )
            if permission is None:
                return {}
            normalized.append(permission)
        effective = assignment.effective_role_definition(role, normalized)
        if effective != assignment.REVIEWED_CATALOG[key]["permissions"]:
            return {}
        resolved[key] = (role,)
    return resolved


def _result(target_matches, actor_matches, catalog_matches, matches,
            target_roles, catalog, catalog_serialized):
    return {
        "target_version_matches": target_matches,
        "actor_account_matches": actor_matches,
        "catalog_matches": catalog_matches,
        "catalog_serialized": catalog_serialized,
        "database_facts_match": matches,
        "target_roles": tuple(target_roles),
        "catalog": dict(catalog),
        "proof_status": "database_facts_only",
        "native_policy_gate": "closed_unattested",
        "native_policy_attested": False,
        "unproven_sources": UNPROVEN_SOURCES,
    }


def _fetch_dicts(cursor):
    names = [column[0] for column in cursor.description]
    rows = cursor.fetchall()
    return [
        dict(row) if isinstance(row, Mapping) else dict(zip(names, row))
        for row in rows
    ]


def _require_index(cursor, table, first_column):
    cursor.execute(f"SHOW INDEX FROM {_quoted(table)}")
    indexes = {}
    for row in _fetch_dicts(cursor):
        indexes.setdefault(row["Key_name"], []).append(
            (int(row["Seq_in_index"]), row["Column_name"])
        )
    matches = [
        name for name, columns in indexes.items()
        if sorted(columns)[0] == (1, first_column)
    ]
    if not matches:
        raise AssignmentFreshnessUnavailable(
            f"{table} has no index beginning with {first_column}"
        )
    return sorted(matches)[0]


def _require_repeatable_read_transaction(cursor):
    cursor.execute(
        "SELECT @@SESSION.tx_isolation, @@SESSION.autocommit, "
        "@@SESSION.in_transaction"
    )
    isolation, autocommit, in_transaction = cursor.fetchone()
    if (
        str(isolation).upper() != "REPEATABLE-READ"
        or autocommit not in (0, False)
        or in_transaction not in (1, True)
    ):
        raise AssignmentFreshnessUnavailable(
            "connection is not in an active repeatable-read transaction"
        )


def _require_primary(cursor, table):
    if _require_index(cursor, table, "name") != "PRIMARY":
        raise AssignmentFreshnessUnavailable(
            f"{table} has no primary key beginning with name"
        )


def _quoted(identifier):
    if not isinstance(identifier, str) or _IDENTIFIER.fullmatch(identifier) is None:
        raise AssignmentFreshnessUnavailable("unsafe SQL identifier")
    return f"`{identifier}`"
