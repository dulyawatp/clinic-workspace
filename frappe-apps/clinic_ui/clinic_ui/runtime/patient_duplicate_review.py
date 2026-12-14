"""Fail-closed, bounded native Patient contact duplicate review."""

from collections.abc import Mapping
from datetime import datetime

from clinic_ui.core.patient_duplicate_lookup import contact_criteria, email_matches
from clinic_ui.core.patient_write import MAX_PATIENT_ID_LENGTH
from clinic_ui.core.text import is_valid_text


class DuplicateReviewUnavailable(Exception):
    """Generic failure for an incomplete or unauthorized duplicate review."""


def _unavailable():
    raise DuplicateReviewUnavailable("duplicate review unavailable") from None


def _mask_name(value):
    if not isinstance(value, str) or not value.strip():
        return "•••"
    parts = value.strip().split()
    return " ".join(part[:1] + "•••" for part in parts)


def _mask_mobile(value):
    if not isinstance(value, str) or len(value) < 4:
        return "••••"
    return "••••" + value[-4:]


def _mask_email(value):
    if not isinstance(value, str) or "@" not in value:
        return "•••"
    local, domain = value.strip().split("@", 1)
    return (local[:1] or "•") + "•••@" + (domain[:1] or "•") + "•••"


def _check_policy(frappe, fields, arms, *, owner_only=False):
    user = getattr(getattr(frappe, "session", None), "user", None)
    if not isinstance(user, str) or user in ("Guest", "Administrator") or not user:
        _unavailable()
    if owner_only and (
        not user.isascii()
        or user != user.lower()
        or user != user.strip()
        or any(ord(character) <= 32 or ord(character) == 127 for character in user)
    ):
        _unavailable()
    try:
        meta = frappe.get_meta("Patient")
        roles = frappe.permissions.get_role_permissions(meta, user=user, is_owner=False)
        if owner_only:
            if (
                not isinstance(roles, dict)
                or type(roles.get("read")) is not int
                or roles.get("read") != 1
                or roles.get("has_if_owner_enabled") is not True
                or type(roles.get("select")) is not int
                or roles.get("select") != 0
            ):
                _unavailable()
            owner_permissions = roles.get("if_owner")
            if (
                not isinstance(owner_permissions, dict)
                or type(owner_permissions.get("read")) is not int
                or owner_permissions.get("read") != 0
                or (
                    "select" in owner_permissions
                    and (
                        type(owner_permissions.get("select")) is not int
                        or owner_permissions.get("select") != 0
                    )
                )
            ):
                _unavailable()
        elif not roles.get("read") or "read" in roles.get("if_owner", {}):
            _unavailable()
        if not owner_only and not frappe.has_permission("Patient", ptype="read", user=user):
            _unavailable()
        if not frappe.has_permission("Patient", ptype="create", user=user):
            _unavailable()
        permissions = frappe.permissions.get_user_permissions(user)
        if owner_only:
            if not isinstance(permissions, Mapping) or permissions:
                _unavailable()
        if not owner_only and permissions and any(
            frappe.permissions.get_allowed_docs_for_doctype(rules, doctype)
            for rules in permissions.values()
            for doctype in ("Patient", "*")
        ):
            _unavailable()
        if owner_only:
            get_shared = getattr(getattr(frappe, "share", None), "get_shared", None)
            if not callable(get_shared):
                _unavailable()
            shares = get_shared("Patient", user=user, rights=["read"], limit=1)
            if not isinstance(shares, (dict, list, tuple)) or shares:
                _unavailable()
        for hook in ("has_permission", "permission_query_conditions",
                     "override_doctype_class", "extend_doctype_class"):
            entries = frappe.get_hooks(hook, default={})
            if not isinstance(entries, dict) or entries.get("Patient") or entries.get("*"):
                _unavailable()
        if frappe.db.exists("Server Script", {
            "reference_doctype": "Patient", "script_type": "Permission Query", "disabled": 0,
        }):
            _unavailable()
        readable_levels = meta.get_permlevel_access("read", user=user)
        if not isinstance(readable_levels, (list, tuple, set)):
            _unavailable()
        masked_fields = meta.get_masked_fields()
        if not isinstance(masked_fields, (list, tuple)):
            _unavailable()
        masked_names = {
            getattr(field, "fieldname", None)
            for field in masked_fields
        }
        for field in ("patient_name", *(arm[0] for arm in arms)):
            definition = meta.get_field(field)
            if definition is None:
                _unavailable()
            level = getattr(definition, "permlevel", None)
            if not isinstance(level, int) or level not in readable_levels or field in masked_names:
                _unavailable()
    except DuplicateReviewUnavailable:
        raise
    except Exception:
        _unavailable()
    return user


def _mask_contact(field, value):
    return _mask_mobile(value) if field == "mobile" else _mask_email(value)


def review_native_contacts(frappe, fields, *, owner_only=False):
    """Return advisory masked candidates after a complete native permission review."""
    return _review_native_contacts(frappe, fields, owner_only=owner_only, with_generation=False)


def review_native_contacts_with_generation(frappe, fields):
    """Return masked candidates with exact, verified native creation times."""
    return _review_native_contacts(frappe, fields, owner_only=False, with_generation=True)


def require_current_generation(frappe, name, generation):
    """Require exact native generation after the caller has checked document Read."""
    if type(generation) is not datetime or generation.tzinfo is not None:
        _unavailable()
    current = frappe.db.get_value(
        "Patient", {"name": name}, ["name", "creation"],
        as_dict=True, cache=False, order_by=None,
    )
    if not isinstance(current, Mapping) or current.get("name") != name:
        _unavailable()
    creation = current.get("creation")
    if type(creation) is not datetime or creation.tzinfo is not None or creation != generation:
        _unavailable()


def _review_native_contacts(frappe, fields, *, owner_only, with_generation):
    try:
        if type(owner_only) is not bool:
            _unavailable()
        arms = contact_criteria(fields)
        user = _check_policy(frappe, fields, arms, owner_only=owner_only)
        if getattr(getattr(frappe, "conf", None), "db_type", None) != "mariadb":
            _unavailable()
        results = {}
        generations = {}
        for field, operator, value in arms:
            projection = ["name", "patient_name", field]
            if with_generation:
                projection.append("creation")
            query = frappe.get_list(
                "Patient",
                fields=projection,
                filters={field: [operator, value]},
                order_by=f"{field} asc",
                limit=6,
                run=False,
            )
            if owner_only:
                from frappe.query_builder.functions import Cast_

                owner = frappe.qb.DocType("Patient").owner
                query = query.where(Cast_(owner, "BINARY") == user)
            sql, params = query.walk()
            connection = getattr(frappe.db, "_conn", None)
            if connection is None:
                _unavailable()
            cursor = connection.cursor()
            try:
                cursor.execute("SET STATEMENT max_statement_time=1 FOR " + sql, params)
                rows = cursor.fetchall()
            finally:
                cursor.close()
            if len(rows) > 5:
                _unavailable()
            for row in rows:
                if not isinstance(row, tuple) or len(row) != (4 if with_generation else 3):
                    _unavailable()
                name, patient_name, stored = row[:3]
                if not isinstance(name, str) or not name or name != name.strip():
                    _unavailable()
                if with_generation and (
                    not is_valid_text(name, MAX_PATIENT_ID_LENGTH)
                    or not isinstance(patient_name, str)
                    or not isinstance(stored, str)
                ):
                    _unavailable()
                if not frappe.has_permission("Patient", ptype="read", doc=name, user=user):
                    _unavailable()
                if with_generation:
                    generation = row[3]
                    require_current_generation(frappe, name, generation)
                    if generations.setdefault(name, generation) != generation:
                        _unavailable()
                if field == "email":
                    if not email_matches(stored, fields.get("email")):
                        continue
                elif stored not in value:
                    _unavailable()
                candidate = results.setdefault(name, {"_fields": {}, "name": patient_name})
                candidate["_fields"][field] = stored
                if len(results) > 5:
                    _unavailable()
        ordered = sorted(results.items(), key=lambda item: (0 if "mobile" in item[1]["_fields"] else 1, item[0]))
        output = []
        for name, candidate in ordered:
            matching = candidate["_fields"]
            reason = "both" if len(matching) > 1 else next(iter(matching))
            contact_field = "mobile" if "mobile" in matching else "email"
            output.append({
                "patient_id": name,
                "patient_name": _mask_name(candidate["name"]),
                "contact": _mask_contact(contact_field, matching[contact_field]),
                "reason": reason,
            })
            if with_generation:
                output[-1]["generation"] = generations[name]
        return tuple(output)
    except DuplicateReviewUnavailable:
        raise
    except Exception:
        _unavailable()
