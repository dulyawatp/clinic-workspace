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
  describe the stored rules: every stored rule present, with applicability
  judged per parent, and any extra projected rule exactly a current descendant
  of a stored, non-hidden nested-set root. Link targets — computed child tables
  included — are part of that comparison because native reads check them too.
  The native getter is only *read*; this module never writes or invalidates the
  cache.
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
# Headroom over the verified production schema — Item 8 child tables; Company +
# Item + their children 28 unique non-ignored Link targets; Lab Test Template 4
# child tables; Medical Department 0; 32 together — so an ordinary Custom Field
# cannot refuse a caller while a surprising schema still fails closed.
_MAX_LINKED_DOCTYPES = 64
_MAX_LINKED_CHILD_TABLES = 16
# Every extra projected rule must be proven individually, and each node's tree
# window is read at most once, so the evidence stays bounded.
_MAX_EXPANDED_RULES = 128
_MAX_TREE_LOOKUPS = 256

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


def _field_mapping(fields, *, tables=False):
    """Effective native Link or child-table mapping keyed by fieldname."""

    if not isinstance(fields, (list, tuple)):
        return None
    mapping = {}
    for field in fields:
        name = getattr(field, "fieldname", None)
        options = getattr(field, "options", None)
        if not is_wire_safe_text(name) or not is_wire_safe_text(options) or name in mapping:
            return None
        if tables:
            mapping[name] = (options, field.fieldtype, bool(field.is_virtual))
        else:
            mapping[name] = (options, bool(field.ignore_user_permissions))
    return mapping


def _current_link_mapping(gateway, doctype, *, include_tables=False):
    ordinary = gateway.frappe.get_meta(doctype)
    fresh = _fresh_meta(doctype)
    if ordinary is fresh or any(getattr(meta, "name", None) != doctype
                                for meta in (ordinary, fresh)):
        return None
    links = _field_mapping(fresh.get_link_fields())
    if links is None or links != _field_mapping(ordinary.get_link_fields()):
        return None
    tables = {}
    if include_tables:
        tables = _field_mapping(fresh.get_table_fields(include_computed=True), tables=True)
        if (tables is None or len(tables) > _MAX_LINKED_CHILD_TABLES
                or tables != _field_mapping(
                    ordinary.get_table_fields(include_computed=True), tables=True)):
            return None
    return {target for target, ignored in links.values() if not ignored}, tables


def _link_targets(gateway, doctype):
    """Allowed names native read checks consult when ``doctype`` is read.

    Pinned ``get_doctype_link_fields`` prepends the doctype's own ``name`` and
    then every non-ignored link field, and ``has_permission`` runs the same
    check over the parent and every child row — computed table fields included
    (``meta.get_table_fields(include_computed=True)``). ``None`` means the set
    could not be proven bounded.
    """

    try:
        current = _current_link_mapping(gateway, doctype, include_tables=True)
        if current is None:
            return None
        names, tables = current
        names.add(doctype)
        for child in {options for options, _, _ in tables.values()}:
            current = _current_link_mapping(gateway, child)
            if current is None:
                return None
            names.update(current[0])
    except Exception as exc:
        raise LookupUnavailable() from exc
    if len(names) > _MAX_LINKED_DOCTYPES:
        return None
    return frozenset(names)


def _relevant_scopes(gateway, requirements):
    """Per-parent allowed names, because applicability is judged per parent.

    Pinned ``filter_allowed_docs_for_doctype`` accepts a rule when
    ``not applicable_for or applicable_for == doctype``, where ``doctype`` is the
    document being read. A rule scoped to ``Item Price`` therefore restricts
    price reads only: it must never be used to refuse a master read that happens
    to share the same link target.
    """

    scopes = {}
    for doctype, _fields in requirements:
        names = _link_targets(gateway, doctype)
        if names is None:
            return None
        scopes[doctype] = names
    # Bound the aggregate too: per-parent sets could each be small while the
    # whole surface still touches an unexpected number of doctypes.
    if len(_scope_allows(scopes)) > _MAX_LINKED_DOCTYPES:
        return None
    return scopes


def _scope_allows(scopes):
    return frozenset().union(*scopes.values())


def _in_scope(rule, scopes, allows):
    allow, _doc, applicable, _hidden = rule
    if applicable is None:
        return allow in allows
    names = scopes.get(applicable)
    return names is not None and allow in names


def _projected_rules(projection, scopes, allows, limit):
    """Validated rules of one native projection that can affect this surface."""

    if not isinstance(projection, Mapping):
        return None
    rules = set()
    for allow, entries in projection.items():
        if allow not in allows:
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
            if _in_scope(rule, scopes, allows):
                rules.add(rule)
                if len(rules) > limit:
                    return None
    return rules


def _stored_user_rules(gateway, scopes, allows):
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
        if allow not in allows:
            continue
        rule = _rule(allow, value, applicable, hidden)
        if rule is None:
            return None
        if _in_scope(rule, scopes, allows):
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


def _window(row):
    if not isinstance(row, (list, tuple)) or len(row) != 2:
        return None
    left, right = row
    if type(left) is not int or type(right) is not int or left < 1 or right <= left:
        return None
    return (left, right)


def _node_bounds(gateway, doctype, name, memo):
    """Validated ``lft``/``rgt`` window for one node, fetched at most once."""

    key = (doctype, name)
    if key not in memo:
        try:
            row = gateway.frappe.db.get_value(doctype, name, ["lft", "rgt"])
        except Exception as exc:
            raise LookupUnavailable() from exc
        memo[key] = _window(row)
    return memo[key]


def _descends(gateway, doctype, doc, window, memo):
    node = _node_bounds(gateway, doctype, doc, memo)
    if node is None:
        return False
    return window[0] < node[0] and node[1] < window[1]


def _root_windows(gateway, stored, memo):
    """Windows of the stored roots whose rule can expand natively.

    Pinned ``get_user_permissions`` adds descendants only for a stored rule of a
    nested-set doctype whose ``hide_descendants`` is unset, so only those roots
    can account for an extra projected entry. ``None`` means unprovable.
    """

    windows = []
    nested = {}
    for rule in stored:
        allow, doc, _applicable, hidden = rule
        if hidden:
            continue
        if allow not in nested:
            nested[allow] = _nested_doctype(gateway, allow)
        if not nested[allow]:
            continue
        window = _node_bounds(gateway, allow, doc, memo)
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
    if len(extra) > _MAX_EXPANDED_RULES:
        return False
    memo = {}
    windows = _root_windows(gateway, stored, memo)
    if windows is None:
        return False
    for allow, doc, applicable, hidden in extra:
        if hidden:
            return False
        proven = False
        for (root, window) in windows:
            if root[0] != allow or root[2] != applicable:
                continue
            if _descends(gateway, allow, doc, window, memo):
                proven = True
                break
        if not proven:
            return False
        if len(memo) > _MAX_TREE_LOOKUPS:
            return False
    return True


def user_permissions_current(gateway, requirements):
    """Corroborate the *native* User Permission projection against stored rules.

    Pinned ``get_user_permissions`` returns the request cache when it is warm, so
    a revoked, added or re-scoped rule can stay invisible to every native
    list/has_permission call. The native getter is therefore called itself — a
    read, whose ordinary cache population is native behaviour, never a direct
    write or invalidation — and its result must equal the stored evidence:
    every stored rule present with the same applicability and
    ``hide_descendants``, and any extra projected rule exactly a *current*
    descendant of a stored, non-hidden nested-set root.

    A warm cache is compared directly. A cold cache is rebuilt by that same
    native call, which also covers the pinned partial-result path (a swallowed
    ``SQLError`` returns an incomplete projection): anything the stored evidence
    has and the projection lacks fails closed. A caller is never refused for
    having restrictions, and an unrestricted caller compares two empty sets.
    """

    frappe = gateway.frappe
    actor = frappe.session.user
    if not is_wire_safe_text(actor):
        return False
    scopes = _relevant_scopes(gateway, requirements)
    if scopes is None:
        return False
    allows = _scope_allows(scopes)
    stored = _stored_user_rules(gateway, scopes, allows)
    if stored is None:
        return False
    try:
        projection = frappe.permissions.get_user_permissions(actor)
    except Exception as exc:
        raise LookupUnavailable() from exc
    return _projection_current(
        gateway,
        _projected_rules(projection, scopes, allows, len(stored) + _MAX_EXPANDED_RULES),
        stored,
    )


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

    # The mandatory native company authorization runs first, so the projection
    # corroborated below is the one the rest of this request will use.
    return (
        roles_current(gateway)
        and company(gateway) is not None
        and user_permissions_current(gateway, MASTER_REQUIREMENTS)
        and documents_current(gateway, MASTER_REQUIREMENTS)
    )
