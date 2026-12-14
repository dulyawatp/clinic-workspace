"""Unwired Tx B native authority parity for the dedicated U1 tester."""

from collections import Counter
from collections.abc import Mapping


_U1_ACTOR = "rec-add-patient-uat@example.invalid"
_U1_ROLE = "Clinic UAT Reception Registration"
_PATIENT = "Patient"
_FLAGS = (
    "if_owner", "select", "read", "write", "create", "delete", "submit", "cancel",
    "amend", "print", "email", "report", "import", "export", "share", "mask", "impersonate",
)
_GRANT_FIELDS = ("role", "permlevel", *_FLAGS)
_ACL_LIMIT = 33


def _locked_rows(frappe, doctype, filters, fields, limit):
    rows = frappe.db.get_values(
        doctype, filters, fields, as_dict=True, cache=False, for_update=True,
        wait=False, order_by=None, limit=limit,
    )
    if not isinstance(rows, (list, tuple)) or len(rows) > limit:
        raise ValueError
    return rows


def _grant_shapes(rows, roles):
    if not isinstance(rows, (list, tuple)) or len(rows) >= _ACL_LIMIT:
        raise ValueError
    grants = Counter()
    for row in rows:
        role = row.get("role")
        if not isinstance(role, str) or not role:
            raise ValueError
        if role not in roles:
            continue
        level = row.get("permlevel")
        flags = tuple(row.get(flag) for flag in _FLAGS)
        if (
            type(level) is not int or level < 0
            or any(type(value) is not int or value not in (0, 1) for value in flags)
        ):
            raise ValueError
        grants[(role, level, flags)] += 1
    return grants


def _owner_shape(values, *, is_owner):
    if not isinstance(values, Mapping):
        return False
    owner = values.get("if_owner")
    return (
        values.get("has_if_owner_enabled") is True
        and type(values.get("read")) is int and values["read"] == 1
        and type(values.get("select")) is int and values["select"] == 0
        and isinstance(owner, Mapping)
        and type(owner.get("read")) is int and owner["read"] == int(is_owner)
        and ("select" not in owner or (type(owner["select"]) is int and owner["select"] == 0))
    )


def registration_native_authority_current(gateway, context) -> bool:
    """Check Tx B ACL parity after caller's live selected-REC/role proof.

    Caller owns actor/session binding, already locked User/Has Role, and
    installed runtime and lock proof. This is not document insert/list proof.
    """
    try:
        actor = context.actor
        frappe = gateway.frappe
        if actor != _U1_ACTOR or context.owner_only is not True or frappe.session.user != actor:
            return False
        for doctype, filters in (
            ("User Permission", {"user": actor}),
            ("DocShare", {"share_doctype": _PATIENT, "user": actor}),
            ("DocShare", {"share_doctype": _PATIENT, "everyone": 1}),
        ):
            if _locked_rows(frappe, doctype, filters, "name", 1):
                return False
        permissions = frappe.permissions.get_user_permissions(actor)
        if not isinstance(permissions, Mapping) or permissions:
            return False

        roles = frappe.get_roles(actor)
        if (
            not isinstance(roles, (list, tuple))
            or any(not isinstance(role, str) or not role for role in roles)
            or _U1_ROLE not in roles
        ):
            return False
        # Use a locking read as the current anchor; fresh metadata itself can
        # still observe an earlier consistent snapshot on this connection.
        fields = ("parent", *_GRANT_FIELDS)
        active = _locked_rows(frappe, "Custom DocPerm", {"parent": _PATIENT}, fields, _ACL_LIMIT)
        if any(
            not isinstance(row, Mapping) or set(row) != set(fields) or row["parent"] != _PATIENT
            for row in active
        ):
            return False
        fresh = frappe.get_meta(_PATIENT, cached=False)
        cached = frappe.get_meta(_PATIENT)
        if fresh.name != _PATIENT or cached.name != _PATIENT:
            return False
        grants = _grant_shapes(active, roles)
        if (
            not grants
            or grants != _grant_shapes(fresh.permissions, roles)
            or grants != _grant_shapes(cached.permissions, roles)
        ):
            return False

        # Pinned get_role_permissions uses (meta.name, user, bool(is_owner)).
        cache = frappe.local.role_permissions
        if not isinstance(cache, dict):
            return False
        for is_owner in (False, True):
            cache.pop((_PATIENT, actor, is_owner), None)
        for is_owner in (False, True):
            values = frappe.permissions.get_role_permissions(cached, user=actor, is_owner=is_owner)
            if cache.get((_PATIENT, actor, is_owner)) is not values or not _owner_shape(
                values, is_owner=is_owner
            ):
                return False
        return frappe.has_permission(_PATIENT, ptype="create", user=actor) is True
    except Exception:
        return False
