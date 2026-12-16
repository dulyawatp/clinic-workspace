"""Offline tests for the read-only external Lab catalogue surface.

The fake framework below is a small, explicit query emulator, not a Frappe
simulation: it evaluates the filters the production code sends (equality,
``in``, ``<=``/``>=`` on dates and ``is not set``), applies the current native
read/field decisions, and records every call. Nothing here opens a database,
site, socket or write path.
"""

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.endpoints import lab_catalogue as endpoint
from clinic_ui.runtime.frappe_gateway import Gateway

from .fake_gateway import FakeGateway, session_view, settings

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


def _matches(row, filters):
    for field, expected in _conditions(filters):
        if isinstance(expected, tuple):
            operator, value = expected
            stored = row.get(field)
            if operator == "in":
                if stored not in value:
                    return False
            elif operator == "<=":
                if stored in (None, "") or str(stored)[:10] > value:
                    return False
            elif operator == ">=":
                if stored not in (None, "") and str(stored)[:10] < value:
                    return False
            elif operator == "!=":
                if stored == value:
                    return False
            elif operator == "is":
                if value == "not set" and stored not in (None, ""):
                    return False
                if value == "set" and stored in (None, ""):
                    return False
                if value not in ("not set", "set"):
                    raise AssertionError(f"unsupported operator: {expected}")
            else:
                raise AssertionError(f"unsupported operator: {expected}")
        elif row.get(field) != expected:
            return False
    return True


class FakeFrappe:
    """Minimal permission-aware read emulator."""

    PermissionError = Denied
    ValidationError = Invalid
    DoesNotExistError = Missing

    def __init__(self):
        self.session = SimpleNamespace(user="staff@example.test")
        self.local = Mock()
        self.rows = {
            "Lab Test Template": [],
            "Item": [],
            "Item Price": [],
            "Price List": [],
            "Medical Department": [],
        }
        self.denied_doctypes = set()
        self.denied_documents = set()
        self.masked = {}
        self.declared_fields = {}
        self.today_value = "2026-12-16"
        self.selling_price_list = "Standard Selling"
        self.calls = []
        self.utils = SimpleNamespace(
            today=lambda: self.today_value, nowdate=lambda: self.today_value
        )
        self.db = SimpleNamespace(
            get_single_value=self._single_value,
            set_value=self._forbidden_write,
            sql=self._forbidden_write,
        )
        self.get_list = self._get_list
        self.get_doc = self._get_doc
        self.get_meta = self._get_meta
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

    def _has_permission(self, doctype, ptype=None, doc=None, user=None):
        self.calls.append(("has_permission", doctype, ptype, doc))
        if doctype in self.denied_doctypes:
            return False
        if doc is not None and (doctype, doc) in self.denied_documents:
            return False
        return True

    def _get_meta(self, doctype):
        fields = self.declared_fields.get(doctype)
        if fields is None:
            fields = {
                "Lab Test Template": {
                    "lab_test_name", "lab_test_code", "department", "disabled",
                    "lab_test_template_type", "is_billable", "link_existing_item", "item",
                },
                "Item": {
                    "item_code", "is_stock_item", "is_sales_item", "disabled", "stock_uom",
                },
                "Item Price": {
                    "item_code", "price_list", "price_list_rate", "valid_from", "valid_upto",
                    "currency", "uom", "selling", "customer", "supplier", "batch_no",
                    "packing_unit",
                },
                "Price List": {"currency", "selling", "enabled"},
            }.get(doctype, set())
        masked = self.masked.get(doctype, ())
        return SimpleNamespace(
            get_field=lambda name: SimpleNamespace(permlevel=0) if name in fields else None,
            get_permlevel_access=lambda ptype, user=None: {0},
            get_masked_fields=lambda: [SimpleNamespace(fieldname=name) for name in masked],
        )

    def _get_doc(self, doctype, name):
        self.calls.append(("get_doc", doctype, name))
        for row in self.rows.get(doctype, ()):
            if row.get("name") == name:
                return SimpleNamespace(**row)
        raise Missing(name)

    def _get_list(self, doctype, filters=None, or_filters=None, fields=None,
                  order_by=None, limit_start=0, limit_page_length=None):
        self.calls.append(
            ("get_list", doctype, filters, or_filters, tuple(fields or ()), limit_start,
             limit_page_length)
        )
        rows = [
            dict(row) for row in self.rows.get(doctype, ())
            if _matches(row, filters)
            and (not or_filters or any(_matches(row, [group]) for group in or_filters))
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
            rows = [{field: row.get(field) for field in fields} for row in rows]
        return rows


def template(name, code, *, kind="No Result", billable=1, link=0, item=None,
             disabled=0, department="Pathology", template_name=None):
    return {
        "name": name,
        "lab_test_name": template_name if template_name is not None else name,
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
        "selling": 1, "customer": None, "supplier": None, "batch_no": None,
        "packing_unit": None,
    }
    row.update(extra)
    return row


PRICE_LIST = {
    "name": "Standard Selling", "currency": "THB", "selling": 1, "enabled": 1,
}


class CatalogueTestCase(unittest.TestCase):
    """Shared fixture: one permitted catalogue and a recorded call log."""

    def setUp(self):
        self.frappe = FakeFrappe()
        self.frappe.rows["Price List"] = [dict(PRICE_LIST)]
        self.frappe.rows["Medical Department"] = [
            {"name": "Pathology"}, {"name": "Radiology"},
        ]
        self.frappe.rows["Lab Test Template"] = [
            template("CBC", "LAB-CBC"),
        ]
        self.frappe.rows["Item"] = [item("LAB-CBC")]
        self.frappe.rows["Item Price"] = [price("LAB-CBC", 320.0)]
        self.gateway = Gateway(self.frappe)
        self.gateway.mark_no_store = Mock()
        self.gateway.csrf_token_valid = lambda token: token == "token"
        self.authorize = patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(
                SimpleNamespace(), SimpleNamespace(user="staff@example.test", roles=("Clinic Reception",)),
                "REC", ("REC",),
            ),
        )
        self.authorize.start()
        self.addCleanup(self.authorize.stop)
        self.addCleanup(patch.stopall)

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


class SearchShapeTests(CatalogueTestCase):
    def test_exact_response_shape_and_literal_thai_substring(self):
        self.frappe.rows["Lab Test Template"].append(
            template("ตรวจเลือด", "LAB-TH")
        )
        self.frappe.rows["Item"].append(item("LAB-TH"))
        result = self.search("ตรวจ")
        self.assertEqual(set(result), {"items", "hasNext"})
        self.assertEqual(result["items"], [{"name": "ตรวจเลือด", "itemCode": "LAB-TH"}])
        self.assertEqual(set(result["items"][0]), {"name", "itemCode"})
        self.assertIs(result["hasNext"], False)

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

    def test_detail_rejects_extra_fields_and_bad_csrf(self):
        with self.assertRaises(Invalid):
            endpoint.lab_details(self.gateway, {"name": "CBC", "item": "LAB-CBC"}, "token")
        with self.assertRaises(Invalid):
            endpoint.lab_details(self.gateway, {}, "token")
        with self.assertRaises(Denied):
            self.detail("CBC", token="wrong")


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
        self.frappe.rows["Lab Test Template"] = [
            template("A", "X-1"), template("B", "X%1"),
        ]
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
        # Visible: 1..20 and 56..60.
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

    def test_scan_exhaustion_returns_unavailable_rather_than_a_partial_page(self):
        # Ten full batches of non-matching rows exhaust the bounded scan.
        self.frappe.rows["Lab Test Template"] = [
            template(f"Z-{index:05d}", f"LAB-Z-{index}") for index in range(1000)
        ]
        self.frappe.rows["Item"] = [
            item(f"LAB-Z-{index}") for index in range(1000)
        ]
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
        bounds = [
            (call[5], call[6]) for call in self.list_calls("Lab Test Template")
        ]
        self.assertEqual(bounds[0], (0, 100))
        for start, length in bounds:
            self.assertLessEqual(length, 100)
            self.assertLess(start, 1000)


class EligibilityAndRevocationTests(CatalogueTestCase):
    def test_unsupported_templates_are_never_listed(self):
        self.frappe.rows["Lab Test Template"] = [
            template("GROUPED", "LAB-G", kind="Group"),
            template("UNBILLED", "LAB-U", billable=0),
            template("LINKED", "LAB-L", link=1),
            template("STOCKED", "LAB-S"),
            template("NOTSALES", "LAB-N"),
            template("CODEMISMATCH", "LAB-M"),
            template("GOOD", "LAB-OK"),
        ]
        self.frappe.rows["Item"] = [
            item("LAB-G"), item("LAB-U"), item("LAB-L"), item("LAB-S", stock=1),
            item("LAB-N", sales=0), dict(item("LAB-M"), item_code="LAB-OTHER"),
            item("LAB-OK"),
        ]
        self.assertEqual(
            self.search("LAB-")["items"], [{"name": "GOOD", "itemCode": "LAB-OK"}]
        )

    def test_revoked_template_read_denies_detail_after_a_successful_search(self):
        self.assertEqual(self.search("CBC")["items"], [{"name": "CBC", "itemCode": "LAB-CBC"}])
        before = len(self.frappe.calls)
        self.frappe.denied_documents.add(("Lab Test Template", "CBC"))
        with self.assertRaises(Denied):
            self.detail("CBC")
        after = [call for call in self.frappe.calls[before:] if call[0] == "get_list"]
        self.assertEqual(after, [])

    def test_masked_field_between_search_and_detail_prevents_disclosure(self):
        self.assertEqual(len(self.search("CBC")["items"]), 1)
        before = len(self.frappe.calls)
        self.frappe.masked["Lab Test Template"] = ("department",)
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.assertEqual(
            [call for call in self.frappe.calls[before:] if call[0] == "get_doc"], []
        )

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

    def test_disabled_template_or_item_is_reported_as_disabled(self):
        self.frappe.rows["Lab Test Template"][0]["disabled"] = 1
        self.assertIs(self.detail("CBC")["disabled"], True)
        self.frappe.rows["Lab Test Template"][0]["disabled"] = 0
        self.frappe.rows["Item"][0]["disabled"] = 1
        self.assertIs(self.detail("CBC")["disabled"], True)


class ReferencePriceTests(CatalogueTestCase):
    def test_ambiguous_overlapping_prices_return_null(self):
        self.frappe.rows["Item Price"] = [price("LAB-CBC", 320.0), price("LAB-CBC", 350.0)]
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

    def test_unreadable_price_rows_and_price_list_return_null(self):
        self.frappe.denied_doctypes.add("Item Price")
        with self.assertRaises(Denied):
            self.detail("CBC")
        self.frappe.denied_doctypes.clear()
        self.frappe.rows["Price List"][0]["selling"] = 0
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

    def test_missing_department_is_reported_without_denying_detail(self):
        self.frappe.rows["Lab Test Template"][0]["department"] = ""
        result = self.detail("CBC")
        self.assertEqual(result["department"], "")
        self.assertEqual(result["referencePrice"], {"amount": 320.0, "currency": "THB"})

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
        # No write switch, feature flag or named clinic role is consulted: the
        # native read decisions are the whole authority.
        self.frappe.calls.clear()
        result = self.search("CBC")
        self.assertEqual(result["items"], [{"name": "CBC", "itemCode": "LAB-CBC"}])
        self.assertEqual(self.detail("CBC")["itemCode"], "LAB-CBC")
        self.assertEqual(
            {call[1] for call in self.frappe.calls if call[0] == "get_single_value"},
            {"Selling Settings"},
        )

    def test_denied_admin_and_denied_clinic_admin_get_no_read(self):
        # The framework's automatic Administrator session is refused by the
        # shared authorization gate.
        with patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            side_effect=Denied("administrator"),
        ), self.assertRaises(Denied):
            self.search("CBC")
        # An enrolled admin without native read authority is refused too.
        self.frappe.denied_doctypes.add("Lab Test Template")
        with self.assertRaises(Denied):
            self.search("CBC")
        with self.assertRaises(Denied):
            self.detail("CBC")

    def test_request_scope_requires_every_document_and_field(self):
        for doctype in ("Lab Test Template", "Item", "Item Price", "Medical Department"):
            with self.subTest(doctype=doctype):
                self.frappe.denied_doctypes.add(doctype)
                with self.assertRaises(Denied):
                    self.search("CBC")
                self.frappe.denied_doctypes.clear()
        for doctype, field in (
            ("Lab Test Template", "lab_test_code"),
            ("Item", "is_sales_item"),
            ("Item Price", "price_list_rate"),
        ):
            with self.subTest(field=field):
                self.frappe.masked[doctype] = (field,)
                with self.assertRaises(Denied):
                    self.search("CBC")
                self.frappe.masked.clear()


class SessionDiscoveryTests(unittest.TestCase):
    def legacy_gateway(self):
        values = {
            "site": "marley.test",
            "settings": settings(),
            "current_session": session_view(sid="sid-abc123"),
            "csrf_token": "csrf-token-value",
        }
        return FakeGateway(**values)

    def bootstrap(self, available):
        from clinic_ui.endpoints import session as session_endpoint

        fake = self.legacy_gateway()
        with patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected", return_value=None
        ), patch(
            "clinic_ui.runtime.lab_catalogue.discovery_available", return_value=available
        ):
            return session_endpoint.bootstrap(fake)

    def test_catalogue_read_is_advertised_only_on_affirmative_discovery(self):
        self.assertIs(self.bootstrap(True).get("labCatalogueRead"), True)
        self.assertNotIn("labCatalogueRead", self.bootstrap(False))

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

    def test_discovery_requires_native_reads_and_fields(self):
        from clinic_ui.runtime import lab_catalogue

        frappe = FakeFrappe()
        gateway = Gateway(frappe)
        self.assertIs(lab_catalogue.discovery_available(gateway), True)
        frappe.denied_doctypes.add("Item Price")
        self.assertIs(lab_catalogue.discovery_available(gateway), False)
        frappe.denied_doctypes.clear()
        frappe.masked["Item"] = ("stock_uom",)
        self.assertIs(lab_catalogue.discovery_available(gateway), False)
        frappe.masked.clear()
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


if __name__ == "__main__":
    unittest.main()
