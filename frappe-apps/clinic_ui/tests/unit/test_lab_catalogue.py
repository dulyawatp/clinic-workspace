"""Offline tests for the read-only external Lab catalogue surface.

The fake framework below is a small, explicit emulator, not a Frappe
simulation: it evaluates the filters the production code sends (equality,
``in``, ``!=``, ``<=``/``>=``, ``<`` and ``is not set``), models native list
visibility separately from document visibility, projects ordinary and fresh
Meta snapshots with their own masks and permlevels, and records every call.
Nothing here opens a database, site, socket or write path.
"""

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core.config import Settings
from clinic_ui.endpoints import lab_catalogue as endpoint
from clinic_ui.runtime import lab_catalogue_access as access
from clinic_ui.runtime.frappe_gateway import Gateway

from .fake_gateway import SECRET, FakeGateway, session_view, settings

APP_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = APP_ROOT / "clinic_ui"


class Denied(Exception):
    """The framework permission error raised by the gateway's ``deny``."""


class Invalid(Exception):
    """A validation refusal."""


class Missing(Exception):
    """A nonexistent native document."""


def _conditions(filters):
    if not filters:
        return []
    if isinstance(filters, dict):
        return list(filters.items())
    return [(item[0], (item[1], item[2])) for item in filters]


# Pinned ``_null_filter_value`` (database/query.py): ``db_query_compat``
# coalesces a nullable column to a type-specific fallback before a range
# comparison, while ``db.count`` leaves it NULL and therefore unmatched.
_DB_QUERY_NULL_FALLBACK = {
    ("Item Price", "valid_from"): "0001-01-01",
    ("Item Price", "valid_upto"): "0001-01-01",
    ("Item Price", "packing_unit"): 0,
    ("Item Price", "customer"): "",
    ("Item Price", "supplier"): "",
    ("Item Price", "batch_no"): "",
}

# Pinned ``IS_SET_EMPTY_VALUES``: numeric zero counts as empty for ``is``.
_NUMERIC_UNSET_FIELDS = {("Item Price", "packing_unit")}


def _matches(row, filters, coalesce=False, doctype=None):
    for field, expected in _conditions(filters):
        stored = row.get(field)
        if isinstance(expected, tuple):
            operator, value = expected
            if coalesce and stored is None and operator in ("<=", ">=", "<", ">"):
                stored = _DB_QUERY_NULL_FALLBACK.get((doctype, field), "")
            if operator == "=":
                if stored != value:
                    return False
            elif operator == "in":
                if stored not in value:
                    return False
            elif operator == "!=":
                if stored == value:
                    return False
            elif operator == "<=":
                if stored is None or str(stored)[:10] > value:
                    return False
            elif operator == ">=":
                if stored is not None and str(stored)[:10] < value:
                    return False
            elif operator == "<":
                if stored is None or str(stored)[:10] >= value:
                    return False
            elif operator == "is":
                empty = stored is None or stored == ""
                if (
                    (doctype, field) in _NUMERIC_UNSET_FIELDS
                    and type(stored) in (int, float)
                    and not isinstance(stored, bool)
                    and stored == 0
                ):
                    empty = True
                if value == "not set" and not empty:
                    return False
                if value == "set" and empty:
                    return False
                if value not in ("not set", "set"):
                    raise AssertionError(f"unsupported operator: {expected}")
            else:
                raise AssertionError(f"unsupported operator: {expected}")
        elif stored != expected:
            return False
    return True


def _link(fieldname, options, *, fieldtype="Link", ignore=0):
    return SimpleNamespace(
        fieldname=fieldname, options=options, fieldtype=fieldtype,
        ignore_user_permissions=ignore,
    )


class Row(dict):
    """A projected row with both mapping and attribute access (``frappe._dict``)."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as error:
            raise AttributeError(name) from error


class FakeMeta:
    """One Meta snapshot with its own definitions, masks and DocPerm list."""

    def __init__(self, doctype, definitions, masked, permissions, nested=False,
                 link_fields=(), table_fields=(), computed_table_fields=()):
        self.name = doctype
        self.istable = 0
        self.permissions = permissions
        self._definitions = definitions
        self._masked = masked
        self._nested = nested
        self._link_fields = tuple(link_fields)
        self._table_fields = tuple(table_fields)
        self._computed_table_fields = tuple(computed_table_fields)

    def get_link_fields(self):
        return list(self._link_fields)

    def get_table_fields(self, include_computed=False):
        definitions = [(name, 0) for name in self._table_fields]
        if include_computed:
            definitions += [(name, 1) for name in self._computed_table_fields]
        return [
            SimpleNamespace(fieldname=f"table_{index}", options=name,
                            fieldtype="Table", is_virtual=virtual)
            for index, (name, virtual) in enumerate(definitions)
        ]

    def is_nested_set(self):
        return self._nested

    def get_field(self, name):
        if name not in self._definitions:
            return None
        level, mask = self._definitions[name]
        return SimpleNamespace(fieldname=name, permlevel=level, mask=mask)

    def get_masked_fields(self, parenttype=None):
        definition_masks = {
            name for name, (_level, mask) in self._definitions.items() if mask
        }
        return [
            SimpleNamespace(fieldname=name)
            for name in sorted(set(self._masked) | definition_masks)
        ]

    def get_permlevel_access(self, permission_type="read", parenttype=None, *, user=None):
        return {level for level, _ in self._definitions.values()}


DEFAULT_FIELDS = {
    "Lab Test Template": {
        "lab_test_name", "lab_test_code", "department", "disabled",
        "lab_test_template_type", "is_billable", "item",
    },
    "Item": {"item_code", "is_stock_item", "is_sales_item", "disabled", "stock_uom"},
    "Item Price": {
        "item_code", "price_list", "price_list_rate", "valid_from", "valid_upto",
        "currency", "uom", "selling", "customer", "supplier", "batch_no",
        "packing_unit",
    },
    "Price List": {"currency", "selling", "enabled"},
    "Selling Settings": {"selling_price_list"},
    "Company": {"is_group"},
    "UOM": {"enabled"},
    "Currency": {"symbol"},
    "Medical Department": set(),
}


class FakeFrappe:
    """Minimal permission-aware read emulator."""

    PermissionError = Denied
    ValidationError = Invalid
    DoesNotExistError = Missing

    def __init__(self):
        self.session = SimpleNamespace(user="staff@example.test")
        # Real message containers: the production strip helper must empty them.
        self.local = SimpleNamespace(message_log=[], response={}, flags=SimpleNamespace())
        self.flags = SimpleNamespace()
        self.user_permission_cache = None
        self.cache = SimpleNamespace(hget=self._hget)
        self.rows = {doctype: [] for doctype in DEFAULT_FIELDS}
        self.denied_doctypes = set()
        # Document-level refusals (``has_permission``).
        self.denied_documents = set()
        # Rows the caller's own native list does not return (permission query
        # conditions / user permissions). ``get_doc`` still finds them, so a
        # document read alone must never be accepted as list proof.
        self.hidden_documents = set()
        # Ordinary cached roles versus the fresh stored ``Has Role`` rows.
        self.session_roles = ("All", "Guest", "Desk User", "Clinic Reception")
        self.stored_roles = ("Clinic Reception",)
        self.session_roles_error = None
        self.stored_roles_error = None
        # Metadata evidence: masks and permlevels, per snapshot.
        self.masked = {}
        self.fresh_masked = {}
        self.field_levels = {}
        self.fresh_levels = {}
        # DocPerm shape: doctypes with no ordinary read grant, or owner-only.
        self.no_read_grant = set()
        # A read grant that the cached (ordinary) snapshot still shows but the
        # fresh DocPerm rows no longer carry.
        self.fresh_acl_missing = set()
        self.owner_only = set()
        self.read_levels = {}
        # Definition-level masks: both snapshots, or only the fresh one.
        self.field_masks = {}
        self.fresh_field_masks = {}
        self.nested = set()
        # Link evidence native permission checks also consult (permissions.py).
        self.link_fields = {
            "Lab Test Template": [_link("department", "Medical Department"),
                                  _link("item", "Item")],
            "Item": [_link("item_group", "Item Group"),
                     _link("stock_uom", "UOM"),
                     _link("default_warehouse", "Warehouse", ignore=1)],
            "Item Price": [_link("item_code", "Item"), _link("price_list", "Price List"),
                           _link("uom", "UOM"), _link("currency", "Currency"),
                           _link("customer", "Customer"), _link("supplier", "Supplier"),
                           _link("batch_no", "Batch")],
            "Price List": [_link("currency", "Currency")],
            "Selling Settings": [_link("selling_price_list", "Price List")],
            "Company": [_link("default_currency", "Currency")],
        }
        self.table_fields = {}
        # Child tables that exist only as computed fields (pinned
        # ``get_table_fields(include_computed=True)``).
        self.computed_table_fields = {}
        # Native ``get_user_permissions`` behaviour controls.
        self.native_projection_error = None
        self.native_projection_partial = False
        self.doc_permission_errors = set()
        self.permission_probe_error = None
        self.permission_probe_doctypes = set()
        self.today_value = "2026-12-16"
        self.selling_price_list = "Standard Selling"
        self.calls = []
        self.utils = SimpleNamespace(
            today=lambda: self.today_value, nowdate=lambda: self.today_value
        )
        self.db = SimpleNamespace(
            get_single_value=self._single_value,
            count=self._count,
            get_values=self._get_values,
            get_value=self._get_value,
            set_value=self._forbidden_write,
            sql=self._forbidden_write,
        )
        self.permissions = SimpleNamespace(
            has_permission=self._module_has_permission,
            get_user_permissions=self._get_user_permissions,
        )
        self.get_list = self._get_list
        self.get_doc = self._get_doc
        self.get_meta = self._get_meta
        self.get_roles = self._get_roles
        self.has_permission = self._has_permission
        self.throw = self._throw

    # -- configuration helpers ---------------------------------------
    def _forbidden_write(self, *args, **kwargs):
        raise AssertionError("a read surface attempted a write")

    def _throw(self, message, exception):
        raise exception(message)

    def _single_value(self, doctype, field):
        self.calls.append(("get_single_value", doctype, field))
        if (doctype, field) == ("Selling Settings", "selling_price_list"):
            return self.selling_price_list
        return None

    def _get_roles(self, user=None):
        self.calls.append(("get_roles", user))
        if self.session_roles_error is not None:
            raise self.session_roles_error
        return list(self.session_roles)

    def stored_roles_for(self, user=None):
        if self.stored_roles_error is not None:
            raise self.stored_roles_error
        return tuple(self.stored_roles)

    def _has_permission(self, doctype, ptype=None, doc=None, user=None):
        self.calls.append(("has_permission", doctype, ptype, doc))
        if self.permission_probe_error is not None and (
            not self.permission_probe_doctypes
            or doctype in self.permission_probe_doctypes
        ):
            raise self.permission_probe_error
        if doctype in self.denied_doctypes:
            return False
        name = doc if isinstance(doc, str) else getattr(doc, "name", None)
        if name is not None and (doctype, name) in self.denied_documents:
            return False
        return True

    def _module_has_permission(self, doctype, ptype=None, doc=None, user=None,
                               print_logs=None):
        return self._has_permission(doctype, ptype=ptype, doc=doc, user=user)

    def _count(self, doctype, filters=None, debug=False, cache=False, distinct=True):
        self.calls.append(("count", doctype, filters))
        return len([
            row for row in self.rows.get(doctype, ())
            if _matches(row, filters, doctype=doctype)
        ])

    def _get_values(self, doctype, filters=None, fieldname="name", **query):
        fields = list(fieldname) if isinstance(fieldname, (list, tuple)) else [fieldname]
        self.calls.append(("get_values", doctype, filters, tuple(fields)))
        rows = [
            row for row in self.rows.get(doctype, ())
            if _matches(row, filters, doctype=doctype)
        ]
        limit = query.get("limit")
        if limit is not None:
            rows = rows[:limit]
        return [tuple(row.get(field) for field in fields) for row in rows]

    def _get_user_permissions(self, user=None):
        """Pinned ``user_permission.get_user_permissions``, faithfully.

        Warm cache is served as-is (that is the staleness this surface has to
        detect); a cold cache is rebuilt from stored rows plus the descendants
        of stored, non-hidden nested-set roots, and then cached. A swallowed
        SQL error returns the partial projection *without* caching it.
        """

        self.calls.append(("get_user_permissions", user))
        if self.native_projection_error is not None:
            raise self.native_projection_error
        if self.user_permission_cache is not None:
            return self.user_permission_cache
        if self.native_projection_partial:
            return self._rebuild_user_permissions(user, limit=1)
        projection = self._rebuild_user_permissions(user)
        self.user_permission_cache = projection
        return projection

    def _rebuild_user_permissions(self, user=None, limit=None):
        projection = {}
        rows = [
            row for row in self.rows.get("User Permission", ())
            if user is None or row.get("user") == user
        ]
        if limit is not None:
            rows = rows[:limit]
        for row in rows:
            allow, value = row["allow"], row["for_value"]
            applicable = row.get("applicable_for")
            hidden = row.get("hide_descendants", 0)
            projection.setdefault(allow, []).append({
                "doc": value, "applicable_for": applicable,
                "is_default": row.get("is_default", 0), "hide_descendants": hidden,
            })
            if hidden or allow not in self.nested:
                continue
            for name in self._tree_descendants(allow, value):
                projection[allow].append({
                    "doc": name, "applicable_for": applicable,
                    "is_default": 0, "hide_descendants": False,
                })
        return projection

    def _tree_descendants(self, doctype, name):
        nodes = {row["name"]: (row["lft"], row["rgt"])
                 for row in self.rows.get(doctype, ())}
        if name not in nodes:
            return []
        left, right = nodes[name]
        return [other for other, (node_left, node_right) in nodes.items()
                if other != name and left < node_left and node_right < right]

    def _get_value(self, doctype, filters=None, fieldname="name", **query):
        self.calls.append(("get_value", doctype, filters, tuple(
            fieldname if isinstance(fieldname, (list, tuple)) else [fieldname]
        )))
        name = filters.get("name") if isinstance(filters, dict) else filters
        for row in self.rows.get(doctype, ()):
            if row.get("name") == name:
                if isinstance(fieldname, (list, tuple)):
                    return tuple(row.get(field) for field in fieldname)
                return row.get(fieldname)
        return None

    def _hget(self, key, user):
        self.calls.append(("cache_hget", key, user))
        return self.user_permission_cache

    def _permissions_for(self, doctype, fresh=False):
        rows = []
        revoked = doctype in self.no_read_grant or (
            fresh and doctype in self.fresh_acl_missing
        )
        for role in self.session_roles:
            if role in ("All", "Guest", "Desk User"):
                continue
            rows.append({
                "parent": doctype, "role": role,
                "permlevel": self.read_levels.get(doctype, 0),
                "if_owner": 1 if doctype in self.owner_only else 0,
                "read": 0 if revoked else 1,
                "create": 0, "write": 0, "mask": 0, "select": 0,
            })
        return rows

    def _definitions(self, doctype, fresh=False):
        levels = dict(self.field_levels.get(doctype, {}))
        if fresh:
            levels.update(self.fresh_levels.get(doctype, {}))
        masks = dict(self.field_masks.get(doctype, {}))
        if fresh:
            masks.update(self.fresh_field_masks.get(doctype, {}))
        return {
            name: (levels.get(name, 0), masks.get(name, 0))
            for name in DEFAULT_FIELDS.get(doctype, set())
        }

    def _masks(self, doctype, fresh=False):
        names = set(self.masked.get(doctype, ()))
        if fresh:
            names.update(self.fresh_masked.get(doctype, ()))
        return tuple(sorted(names))

    def _meta_links(self, doctype):
        return self.link_fields.get(doctype, ())

    def _get_meta(self, doctype):
        self.calls.append(("get_meta", doctype))
        return FakeMeta(doctype, self._definitions(doctype), self._masks(doctype),
                        self._permissions_for(doctype), doctype in self.nested,
                        self._meta_links(doctype), self.table_fields.get(doctype, ()),
                        self.computed_table_fields.get(doctype, ()))

    def fresh_meta(self, doctype):
        """Stand-in for the non-publishing ``load_meta`` snapshot."""

        return FakeMeta(doctype, self._definitions(doctype, fresh=True),
                        self._masks(doctype, fresh=True),
                        self._permissions_for(doctype, fresh=True),
                        doctype in self.nested,
                        getattr(self, "fresh_links", {}).get(doctype, self._meta_links(doctype)),
                        self.table_fields.get(doctype, ()),
                        getattr(self, "fresh_computed_tables", {}).get(
                            doctype, self.computed_table_fields.get(doctype, ())))

    def _get_doc(self, doctype, name):
        self.calls.append(("get_doc", doctype, name))
        if (doctype, name) in self.doc_permission_errors:
            raise Denied(f"no document permission for {name}")
        for row in self.rows.get(doctype, ()):
            if row.get("name") == name:
                return SimpleNamespace(**row)
        raise Missing(name)

    def _get_list(self, doctype, filters=None, or_filters=None, fields=None,
                  order_by=None, limit_start=0, limit_page_length=None,
                  page_length=None):
        if limit_page_length is None:
            limit_page_length = page_length
        self.calls.append(
            ("get_list", doctype, filters, or_filters, tuple(fields or ()), limit_start,
             limit_page_length)
        )
        if doctype in self.denied_doctypes:
            raise Denied(f"no list permission for {doctype}")
        rows = [
            dict(row) for row in self.rows.get(doctype, ())
            if (doctype, row.get("name")) not in self.hidden_documents
            and _matches(row, filters, coalesce=True, doctype=doctype)
            and (not or_filters
                 or any(_matches(row, [group], coalesce=True, doctype=doctype)
                        for group in or_filters))
        ]
        if order_by:
            for clause in reversed([part.strip() for part in order_by.split(",") if part.strip()]):
                name, _, direction = clause.partition(" ")
                if name not in {"name", "modified"} or direction.strip().lower() not in {"asc", "desc"}:
                    raise AssertionError(f"unsupported order_by: {order_by}")
                rows.sort(key=lambda row: str(row.get(name) or ""),
                          reverse=direction.strip().lower() == "desc")
        rows = rows[limit_start:]
        if limit_page_length is not None:
            rows = rows[:limit_page_length]
        if fields:
            rows = [Row((field, row[field]) for field in fields if field in row)
                    for row in rows]
        else:
            rows = [Row(row) for row in rows]
        return rows


def template(name, code, *, kind="No Result", billable=1, link=0, item=None,
             disabled=0, department="Pathology"):
    return {
        "name": name,
        "lab_test_name": name,
        "lab_test_code": code,
        "lab_test_template_type": kind,
        "is_billable": billable,
        "link_existing_item": link,
        "item": code if item is None else item,
        "disabled": disabled,
        "department": department,
    }


def item(code, *, stock=0, sales=1, disabled=0, uom="Unit"):
    return {
        "name": code, "item_code": code, "is_stock_item": stock,
        "is_sales_item": sales, "disabled": disabled, "stock_uom": uom,
    }


def price(code, rate, *, uom="Unit", currency="THB", valid_from="2026-01-01",
          valid_upto=None, price_list="Standard Selling", **extra):
    row = {
        "name": f"IP-{code}-{rate}-{uom}", "item_code": code,
        "price_list": price_list, "price_list_rate": rate, "uom": uom,
        "currency": currency, "valid_from": valid_from, "valid_upto": valid_upto,
        "selling": 1, "docstatus": 1, "customer": None, "supplier": None,
        "batch_no": None, "packing_unit": None,
    }
    row.update(extra)
    return row


PRICE_LIST = {
    "name": "Standard Selling", "currency": "THB", "selling": 1, "enabled": 1,
}

COMPANY = {"name": "Clinic Co", "is_group": 0}


class CatalogueTestCase(unittest.TestCase):
    """Shared fixture: one permitted catalogue and a recorded call log."""

    def setUp(self):
        self.frappe = FakeFrappe()
        self.frappe.rows["Company"] = [dict(COMPANY)]
        self.frappe.rows["Price List"] = [dict(PRICE_LIST)]
        self.frappe.rows["UOM"] = [{"name": "Unit", "enabled": 1}]
        self.frappe.rows["Currency"] = [{"name": "THB", "symbol": "฿"}]
        self.frappe.rows["Medical Department"] = [
            {"name": "Pathology"}, {"name": "Radiology"},
        ]
        self.frappe.rows["Lab Test Template"] = [template("CBC", "LAB-CBC")]
        self.frappe.rows["Item"] = [item("LAB-CBC")]
        self.frappe.rows["Item Price"] = [price("LAB-CBC", 320.0)]
        self.frappe.rows["Selling Settings"] = [
            {"name": "Selling Settings", "selling_price_list": "Standard Selling"},
        ]
        self.gateway = Gateway(self.frappe)
        self.gateway.mark_no_store = Mock()
        self.gateway.csrf_token_valid = lambda token: token == "token"
        self.gateway.fresh_user_roles = self.frappe.stored_roles_for
        self.meta = patch.object(access, "_fresh_meta", self.frappe.fresh_meta)
        self.meta.start()
        self.addCleanup(self.meta.stop)
        self.authorize = patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(
                SimpleNamespace(), SimpleNamespace(user="staff@example.test", roles=("Clinic Reception",)),
                "REC", ("REC",),
            ),
        )
        self.authorize.start()
        self.addCleanup(self.authorize.stop)

    # -- call helpers ------------------------------------------------
    def search(self, query, page=1, token="token"):
        return endpoint.search_labs(self.gateway, {"query": query, "page": page}, token)

    def detail(self, name, token="token"):
        return endpoint.lab_details(self.gateway, {"name": name}, token)

    def list_calls(self, doctype=None):
        return [
            call for call in self.frappe.calls
            if call[0] == "get_list" and (doctype is None or call[1] == doctype)
        ]

    def calls_since(self, marker, kind):
        return [call for call in self.frappe.calls[marker:] if call[0] == kind]


class SearchShapeTests(CatalogueTestCase):
    def test_exact_response_shape_and_literal_thai_substring(self):
        self.frappe.rows["Lab Test Template"].append(template("ตรวจเลือด", "LAB-TH"))
        self.frappe.rows["Item"].append(item("LAB-TH"))
        result = self.search("ตรวจ")
        self.assertEqual(set(result), {"items", "hasNext"})
        self.assertEqual(result["items"], [{"name": "ตรวจเลือด", "itemCode": "LAB-TH"}])
        self.assertEqual(set(result["items"][0]), {"name", "itemCode"})
        self.assertIs(result["hasNext"], False)
        self.assertEqual(self.frappe.local.message_log, [])

    def test_empty_query_and_invalid_page_are_refused_without_a_read(self):
        for payload in (
            {"query": "", "page": 1},
            {"query": "   ", "page": 1},
            {"query": "CBC", "page": 0},
            {"query": "CBC", "page": -1},
            {"query": "CBC", "page": True},
            {"query": "CBC", "page": "1"},
            {"query": "CBC", "page": 1.0},
            {"query": "CBC", "page": 51},
            {"query": "x" * 141, "page": 1},
            {"query": " CBC", "page": 1},
        ):
            with self.subTest(payload=payload), self.assertRaises(Invalid):
                endpoint.search_labs(self.gateway, payload, "token")
        self.assertEqual(self.list_calls(), [])

    def test_extra_or_missing_fields_and_bad_csrf_never_reach_a_read(self):
        for payload in (
            {"query": "CBC", "page": 1, "workspace": "MGR"},
            {"page": 1},
            {"query": "CBC"},
            [],
        ):
            with self.subTest(payload=payload), self.assertRaises(Invalid):
                endpoint.search_labs(self.gateway, payload, "token")
        with self.assertRaises(Denied):
            self.search("CBC", token="wrong")
        self.assertEqual(self.list_calls(), [])

    def test_detail_shape_is_fixed_and_numbers_are_verified(self):
        result = self.detail("CBC")
        self.assertEqual(
            set(result),
            {"name", "itemCode", "department", "disabled", "referencePrice"},
        )
        self.assertEqual(
            result,
            {
                "name": "CBC", "itemCode": "LAB-CBC", "department": "Pathology",
                "disabled": False, "referencePrice": {"amount": 320.0, "currency": "THB"},
            },
        )
        self.assertEqual(self.frappe.local.message_log, [])
        self.assertNotIn("_server_messages", self.frappe.local.response)

    def test_detail_rejects_extra_fields_and_bad_csrf(self):
        with self.assertRaises(Invalid):
            endpoint.lab_details(self.gateway, {"name": "CBC", "item": "LAB-CBC"}, "token")
        with self.assertRaises(Invalid):
            endpoint.lab_details(self.gateway, {}, "token")
        with self.assertRaises(Denied):
            self.detail("CBC", token="wrong")

    def test_search_name_is_accepted_by_detail_with_the_same_code(self):
        found = self.search("CBC")["items"]
        self.assertEqual(len(found), 1)
        detail = self.detail(found[0]["name"])
        self.assertEqual(
            (detail["name"], detail["itemCode"]), (found[0]["name"], found[0]["itemCode"])
        )


class LiteralMatchingTests(CatalogueTestCase):
    def test_percent_underscore_and_backslash_are_literal_not_wildcards(self):
        self.frappe.rows["Lab Test Template"] = [
            template("50% discount", "LAB-PCT"),
            template("ตรวจ_x", "LAB-UND"),
            template("ตรวจ\\y", "LAB-BSK"),
            template("50 percent discount", "LAB-PLAIN"),
        ]
        self.frappe.rows["Item"] = [item("LAB-PCT"), item("LAB-UND"), item("LAB-BSK"),
                                    item("LAB-PLAIN")]
        for query, expected in (
            ("%", [{"name": "50% discount", "itemCode": "LAB-PCT"}]),
            ("_", [{"name": "ตรวจ_x", "itemCode": "LAB-UND"}]),
            ("\\", [{"name": "ตรวจ\\y", "itemCode": "LAB-BSK"}]),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.search(query)["items"], expected)

    def test_item_code_search_is_literal_too(self):
        self.frappe.rows["Lab Test Template"] = [template("A", "X-1"), template("B", "X%1")]
        self.frappe.rows["Item"] = [item("X-1"), item("X%1")]
        self.assertEqual(self.search("X-1")["items"], [{"name": "A", "itemCode": "X-1"}])
        self.assertEqual(self.search("X%1")["items"], [{"name": "B", "itemCode": "X%1"}])
        self.assertEqual(self.search("X_1")["items"], [])


class PaginationTests(CatalogueTestCase):
    def _rows(self, names):
        self.frappe.rows["Lab Test Template"] = [
            template(name, f"LAB-{name}") for name in names
        ]
        self.frappe.rows["Item"] = [item(f"LAB-{name}") for name in names]

    def test_first_page_holds_twenty_and_has_next_only_with_a_visible_21st(self):
        names = [f"T-{index:03d}" for index in range(1, 22)]
        self._rows(names)
        first = self.search("T-")
        self.assertEqual(len(first["items"]), 20)
        self.assertIs(first["hasNext"], True)
        second = self.search("T-", page=2)
        self.assertEqual(len(second["items"]), 1)
        self.assertIs(second["hasNext"], False)

    def test_exactly_twenty_visible_matches_end_the_catalogue(self):
        names = [f"T-{index:03d}" for index in range(1, 21)]
        self._rows(names)
        page = self.search("T-")
        self.assertEqual(len(page["items"]), 20)
        self.assertIs(page["hasNext"], False)

    def test_unsupported_and_unreadable_records_consume_no_page_slot(self):
        names = [f"T-{index:03d}" for index in range(1, 61)]
        self._rows(names)
        rows = self.frappe.rows["Lab Test Template"]
        for index, row in enumerate(rows):
            if 20 <= index < 40:
                row["lab_test_template_type"] = "Group"
            elif 40 <= index < 55:
                self.frappe.denied_documents.add(("Item", f"LAB-{row['name']}"))
        first = self.search("T-")
        self.assertEqual([entry["name"] for entry in first["items"]],
                         [f"T-{index:03d}" for index in range(1, 21)])
        self.assertIs(first["hasNext"], True)
        second = self.search("T-", page=2)
        self.assertEqual([entry["name"] for entry in second["items"]],
                         [f"T-{index:03d}" for index in range(56, 61)])
        self.assertIs(second["hasNext"], False)
        third = self.search("T-", page=3)
        self.assertEqual(third, {"items": [], "hasNext": False})

    def test_list_hidden_records_consume_no_page_slot(self):
        names = [f"T-{index:03d}" for index in range(1, 22)]
        self._rows(names)
        self.frappe.hidden_documents.add(("Lab Test Template", "T-001"))
        first = self.search("T-")
        self.assertEqual(len(first["items"]), 20)
        self.assertEqual(first["items"][0]["name"], "T-002")
        self.assertIs(first["hasNext"], False)

    def test_scan_exhaustion_returns_unavailable_rather_than_a_partial_page(self):
        self.frappe.rows["Lab Test Template"] = [
            template(f"Z-{index:05d}", f"LAB-Z-{index}") for index in range(1000)
        ]
        self.frappe.rows["Item"] = [item(f"LAB-Z-{index}") for index in range(1000)]
        result = self.search("no-such-match")
        self.assertEqual(result, {"code": "UNAVAILABLE"})
        self.assertEqual(len(self.list_calls("Lab Test Template")), 10)

    def test_search_is_stable_ordered_by_name(self):
        self._rows(["T-B", "T-A", "T-C"])
        self.assertEqual(
            [entry["name"] for entry in self.search("T-")["items"]], ["T-A", "T-B", "T-C"]
        )

    def test_page_fetch_is_bounded_and_offset_ordered(self):
        self._rows([f"T-{index:03d}" for index in range(1, 46)])
        self.search("T-", page=2)
        bounds = [(call[5], call[6]) for call in self.list_calls("Lab Test Template")]
        self.assertEqual(bounds[0], (0, 100))
        for start, length in bounds:
            self.assertLessEqual(length, 100)
            self.assertLess(start, 1000)


class EligibilityTests(CatalogueTestCase):
    def test_canonical_name_must_match_exactly(self):
        row = self.frappe.rows["Lab Test Template"][0]
        for label in ("cbc", "CBC Display", None):
            with self.subTest(label=label):
                row["lab_test_name"] = label
                self.assertEqual(self.search("LAB-CBC")["items"], [])
                with self.assertRaises(Denied):
                    self.detail("CBC")
        row["lab_test_name"] = "CBC"
        self.assertEqual(len(self.search("LAB-CBC")["items"]), 1)
        self.assertEqual(self.detail("CBC")["name"], "CBC")

    def test_unsupported_templates_are_never_listed(self):
        self.frappe.rows["Lab Test Template"] = [
            template("GROUPED", "LAB-G", kind="Group"),
            template("UNBILLED", "LAB-U", billable=0),
            template("STOCKED", "LAB-S"),
            template("NOTSALES", "LAB-N"),
            template("CODEMISMATCH", "LAB-M"),
            template("GOOD", "LAB-OK"),
        ]
        self.frappe.rows["Item"] = [
            item("LAB-G"), item("LAB-U"), item("LAB-S", stock=1),
            item("LAB-N", sales=0), dict(item("LAB-M"), item_code="LAB-OTHER"),
            item("LAB-OK"),
        ]
        self.assertEqual(
            self.search("LAB-")["items"], [{"name": "GOOD", "itemCode": "LAB-OK"}]
        )

    def test_linked_existing_item_is_supported_configuration_not_provenance(self):
        # ``link_existing_item`` only records which request created the item.
        self.frappe.rows["Lab Test Template"] = [
            template("LINKED", "LAB-L", link=1),
        ]
        self.frappe.rows["Item"] = [item("LAB-L")]
        self.frappe.rows["Item Price"] = [price("LAB-L", 210.0)]
        self.assertEqual(self.search("LINKED")["items"], [{"name": "LINKED", "itemCode": "LAB-L"}])
        detail = self.detail("LINKED")
        self.assertEqual(detail["itemCode"], "LAB-L")
        self.assertEqual(detail["referencePrice"], {"amount": 210.0, "currency": "THB"})

    def test_disabled_template_or_item_is_reported_as_disabled(self):
        self.frappe.rows["Lab Test Template"][0]["disabled"] = 1
        self.assertIs(self.detail("CBC")["disabled"], True)
        self.frappe.rows["Lab Test Template"][0]["disabled"] = 0
        self.frappe.rows["Item"][0]["disabled"] = 1
        self.assertIs(self.detail("CBC")["disabled"], True)

    def test_missing_department_is_reported_without_denying_detail(self):
        self.frappe.rows["Lab Test Template"][0]["department"] = ""
        result = self.detail("CBC")
        self.assertEqual(result["department"], "")
        self.assertEqual(result["referencePrice"], {"amount": 320.0, "currency": "THB"})


class RevocationTests(CatalogueTestCase):
    def test_revoked_template_read_denies_detail_after_a_successful_search(self):
        self.assertEqual(self.search("CBC")["items"], [{"name": "CBC", "itemCode": "LAB-CBC"}])
        marker = len(self.frappe.calls)
        self.frappe.denied_documents.add(("Lab Test Template", "CBC"))
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.assertEqual(self.calls_since(marker, "get_list") and [
            call for call in self.calls_since(marker, "get_list") if call[1] == "Item Price"
        ], [])

    def test_masked_field_in_the_current_snapshot_prevents_disclosure(self):
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        marker = len(self.frappe.calls)
        self.frappe.masked["Lab Test Template"] = ("department",)
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.assertEqual(
            [call for call in self.calls_since(marker, "get_doc")
             if call[1] == "Lab Test Template"],
            [],
        )

    def test_mask_appearing_only_in_the_fresh_snapshot_prevents_disclosure(self):
        self.frappe.fresh_masked["Lab Test Template"] = ("department",)
        with self.assertRaises(Denied):
            self.search("CBC")
        self.assertEqual(self.list_calls("Lab Test Template"), [])

    def test_permlevel_drift_between_snapshots_is_refused(self):
        self.frappe.fresh_levels["Item"] = {"is_sales_item": 2}
        with self.assertRaises(Denied):
            self.search("CBC")
        self.assertEqual(self.list_calls("Lab Test Template"), [])

    def test_missing_and_inaccessible_detail_share_an_opaque_denial(self):
        with self.assertRaises(Denied):
            self.detail("NO-SUCH-TEST")
        self.frappe.denied_doctypes.add("Medical Department")
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.frappe.denied_doctypes.clear()
        self.frappe.denied_documents.add(("Medical Department", "Pathology"))
        with self.assertRaises(Denied):
            self.detail("CBC")


class ListProofTests(CatalogueTestCase):
    def test_hidden_template_row_denies_without_loading_the_document(self):
        self.frappe.hidden_documents.add(("Lab Test Template", "CBC"))
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.assertEqual(
            [call for call in self.calls_since(0, "get_doc")
             if call[1] == "Lab Test Template"],
            [],
        )

    def test_hidden_item_row_denies_without_loading_the_item_or_its_price(self):
        self.frappe.hidden_documents.add(("Item", "LAB-CBC"))
        with self.assertRaises(Denied):
            self.detail("CBC")
        loaded = [call for call in self.calls_since(0, "get_doc") if call[1] == "Item"]
        self.assertEqual(loaded, [])
        self.assertEqual(self.list_calls("Item Price"), [])

    def test_hidden_department_row_denies(self):
        self.frappe.hidden_documents.add(("Medical Department", "Pathology"))
        with self.assertRaises(Denied):
            self.detail("CBC")

    def test_list_visible_but_document_denied_stops_before_pricing(self):
        self.frappe.denied_documents.add(("Item", "LAB-CBC"))
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.assertEqual(self.list_calls("Item Price"), [])
        self.assertEqual(
            [call for call in self.frappe.calls if call[0] == "get_single_value"], []
        )

    def test_search_uses_list_visibility_while_detail_uses_both(self):
        self.frappe.hidden_documents.add(("Item", "LAB-CBC"))
        self.assertEqual(self.search("CBC")["items"], [])
        self.frappe.hidden_documents.clear()
        self.frappe.denied_documents.add(("Lab Test Template", "CBC"))
        self.assertEqual(self.search("CBC")["items"], [])
        with self.assertRaises(Denied):
            self.detail("CBC")


class ReferencePriceTests(CatalogueTestCase):
    def test_ambiguous_overlapping_prices_return_null(self):
        self.frappe.rows["Item Price"] = [price("LAB-CBC", 320.0), price("LAB-CBC", 350.0)]
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_conditional_scope_rows_cannot_make_a_generic_row_look_unique(self):
        # generic + customer + generic: two unconditional rows are candidates.
        self.frappe.rows["Item Price"] = [
            price("LAB-CBC", 320.0, name="IP-1"),
            price("LAB-CBC", 900.0, name="IP-2", customer="CUST-1"),
            price("LAB-CBC", 350.0, name="IP-3"),
        ]
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_only_expired_prices_return_null(self):
        self.frappe.rows["Item Price"] = [
            price("LAB-CBC", 320.0, valid_from="2025-01-01", valid_upto="2025-12-31"),
        ]
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_wrong_unit_currency_or_price_list_returns_null(self):
        for row in (
            price("LAB-CBC", 320.0, uom="Box"),
            price("LAB-CBC", 320.0, currency="USD"),
            price("LAB-CBC", 320.0, price_list="Other List"),
            price("LAB-CBC", 320.0, customer="CUST-1"),
            price("LAB-CBC", 320.0, batch_no="BATCH-1"),
        ):
            with self.subTest(row=row):
                self.frappe.rows["Item Price"] = [row]
                self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_additional_active_row_hidden_from_the_list_returns_null(self):
        # Two active generic rows exist; the caller can list only one.
        self.frappe.rows["Item Price"] = [
            price("LAB-CBC", 320.0, name="IP-1"),
            price("LAB-CBC", 350.0, name="IP-2"),
        ]
        self.frappe.hidden_documents.add(("Item Price", "IP-2"))
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_row_whose_document_read_is_refused_returns_null(self):
        self.frappe.denied_documents.add(("Item Price", "IP-LAB-CBC-320.0-Unit"))
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_missing_projected_price_keys_are_not_treated_as_unset(self):
        complete = price("LAB-CBC", 320.0)
        for field in ("customer", "supplier", "batch_no", "packing_unit", "currency"):
            with self.subTest(field=field):
                partial = dict(complete)
                partial.pop(field)
                self.frappe.rows["Item Price"] = [partial]
                # Projection always names every field, so a native row that
                # omits one is unprovable rather than an unset conditional.
                self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_missing_price_authority_keeps_the_master_and_reports_null(self):
        self.frappe.denied_doctypes.add("Item Price")
        result = self.detail("CBC")
        self.assertEqual(
            (result["name"], result["itemCode"], result["department"]),
            ("CBC", "LAB-CBC", "Pathology"),
        )
        self.assertIs(result["referencePrice"], None)
        self.frappe.denied_doctypes.clear()
        self.frappe.no_read_grant.add("Price List")
        self.assertIs(self.detail("CBC")["referencePrice"], None)
        self.frappe.no_read_grant.clear()
        self.frappe.masked["Selling Settings"] = ("selling_price_list",)
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_owner_only_read_grant_is_not_price_authority(self):
        self.frappe.owner_only.add("Item Price")
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_unreadable_or_invisible_references_return_null(self):
        self.frappe.hidden_documents.add(("UOM", "Unit"))
        self.assertIs(self.detail("CBC")["referencePrice"], None)
        self.frappe.hidden_documents.clear()
        self.frappe.hidden_documents.add(("Currency", "THB"))
        self.assertIs(self.detail("CBC")["referencePrice"], None)
        self.frappe.hidden_documents.clear()
        self.frappe.denied_doctypes.add("Currency")
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_unreadable_price_list_document_or_missing_row_returns_null(self):
        self.frappe.denied_doctypes.add("Price List")
        self.assertIs(self.detail("CBC")["referencePrice"], None)
        self.frappe.denied_doctypes.clear()
        self.frappe.hidden_documents.add(("Price List", "Standard Selling"))
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_non_selling_or_disabled_price_list_returns_null(self):
        for field, value in (("selling", 0), ("enabled", 0)):
            with self.subTest(field=field):
                self.frappe.rows["Price List"] = [dict(PRICE_LIST, **{field: value})]
                self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_unique_effective_price_for_today_with_matching_currency_and_unit(self):
        self.frappe.rows["Item Price"] = [
            price("LAB-CBC", 300.0, valid_from="2024-01-01", valid_upto="2025-12-31"),
            price("LAB-CBC", 320.0, valid_from="2026-01-01", valid_upto="2026-12-31"),
            price("LAB-CBC", 400.0, valid_from="2027-01-01"),
        ]
        self.assertEqual(
            self.detail("CBC")["referencePrice"], {"amount": 320.0, "currency": "THB"}
        )

    def test_decimal_price_is_reported_as_a_number(self):
        from decimal import Decimal

        self.frappe.rows["Item Price"] = [price("LAB-CBC", Decimal("320.25"))]
        self.assertEqual(
            self.detail("CBC")["referencePrice"], {"amount": 320.25, "currency": "THB"}
        )

    def test_unprovable_amounts_return_null(self):
        from decimal import Decimal

        for rate in (True, "320", float("nan"), float("inf"), -1.0, Decimal("NaN")):
            with self.subTest(rate=rate):
                self.frappe.rows["Item Price"] = [price("LAB-CBC", rate)]
                self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_missing_selling_price_list_returns_null(self):
        self.frappe.selling_price_list = None
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_price_query_filters_conditional_scope_natively_and_aligns_valid_from(self):
        self.detail("CBC")
        query = self.list_calls("Item Price")[0]
        filters = [tuple(condition) for condition in query[2]]
        for field in ("customer", "supplier", "batch_no", "packing_unit"):
            self.assertIn((field, "is", "not set"), filters)
        self.assertIn(("selling", "=", 1), filters)
        self.assertIn(("docstatus", "!=", 2), filters)
        # The count has no db_query_compat, so the NULL start is excluded on
        # both sides by an explicit predicate.
        self.assertIn(("valid_from", "is", "set"), filters)
        self.assertIn(("valid_from", "<=", "2026-12-16"), filters)
        self.assertEqual(query[6], 2)
        counts = [
            call for call in self.frappe.calls
            if call[0] == "count" and call[1] == "Item Price"
        ]
        self.assertEqual(len(counts), 2)
        self.assertEqual(counts[0][2], query[2])
        self.assertEqual(
            [tuple(condition) for condition in counts[1][2]],
            filters + [("valid_upto", "<", "2026-12-16")],
        )


class AuthorityTests(CatalogueTestCase):
    def test_unsigned_legacy_session_is_denied_before_any_read(self):
        with patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=None,
        ), self.assertRaises(Denied):
            self.search("CBC")
        self.assertEqual(self.list_calls(), [])

    def test_selected_workspace_denial_is_not_swallowed(self):
        with patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            side_effect=Denied("denied workspace"),
        ), self.assertRaises(Denied):
            self.search("CBC")
        self.assertEqual(self.list_calls(), [])

    def test_custom_role_with_every_write_flag_off_can_still_read(self):
        result = self.search("CBC")
        self.assertEqual(result["items"], [{"name": "CBC", "itemCode": "LAB-CBC"}])
        self.assertEqual(self.detail("CBC")["itemCode"], "LAB-CBC")
        self.assertEqual(
            {call[1] for call in self.frappe.calls if call[0] == "get_single_value"},
            {"Selling Settings"},
        )

    def test_denied_admin_and_denied_clinic_admin_get_no_read(self):
        with patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            side_effect=Denied("administrator"),
        ), self.assertRaises(Denied):
            self.search("CBC")
        self.frappe.denied_doctypes.add("Lab Test Template")
        with self.assertRaises(Denied):
            self.search("CBC")
        with self.assertRaises(Denied):
            self.detail("CBC")

    def test_request_scope_requires_every_master_document_and_field(self):
        for doctype in ("Lab Test Template", "Item", "Medical Department"):
            with self.subTest(doctype=doctype):
                self.frappe.denied_doctypes.add(doctype)
                with self.assertRaises(Denied):
                    self.search("CBC")
                self.frappe.denied_doctypes.clear()
        for doctype, field in (
            ("Lab Test Template", "lab_test_code"),
            ("Item", "is_sales_item"),
        ):
            with self.subTest(field=field):
                self.frappe.masked[doctype] = (field,)
                with self.assertRaises(Denied):
                    self.search("CBC")
                self.frappe.masked.clear()

    def test_stale_cached_roles_fail_closed_on_every_request(self):
        self.frappe.stored_roles = ("Clinic Reception", "Clinic Manager")
        with self.assertRaises(Denied):
            self.search("CBC")
        self.assertEqual(self.list_calls(), [])
        self.frappe.stored_roles = ("Clinic Reception",)
        self.frappe.session_roles = ("All", "Guest", "Desk User", "Clinic Reception",
                                     "Clinic Manager")
        with self.assertRaises(Denied):
            self.detail("CBC")

    def test_unreadable_stored_roles_is_a_sanitized_unavailable(self):
        self.frappe.stored_roles_error = RuntimeError("role table unavailable")
        self.assertEqual(self.search("CBC"), {"code": "UNAVAILABLE"})
        self.assertEqual(self.list_calls(), [])

    def test_revoked_read_grant_fails_closed(self):
        self.frappe.no_read_grant.add("Lab Test Template")
        with self.assertRaises(Denied):
            self.search("CBC")
        self.frappe.no_read_grant.clear()
        self.frappe.no_read_grant.add("Item")
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.assertEqual(self.list_calls("Item Price"), [])

    def test_company_scope_is_required_on_every_request(self):
        self.frappe.hidden_documents.add(("Company", "Clinic Co"))
        with self.assertRaises(Denied):
            self.search("CBC")
        self.frappe.hidden_documents.clear()
        self.frappe.rows["Company"].append({"name": "Second Co", "is_group": 0})
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.frappe.rows["Company"] = [dict(COMPANY)]
        self.frappe.denied_doctypes.add("Company")
        with self.assertRaises(Denied):
            self.search("CBC")
        self.frappe.denied_doctypes.clear()
        self.frappe.rows["Company"] = []
        with self.assertRaises(Denied):
            self.detail("CBC")

    def test_company_revocation_between_search_and_detail_denies(self):
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        marker = len(self.frappe.calls)
        self.frappe.hidden_documents.add(("Company", "Clinic Co"))
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.assertEqual(self.calls_since(marker, "get_doc"), [])
        self.assertEqual(
            [call for call in self.calls_since(marker, "get_list") if call[1] == "Item Price"],
            [],
        )


class TransientFailureTests(CatalogueTestCase):
    def test_native_search_failure_is_a_sanitized_unavailable(self):
        native = self.frappe.get_list

        def explode(doctype, **kwargs):
            if doctype == "Lab Test Template":
                raise RuntimeError("database gone")
            return native(doctype, **kwargs)

        self.frappe.get_list = explode
        result = self.search("CBC")
        self.assertEqual(result, {"code": "UNAVAILABLE"})
        self.assertEqual(self.frappe.local.message_log, [])

    def test_native_detail_failure_is_a_sanitized_unavailable(self):
        native = self.frappe.get_doc

        def explode(doctype, name):
            if doctype == "Lab Test Template":
                raise RuntimeError("database gone")
            return native(doctype, name)

        self.frappe.get_doc = explode
        self.assertEqual(self.detail("CBC"), {"code": "UNAVAILABLE"})

    def test_transient_role_probe_is_unavailable_not_a_denial(self):
        self.frappe.session_roles_error = RuntimeError("roles unavailable")
        self.assertEqual(self.search("CBC"), {"code": "UNAVAILABLE"})
        self.gateway.deny = Mock(side_effect=AssertionError("must not deny"))
        self.assertEqual(self.detail("CBC"), {"code": "UNAVAILABLE"})


class UserPermissionFreshnessTests(CatalogueTestCase):
    """The native User Permission cache is corroborated read-only.

    Native authorization is not limited to the doctype being read: every
    non-ignored link field of the parent document and of its child records is
    also checked against the same projection, so the freshness proof has to
    cover those targets too.
    """

    def _stored(self, *rules):
        self.frappe.rows["User Permission"] = [
            {
                "name": f"UP-{index}", "user": "staff@example.test",
                "allow": rule[0], "for_value": rule[1],
                "applicable_for": rule[2] if len(rule) > 2 else None,
                "is_default": 0,
                "hide_descendants": rule[3] if len(rule) > 3 else 0,
            }
            for index, rule in enumerate(rules)
        ]

    def _cached(self, *rules):
        projection = {}
        for rule in rules:
            projection.setdefault(rule[0], []).append(
                {"doc": rule[1],
                 "applicable_for": rule[2] if len(rule) > 2 else None,
                 "is_default": 0,
                 "hide_descendants": rule[3] if len(rule) > 3 else 0}
            )
        self.frappe.user_permission_cache = projection

    def _tree(self, doctype, nodes):
        self.frappe.nested.add(doctype)
        self.frappe.rows[doctype] = [
            {"name": name, "lft": lft, "rgt": rgt} for name, lft, rgt in nodes
        ]

    def test_absent_cache_is_current_and_scoped_users_are_not_refused(self):
        self._stored(("Company", "Clinic Co"))
        self.assertIsNone(self.frappe.user_permission_cache)
        self.assertEqual(
            self.search("CBC")["items"], [{"name": "CBC", "itemCode": "LAB-CBC"}]
        )

    def test_matching_cache_is_current(self):
        self._stored(("Company", "Clinic Co"))
        self._cached(("Company", "Clinic Co"))
        self.assertEqual(len(self.search("CBC")["items"]), 1)

    def test_revoked_rule_still_cached_denies(self):
        self._stored()
        self._cached(("Company", "Clinic Co"))
        with self.assertRaises(Denied):
            self.search("CBC")
        self.assertEqual(self.list_calls("Lab Test Template"), [])

    def test_stored_rule_missing_from_the_cache_denies(self):
        self._stored(("Item", "LAB-CBC"))
        self._cached()
        with self.assertRaises(Denied):
            self.detail("CBC")

    def test_ignored_and_unrelated_cached_rules_are_not_stale(self):
        self._stored(("Company", "Clinic Co"))
        self._cached(("Company", "Clinic Co"))
        # ``Warehouse`` is only reached through an ignored link field.
        self.frappe.user_permission_cache["Warehouse"] = [
            {"doc": "WH-1", "applicable_for": None, "is_default": 0,
             "hide_descendants": 0}
        ]
        self.assertEqual(len(self.search("CBC")["items"]), 1)

    def test_nested_descendant_inside_a_current_root_is_current(self):
        self._tree("Item Group", [("GROUP-ROOT", 1, 10), ("GROUP-CHILD", 2, 3)])
        self._stored(("Item Group", "GROUP-ROOT"))
        self._cached(("Item Group", "GROUP-ROOT"), ("Item Group", "GROUP-CHILD"))
        self.assertEqual(len(self.search("CBC")["items"]), 1)

    def test_descendant_moved_out_of_the_root_is_stale(self):
        self._tree("Item Group", [("GROUP-ROOT", 1, 10), ("GROUP-CHILD", 12, 13)])
        self._stored(("Item Group", "GROUP-ROOT"))
        self._cached(("Item Group", "GROUP-ROOT"), ("Item Group", "GROUP-CHILD"))
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_removed_root_leaves_its_cached_expansion_stale(self):
        self._tree("Item Group", [("GROUP-ROOT", 1, 10), ("GROUP-CHILD", 2, 3)])
        self._stored()
        self._cached(("Item Group", "GROUP-ROOT"), ("Item Group", "GROUP-CHILD"))
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_changed_hide_descendants_makes_the_cached_expansion_stale(self):
        self._tree("Item Group", [("GROUP-ROOT", 1, 10), ("GROUP-CHILD", 2, 3)])
        self._stored(("Item Group", "GROUP-ROOT", None, 1))
        self._cached(("Item Group", "GROUP-ROOT", None, 1),
                     ("Item Group", "GROUP-CHILD"))
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_descendant_of_a_non_nested_doctype_is_stale(self):
        self._stored(("Item Group", "GROUP-ROOT"))
        self._cached(("Item Group", "GROUP-ROOT"), ("Item Group", "GROUP-CHILD"))
        self.frappe.rows["Item Group"] = [
            {"name": "GROUP-ROOT", "lft": 1, "rgt": 10},
            {"name": "GROUP-CHILD", "lft": 2, "rgt": 3},
        ]
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_stale_rule_on_a_linked_doctype_denies_the_master(self):
        # ``Item.item_group`` is a live link: native reads consult Item Group.
        self._stored()
        self._cached(("Item Group", "GROUP-ROOT"))
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_stale_rule_reached_only_through_a_child_table_denies(self):
        self.frappe.table_fields["Item"] = ("Item Default",)
        self.frappe.link_fields["Item Default"] = [_link("supplier", "Supplier")]
        self._stored()
        self._cached(("Supplier", "SUP-1"))
        with self.assertRaises(Denied):
            self.search("CBC")

        self.frappe.table_fields.clear()
        self.frappe.link_fields.pop("Item Default")
        self.assertEqual(len(self.search("CBC")["items"]), 1)

    def test_price_only_rule_mismatch_keeps_the_master_and_drops_the_price(self):
        # ``Price List`` is reached from Item Price only, never from the master.
        self._stored()
        self._cached(("Price List", "Standard Selling"))
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        result = self.detail("CBC")
        self.assertEqual(result["itemCode"], "LAB-CBC")
        self.assertIs(result["referencePrice"], None)
        # Control: the same rule set, matching, still yields the price, so the
        # price really is what the price-only evidence gates.
        self._stored(("Price List", "Standard Selling"))
        self._cached(("Price List", "Standard Selling"))
        self.assertEqual(
            self.detail("CBC")["referencePrice"], {"amount": 320.0, "currency": "THB"}
        )

    def test_empty_string_applicable_for_is_unrestricted(self):
        # Pinned permissions.py: ``not applicable_for`` covers ``None`` and ``""``.
        self._stored(("Company", "Clinic Co", "", 0))
        self._cached(("Company", "Clinic Co", None, 0))
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        self._cached(("Company", "Clinic Co", "", 0))
        self.assertEqual(len(self.search("CBC")["items"]), 1)

    def test_scoped_rule_for_another_doctype_is_not_unrestricted_evidence(self):
        # The rule applies to Item, so a different applicable_for is a mismatch.
        self._stored(("Company", "Clinic Co", "Item", 0))
        self._cached(("Company", "Clinic Co", None, 0))
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_cold_cache_still_reads_and_counts_the_stored_evidence(self):
        self._stored(("Company", "Clinic Co"))
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        self.assertIn(("get_user_permissions", "staff@example.test"),
                      self.frappe.calls)
        self.assertIn(("get_values", "User Permission", {"user": "staff@example.test"},
                       ("allow", "for_value", "applicable_for", "is_default",
                        "hide_descendants")),
                      self.frappe.calls)
        counts = [call for call in self.frappe.calls
                  if call[0] == "count" and call[1] == "User Permission"]
        self.assertEqual(counts, [("count", "User Permission",
                                   {"user": "staff@example.test"})])

    def test_cold_cache_with_oversized_evidence_denies(self):
        self._stored(*[("Company", f"Co-{index}") for index in range(65)])
        self.assertIsNone(self.frappe.user_permission_cache)
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_cold_cache_with_a_malformed_row_denies(self):
        self._stored(("Company", "Clinic Co", None, 2))
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_malformed_cache_denies(self):
        for cached in (["not", "a", "mapping"],
                       {"Company": [{"doc": "Clinic Co"}]},
                       {"Company": [{"doc": "Clinic Co", "applicable_for": 7,
                                     "is_default": 0, "hide_descendants": 0}]}):
            with self.subTest(cached=cached):
                self.frappe.user_permission_cache = cached
                with self.assertRaises(Denied):
                    self.search("CBC")

    def test_cold_cache_partial_native_projection_denies(self):
        # Pinned ``get_user_permissions`` swallows a mid-rebuild SQLError and
        # returns what it had, without caching it.
        self._stored(("Company", "Clinic Co"), ("Item", "LAB-CBC"))
        self.frappe.native_projection_partial = True
        with self.assertRaises(Denied):
            self.search("CBC")
        self.assertIsNone(self.frappe.user_permission_cache)

    def test_native_projection_failure_is_unavailable(self):
        self.frappe.native_projection_error = RuntimeError("boom")
        self.assertEqual(self.search("CBC"), {"code": "UNAVAILABLE"})

    def test_unrestricted_caller_compares_two_empty_projections(self):
        self.assertEqual(self.frappe.rows.get("User Permission", []), [])
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        self.assertIn(("get_user_permissions", "staff@example.test"),
                      self.frappe.calls)
        self.assertEqual(self.frappe.user_permission_cache, {})

    def test_computed_child_table_link_is_part_of_the_proof(self):
        # Pinned has_permission walks ``get_all_children(include_computed=True)``
        # and meta.get_table_fields only reports computed tables when asked.
        self.frappe.computed_table_fields["Item"] = ("Item Computed Child",)
        self.frappe.link_fields["Item Computed Child"] = [_link("supplier", "Supplier")]
        self._stored()
        self._cached(("Supplier", "SUP-1"))
        with self.assertRaises(Denied):
            self.search("CBC")

        self.frappe.computed_table_fields.clear()
        self.frappe.link_fields.pop("Item Computed Child")
        self.assertEqual(len(self.search("CBC")["items"]), 1)

    def test_price_scoped_uom_rule_does_not_deny_the_master(self):
        # ``applicable_for="Item Price"`` restricts Item Price reads only, even
        # though UOM is also linked from Item.stock_uom.
        self._stored(("UOM", "Unit", "Item Price", 0))
        self._cached(("UOM", "Unit", "Item Price", 0))
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        self.assertEqual(
            self.detail("CBC")["referencePrice"], {"amount": 320.0, "currency": "THB"}
        )

        # The same rule, stale, still leaves the master readable and removes
        # only the price.
        self._stored()
        result = self.detail("CBC")
        self.assertEqual(result["itemCode"], "LAB-CBC")
        self.assertIs(result["referencePrice"], None)

    def test_multi_root_expansion_reads_each_node_once(self):
        self._tree("Item Group", [
            ("ROOT-A", 1, 4), ("ROOT-B", 5, 20), ("GROUP-CHILD", 6, 7),
        ])
        self._stored(("Item Group", "ROOT-A"), ("Item Group", "ROOT-B"))
        self._cached(("Item Group", "ROOT-A"), ("Item Group", "ROOT-B"),
                     ("Item Group", "GROUP-CHILD"))
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        lookups = [call[2] for call in self.frappe.calls
                   if call[0] == "get_value" and call[1] == "Item Group"]
        self.assertEqual(sorted(lookups), sorted(set(lookups)))
        self.assertEqual(sorted(lookups),
                         ["GROUP-CHILD", "ROOT-A", "ROOT-B"])

    def test_oversized_expansion_evidence_denies(self):
        count = access._MAX_EXPANDED_RULES + 1
        self._tree("Item Group", [("GROUP-ROOT", 1, 2 * count + 10)])
        self.frappe.rows["Item Group"] += [
            {"name": f"GROUP-{index}", "lft": 2 + 2 * index, "rgt": 3 + 2 * index}
            for index in range(count)
        ]
        self._stored(("Item Group", "GROUP-ROOT"))
        self._cached(("Item Group", "GROUP-ROOT"),
                     *[("Item Group", f"GROUP-{index}") for index in range(count)])
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_verified_schema_sizes_are_accepted(self):
        # Verified baseline: Item 8 child tables; Company + Item + children 28
        # unique non-ignored Link targets; Lab Test Template 4 child tables;
        # Medical Department 0 — 32 targets, 36 allowed names in total.
        self.frappe.link_fields["Company"] = [
            _link(f"company_link_{index}", f"Company-Target-{index}")
            for index in range(6)
        ]
        self.frappe.link_fields["Item"] = [
            _link("item_group", "Item Group"), _link("stock_uom", "UOM"),
            _link("direct_0", "Item Direct 0"), _link("direct_1", "Item Direct 1"),
        ]
        self.frappe.table_fields["Item"] = tuple(
            f"Item Child {index}" for index in range(8)
        )
        for index in range(8):
            self.frappe.link_fields[f"Item Child {index}"] = [
                _link(f"link_{slot}", f"Item Child {index} Target {slot}")
                for slot in range(3)
            ]
        self.frappe.table_fields["Lab Test Template"] = tuple(
            f"Template Child {index}" for index in range(4)
        )
        for index in range(4):
            self.frappe.link_fields[f"Template Child {index}"] = [
                _link("company", "Company-Target-0")
            ]
        self.assertGreaterEqual(access._MAX_LINKED_DOCTYPES, 36)
        self.assertGreaterEqual(access._MAX_LINKED_CHILD_TABLES, 8)
        self.assertEqual(len(self.search("CBC")["items"]), 1)

        # Additive extension: 8 Custom Field link targets still fit the headroom.
        self.frappe.link_fields["Company"] += [
            _link(f"custom_link_{index}", f"Custom-Target-{index}")
            for index in range(8)
        ]
        self.assertEqual(len(self.search("CBC")["items"]), 1)

        # A schema past the bounded headroom fails closed instead.
        self.frappe.link_fields["Company"] = [
            _link(f"extra_{index}", f"Extra-Target-{index}") for index in range(40)
        ]
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_child_tables_beyond_the_bounded_headroom_deny(self):
        self.frappe.table_fields["Item"] = tuple(
            f"Item Child {index}"
            for index in range(access._MAX_LINKED_CHILD_TABLES + 1)
        )
        for name in self.frappe.table_fields["Item"]:
            self.frappe.link_fields[name] = []
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_parent_link_drift_denies_even_when_rule_matches(self):
        self._stored(("Item Group", "Lab"))
        self._cached(("Item Group", "Lab"))
        links = [_link("item_group", "Item Group"), _link("stock_uom", "UOM")]
        self.frappe.link_fields["Item"] = links
        for fresh in (
            [_link("item_group", "Item Group", ignore=1), links[1]],
            [_link("item_group", "UOM"), _link("stock_uom", "Item Group")],
        ):
            with self.subTest(fresh=fresh):
                self.frappe.fresh_links = {"Item": fresh}
                with self.assertRaises(Denied):
                    self.search("CBC")
        self.frappe.link_fields["Item"] = [
            _link("item_group", "Item Group", ignore=1), links[1],
        ]
        self.frappe.fresh_links = {"Item": links}
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.frappe.link_fields["Item"] = links
        self.assertEqual(len(self.search("CBC")["items"]), 1)

    def test_computed_child_link_and_table_mapping_drift_deny(self):
        self._stored(("Supplier", "SUP"))
        self._cached(("Supplier", "SUP"))
        self.frappe.computed_table_fields["Item"] = ("Computed A", "Computed B")
        self.frappe.link_fields["Computed A"] = [_link("supplier", "Supplier", ignore=1)]
        self.frappe.link_fields["Computed B"] = [_link("supplier", "Supplier")]
        self.frappe.fresh_links = {"Computed A": [_link("supplier", "Supplier")]}
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.frappe.fresh_links.clear()
        self.frappe.fresh_computed_tables = {"Item": ("Computed B", "Computed A")}
        with self.assertRaises(Denied):
            self.search("CBC")
        self.frappe.fresh_computed_tables.clear()
        self.assertEqual(self.detail("CBC")["name"], "CBC")

    def test_price_only_link_drift_suppresses_price(self):
        self.frappe.fresh_links = {"Item Price": [
            _link("customer", "Customer", ignore=1),
            *[field for field in self.frappe.link_fields["Item Price"]
              if field.fieldname != "customer"],
        ]}
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        self.assertIsNone(self.detail("CBC")["referencePrice"])
        self.frappe.fresh_links.clear()
        self.assertIsNotNone(self.detail("CBC")["referencePrice"])

    def test_oversized_projection_stops_before_trailing_entry(self):
        class UnreadEntry(dict):
            def get(self, *args):
                raise AssertionError("traversed beyond projection budget")

        self._cached(*[("Item", f"LAB-{index}")
                       for index in range(access._MAX_EXPANDED_RULES + 1)])
        self.frappe.user_permission_cache["Item"].append(UnreadEntry())
        with self.assertRaises(Denied):
            self.search("CBC")

    def test_unreadable_user_permission_table_is_unavailable(self):
        # Cold cache: the corroboration still has to read stored evidence.
        self.frappe.db.get_values = Mock(side_effect=RuntimeError("gone"))
        self.assertEqual(self.search("CBC"), {"code": "UNAVAILABLE"})


class CountListAlignmentTests(CatalogueTestCase):
    """Raw count and visible list must agree on exactly one active row."""

    def test_null_start_row_visible_only_through_list_compat_returns_null(self):
        self.frappe.rows["Item Price"] = [
            price("LAB-CBC", 320.0, name="IP-VALID", valid_from="2026-01-01"),
            price("LAB-CBC", 999.0, name="IP-NULL", valid_from=None),
            price("LAB-CBC", 350.0, name="IP-HIDDEN", valid_from="2026-02-01"),
        ]
        self.frappe.hidden_documents.add(("Item Price", "IP-HIDDEN"))
        self.assertIs(self.detail("CBC")["referencePrice"], None)

    def test_two_visible_active_rows_are_never_a_single_price(self):
        self.frappe.rows["Item Price"] = [
            price("LAB-CBC", 320.0, name="IP-1"),
            price("LAB-CBC", 330.0, name="IP-2"),
        ]
        self.assertIs(self.detail("CBC")["referencePrice"], None)
        counts = [
            call for call in self.frappe.calls
            if call[0] == "count" and call[1] == "Item Price"
        ]
        self.assertEqual(len(counts), 2)

    def test_expired_rows_are_excluded_on_both_sides(self):
        self.frappe.rows["Item Price"] = [
            price("LAB-CBC", 300.0, valid_from="2025-01-01", valid_upto="2025-06-30"),
            price("LAB-CBC", 320.0, valid_from="2026-01-01"),
        ]
        self.assertEqual(
            self.detail("CBC")["referencePrice"], {"amount": 320.0, "currency": "THB"}
        )

    def test_numeric_zero_packing_unit_is_unset_but_zero_links_are_not(self):
        # Pinned IS_SET_EMPTY_VALUES: numeric zero is "not set" for numeric fields.
        self.frappe.rows["Item Price"] = [price("LAB-CBC", 320.0, packing_unit=0)]
        self.assertEqual(
            self.detail("CBC")["referencePrice"], {"amount": 320.0, "currency": "THB"}
        )
        for field in ("customer", "supplier", "batch_no"):
            with self.subTest(field=field):
                self.frappe.rows["Item Price"] = [price("LAB-CBC", 320.0, **{field: 0})]
                self.assertIs(self.detail("CBC")["referencePrice"], None)


class ExplicitEvidenceTests(CatalogueTestCase):
    def test_missing_is_stock_item_is_not_non_stock_evidence(self):
        self.frappe.rows["Item Price"] = [price("LAB-CBC", 320.0)]
        eligible = dict(self.frappe.rows["Item"][0])
        eligible.pop("is_stock_item")
        self.frappe.rows["Item"] = [eligible]
        self.assertEqual(self.search("CBC")["items"], [])
        with self.assertRaises(Denied):
            self.detail("CBC")

    def test_missing_is_sales_item_is_not_sales_evidence(self):
        self.frappe.rows["Item"] = [dict(item("LAB-CBC"), is_sales_item=None)]
        self.assertEqual(self.search("CBC")["items"], [])
        with self.assertRaises(Denied):
            self.detail("CBC")

    def test_missing_is_billable_is_not_billable_evidence(self):
        row = self.frappe.rows["Lab Test Template"][0]
        row.pop("is_billable")
        self.assertEqual(self.search("CBC")["items"], [])

    def test_masked_unit_suppresses_only_the_price(self):
        self.frappe.field_masks["Item"] = {"stock_uom": 1}
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        result = self.detail("CBC")
        self.assertEqual(result["itemCode"], "LAB-CBC")
        self.assertIs(result["referencePrice"], None)

    def test_document_permission_error_is_a_denial_not_unavailable(self):
        self.frappe.doc_permission_errors.add(("Lab Test Template", "CBC"))
        with self.assertRaises(Denied):
            self.detail("CBC")

    def test_permission_probe_error_is_unavailable_not_an_empty_search(self):
        self.frappe.permission_probe_error = RuntimeError("probe failed")
        self.frappe.permission_probe_doctypes = {
            "Lab Test Template", "Item", "Medical Department",
        }
        self.assertEqual(self.search("CBC"), {"code": "UNAVAILABLE"})
        self.assertEqual(self.detail("CBC"), {"code": "UNAVAILABLE"})

    def test_message_channels_are_cleared_after_success_and_after_unavailable(self):
        native = self.frappe.get_list

        def noisy(doctype, **kwargs):
            self.frappe.local.message_log.append("noisy")
            self.frappe.local.response["_server_messages"] = '["boom"]'
            self.frappe.local.response["messages"] = '["boom"]'
            self.frappe.local.response["errors"] = '["boom"]'
            self.frappe.local.flags.error_message = "boom"
            return native(doctype, **kwargs)

        self.frappe.get_list = noisy
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        self.assertEqual(self.frappe.local.message_log, [])
        for key in ("_server_messages", "messages", "errors"):
            self.assertNotIn(key, self.frappe.local.response)
        self.assertIsNone(self.frappe.local.flags.error_message)

        def broken(doctype, **kwargs):
            if doctype == "Lab Test Template":
                self.frappe.local.message_log.append("noisy")
                self.frappe.local.response["_server_messages"] = '["boom"]'
                raise RuntimeError("gone")
            return native(doctype, **kwargs)

        self.frappe.get_list = broken
        self.assertEqual(self.search("CBC"), {"code": "UNAVAILABLE"})
        self.assertEqual(self.frappe.local.message_log, [])
        self.assertNotIn("_server_messages", self.frappe.local.response)


class StaleEvidenceTests(CatalogueTestCase):
    def test_cached_acl_grant_with_fresh_revocation_denies(self):
        self.frappe.fresh_acl_missing.add("Lab Test Template")
        self.assertIs(
            self.frappe.has_permission("Lab Test Template", ptype="read"), True
        )
        with self.assertRaises(Denied):
            self.search("CBC")
        self.assertEqual(self.list_calls("Lab Test Template"), [])

    def test_fresh_revocation_on_a_name_only_reference_denies(self):
        for doctype in ("Medical Department", "Company"):
            with self.subTest(doctype=doctype):
                self.frappe.fresh_acl_missing.add(doctype)
                with self.assertRaises(Denied):
                    self.detail("CBC")
                self.frappe.fresh_acl_missing.clear()

    def test_fresh_revocation_on_price_references_only_removes_the_price(self):
        for doctype in ("UOM", "Currency"):
            with self.subTest(doctype=doctype):
                self.frappe.fresh_acl_missing.add(doctype)
                result = self.detail("CBC")
                self.assertEqual(result["itemCode"], "LAB-CBC")
                self.assertIs(result["referencePrice"], None)
                self.frappe.fresh_acl_missing.clear()

    def test_fresh_level0_authority_is_required_for_name_only_doctypes(self):
        self.frappe.read_levels["Medical Department"] = 1
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.frappe.read_levels.clear()
        self.frappe.read_levels["Company"] = 1
        with self.assertRaises(Denied):
            self.search("CBC")
        self.frappe.read_levels.clear()
        self.frappe.read_levels["UOM"] = 1
        result = self.detail("CBC")
        self.assertEqual(result["itemCode"], "LAB-CBC")
        self.assertIs(result["referencePrice"], None)

    def test_mask_only_in_the_fresh_field_definition_denies(self):
        self.frappe.fresh_field_masks["Lab Test Template"] = {"department": 1}
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.assertEqual(
            [call for call in self.frappe.calls if call[0] == "get_doc"
             and call[1] == "Lab Test Template"],
            [],
        )

    def test_company_is_group_freshness_is_required(self):
        self.frappe.fresh_field_masks["Company"] = {"is_group": 1}
        with self.assertRaises(Denied):
            self.search("CBC")
        self.frappe.fresh_field_masks.clear()
        self.frappe.fresh_levels["Company"] = {"is_group": 2}
        with self.assertRaises(Denied):
            self.search("CBC")


class ProductionAuthorizationTests(unittest.TestCase):
    def gateway(self):
        frappe = FakeFrappe()
        frappe.rows["Company"] = [dict(COMPANY)]
        frappe.rows["Medical Department"] = [{"name": "Pathology"}]
        gateway = Gateway(frappe)
        gateway.mark_no_store = Mock()
        gateway.csrf_token_valid = lambda token: token == "token"
        gateway.fresh_user_roles = frappe.stored_roles_for
        return frappe, gateway

    def test_real_production_gate_denies_an_unenrolled_caller(self):
        frappe, gateway = self.gateway()
        with patch.object(access, "_fresh_meta", frappe.fresh_meta), patch(
            "clinic_ui.endpoints.production_read.ENABLED",
            "clinic_ui_production_read_enabled",
        ), patch.dict("os.environ", {}, clear=False):
            import os

            os.environ.pop("CLINIC_UI_PRODUCTION_MARKER_PATH", None)
            with self.assertRaises(Denied):
                endpoint.search_labs(gateway, {"query": "CBC", "page": 1}, "token")
        self.assertEqual(
            [call for call in frappe.calls if call[0] == "get_list"], []
        )

    def test_endpoint_requests_strict_workspace_selection(self):
        frappe, gateway = self.gateway()
        with patch.object(access, "_fresh_meta", frappe.fresh_meta), patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=None,
        ) as authorize:
            with self.assertRaises(Denied):
                endpoint.search_labs(gateway, {"query": "CBC", "page": 1}, "token")
        kwargs = authorize.call_args.kwargs
        self.assertIs(kwargs["begun"], True)
        self.assertIs(kwargs["strict_selection"], True)
        self.assertIn("REC", authorize.call_args.args[1])


class SessionDiscoveryTests(unittest.TestCase):
    def legacy_gateway(self):
        return FakeGateway(
            site="marley.test",
            settings=settings(),
            current_session=session_view(sid="sid-abc123"),
            csrf_token="csrf-token-value",
        )

    def test_legacy_lane_never_advertises_catalogue_read(self):
        from clinic_ui.endpoints import session as session_endpoint

        fake = self.legacy_gateway()
        with patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected", return_value=None
        ), patch(
            "clinic_ui.runtime.lab_catalogue.discovery_available", return_value=True
        ):
            payload = session_endpoint.bootstrap(fake)
        self.assertNotIn("labCatalogueRead", payload)
        self.assertEqual(payload["mode"], "live")

    def test_production_lane_advertises_only_on_affirmative_discovery(self):
        from clinic_ui.endpoints import session as session_endpoint

        fake = self.legacy_gateway()
        enrolled = Settings(role_map=(), allowlist=(), epoch_secret=SECRET.encode())
        for available, expected in ((True, True), (False, None)):
            with self.subTest(available=available), patch(
                "clinic_ui.endpoints.production_read.authorize_if_selected",
                return_value=(enrolled, fake.current_session, "REC", ["REC"], fake.current_session.roles),
            ), patch(
                "clinic_ui.endpoints.session._finance_write_flags", return_value=(False, False)
            ), patch(
                "clinic_ui.endpoints.session._production_procurement_workspace",
                return_value=None,
            ), patch(
                "clinic_ui.endpoints.stock_write.enrolled_transfer_enabled",
                return_value=False,
            ), patch(
                "clinic_ui.endpoints.session._lab_catalogue_read",
                return_value=available,
            ):
                payload = session_endpoint.bootstrap(fake, workspace="REC")
            self.assertEqual(payload.get("labCatalogueRead"), expected)

    def test_session_helper_uses_the_safe_discovery_probe(self):
        from unittest.mock import MagicMock

        from clinic_ui.endpoints import session as session_endpoint

        fake = SimpleNamespace(frappe=MagicMock(), setting=lambda key: None)
        with patch(
            "clinic_ui.runtime.lab_catalogue.discovery_available", return_value=True
        ):
            self.assertIs(session_endpoint._lab_catalogue_read(fake), True)
        with patch(
            "clinic_ui.runtime.lab_catalogue.discovery_available", return_value=False
        ):
            self.assertIs(session_endpoint._lab_catalogue_read(fake), False)
        with patch(
            "clinic_ui.runtime.lab_catalogue.discovery_available",
            side_effect=RuntimeError("probe failed"),
        ):
            self.assertIs(session_endpoint._lab_catalogue_read(fake), False)

    def test_discovery_failure_never_breaks_the_session(self):
        from clinic_ui.endpoints import session as session_endpoint

        fake = self.legacy_gateway()
        with patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected", return_value=None
        ), patch(
            "clinic_ui.runtime.lab_catalogue.discovery_available",
            side_effect=RuntimeError("probe failed"),
        ):
            payload = session_endpoint.bootstrap(fake)
        self.assertNotIn("labCatalogueRead", payload)
        self.assertEqual(payload["mode"], "live")

    def test_discovery_requires_company_roles_and_master_fields(self):
        from clinic_ui.runtime import lab_catalogue

        frappe = FakeFrappe()
        frappe.rows["Company"] = [dict(COMPANY)]
        frappe.rows["Medical Department"] = [{"name": "Pathology"}]
        gateway = Gateway(frappe)
        gateway.fresh_user_roles = frappe.stored_roles_for
        with patch.object(access, "_fresh_meta", frappe.fresh_meta):
            self.assertIs(lab_catalogue.discovery_available(gateway), True)
            frappe.stored_roles = ("Clinic Reception", "Clinic Manager")
            self.assertIs(lab_catalogue.discovery_available(gateway), False)
            frappe.stored_roles = ("Clinic Reception",)
            frappe.rows["Company"] = []
            self.assertIs(lab_catalogue.discovery_available(gateway), False)
            frappe.rows["Company"] = [dict(COMPANY)]
            frappe.denied_doctypes.add("Item")
            self.assertIs(lab_catalogue.discovery_available(gateway), False)
            frappe.denied_doctypes.clear()
            frappe.denied_doctypes.add("Item Price")
            self.assertIs(lab_catalogue.discovery_available(gateway), True)
            frappe.denied_doctypes.clear()
            frappe.field_masks["Item"] = {"stock_uom": 1}
            self.assertIs(lab_catalogue.discovery_available(gateway), True)
            frappe.masked["Item"] = ("is_sales_item",)
            self.assertIs(lab_catalogue.discovery_available(gateway), False)
            frappe.masked.clear()
            frappe.field_masks.clear()
            self.assertIs(lab_catalogue.discovery_available(SimpleNamespace()), False)


class StaticSurfaceTests(unittest.TestCase):
    def _tree(self, relative):
        path = PACKAGE_ROOT / relative
        return path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    def test_both_rpcs_are_post_only_and_never_guest(self):
        _, tree = self._tree("api/clinical_master_forms.py")
        found = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef) or node.name not in {
                "search_labs", "lab_details",
            }:
                continue
            for decorator in node.decorator_list:
                call = decorator if isinstance(decorator, ast.Call) else None
                target = call.func if call else decorator
                if not isinstance(target, ast.Attribute) or target.attr != "whitelist":
                    continue
                keywords = {keyword.arg: ast.literal_eval(keyword.value)
                            for keyword in (call.keywords if call else [])}
                found[node.name] = keywords
        self.assertEqual(found, {
            "search_labs": {"methods": ["POST"]},
            "lab_details": {"methods": ["POST"]},
        })

    def test_new_read_surface_performs_no_dml(self):
        forbidden = {"insert", "save", "submit", "cancel", "delete", "set_value", "new_doc"}
        for relative in (
            "runtime/lab_catalogue.py",
            "runtime/lab_catalogue_access.py",
            "endpoints/lab_catalogue.py",
            "api/clinical_master_forms.py",
        ):
            path, tree = self._tree(relative)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                for keyword in node.keywords:
                    self.assertNotIn(
                        keyword.arg, ("ignore_permissions", "ignore_csrf"),
                        f"{path}: forbidden keyword {keyword.arg}",
                    )
                if isinstance(node.func, ast.Attribute):
                    self.assertNotIn(node.func.attr, forbidden, f"{path}: {node.func.attr}")
                if isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, forbidden, f"{path}: {node.func.id}")

    def test_whitelist_surface_lists_only_the_two_new_methods(self):
        from . import test_whitelist_surface as surface

        expected = {
            "clinic_ui.api.clinical_master_forms.search_labs",
            "clinic_ui.api.clinical_master_forms.lab_details",
        }
        self.assertTrue(expected.issubset(surface.EXPECTED_ENDPOINTS))
        for name in expected:
            self.assertEqual(surface.EXPECTED_METHODS[name], ["POST"])

    def test_success_paths_strip_message_channels(self):
        _, tree = self._tree("endpoints/lab_catalogue.py")
        stripped = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "strip_message_channels"
        ]
        self.assertTrue(stripped)


if __name__ == "__main__":
    unittest.main()
