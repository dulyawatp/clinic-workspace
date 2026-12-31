"""Socket-free tests of native receipt browse authorization and projection."""

import json
import unittest
from unittest.mock import Mock, patch

from clinic_ui.endpoints import delivery_receipts, purchase_receipt_browse
from tests.unit import test_native_purchase_receipts as fixtures


class PurchaseReceiptBrowseTest(unittest.TestCase):
    def setUp(self):
        native = fixtures.PurchaseReceiptTest()
        native.setUp()
        self.addCleanup(native.doCleanups)
        self.native = native
        self.frappe = native.frappe
        self.frappe.local.message_log = []
        self.docs = {}
        self.links = {"Item": {}, "Supplier": {}}
        self.list_denied = set()
        self.doc_denied = set()
        self.user_denied = set()
        native.matching = ["PR-1"]
        self.frappe.get_list.side_effect = self.get_list
        self.frappe.get_doc.side_effect = self.get_doc
        self.frappe.has_permission.side_effect = (
            lambda _, ptype, doc=None, **kw: doc is None or doc.get("name") not in self.doc_denied
        )
        self.frappe.permissions.has_user_permission.side_effect = (
            lambda doc, **kw: doc.get("name") not in self.user_denied
        )
        self.add_receipt("PR-1", native.doc)
        self.add_link("Item", "SKU", **native.item)
        self.add_link("Supplier", "Supplier")

    def add_link(self, doctype, name, **fields):
        data = fixtures.Row(name=name, **fields)
        doc = Mock()
        doc.get.side_effect = data.get
        doc.get_permlevel_access.return_value = [0]
        doc.meta.get_field.return_value = fixtures.Row(permlevel=0)
        doc.meta.get_masked_fields.return_value = []
        self.links[doctype][name] = doc
        return doc

    def add_receipt(self, name, doc=None, **fields):
        doc = doc if doc is not None else self.native.make_doc()
        doc.data.update(name=name, **fields)
        for line in doc.data["items"]:
            line.update(parent=name, parenttype="Purchase Receipt", parentfield="items")
        self.docs[name] = doc
        return doc

    def get_list(self, doctype, *, filters, fields, or_filters=None, **kwargs):
        if doctype == "Warehouse" and filters.get("name") == "Annex":
            return [] if "Annex" in self.native.denied_choices else [fixtures.Row(name="Annex")]
        if doctype in self.links and (name := filters.get("name")) in self.links[doctype]:
            doc = self.links[doctype][name]
            return [] if name in self.list_denied | self.native.denied_choices else [
                fixtures.Row({field: doc.get(field) for field in fields}),
            ]
        if doctype != "Purchase Receipt":
            return self.native.list_rows(doctype, filters=filters, fields=fields, **kwargs)
        docs = [
            doc.data for doc in self.docs.values()
            if doc.data.name not in self.list_denied
            and doc.data.name.casefold() == filters.get("name", doc.data.name).casefold()
            and doc.data.docstatus in filters["docstatus"][1]
            # Model a native LIKE that doesn't expand Unicode case folds.
            and (not or_filters or any(
                pattern[1:-1].lower() in (doc.data.get(field) or "").lower()
                for field, (operator, pattern) in or_filters.items() if operator == "like"
            ))
        ]
        self.assertEqual(kwargs["order_by"], "modified desc, name desc")
        docs.sort(key=lambda row: (row.modified, row.name), reverse=True)
        start = kwargs.get("limit_start", 0)
        limit = kwargs["limit_page_length"]
        return [fixtures.Row({field: row.get(field) for field in fields}) for row in docs[start:start + limit]]

    def get_doc(self, doctype, name=None, **kwargs):
        self.assertFalse(kwargs.get("for_update"))
        if doctype in self.links:
            if name not in self.links[doctype]:
                raise fixtures.Missing()
            return self.links[doctype][name]
        if doctype != "Purchase Receipt":
            return self.native.get_doc(doctype, name, **kwargs)
        if name not in self.docs:
            raise fixtures.Missing()
        return self.docs[name]

    def list(self, *, status="all", query="", offset=0, token="token", **fields):
        return purchase_receipt_browse.list_receipts(
            self.native.gateway, {"status": status, "query": query, "offset": offset, **fields}, token,
        )

    def detail(self, name, **fields):
        return purchase_receipt_browse.receipt_detail(self.native.gateway, {"name": name, **fields}, "token")

    def v1_response(self, message):
        # Mirror pinned Frappe's success handler and _make_logs_v1 serialization.
        response = {**self.frappe.local.response, "message": message}
        if self.frappe.local.message_log:
            response["_server_messages"] = json.dumps([json.dumps(row) for row in self.frappe.local.message_log])
        return json.loads(json.dumps(response))

    def assert_no_writes(self, *, allow_supplier_lock=False):
        for doc in self.docs.values():
            doc.insert.assert_not_called()
            doc.submit.assert_not_called()
        self.frappe.db.commit.assert_not_called()
        forbidden = {"new", "insert", "post"}
        if not allow_supplier_lock:
            forbidden.add("supplier_lock")
        self.assertFalse(any(event[0] in forbidden for event in self.native.events))

    def test_list_search_scope_fields_and_page(self):
        for suffix in range(26):
            self.add_receipt(f"PR-{suffix:02d}", docstatus=suffix % 2,
                             posting_date="2010-02-01", supplier="Plain")
        self.docs["PR-24"].data.supplier_delivery_note = "Delta%_7"
        self.docs["PR-23"].data.supplier_delivery_note = "DeltaXY7"
        self.docs["PR-22"].data.supplier = "Sensitive Supplier"
        self.docs["PR-22"].meta.get_masked_fields.return_value = [fixtures.Row(fieldname="supplier")]
        self.docs["PR-21"].meta.get_field.side_effect = (
            lambda field: fixtures.Row(permlevel=1 if field == "supplier_delivery_note" else 0)
        )
        self.docs["PR-21"].data.supplier_delivery_note = "Restricted ref"
        self.add_receipt("PR-CANCELLED", docstatus=2)
        for name, blocked in [("PR-LIST", self.list_denied), ("PR-DOC", self.doc_denied), ("PR-USER", self.user_denied)]:
            self.add_receipt(name, supplier="Hidden")
            blocked.add(name)
        self.docs["PR-24"].data["items"][0].warehouse = "Annex"
        self.frappe.permissions.get_user_permissions.return_value = {
            "Warehouse": [fixtures.Row(doc="Stores", applicable_for="Purchase Receipt")],
        }
        self.frappe.permissions.get_allowed_docs_for_doctype.return_value = ["Stores"]
        self.docs["PR-25"].data["items"][0].name = "BLOCKED-LINE"
        self.doc_denied.add("BLOCKED-LINE")

        all_rows = self.list()
        self.assertEqual([row["name"] for row in all_rows["rows"]],
                         [f"PR-{suffix:02d}" for suffix in range(25, 9, -1)]
                         + ["PR-1"] + [f"PR-{suffix:02d}" for suffix in range(9, 3, -1)])
        self.assertEqual(all_rows["next_offset"], 25)
        self.assertEqual([row["name"] for row in self.list(offset=25)["rows"]],
                         ["PR-03", "PR-02", "PR-01", "PR-00"])
        self.assertIsNone(self.list(offset=25)["next_offset"])
        self.assertEqual({row["docstatus"] for row in self.list(status="draft")["rows"]}, {0})
        self.assertEqual({row["docstatus"] for row in self.list(status="posted")["rows"]}, {1})
        self.assertEqual(all_rows["rows"][0], {
            "name": "PR-25", "docstatus": 1, "supplier": "Plain", "supplier_delivery_note": "DN-1",
            "posting_date": "2010-02-01", "currency": "THB", "grand_total": 25, "warehouse": None, "items": [],
            "supplier_name": None,
        })
        self.assertIsNone(all_rows["rows"][1]["warehouse"])
        for query, names in (
            ("  PR-24  ", ["PR-24"]), ("PR-2", []), ("pliEr", ["PR-1"]),
            ("delta", ["PR-24", "PR-23"]), ("%_", ["PR-24"]), ("Sensitive", []),
            ("Restricted ref", []), ("Hidden", []),
        ):
            with self.subTest(query=query):
                self.assertEqual([row["name"] for row in self.list(query=query)["rows"]], names)
        self.frappe.get_meta.return_value.get_masked_fields.return_value = [fixtures.Row(fieldname="warehouse")]
        self.assertIsNone(self.list(query="PR-1")["rows"][0]["warehouse"])
        self.assert_no_writes()

    def test_sparse_search_uses_bounded_candidate_windows_at_deep_offsets(self):
        self.docs.clear()
        for suffix in range(140):
            self.add_receipt(f"PR-{suffix:03d}", supplier="Other")
        self.docs["PR-000"].data.supplier = "Find me"
        self.assertEqual(len(self.list()["rows"]), 25)
        for offset, expected_next in ((0, 25), (100, 125)):
            self.frappe.get_doc.reset_mock()
            self.assertEqual(self.list(query="find me", offset=offset), {
                "rows": [], "next_offset": expected_next,
            })
            self.assertLessEqual(sum(call.args[0] == "Purchase Receipt"
                                     for call in self.frappe.get_doc.call_args_list), 25)
            window = [call.kwargs for call in self.frappe.get_list.call_args_list
                      if call.args == ("Purchase Receipt",)][-1]
            self.assertEqual((window["limit_start"], window["limit_page_length"]), (offset, 26))
            self.assertEqual(window["filters"], {"docstatus": ["in", (0, 1)]})
        page = self.list(query="find me", offset=125)
        self.assertEqual([row["name"] for row in page["rows"]], ["PR-000"])
        self.assertIsNone(page["next_offset"])

        self.docs["PR-139"].data.supplier = "Uses PR-000"
        self.frappe.get_list.reset_mock()
        self.frappe.get_doc.reset_mock()
        exact = self.list(query="PR-000")
        self.assertEqual([row["name"] for row in exact["rows"]], ["PR-000"])
        self.assertIsNone(exact["next_offset"])
        self.assertEqual(self.frappe.get_list.call_args_list[0].kwargs["filters"]["name"], "PR-000")
        self.assertEqual([call.args for call in self.frappe.get_doc.call_args_list
                          if call.args[0] == "Purchase Receipt"], [("Purchase Receipt", "PR-000")])

        self.doc_denied.add("PR-000")
        self.assertEqual([row["name"] for row in self.list(query="PR-000")["rows"]], ["PR-139"])
        self.assert_no_writes()

    def test_ascii_query_matches_unicode_text_after_projection(self):
        self.frappe.db.db_type = "mariadb"
        self.frappe.get_meta.return_value.get_permitted_fieldnames.return_value = [
            "supplier", "supplier_delivery_note",
        ]
        self.docs["PR-1"].data.supplier = "Straße Pharmacy"
        self.add_receipt("PR-2", supplier_delivery_note="Straße Delivery")
        page = self.list(query="STRASSE")
        self.assertEqual([row["name"] for row in page["rows"]], ["PR-2", "PR-1"])
        self.assertIsNone(page["next_offset"])

    def test_hidden_text_cannot_change_continuation(self):
        self.frappe.db.db_type = "mariadb"
        self.frappe.get_meta.return_value.get_permitted_fieldnames.return_value = [
            "supplier", "supplier_delivery_note",
        ]
        self.docs.clear()
        for suffix in range(25):
            self.add_receipt(f"PR-{suffix:03d}", supplier="Find me")
        hidden = self.add_receipt("PR-025")
        self.user_denied.add("PR-025")
        for supplier, delivery in (("Other", "Other"), ("Find me", "Other"), ("Other", "Find me")):
            with self.subTest(supplier=supplier, delivery=delivery):
                hidden.data.update(supplier=supplier, supplier_delivery_note=delivery)
                self.frappe.get_list.reset_mock()
                page = self.list(query="find me")
                self.assertEqual(page["next_offset"], 25)
                self.assertEqual([row["name"] for row in page["rows"]],
                                 [f"PR-{suffix:03d}" for suffix in range(24, 0, -1)])
                window = [call.kwargs for call in self.frappe.get_list.call_args_list
                          if call.args == ("Purchase Receipt",)][-1]
                self.assertEqual(window["filters"], {"docstatus": ["in", (0, 1)]})
                self.assertNotIn("or_filters", window)

    def test_item_and_supplier_match_authorized_lines(self):
        self.docs.clear()
        for suffix in range(25):
            self.add_receipt(f"PR-{suffix + 10}", supplier="Supplier")
        alpha = self.add_link("Supplier", "SUP-A", supplier_name="Alpha Medical %_")
        self.add_link("Supplier", "SUP-B", supplier_name="Beta Medical")
        self.add_link("Item", "SKU-2")
        first = self.add_receipt("PR-01", supplier="SUP-A")
        second = self.add_receipt("PR-02", supplier="SUP-B")
        for doc in (first, second):
            doc.data["items"][0].item_name = "Wound Dressing"
        first.data["items"].extend([
            fixtures.Row(first.data["items"][0], name="SECOND", uom="Each", qty=18),
            fixtures.Row(first.data["items"][0], name="THIRD", item_code="SKU-2", item_name="Tape"),
        ])

        self.assertEqual(self.list(query=" dressing "), {"rows": [], "next_offset": 25})
        self.assertEqual([row["name"] for row in self.list(query="DRESSING", offset=25)["rows"]],
                         ["PR-02", "PR-01"])
        for supplier in ("suP-a", "alpha", "%_"):
            with self.subTest(supplier=supplier):
                page = self.list(query="dress", supplier=supplier)
                self.assertIsNone(page["next_offset"])
                self.assertEqual([row["name"] for row in page["rows"]], ["PR-01"])
                self.assertEqual(page["rows"][0].get("supplier_name"), "Alpha Medical %_")
                self.assertEqual(page["rows"][0]["items"], [
                    {"item_code": "SKU", "item_name": "Wound Dressing", "qty": 2, "uom": "Box"},
                    {"item_code": "SKU", "item_name": "Wound Dressing", "qty": 18, "uom": "Each"},
                ])
        self.assertEqual([row["name"] for row in self.list(query="sku-2", offset=25)["rows"]], ["PR-01"])

        first.data.modified = "2026-11-30 11:00:00"
        self.assertEqual([row["name"] for row in self.list(supplier="alpha")["rows"]], ["PR-01"])
        self.assertEqual(self.detail("PR-01")["summary"].get("supplier_name"), "Alpha Medical %_")
        for deny in (self.doc_denied, self.list_denied, self.user_denied):
            with self.subTest(deny=deny):
                deny.add("SUP-A")
                self.assertEqual(self.list(supplier="alpha"), {"rows": [], "next_offset": None})
                identity_page = self.list(supplier="sup-a")
                self.assertEqual([row["supplier"] for row in identity_page["rows"]], ["SUP-A"])
                self.assertIn("supplier_name", identity_page["rows"][0])
                self.assertIsNone(identity_page["rows"][0]["supplier_name"])
                self.assertIsNone(identity_page["next_offset"])
                deny.clear()
        alpha.meta.get_masked_fields.return_value = [fixtures.Row(fieldname="supplier_name")]
        self.assertEqual(self.list(supplier="alpha"), {"rows": [], "next_offset": None})
        self.assertEqual([row["name"] for row in self.list(supplier="sup-a")["rows"]], ["PR-01"])
        self.assertIsNone(self.detail("PR-01")["summary"]["supplier_name"])
        alpha.meta.get_masked_fields.return_value = []
        alpha.meta.get_field.return_value = fixtures.Row(permlevel=1)
        self.assertEqual(self.list(supplier="alpha"), {"rows": [], "next_offset": None})
        self.assertIsNone(self.detail("PR-01")["summary"]["supplier_name"])
        alpha.meta.get_field.return_value = fixtures.Row(permlevel=0)
        first.meta.get_masked_fields.return_value = [fixtures.Row(fieldname="supplier")]
        self.assertEqual(self.list(supplier="sup-a"), {"rows": [], "next_offset": None})
        self.assertEqual(self.list(supplier="alpha"), {"rows": [], "next_offset": None})
        self.assertIsNone(self.detail("PR-01")["summary"]["supplier_name"])
        self.assert_no_writes()

    def test_supplier_page_offsets_count_only_projected_supplier_and_receipt_matches(self):
        self.docs.clear()
        self.add_link("Supplier", "SUP-A", supplier_name="Alpha %_")
        hidden = self.add_link("Supplier", "SUP-HIDDEN", supplier_name="Alpha %_")
        hidden.meta.get_masked_fields.return_value = [fixtures.Row(fieldname="supplier_name")]
        for i in range(90):
            self.add_receipt(
                f"PR-{i:02}", supplier="SUP-A" if i % 3 != 1 else "SUP-HIDDEN",
                supplier_delivery_note="Match" if i % 3 != 2 else "Other",
            )
        first = self.list(query="match", supplier="%_")
        self.assertEqual([row["name"] for row in first["rows"]], [f"PR-{i:02}" for i in range(87, 12, -3)])
        self.assertEqual(first["next_offset"], 25)
        second = self.list(query="match", supplier="%_", offset=25)
        self.assertEqual([row["name"] for row in second["rows"]], ["PR-12", "PR-09", "PR-06", "PR-03", "PR-00"])
        self.assertIsNone(second["next_offset"])
        self.assertEqual(self.list(query="match", supplier="%_", offset=50), {"rows": [], "next_offset": None})

    def test_hidden_line_does_not_change_search_or_continuation(self):
        self.docs.clear()
        for suffix in range(26):
            self.add_receipt(f"PR-{suffix:02d}")
        doc = self.docs["PR-25"]
        line = doc.data["items"][0]
        line.item_name = "Distinctive"
        self.assertEqual([row["name"] for row in self.list(query="distinctive")["rows"]], ["PR-25"])
        for denied, key in (
            (self.doc_denied, "LINE"), (self.user_denied, "SKU"),
            (self.doc_denied, "SKU"), (self.list_denied, "SKU"),
        ):
            with self.subTest(denied=denied, key=key):
                denied.add(key)
                self.assertEqual(self.list(query="distinctive"), {"rows": [], "next_offset": 25})
                self.assertEqual(self.list(query="PR-25")["rows"][0]["items"], [])
                self.assertEqual(self.detail("PR-25", query="distinctive")["items"], [])
                denied.clear()
        self.frappe.permissions.get_user_permissions.return_value = {
            "Item": [fixtures.Row(doc="OTHER", applicable_for="Purchase Receipt")],
        }
        self.frappe.permissions.get_allowed_docs_for_doctype.return_value = ["OTHER"]
        self.assertEqual(self.list(query="distinctive"), {"rows": [], "next_offset": 25})
        self.frappe.permissions.get_user_permissions.return_value = {}

        meta = self.frappe.get_meta.return_value
        self.add_link("Item", "SKU", item_name="Distinctive", **self.native.item)
        meta.get_masked_fields.return_value = [fixtures.Row(fieldname="item_name")]
        meta.get_field.side_effect = lambda field: fixtures.Row(permlevel=int(field == "qty"))
        self.assertEqual(self.list(query="distinctive"), {"rows": [], "next_offset": 25})
        self.assertEqual(self.detail("PR-25", query="sku")["items"], [
            {"item_code": "SKU", "item_name": None, "qty": None, "uom": "Box", "matches_query": True},
        ])
        meta.get_masked_fields.return_value = [fixtures.Row(fieldname="item_code")]
        self.assertEqual(self.list(query="distinctive"), {"rows": [], "next_offset": 25})
        doc.meta.get_masked_fields.return_value = [fixtures.Row(fieldname="items")]
        self.assertEqual(self.detail("PR-25")["items"], [])
        self.assert_no_writes()

    def test_exact_receipt_keeps_all_visible_lines(self):
        doc = self.docs["PR-1"]
        self.add_link("Item", "LATE")
        line = doc.data["items"][0]
        doc.data["items"].extend(fixtures.Row(line, name=f"LINE-{i}") for i in range(30))
        doc.data["items"].append(fixtures.Row(line, name="TAIL", item_code="LATE", item_name="Late Match"))
        self.add_link("Supplier", "SUP-B", supplier_name="Beta Medical")
        self.add_receipt("PR-2", supplier="SUP-B", supplier_delivery_note="Ref PR-1", docstatus=1)

        self.assertTrue(self.list(query="PR-1")["rows"][0].get("items"))
        exact = self.list(query="PR-1", supplier="supplier")
        self.assertEqual([row["name"] for row in exact["rows"]], ["PR-1"])
        self.assertIsNone(exact["next_offset"])
        self.assertEqual(len(exact["rows"][0]["items"]), 5)
        self.assertEqual(len(self.list(query="sku", supplier="supplier")["rows"][0]["items"]), 5)
        for status in ("all", "posted"):
            fallback = self.list(query="PR-1", supplier="beta", status=status)
            self.assertEqual([row["name"] for row in fallback["rows"]], ["PR-2"])
        self.assertEqual(self.list(query="LATE")["rows"][0]["items"], [
            {"item_code": "LATE", "item_name": "Late Match", "qty": 2, "uom": "Box"},
        ])
        detail = self.detail("PR-1", query="late")
        self.assertNotIn("query", detail)
        self.assertEqual(len(detail["items"]), 32)
        self.assertEqual([item["matches_query"] for item in detail["items"]], [False] * 31 + [True])
        self.assertFalse(any(item["matches_query"] for item in self.detail("PR-1")["items"]))
        self.assert_no_writes()

    def test_posted_standalone_invoice_source_uses_native_modified_not_review_hash(self):
        doc = self.docs["PR-1"].data
        doc.update(doctype="Purchase Receipt", docstatus=1, status="To Bill")
        line = doc["items"][0]
        line.update(doctype="Purchase Receipt Item", docstatus=1, purchase_order="", purchase_order_item=None)
        detail = self.detail("PR-1")
        self.assertEqual(detail.get("invoice_source"), {
            "receipt": "PR-1", "receipt_modified": "2026-11-30 10:20:30.000001",
        })
        self.assertNotIn("invoice_source", self.list()["rows"][0])
        for record, field, value in (
            (doc, "docstatus", 0), (doc, "status", "Closed"), (doc, "is_return", 1),
            (line, "purchase_order", "PO-1"), (line, "purchase_order_item", "POI-1"),
            (line, "purchase_order", False), (line, "docstatus", 0),
            (doc, "items", [line, line]),
        ):
            with self.subTest(field=field, value=value):
                old = record.get(field)
                record[field] = value
                self.assertNotIn("invoice_source", self.detail("PR-1"))
                record[field] = old
        self.assert_no_writes()

    def test_invoice_source_respects_child_field_and_invoice_permissions(self):
        doc = self.docs["PR-1"].data
        doc.update(doctype="Purchase Receipt", docstatus=1, status="To Bill")
        doc["items"][0].update(doctype="Purchase Receipt Item", docstatus=1)
        self.assertIn("invoice_source", self.detail("PR-1"))
        self.user_denied.add("LINE")
        self.assertNotIn("invoice_source", self.detail("PR-1"))
        self.user_denied.clear()
        doc_meta = self.docs["PR-1"].meta
        for field in ("status", "return_against"):
            doc_meta.get_masked_fields.return_value = [fixtures.Row(fieldname=field)]
            self.assertNotIn("invoice_source", self.detail("PR-1"))
        doc_meta.get_masked_fields.return_value = []
        prior = self.frappe.has_permission.side_effect

        def denied(dt, ptype, **kw):
            if dt == "Purchase Invoice":
                self.frappe.local.message_log.append("Invoice denial")
                raise self.frappe.PermissionError()
            return prior(dt, ptype, **kw)

        self.frappe.has_permission.side_effect = denied
        self.assertNotIn("invoice_source", self.detail("PR-1"))
        self.assertEqual(self.frappe.local.message_log, [])
        self.frappe.has_permission.side_effect = prior
        self.frappe.get_meta.return_value.get_masked_fields.return_value = [fixtures.Row(fieldname="purchase_order")]
        self.assertNotIn("invoice_source", self.detail("PR-1"))
        self.frappe.get_meta.return_value.get_masked_fields.return_value = []
        for denied in ("read", "create"):
            self.frappe.has_permission.side_effect = lambda dt, ptype, **kw: (dt, ptype) != ("Purchase Invoice", denied)
            self.assertNotIn("invoice_source", self.detail("PR-1"))
        self.assert_no_writes()

    def test_invoice_source_requires_all_standalone_posted_lines_visible(self):
        doc = self.docs["PR-1"].data
        doc.update(doctype="Purchase Receipt", docstatus=1, status="To Bill")
        first = doc["items"][0]
        first.update(doctype="Purchase Receipt Item", docstatus=1, purchase_order="", purchase_order_item=None)
        second = fixtures.Row(first, name="LINE-2")
        doc["items"].append(second)
        self.assertEqual(self.detail("PR-1").get("invoice_source"), {
            "receipt": "PR-1", "receipt_modified": "2026-11-30 10:20:30.000001",
        })
        for denied in (self.user_denied, self.doc_denied):
            denied.add("LINE-2")
            self.assertNotIn("invoice_source", self.detail("PR-1"))
            denied.clear()
        for key, value in (
            ("name", "LINE"), ("parent", "PR-2"), ("purchase_order", False),
            ("purchase_order_item", "POI-1"), ("qty", 0),
        ):
            with self.subTest(key=key):
                old = second.get(key)
                second[key] = value
                self.assertNotIn("invoice_source", self.detail("PR-1"))
                second[key] = old
        second.update(purchase_order="PO-1", purchase_order_item="POI-1")
        self.assertNotIn("invoice_source", self.detail("PR-1"))
        self.assert_no_writes()

    def test_denied_linked_item_is_not_disclosed_in_browse_review(self):
        doc = self.docs["PR-1"]
        permission = self.frappe.has_permission.side_effect
        for disposition, docstatus, date, can_write in (
            ("posted", 1, "2026-11-30", True),
            ("stale", 0, "2026-11-29", True),
            ("non-submittable", 0, "2026-11-30", False),
        ):
            with self.subTest(disposition=disposition):
                doc.data.update(docstatus=docstatus, posting_date=date)
                self.frappe.has_permission.side_effect = (
                    lambda doctype, ptype, **kw:
                    (can_write or ptype == "read") and permission(doctype, ptype, **kw)
                )
                permitted = self.detail("PR-1")["review"]
                self.assertEqual(permitted["item_code"], "SKU")
                self.list_denied.add("SKU")
                try:
                    response = self.v1_response(self.detail("PR-1"))
                    self.assertEqual(response, {"message": {
                        "summary": {
                            "name": "PR-1", "docstatus": docstatus, "supplier": "Supplier",
                            "supplier_name": None, "supplier_delivery_note": "DN-1", "posting_date": date,
                            "currency": "THB", "grand_total": 25,
                            "warehouse": {"kind": "single", "name": "Stores"},
                        },
                        "items": [], "review": None, "review_state": "unavailable",
                        "lot_review_available": False,
                    }})
                finally:
                    self.list_denied.remove("SKU")
        self.assert_no_writes()

    def test_optional_link_lookup_messages_do_not_change_response_envelope(self):
        native_list, native_doc = self.get_list, self.get_doc
        self.add_link("Supplier", "Supplier", supplier_name="Private label")
        before, after = {"message": "Earlier notice"}, {"message": "Warehouse notice"}

        for before_messages in ([], [before]):
            for failure in ("list-denied", "document-disappeared"):
                with self.subTest(before_messages=before_messages, failure=failure):
                    self.frappe.local.message_log.clear()

                    def lookup_list(doctype, *, filters, **kw):
                        if doctype == "Purchase Receipt":
                            self.frappe.local.message_log.extend(before_messages)
                        if doctype in ("Item", "Supplier") and failure == "list-denied":
                            self.frappe.local.message_log.append({"message": f"Denied list {doctype}"})
                            raise fixtures.Denied()
                        if doctype == "Warehouse" and before_messages:
                            self.frappe.local.message_log.append(after)
                        return native_list(doctype, filters=filters, **kw)

                    def lookup_doc(doctype, name=None, **kw):
                        if doctype in ("Item", "Supplier") and failure == "document-disappeared":
                            self.frappe.local.message_log.extend([
                                {"message": f"Missing {doctype}"}, {"message": f"Missing {name}"},
                            ])
                            raise fixtures.Missing()
                        return native_doc(doctype, name, **kw)

                    self.frappe.get_list.side_effect = lookup_list
                    self.frappe.get_doc.side_effect = lookup_doc
                    expected = {"message": {"rows": [{
                        "name": "PR-1", "docstatus": 0, "supplier": "Supplier", "supplier_name": None,
                        "supplier_delivery_note": "DN-1", "posting_date": "2026-11-30",
                        "currency": "THB", "grand_total": 25, "items": [],
                        "warehouse": {"kind": "single", "name": "Stores"},
                    }], "next_offset": None}}
                    if before_messages:
                        expected["_server_messages"] = json.dumps([json.dumps(before), json.dumps(after)])
                    self.assertEqual(self.v1_response(self.list(query="PR-1")), expected)
        self.assert_no_writes()

    def test_detail_permission_and_disposition(self):
        doc = self.docs["PR-1"]
        for denied in (self.list_denied, self.doc_denied, self.user_denied):
            denied.add("PR-1")
            with self.assertRaises(fixtures.Denied):
                self.detail("PR-1")
            denied.clear()
        for guess in ("pr-1", "missing"):
            with self.assertRaises(fixtures.Denied):
                self.detail(guess)

        fresh = self.detail("PR-1")
        self.assertEqual((fresh["summary"]["name"], fresh["review_state"]), ("PR-1", "available"))
        self.assertTrue(fresh["review"]["can_submit"])
        settings_read = self.frappe.db.get_single_value.side_effect
        for doctype, field, value in (
            ("Buying Settings", "po_required", "Yes"),
            ("Stock Settings", "auto_insert_price_list_rate_if_missing", 1),
        ):
            with self.subTest(setting=field):
                self.frappe.db.get_single_value.side_effect = (
                    lambda dt, name, cache: value if (dt, name) == (doctype, field)
                    else settings_read(dt, name, cache)
                )
                blocked = self.detail("PR-1")
                self.assertEqual((blocked["review_state"], blocked["review"]), ("unsupported", None))
                doc.data.docstatus = 1
                self.assertEqual(self.detail("PR-1")["review_state"], "available")
                doc.data.docstatus = 0
        self.frappe.db.get_single_value.side_effect = settings_read
        native_permissions = self.frappe.has_permission.side_effect
        self.frappe.has_permission.side_effect = (
            lambda doctype, ptype, **kw: ptype == "read" and native_permissions(doctype, ptype, **kw)
        )
        blocked = self.detail("PR-1")
        self.assertEqual(blocked["review_state"], "available")
        self.assertFalse(blocked["review"]["can_submit"])
        self.frappe.has_permission.side_effect = native_permissions
        self.native.denied_choices.add("Supplier")
        denied = self.detail("PR-1")
        self.assertEqual((denied["review_state"], denied["review"]), ("unavailable", None))
        self.native.denied_choices.clear()
        self.native.default_tax = "Native default tax"
        unsupported = self.detail("PR-1")
        self.assertEqual((unsupported["review_state"], unsupported["review"]), ("unsupported", None))
        self.native.default_tax = None
        doc.data.posting_date = "2026-11-29"
        stale = self.detail("PR-1")
        self.assertEqual(stale["review_state"], "stale")
        self.assertFalse(stale["review"]["can_submit"])
        doc.data.posting_date = "2026-11-30"

        self.native.ledger_result = [fixtures.Row(name="unexpected")]
        unverified = self.detail("PR-1")
        self.assertEqual((unverified["review_state"], unverified["review"]), ("unavailable", None))
        ledger_read = self.frappe.db.get_values.side_effect
        self.frappe.db.get_values.side_effect = RuntimeError("ledger read failed")
        unavailable = self.detail("PR-1")
        self.assertEqual((unavailable["review_state"], unavailable["review"]), ("unavailable", None))
        self.frappe.db.get_values.side_effect = ledger_read
        doc.data.docstatus = 1
        self.native.ledger_result = []
        unverified = self.detail("PR-1")
        self.assertEqual((unverified["summary"]["docstatus"], unverified["review"], unverified["review_state"]),
                         (1, None, "unavailable"))
        self.native.ledger_result = None
        verified = self.detail("PR-1")
        self.assertEqual(verified["review_state"], "available")
        self.assertFalse(verified["review"]["can_submit"])

        doc.data.docstatus = 0
        line = doc.data["items"][0]
        line.purchase_order = "PO-PRIVATE"
        for lines, warehouse in (
            ([line], {"kind": "single", "name": "Stores"}),
            ([line, fixtures.Row(line, name="LINE2", warehouse="Annex")], {"kind": "multiple"}),
        ):
            doc.data["items"] = lines
            detail = self.detail("PR-1")
            self.assertEqual((detail["summary"]["warehouse"], detail["review"], detail["review_state"]),
                             (warehouse, None, "unsupported"))
        self.native.denied_choices.add("Annex")
        self.assertIsNone(self.detail("PR-1")["summary"]["warehouse"])
        doc.meta.get_masked_fields.return_value = [fixtures.Row(fieldname="supplier"), fixtures.Row(fieldname="items")]
        masked = self.detail("PR-1")
        self.assertIsNone(masked["summary"]["supplier"])
        self.assertIsNone(masked["summary"]["warehouse"])
        self.assertIsNone(masked["review"])
        self.assert_no_writes()

    def test_detail_offers_review_for_ordinary_native_buying_default(self):
        self.native.set_buying_default("Clinic Buying")
        self.docs["PR-1"].data.update(buying_price_list="Clinic Buying", price_list_currency="THB",
                                      plc_conversion_rate=1)
        detail = self.detail("PR-1")
        self.assertEqual(detail["review_state"], "available")
        self.assertIsInstance(detail["review"], dict)
        self.assertTrue(detail["review"]["can_submit"])
        self.assertEqual(detail["review"]["rate"], 12.5)
        self.assertNotIn("buying_price_list", detail["review"])
        self.assert_no_writes()

    def test_detail_reports_nondefault_buying_list_as_unsupported(self):
        self.native.set_buying_default("Clinic Buying")
        self.docs["PR-1"].data.update(buying_price_list="Other Buying", price_list_currency="THB",
                                      plc_conversion_rate=1)
        detail = self.detail("PR-1")
        self.assertEqual(detail["summary"]["name"], "PR-1")
        self.assertEqual((detail["review_state"], detail["review"]), ("unsupported", None))
        self.assert_no_writes()

    def test_delivery_conflict_preserves_selected_summary_and_blocks_submit(self):
        initial = self.detail("PR-1")["review"]
        self.assertTrue(initial["can_submit"])
        sibling = self.add_receipt("PRIVATE-PR-2")
        sibling.data["items"][0].warehouse = "PRIVATE-STORES"
        self.native.matching = ["PR-1", "PRIVATE-PR-2"]
        for status, hidden in ((0, False), (1, False), (1, True)):
            with self.subTest(status=status, hidden=hidden):
                sibling.data.docstatus = status
                if hidden:
                    self.doc_denied.add("PRIVATE-PR-2")
                self.frappe.get_doc.reset_mock()
                self.native.events.clear()
                detail = self.detail("PR-1")
                self.assertEqual(detail, {
                    "summary": {
                        "name": "PR-1", "docstatus": 0, "supplier": "Supplier",
                        "supplier_name": None,
                        "supplier_delivery_note": "DN-1", "posting_date": "2026-11-30",
                        "currency": "THB", "grand_total": 25,
                        "warehouse": {"kind": "single", "name": "Stores"},
                    },
                    "items": [{"item_code": "SKU", "item_name": None, "qty": 2,
                               "uom": "Box", "matches_query": False}],
                    "review": None, "review_state": "unavailable",
                    "lot_review_available": False,
                })
                receipts = [call.args for call in self.frappe.get_doc.call_args_list
                            if call.args[0] == "Purchase Receipt"]
                self.assertEqual(receipts, [("Purchase Receipt", "PR-1")])
                self.assertNotIn("supplier_lock", [event[0] for event in self.native.events])
                self.assertIn(("delivery_key", {
                    "company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1",
                }, False), self.native.events)
        self.assert_no_writes()
        self.frappe.get_doc.side_effect = self.native.get_doc
        self.assertEqual(self.native.api.submit_receipt(
            self.native.gateway, {"name": "PR-1", "version": initial["version"]}, "token",
        ), {"code": "OPERATION_CONFLICT"})
        self.assert_no_writes(allow_supplier_lock=True)

    def test_lot_review_available_is_additive_read_only_and_independent(self):
        line = self.docs["PR-1"].data["items"][0]
        self.assertFalse(self.detail("PR-1")["lot_review_available"])
        line["serial_and_batch_bundle"] = "SBB-1"
        baseline = self.detail("PR-1")["review_state"]
        with patch.object(purchase_receipt_browse.native, "_lot_review",
                          return_value={"name": "PR-1"}):
            detail = self.detail("PR-1")
            self.assertTrue(detail["lot_review_available"])
            self.assertEqual(detail["review_state"], baseline)
            purchase_receipt_browse.native._lot_review.side_effect = fixtures.Invalid("no")
            self.assertFalse(self.detail("PR-1")["lot_review_available"])
            purchase_receipt_browse.native._lot_review.side_effect = fixtures.Denied("no")
            self.assertFalse(self.detail("PR-1")["lot_review_available"])
        def hidden_message(*args, **kw):
            self.frappe.local.message_log.append({"message": "hidden bundle"})
            raise fixtures.Denied()

        with patch.object(purchase_receipt_browse.native, "_lot_review", side_effect=hidden_message):
            response = self.v1_response(self.detail("PR-1"))
            self.assertFalse(response["message"]["lot_review_available"])
            self.assertNotIn("hidden bundle", json.dumps(response))
        self.frappe.get_meta("Purchase Receipt Item").get_masked_fields.return_value = [
            fixtures.Row(fieldname="serial_and_batch_bundle"),
        ]
        with patch.object(purchase_receipt_browse.native, "_lot_review", return_value={}):
            self.assertFalse(self.detail("PR-1")["lot_review_available"])
        self.assert_no_writes()

    def test_linked_lot_review_hint_follows_exact_status_authorization(self):
        doc = self.docs["PR-1"]
        doc.data["items"][0].update(
            serial_and_batch_bundle="SBB-1", purchase_order="PO-1", purchase_order_item="POI-1",
        )
        self.native.auth.return_value = (
            fixtures.Row(epoch_secret=b"test-key"), fixtures.Row(user="pha"), "PHA",
        )
        gateway = self.native.gateway
        native = purchase_receipt_browse.native
        flags = {"clinic_ui_receipt_batch_create_enabled": True}
        with (patch.object(gateway, "setting", side_effect=flags.get),
              patch.object(native, "_lot_review", return_value={"name": "PR-1", "docstatus": 0})
              as review):
            self.assertTrue(self.detail("PR-1")["lot_review_available"])
            self.assertEqual(native.lot_status(gateway, {"name": "PR-1"}, "token")["name"], "PR-1")
            flags["clinic_ui_receipt_batch_create_enabled"] = False
            review.reset_mock()
            self.assertFalse(self.detail("PR-1")["lot_review_available"])
            with self.assertRaises(fixtures.Denied):
                native.lot_status(gateway, {"name": "PR-1"}, "token")
            flags["clinic_ui_receipt_batch_create_enabled"] = True
            self.native.auth.side_effect = lambda *args, **kwargs: (
                None if kwargs.get("current_actor") else self.native.auth.return_value
            )
            self.assertFalse(self.detail("PR-1")["lot_review_available"])
            with self.assertRaises(fixtures.Denied):
                native.lot_status(gateway, {"name": "PR-1"}, "token")
            self.native.auth.side_effect = None
            self.assertFalse(purchase_receipt_browse._lot_review_available(
                gateway, doc, [{"item_code": "SKU"}], "wrong",
            ))
            review.assert_not_called()
        self.assert_no_writes()

    def test_bad_inputs_and_missing_enrollment_cannot_browse(self):
        with self.assertRaises(fixtures.Denied):
            self.list(token="wrong")
        self.native.auth.return_value = None
        with self.assertRaises(fixtures.Denied):
            self.detail("PR-1")
        self.native.auth.return_value = (None, fixtures.Row(user="pha"), "PHA")
        for fields in ({"status": "cancelled"}, {"status": []}, {"offset": -25}, {"offset": 1},
                       {"offset": True}, {"offset": "25"}, {"query": "x" * 141}, {"query": None},
                       {"supplier": None}, {"supplier": "x" * 141}):
            with self.subTest(fields=fields), self.assertRaises(fixtures.Invalid):
                self.list(**fields)
        for query in (None, "x" * 141):
            with self.assertRaises(fixtures.Invalid):
                self.detail("PR-1", query=query)
        self.frappe.get_list.assert_not_called()

    def test_delivery_hint_only_exposes_exact_supported_read_only_detail(self):
        for status in (0, 1):
            with self.subTest(status=status):
                self.docs["PR-1"].data.docstatus = status
                with patch.object(self.native.gateway, "setting", return_value=None):
                    baseline = self.detail("PR-1", query="sku")
                delivery = dict(name="PR-1", docstatus=status, can_save=False, can_submit=False,
                                version="private delivery version", items=[{"lots": ["private batch"]}])
                with (patch.object(self.native.gateway, "setting", return_value=True),
                      patch.object(delivery_receipts, "_delivery_status", return_value=delivery) as probe):
                    self.assertNotIn("delivery_review_available", self.list(query="PR-1")["rows"][0])
                    probe.assert_not_called()
                    detail = self.detail("PR-1", query="sku")
                    self.assertIs(detail.pop("delivery_review_available", None), True)
                    probe.assert_called_once_with(self.native.gateway, {"name": "PR-1"}, "token")
                    self.assertEqual(detail, baseline)
                    for invalid in (None, dict(delivery, name="PR-2"), dict(delivery, docstatus=1 - status)):
                        probe.return_value = invalid
                        self.assertNotIn("delivery_review_available", self.detail("PR-1"))
        self.assert_no_writes()

    def test_delivery_hint_requires_both_literal_flags_and_authorized_exact_detail(self):
        with patch.object(delivery_receipts, "_delivery_status") as probe:
            for draft, workflow in ((None, True), (False, True), (1, True),
                                    (True, None), (True, False), (True, "true")):
                with self.subTest(draft=draft, workflow=workflow):
                    flags = {delivery_receipts.DRAFT_ENABLED_KEY: draft,
                             delivery_receipts.WORKFLOW_ENABLED_KEY: workflow}
                    with patch.object(self.native.gateway, "setting", side_effect=flags.get):
                        self.assertNotIn("delivery_review_available", self.detail("PR-1"))
            with patch.object(self.native.gateway, "setting", return_value=True):
                with self.assertRaises(fixtures.Denied):
                    purchase_receipt_browse.receipt_detail(self.native.gateway, {"name": "PR-1"}, "wrong")
                self.user_denied.add("PR-1")
                with self.assertRaises(fixtures.Denied):
                    self.detail("PR-1")
            probe.assert_not_called()

    def test_delivery_hint_suppresses_optional_denials_but_not_unexpected_errors(self):
        def denied(error):
            def probe(*args):
                self.frappe.local.message_log.append({"message": "private delivery denial"})
                raise error
            return probe

        with patch.object(self.native.gateway, "setting", return_value=True):
            for error in (fixtures.Denied(), fixtures.Invalid()):
                with (self.subTest(error=type(error)),
                      patch.object(delivery_receipts, "_delivery_status", side_effect=denied(error))):
                    self.assertNotIn("delivery_review_available", self.detail("PR-1"))
                    self.assertEqual(self.frappe.local.message_log, [])
                    self.assertNotIn("http_status_code", self.frappe.local.response)
            with patch.object(delivery_receipts, "_delivery_status", side_effect=RuntimeError("bogus")):
                with self.assertRaisesRegex(RuntimeError, "bogus"):
                    self.detail("PR-1")
