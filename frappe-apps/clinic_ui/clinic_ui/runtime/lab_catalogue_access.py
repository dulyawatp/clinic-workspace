"""Current-authority evidence for the read-only external Lab catalogue.

Nothing here grants access. Each check either proves a fact from the caller's
own current native state, refuses it, or reports that the mandatory lookup
itself failed (a transient, sanitized outcome). Three independent pieces of
evidence are required before any match or detail may be disclosed:

- the session roles cached in this request must equal the fresh stored
  ``Has Role`` rows plus the framework's implicit roles, so a revoked or newly
  granted role fails closed even when the selected workspace is unchanged;
- one exact current company must be provable (the reviewed single-company
  probe), because company scope is what makes the native list and price
  evidence complete;
- every projected field (and, for name-only references, level-0 authority)
  must be corroborated from two independent Meta
  snapshots — the ordinary one this request already uses and a fresh,
  non-publishing ``load_meta`` — with identical fieldnames, permlevels and mask
  flags, a native permission list, no mask on any projected field and a
  non-owner-conditional read grant for the caller's own roles at the field's own
  permlevel. No cache is cleared, published or otherwise mutated.
"""

from collections.abc import Mapping

from clinic_ui.core.owner_clinic_role_assignment import native_permission_mapping
from clinic_ui.core.policy import AUTOMATIC_FRAMEWORK_ROLES
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import staff_access
from clinic_ui.runtime.staff_creation_freshness import (
    _IMPLICIT_ROLES,
    _acl_projection,
    _role_set,
    _supports_custom_overlay,
)

TEMPLATE_DOCTYPE = "Lab Test Template"
ITEM_DOCTYPE = "Item"
PRICE_DOCTYPE = "Item Price"
PRICE_LIST_DOCTYPE = "Price List"
DEPARTMENT_DOCTYPE = "Medical Department"
UOM_DOCTYPE = "UOM"
CURRENCY_DOCTYPE = "Currency"
SETTINGS_DOCTYPE = "Selling Settings"
COMPANY_DOCTYPE = "Company"

SUPPORTED_TEMPLATE_TYPE = "No Result"

TEMPLATE_FIELDS = (
    "lab_test_name", "lab_test_code", "department", "disabled",
    "lab_test_template_type", "is_billable", "item",
)
# Eligibility only: the unit serves pricing, so a masked/hidden unit must
# suppress the price, never the authorized master record.
ITEM_FIELDS = ("item_code", "is_stock_item", "is_sales_item", "disabled")
ITEM_UOM_FIELDS = ("stock_uom",)
PRICE_FIELDS = (
    "item_code", "price_list", "price_list_rate", "valid_from", "valid_upto",
    "currency", "uom", "selling", "customer", "supplier", "batch_no", "packing_unit",
)
PRICE_LIST_FIELDS = ("currency", "selling", "enabled")
SETTINGS_FIELDS = ("selling_price_list",)
COMPANY_FIELDS = ("is_group",)

# Every document the response depends on, including the name-only references:
# an empty projected field list still requires fresh level-0 read authority.
MASTER_REQUIREMENTS = (
    (TEMPLATE_DOCTYPE, TEMPLATE_FIELDS),
    (ITEM_DOCTYPE, ITEM_FIELDS),
    (DEPARTMENT_DOCTYPE, ()),
    (COMPANY_DOCTYPE, COMPANY_FIELDS),
)
PRICE_REQUIREMENTS = (
    (PRICE_DOCTYPE, PRICE_FIELDS),
    (PRICE_LIST_DOCTYPE, PRICE_LIST_FIELDS),
    (SETTINGS_DOCTYPE, SETTINGS_FIELDS),
    (ITEM_DOCTYPE, ITEM_UOM_FIELDS),
    (UOM_DOCTYPE, ()),
    (CURRENCY_DOCTYPE, ()),
)

USER_PERMISSION_DOCTYPE = "User Permission"
_USER_PERMISSION_FIELDS = (
    "allow", "for_value", "applicable_for", "is_default", "hide_descendants",
)
_MAX_USER_PERMISSIONS = 64

_ACL_READ = 3
_ACL_IF_OWNER = 2


class LookupUnavailable(Exception):
    """A mandatory native lookup failed; the caller reports a sanitized 503."""


def _fresh_meta(doctype):
    """Load an independent Meta without publishing it through ``get_meta``."""

    from frappe.model.meta import load_meta

    return load_meta(doctype)


def company(gateway):
    """The one proven current company, or ``None`` when it is not provable."""

    try:
        name = staff_access.single_company(gateway)
    except Exception as exc:
        raise LookupUnavailable() from exc
    return name if is_wire_safe_text(name) else None


def roles_current(gateway):
    """True only when the cached roles equal the fresh stored roles + implicit."""

    try:
        frappe = gateway.frappe
        actor = frappe.session.user
        if not is_wire_safe_text(actor):
            return False
        native = _role_set(frappe.get_roles(actor))
    except ValueError:
        return False
    except LookupUnavailable:
        raise
    except Exception as exc:
        raise LookupUnavailable() from exc
    try:
        stored = gateway.fresh_user_roles(actor)
    except Exception as exc:
        raise LookupUnavailable() from exc
    if not isinstance(stored, tuple):
        raise LookupUnavailable()
    try:
        stored_roles = _role_set(stored)
    except ValueError:
        return False
    if native.intersection(AUTOMATIC_FRAMEWORK_ROLES) != _IMPLICIT_ROLES:
        return False
    return native == stored_roles | _IMPLICIT_ROLES


def _relevant_allows():
    return frozenset(
        doctype for doctype, _ in (*MASTER_REQUIREMENTS, *PRICE_REQUIREMENTS)
    )


def _nested(gateway, doctype):
    """True only when the allowed doctype proves a nested-set expansion."""

    try:
        meta = gateway.frappe.get_meta(doctype)
        nested = getattr(meta, "is_nested_set", None)
        if not callable(nested):
            return False
        return bool(nested())
    except Exception as exc:
        raise LookupUnavailable() from exc


def _cached_user_rules(cached, relevant):
    if not isinstance(cached, Mapping):
        return None
    rules = set()
    for allow, entries in cached.items():
        if allow not in relevant:
            continue
        if not isinstance(entries, (list, tuple)):
            return None
        for entry in entries:
            if not isinstance(entry, Mapping):
                return None
            doc, applicable = entry.get("doc"), entry.get("applicable_for")
            if not is_wire_safe_text(doc):
                return None
            if applicable is not None and not is_wire_safe_text(applicable):
                return None
            rules.add((allow, doc, applicable))
    return rules


def _stored_user_rules(gateway, relevant):
    frappe = gateway.frappe
    try:
        rows = frappe.db.get_values(
            USER_PERMISSION_DOCTYPE,
            {"user": frappe.session.user},
            list(_USER_PERMISSION_FIELDS),
            limit=_MAX_USER_PERMISSIONS + 1,
        )
    except Exception as exc:
        raise LookupUnavailable() from exc
    if not isinstance(rows, (list, tuple)) or len(rows) > _MAX_USER_PERMISSIONS:
        return None
    rules = set()
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != len(_USER_PERMISSION_FIELDS):
            return None
        allow, value, applicable = row[0], row[1], row[2]
        if allow not in relevant:
            continue
        if not is_wire_safe_text(allow) or not is_wire_safe_text(value):
            return None
        if applicable is not None and not is_wire_safe_text(applicable):
            return None
        rules.add((allow, value, applicable))
    return rules


def user_permissions_current(gateway):
    """Read-only corroboration of the cached native User Permission view.

    The pinned ``get_user_permissions`` returns whatever sits in
    ``frappe.cache.hget("user_permissions", user)``, so a revoked or added rule
    can stay invisible to every native list/has_permission call. The stored rows
    are compared with that cached projection for the doctypes this surface reads:
    every stored rule must be present, and a cached rule the table no longer has
    fails unless its doctype can expand natively (nested set). A scoped user is
    not refused for having restrictions — only a demonstrably stale cache is. No
    write, lock or cache mutation is performed; an empty cache is current by
    definition because the native check rebuilds it from the stored rows.
    """

    frappe = gateway.frappe
    actor = frappe.session.user
    if not is_wire_safe_text(actor):
        return False
    try:
        cached = frappe.cache.hget("user_permissions", actor)
    except Exception as exc:
        raise LookupUnavailable() from exc
    if cached is None:
        return True
    relevant = _relevant_allows()
    cached_rules = _cached_user_rules(cached, relevant)
    stored_rules = _stored_user_rules(gateway, relevant)
    if cached_rules is None or stored_rules is None:
        return False
    if not stored_rules.issubset(cached_rules):
        return False
    for allow, _value, _applicable in cached_rules - stored_rules:
        if not _nested(gateway, allow):
            return False
    return True


def _masked_names(meta):
    """Validated mask fieldnames, or ``None`` when the native list is unusable."""

    try:
        masked = meta.get_masked_fields()
    except Exception as exc:
        raise LookupUnavailable() from exc
    if not isinstance(masked, (list, tuple)):
        return None
    names = set()
    for item in masked:
        name = getattr(item, "fieldname", None)
        if not is_wire_safe_text(name):
            return None
        names.add(name)
    return names


def _read_levels(permissions, roles, doctype):
    try:
        rows = [native_permission_mapping(row) for row in permissions]
    except Exception as exc:
        raise LookupUnavailable() from exc
    if any(row is None or row.get("parent") != doctype for row in rows):
        return None
    try:
        acl = _acl_projection(rows, roles)
    except ValueError:
        return None
    except Exception as exc:
        raise LookupUnavailable() from exc
    return {
        row[1] for row in acl
        if row[_ACL_IF_OWNER] == 0 and row[_ACL_READ] == 1
    }


def fields_current(gateway, doctype, fields):
    """Corroborate ordinary and fresh Meta evidence for the projected fields."""

    frappe = gateway.frappe
    try:
        meta = frappe.get_meta(doctype)
        current = _fresh_meta(doctype)
    except Exception as exc:
        raise LookupUnavailable() from exc
    if meta is None or current is None or current is meta:
        return False
    if getattr(meta, "name", None) != doctype or getattr(current, "name", None) != doctype:
        return False
    if not _supports_custom_overlay(frappe, doctype, current):
        return False
    if not isinstance(getattr(current, "permissions", None), (list, tuple)):
        return False
    masked = _masked_names(meta)
    fresh_masked = _masked_names(current)
    if masked is None or fresh_masked is None:
        return False
    if not set(fields).isdisjoint(masked) or not set(fields).isdisjoint(fresh_masked):
        return False
    try:
        roles = _role_set(frappe.get_roles(frappe.session.user))
    except ValueError:
        return False
    except Exception as exc:
        raise LookupUnavailable() from exc
    levels = _read_levels(current.permissions, roles, doctype)
    # Fresh level-0 authority is required even when nothing is projected: a
    # name-only reference (Medical Department, UOM, Currency) is still a read.
    if not levels or 0 not in levels:
        return False
    for name in fields:
        first, second = meta.get_field(name), current.get_field(name)
        for definition in (first, second):
            if (
                definition is None
                or definition.fieldname != name
                or type(definition.permlevel) is not int
                or definition.permlevel < 0
                or type(definition.mask) not in (int, bool)
                or definition.mask not in (0, 1)
            ):
                return False
            if definition.mask or definition.permlevel not in levels:
                return False
        if (first.permlevel, first.mask) != (second.permlevel, second.mask):
            return False
    return True


def can_read(gateway, doctype, name=None):
    """Local native read check that keeps denial and unavailable distinct.

    ``frappe_gateway.native_doctype_can_read`` folds a failed probe into
    ``False``; on a read surface that can silently produce a misleading empty
    or partial result. Here a raised probe is ``LookupUnavailable`` (sanitized
    503) and only a genuine native ``False`` is a denial.
    """

    try:
        result = gateway.frappe.has_permission(
            doctype,
            ptype="read",
            doc=name,
            user=gateway.frappe.session.user,
        )
    except Exception as exc:
        raise LookupUnavailable() from exc
    return result is True or (type(result) is int and result == 1)


def doctype_readable(gateway, doctype):
    """Current native role-level read authority for one document type."""

    return can_read(gateway, doctype)


def documents_current(gateway, requirements):
    """All native document reads plus every projected field corroborated."""

    for doctype, fields in requirements:
        if doctype_readable(gateway, doctype) is not True:
            return False
        if not fields_current(gateway, doctype, fields):
            return False
    return True


def master_scope(gateway):
    """Roles, user-permission freshness, company and master documents.

    The price surface is deliberately extra: it can be unavailable while this
    master scope still holds.
    """

    return (
        roles_current(gateway)
        and user_permissions_current(gateway)
        and company(gateway) is not None
        and documents_current(gateway, MASTER_REQUIREMENTS)
    )
