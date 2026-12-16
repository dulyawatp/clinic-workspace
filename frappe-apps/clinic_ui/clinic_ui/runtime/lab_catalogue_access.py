"""Current-authority evidence for the read-only external Lab catalogue.

Nothing here grants access. Each check either proves a fact from the caller's
own current native state, refuses it, or reports that the mandatory lookup
itself failed (a transient, sanitized outcome). Four independent pieces of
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
  permlevel;
- the native User Permission projection this request will rely on must still
  describe the stored rules: every stored rule present, and any extra projected
  rule exactly a current descendant of a stored, non-hidden nested-set root.
  Link targets are included because native reads check them too. No cache is
  cleared, published or otherwise mutated.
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
# Native checks also consult link targets; the set of them stays deliberately
# small so a surprising schema denies instead of scanning the site.
_MAX_LINKED_DOCTYPES = 32
_MAX_LINKED_CHILD_TABLES = 8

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


def _applicable(value):
    """Normalized applicability: ``None`` and ``""`` both mean unrestricted.

    Pinned ``permissions.py``/``database/query.py`` test
    ``if not permission.get("applicable_for")``, so an empty string is the same
    scope as no scope at all.
    """

    if value is None or value == "":
        return None
    if not is_wire_safe_text(value):
        raise ValueError("malformed applicable_for")
    return value


def _rule(allow, doc, applicable, hidden):
    """One authorization-relevant User Permission tuple, or ``None``.

    ``is_default`` is excluded on purpose: it selects a default link value, it
    never widens or narrows what may be read.
    """

    if not is_wire_safe_text(allow) or not is_wire_safe_text(doc):
        return None
    if isinstance(hidden, bool):
        hidden = int(hidden)
    if type(hidden) is not int or hidden not in (0, 1):
        return None
    try:
        scope = _applicable(applicable)
    except ValueError:
        return None
    return (allow, doc, scope, hidden)


def _link_options(fields):
    """Link targets native read checks also apply for one Meta snapshot."""

    targets = set()
    for field in fields:
        # A Dynamic Link stores a fieldname, not a doctype.
        if getattr(field, "fieldtype", None) == "Dynamic Link":
            continue
        if getattr(field, "ignore_user_permissions", 0):
            continue
        options = getattr(field, "options", None)
        if is_wire_safe_text(options):
            targets.add(options)
    return targets


def _link_targets(gateway, doctypes):
    """Doctypes whose User Permissions native reads consult for this surface.

    ``permissions.py`` checks every non-ignored link field of the parent and of
    its child records against the same projection, and ``database/query.py``
    applies the same restrictions to list filters, so a stale rule on a linked
    doctype changes what this caller may read even though it is never queried
    directly. ``None`` means the set could not be proven bounded.
    """

    targets = set()
    try:
        for doctype in doctypes:
            meta = _fresh_meta(doctype)
            if getattr(meta, "name", None) != doctype:
                return None
            link_fields = meta.get_link_fields()
            table_fields = meta.get_table_fields()
            if not isinstance(link_fields, (list, tuple)):
                return None
            if not isinstance(table_fields, (list, tuple)):
                return None
            if len(table_fields) > _MAX_LINKED_CHILD_TABLES:
                return None
            targets |= _link_options(link_fields)
            for table in table_fields:
                child = getattr(table, "options", None)
                if not is_wire_safe_text(child):
                    return None
                child_fields = _fresh_meta(child).get_link_fields()
                if not isinstance(child_fields, (list, tuple)):
                    return None
                targets |= _link_options(child_fields)
    except Exception as exc:
        raise LookupUnavailable() from exc
    if len(targets) > _MAX_LINKED_DOCTYPES:
        return None
    return targets


def _relevant_allows(gateway, requirements):
    """Direct doctypes plus every link target they and their children consult."""

    direct = frozenset(doctype for doctype, _ in requirements)
    targets = _link_targets(gateway, direct)
    if targets is None:
        return None
    return direct | targets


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
            rule = _rule(allow, entry.get("doc"), entry.get("applicable_for"),
                         entry.get("hide_descendants"))
            if rule is None:
                return None
            rules.add(rule)
    return rules


def _stored_user_rules(gateway, relevant):
    """Bounded stored projection, proven complete against the same table."""

    frappe = gateway.frappe
    actor = frappe.session.user
    try:
        rows = frappe.db.get_values(
            USER_PERMISSION_DOCTYPE,
            {"user": actor},
            list(_USER_PERMISSION_FIELDS),
            limit=_MAX_USER_PERMISSIONS + 1,
        )
        stored_total = frappe.db.count(USER_PERMISSION_DOCTYPE, {"user": actor})
    except Exception as exc:
        raise LookupUnavailable() from exc
    if not isinstance(rows, (list, tuple)) or len(rows) > _MAX_USER_PERMISSIONS:
        return None
    # The evidence must be the whole set the native rebuild would consume.
    if type(stored_total) is not int or stored_total != len(rows):
        return None
    rules = set()
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != len(_USER_PERMISSION_FIELDS):
            return None
        allow, value, applicable, _default, hidden = row
        if allow not in relevant:
            continue
        rule = _rule(allow, value, applicable, hidden)
        if rule is None:
            return None
        rules.add(rule)
    return rules


def _nested_doctype(gateway, doctype):
    """Fresh, non-publishing proof that a doctype expands as a nested set."""

    try:
        meta = _fresh_meta(doctype)
        nested = getattr(meta, "is_nested_set", None)
        if not callable(nested):
            return False
        value = nested()
    except Exception as exc:
        raise LookupUnavailable() from exc
    return value is True


def _tree_bounds(gateway, doctype, name):
    """Validated ``lft``/``rgt`` window for one node, or ``None``."""

    try:
        row = gateway.frappe.db.get_value(doctype, name, ["lft", "rgt"])
    except Exception as exc:
        raise LookupUnavailable() from exc
    if not isinstance(row, (list, tuple)) or len(row) != 2:
        return None
    left, right = row
    if type(left) is not int or type(right) is not int or left < 1 or right <= left:
        return None
    return (left, right)


def _descends(gateway, doctype, doc, window):
    node = _tree_bounds(gateway, doctype, doc)
    if node is None:
        return False
    return window[0] < node[0] and node[1] < window[1]


def _root_windows(gateway, stored):
    """Windows of the stored roots whose rule can expand natively.

    Pinned ``get_user_permissions`` adds descendants only for a stored rule of a
    nested-set doctype whose ``hide_descendants`` is unset, so only those roots
    can account for an extra projected entry. ``None`` means unprovable.
    """

    windows = []
    for rule in stored:
        allow, doc, _applicable, hidden = rule
        if hidden:
            continue
        if not _nested_doctype(gateway, allow):
            continue
        window = _tree_bounds(gateway, allow, doc)
        if window is None:
            return None
        windows.append((rule, window))
    return windows


def _projection_current(gateway, projection, stored):
    """Exact comparison: stored evidence present, extras only real descendants."""

    if projection is None or stored is None:
        return False
    if not stored <= projection:
        return False
    extra = projection - stored
    if not extra:
        return True
    windows = _root_windows(gateway, stored)
    if windows is None:
        return False
    for allow, doc, applicable, hidden in extra:
        if hidden:
            return False
        proven = False
        for (root, window) in windows:
            if root[0] != allow or root[2] != applicable:
                continue
            if _descends(gateway, allow, doc, window):
                proven = True
                break
        if not proven:
            return False
    return True


def user_permissions_current(gateway, requirements):
    """Read-only corroboration of the cached native User Permission view.

    Pinned ``get_user_permissions`` serves whatever sits in
    ``frappe.cache.hget("user_permissions", user)``, so a revoked, added or
    re-scoped rule can stay invisible to every native list/has_permission call.
    Both projections are therefore compared exactly: every stored rule must be
    present with the same applicability and ``hide_descendants``, and any extra
    projected rule must be a *current* descendant of a stored, non-hidden
    nested-set root — never merely "somewhere in a nested doctype".

    A caller is never refused for having restrictions; only a demonstrably stale
    projection fails. No write, lock or cache mutation is performed. On a cold
    cache the native rebuild derives exactly the stored rows, so the comparison
    runs against that bounded stored evidence instead of being skipped: the rows
    must be readable, bounded and complete.
    """

    frappe = gateway.frappe
    actor = frappe.session.user
    if not is_wire_safe_text(actor):
        return False
    relevant = _relevant_allows(gateway, requirements)
    if relevant is None:
        return False
    try:
        cached = frappe.cache.hget("user_permissions", actor)
    except Exception as exc:
        raise LookupUnavailable() from exc
    stored = _stored_user_rules(gateway, relevant)
    if stored is None:
        return False
    if cached is None:
        return _projection_current(gateway, set(stored), stored)
    return _projection_current(gateway, _cached_user_rules(cached, relevant), stored)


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
        and user_permissions_current(gateway, MASTER_REQUIREMENTS)
        and company(gateway) is not None
        and documents_current(gateway, MASTER_REQUIREMENTS)
    )
