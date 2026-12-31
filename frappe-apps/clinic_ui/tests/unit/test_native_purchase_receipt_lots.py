"""Socket-free tests of the native lot-aware Purchase Receipt write lane.

The native bundle helper is replaced here; the disposable-site lifecycle evidence
covers its real insert/update behaviour. These tests pin the envelope around it:
permissions, payload shape, same-ID versioning, readback and ledger guards.
"""

import importlib
import json
import math
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, create_autospec, patch

from clinic_ui.endpoints import production_read
from clinic_ui.runtime import purchase_receipts as native
from clinic_ui.runtime.frappe_gateway import Gateway


class Denied(Exception):
    pass


class Invalid(Exception):
    pass


class Missing(Exception):
    pass


class Row(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__

    def precision(self, field):
        return 6


class EnvelopeResponse:
    def __init__(self, status=417):
        self.status_code = status
        self.body = ""
        self.mimetype = "application/json"

    def set_data(self, value):
        self.body = value


def _has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, *,
                    parent_doctype=None, debug=False, ignore_share_permissions=False):
    """Signature of the public Frappe v16.54.0 API."""


DRAFT = {
    "company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1",
    "item_code": "SKU", "stock_uom": "Box", "warehouse": "Stores",
    "qty": 10, "rate": 50,
    "lots": [{"batch_no": "LOT-A", "qty": 6}, {"batch_no": "LOT-B", "qty": 4}],
}
EDIT = {**DRAFT, "name": "PR-1", "version": "version-1"}
PO_SOURCE = {"purchase_order": "PO-1", "purchase_order_item": "POI-2",
             "po_modified": "2026-11-30 09:00:00.000000"}
PO_DRAFT = {**DRAFT, **PO_SOURCE}
BANK_RULE = {"doc": "Clinic Bank", "applicable_for": "Bank Account", "is_default": 0}
RECEIPT_SCOPE = (
    "Purchase Receipt", "Purchase Receipt Item", "Batch", "Item",
    "Serial and Batch Bundle", "Serial and Batch Entry", "Company", "Supplier", "Warehouse",
)


class LotReceiptTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.find_spec("clinic_ui.endpoints.purchase_receipts")
        self.assertIsNotNone(spec, "Native Purchase Receipt endpoints missing")
        self.api = importlib.import_module(spec.name)
        self.frappe = Mock(PermissionError=Denied, ValidationError=Invalid, DoesNotExistError=Missing)
        self.frappe.local.response = {}
        self.frappe.local.flags = Row()
        self.frappe.session.user = "pha@example.com"
        self.frappe._dict = Row
        self.frappe.has_permission = create_autospec(_has_permission, return_value=True)
        self.frappe.permissions.has_user_permission.return_value = True
        self.frappe.permissions.get_user_permissions.return_value = {}
        self.frappe.permissions.filter_allowed_docs_for_doctype.return_value = ([], None)
        self.frappe.permissions.get_role_permissions.return_value = {"read": 1}
        self.frappe.get_hooks.return_value = {}
        self.frappe.db.exists.return_value = False
        self.metas = {}

        def get_meta(doctype):
            if doctype not in self.metas:
                meta = Mock()
                meta.get_masked_fields.return_value = []
                meta.get_field.return_value = Row(permlevel=0)
                meta.has_field.return_value = True
                meta.get_permitted_fieldnames.return_value = ["currency"]
                self.metas[doctype] = meta
            return self.metas[doctype]

        self.frappe.get_meta.side_effect = get_meta
        self.frappe.utils.nowdate.return_value = "2026-11-30"
        self.frappe.utils.flt.side_effect = lambda value, places=6: round(float(value), places)
        self.frappe.throw.side_effect = self.throw
        self.frappe.get_list.side_effect = self.list_rows
        self.frappe.db.get_value.side_effect = self.get_value
        self.frappe.db.get_values.side_effect = self.get_values
        self.batch_setting = 1
        self.buying_default = None
        self.actor_default = None
        self.price_lists = {}
        self.frappe.defaults.get_defaults.return_value = {}
        self.frappe.get_attr.side_effect = {
            "frappe.model.create_new.get_user_default_value": lambda *args: self.actor_default,
            "erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_receipt":
                self.map_receipt,
        }.__getitem__
        self.frappe.db.get_single_value.side_effect = lambda dt, field, **kw: (
            self.batch_setting if field == "enable_serial_and_batch_no_for_item"
            else self.buying_default if (dt, field) == ("Buying Settings", "buying_price_list")
            else None
        )
        self.frappe.get_doc.side_effect = self.get_doc
        self.gateway = Gateway(self.frappe)
        self.gateway.mark_no_store = Mock()
        self.gateway.csrf_token_valid = lambda token: token == "token"
        self.settings = {"clinic_ui_receipt_batch_create_enabled": True}
        self.gateway.setting = self.settings.get
        auth = patch.object(production_read, "authorize_if_selected", return_value=(
            Row(epoch_secret=b"private-test-epoch-secret" * 2), Row(user="pha"), "PHA",
        ))
        self.auth = auth.start()
        self.addCleanup(auth.stop)
        self.events = []
        self.matching = []
        self.ledger = []
        self.denied_choices = set()
        self.default_tax = None
        self.today = "2026-11-30"
        self.item = Row(name="SKU", stock_uom="Box", is_stock_item=1, is_purchase_item=1,
                        has_batch_no=1, has_serial_no=0, create_new_batch=0, disabled=0,
                        is_fixed_asset=0, inspection_required_before_purchase=0, has_variants=0)
        self.batch_rows = [Row(name="LOT-A", item="SKU", expiry_date="2027-11-30", disabled=0),
                           Row(name="LOT-B", item="SKU", expiry_date="2028-11-29", disabled=0)]
        self.bundle = self.make_bundle()
        self.bundle_docs = {"SBB-1": self.bundle}
        self.doc = self.make_receipt()
        self.po = Row(name="PO-1", docstatus=1, supplier="Supplier", company="Clinic",
                      currency="THB", modified=PO_SOURCE["po_modified"], status="To Receive",
                      per_billed=100)
        self.po_item = Row(name="POI-1", parent="PO-1", parenttype="Purchase Order", docstatus=1,
                           parentfield="items",
                           item_code="SKU", uom="Box", conversion_factor=1, qty=10,
                            received_qty=0, returned_qty=0, rate=50)
        self.second_po_item = Row(self.po_item, name="POI-2")
        self.po_items = [self.po_item, self.second_po_item]
        self.allocator = patch.object(native, "allocate_bundle", side_effect=self.allocate)
        self.allocator.start()
        self.addCleanup(self.allocator.stop)
        saver = patch.object(native, "save_draft", side_effect=self.save_receipt)
        saver.start()
        self.addCleanup(saver.stop)
        linker = patch.object(native, "select_link", side_effect=self.select_link)
        linker.start()
        self.addCleanup(linker.stop)

    @staticmethod
    def throw(message, exc):
        raise exc(message)

    def list_rows(self, doctype, *, filters, fields, **kwargs):
        rows = {
            "Company": [Row(name="Clinic")],
            "Warehouse": [Row(name="Stores", company="Clinic")],
            "Supplier": [Row(name="Supplier")],
            "Item": [Row(name="SKU", stock_uom="Box")],
            "Batch": self.batch_rows,
        }[doctype]
        rows = [
            Row({field: row.get(field) for field in fields})
            for row in rows
            if row.name not in self.denied_choices
            and filters.get("name", row.name) == row.name
            and ("item" not in filters or row.get("item") == filters["item"])
            and ("company" not in filters or row.get("company") == filters["company"])
            and row.get("disabled", 0) == filters.get("disabled", row.get("disabled", 0))
        ]
        self.events.append(("list", doctype, dict(filters)))
        return rows

    def select_link(self, doctype, txt, filters, page_length):
        self.events.append(("search_link", doctype, txt, dict(filters)))
        source = self.batch_rows if doctype == "Batch" else [self.po]
        name_filter = filters.get("name")
        rows = [row for row in source
                if (not filters.get("item") or row.get("item") == filters["item"])
                and (not name_filter or (name_filter[1][1:-1].casefold() in row.name.casefold()
                                        if isinstance(name_filter, tuple) else row.name == name_filter))
                and (not filters.get("company") or row.get("company") == filters["company"])
                and (not filters.get("supplier") or row.get("supplier") == filters["supplier"])
                and ("disabled" not in filters or row.get("disabled") == filters["disabled"])]
        if txt:
            rows = [row for row in rows if txt.casefold() in row.name.casefold()]
        return [{"value": row.name, "description": row.item} for row in rows[:page_length]]

    def get_value(self, doctype, filters, *fields, **kwargs):
        if doctype == "Company":
            return "THB"
        if doctype == "Supplier":
            self.events.append(("supplier_lock", filters, kwargs.get("for_update")))
            return filters
        if doctype == "Purchase Taxes and Charges Template":
            return self.default_tax
        if doctype == "Price List":
            return self.price_lists.get(filters)
        if doctype == "Purchase Order Item":
            return next((row.received_qty for row in self.po_items
                         if row.name == filters["name"] and row.parent == filters["parent"]), None)
        raise AssertionError(doctype)

    def get_values(self, doctype, filters, *fields, **kwargs):
        if doctype == "Purchase Receipt":
            self.events.append(("delivery_key", filters, kwargs.get("for_update", False)))
            return self.matching
        if doctype == "Stock Ledger Entry":
            self.events.append(("ledger_read", filters))
            return self.ledger
        if doctype == "Purchase Receipt Item":
            return [line for line in self.doc.data["items"]
                    if line.get("serial_and_batch_bundle") == filters["serial_and_batch_bundle"]]
        raise AssertionError(doctype)

    def make_doc(self, doctype, row):
        doc = Mock(data=row)
        doc.doctype = doctype
        doc.get.side_effect = row.get
        doc.as_dict.return_value = dict(row)
        doc.precision.return_value = 6
        doc.meta.get_field.return_value = Row(permlevel=0)
        doc.meta.get_field.side_effect = lambda field: (
            None if field in ("docstatus", "name", "modified")
            else Row(permlevel=0, fieldname=field, fieldtype="Link", options="Price List",
                     parent=doctype)
            if field == "buying_price_list" else Row(permlevel=0)
        )
        doc.meta.get_masked_fields.return_value = []
        doc.get_permlevel_access.return_value = [0]
        return doc

    def make_bundle(self, entries=None):
        row = Row(name="SBB-1", doctype="Serial and Batch Bundle", docstatus=0,
                  item_code="SKU", warehouse="Stores", company="Clinic",
                  voucher_type="Purchase Receipt", type_of_transaction="Inward",
                  is_rejected=0, modified="2026-11-30 10:20:30.000000",
                  entries=self.bundle_entries(entries or DRAFT["lots"]))
        return self.make_doc("Serial and Batch Bundle", row)

    def bundle_entries(self, entries):
        return [Row(**entry, serial_no=None, warehouse="Stores", parent="SBB-1",
                    parentfield="entries", parenttype="Serial and Batch Bundle") for entry in entries]

    def make_receipt(self, data=None):
        line = Row(name="LINE", idx=1, doctype="Purchase Receipt Item",
                   parent="PR-1", parenttype="Purchase Receipt", parentfield="items",
                   item_code="SKU", stock_uom="Box", uom="Box", conversion_factor=1,
                   warehouse="Stores", qty=10, received_qty=10, stock_qty=10, rate=50,
                   net_rate=50, amount=500, base_amount=500, net_amount=500,
                   base_net_amount=500, valuation_rate=50,
                   serial_and_batch_bundle="SBB-1")
        row = Row(data or {
            "doctype": "Purchase Receipt", "name": "PR-1",
            "modified": "2026-11-30 10:20:30.000001", "docstatus": 0,
            "company": "Clinic", "currency": "THB", "conversion_rate": 1,
            "supplier": "Supplier", "supplier_delivery_note": "DN-1",
            "posting_date": "2026-11-30", "posting_time": "10:20:30",
            "total_qty": 10, "total": 500, "base_total": 500, "net_total": 500,
            "base_net_total": 500, "grand_total": 500, "base_grand_total": 500,
            "items": [line],
        })
        doc = self.make_doc("Purchase Receipt", row)
        doc.insert.side_effect = lambda: self.insert_receipt(doc)
        doc.save.side_effect = lambda: self.save_receipt(doc)
        doc.submit.side_effect = lambda: self.submit_receipt(doc)
        return doc

    def get_doc(self, doctype, name=None, **kwargs):
        if isinstance(doctype, dict):
            self.events.append(("new", doctype))
            self.doc = self.make_receipt({**doctype, "items": [Row(line) for line in doctype["items"]]})
            return self.doc
        if doctype == "Purchase Receipt":
            self.events.append(("receipt", name, kwargs.get("for_update", False)))
            if name == "PR-2":
                return self.other
            if name != "PR-1":
                raise Missing()
            return self.doc
        if doctype == "Serial and Batch Bundle":
            self.events.append(("bundle", name, kwargs.get("for_update", False)))
            if name not in self.bundle_docs:
                raise Missing()
            return self.bundle_docs[name]
        if doctype == "Batch":
            for row in self.batch_rows:
                if row.name == name:
                    return self.make_doc("Batch", row)
            raise Missing()
        if doctype == "Item":
            return self.make_doc("Item", self.item)
        if doctype == "Purchase Order":
            return self.make_doc("Purchase Order", self.po)
        if doctype == "Purchase Order Item":
            for row in self.po_items:
                if row.name == name:
                    return self.make_doc("Purchase Order Item", row)
            raise Missing()
        raise AssertionError(doctype)

    def map_receipt(self, name, *, args):
        self.events.append(("map", name, args))
        items = [row for row in self.po_items if row.name in args["filtered_children"]]
        return self.make_receipt(Row(
            doctype="Purchase Receipt", docstatus=0, company="Clinic", supplier="Supplier",
            currency="THB", conversion_rate=1,
            items=[Row(
                item_code=row.item_code, warehouse="Stores", uom=row.uom, stock_uom="Box",
                conversion_factor=1, qty=row.qty - row.received_qty, rate=row.rate,
                purchase_order=row.parent, purchase_order_item=row.name,
            ) for row in items],
        ))

    def insert_receipt(self, doc):
        self.doc = doc
        if "supplier_delivery_note" not in doc.data:
            doc.data["supplier_delivery_note"] = doc.supplier_delivery_note
        self.events.append(("insert", dict(doc.data)))
        doc.data["name"] = doc.data.get("name") or "PR-1"
        doc.data["docstatus"] = 0
        doc.data["modified"] = "2026-11-30 10:20:30.000001"
        doc.data.setdefault("posting_date", self.today)
        doc.data.setdefault("posting_time", "10:20:30")
        self.totals(doc.data)
        if doc.data["items"][0].get("serial_and_batch_bundle") == "SBB-1":
            self.bundle.data["voucher_detail_no"] = doc.data["items"][0]["name"]

    def totals(self, row):
        line = row["items"][0]
        line["name"] = line.get("name") or "LINE"
        line.update(parent=row["name"], parenttype="Purchase Receipt", parentfield="items")
        line["stock_qty"] = line["qty"]
        line["received_qty"] = line["qty"]
        total = self.frappe.utils.flt(line["qty"] * line["rate"], 6)
        line.update(net_rate=line["rate"], amount=total, base_amount=total,
                    net_amount=total, base_net_amount=total, valuation_rate=line["rate"])
        row.update(total_qty=line["qty"], total=total, base_total=total, net_total=total,
                   base_net_total=total, grand_total=total, base_grand_total=total)

    def save_receipt(self, doc):
        self.events.append(("save", doc.data.get("name")))
        doc.data["modified"] = "2026-11-30 10:20:35.000002"
        self.totals(doc.data)

    def submit_receipt(self, doc):
        self.events.append(("submit", doc.data.get("name")))
        doc.data["docstatus"] = 1
        doc.data["modified"] = "2026-11-30 10:21:30.000001"
        self.bundle.data["docstatus"] = 1
        line = doc.data["items"][0]
        self.bundle.data.update(voucher_no=doc.data["name"], voucher_detail_no=line["name"])
        self.ledger = [Row(voucher_type="Purchase Receipt", voucher_no=doc.data["name"],
                           voucher_detail_no=line["name"], item_code=line["item_code"],
                           warehouse=line["warehouse"], actual_qty=line["stock_qty"],
                           incoming_rate=line["valuation_rate"],
                           serial_and_batch_bundle=line["serial_and_batch_bundle"])]
        if line.get("purchase_order_item"):
            item = next(row for row in self.po_items if row.name == line.purchase_order_item)
            item["received_qty"] += line["qty"]
            self.po.modified = "2026-11-30 10:22:00.000000"
            if self.po.per_billed == 100 and all(row.received_qty == row.qty for row in self.po_items):
                self.po.status = "Completed"

    def allocate(self, frappe, doc, line, entries, warehouse, *, bundle=None):
        self.events.append(("allocate", [dict(entry) for entry in entries], warehouse, dict(line)))
        if bundle is not None:
            self.bundle.data["entries"] = self.bundle_entries(entries)
            self.bundle.data["modified"] = "2026-11-30 10:20:40.000003"
            return self.bundle
        bundle = self.make_bundle(entries)
        self.bundle = bundle
        self.bundle_docs[bundle.data["name"]] = bundle
        return bundle

    def version(self):
        return self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")["version"]

    def select_only(self):
        """Ordinary actor from the disposable gate: Batch select only, no read."""
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: not (
            doctype == "Batch" and ptype == "read")

    def set_buying_default(self, name):
        self.buying_default = self.actor_default = name
        self.price_lists[name] = Row(enabled=1, buying=1, currency="THB")

    def set_header_buying_list(self, name):
        if name:
            self.set_buying_default(name)
        self.doc.data.update(buying_price_list=name, price_list_currency="THB",
                             plc_conversion_rate=1)

    def bank_only_user_permission(self):
        permissions = self.frappe.permissions
        permissions.get_user_permissions.return_value = {"Bank Account": [BANK_RULE]}
        permissions.get_allowed_docs_for_doctype.side_effect = lambda rules, doctype: [
            rule["doc"] for rule in rules if not rule.get("applicable_for") or rule["applicable_for"] == doctype
        ]

    # --- lookup ---------------------------------------------------------

    def test_lot_options_uses_selector_scope_and_returns_visible_lots_only(self):
        result = self.api.lot_options(self.gateway, {"item_code": "SKU"}, "token")
        self.assertEqual(result, {
            "item_code": "SKU", "stock_uom": "Box",
            "lots": [{"name": "LOT-A", "expiry_date": "2027-11-30"},
                     {"name": "LOT-B", "expiry_date": "2028-11-29"}],
            "has_more": False, "may_have_more": False,
        })
        self.assertNotIn("can_create_batch", result)
        self.assertIn(("search_link", "Batch", "",
                       {"item": "SKU", "disabled": 0}), self.events)
        self.assertNotIn(("list", "Batch", {"item": "SKU", "disabled": 0}), self.events)
        self.frappe.db.commit.assert_not_called()

    def test_bank_only_permission_keeps_batch_selector_complete(self):
        self.bank_only_user_permission()
        self.select_only()
        result = self.api.lot_options(self.gateway, {"item_code": "SKU"}, "token")
        self.assertEqual(result["lots"], [{"name": "LOT-A", "expiry_date": None},
                                          {"name": "LOT-B", "expiry_date": None}])
        self.assertFalse(result["may_have_more"])
        checked = self.frappe.permissions.get_allowed_docs_for_doctype.call_args_list
        self.assertEqual({call.args[1] for call in checked}, set(RECEIPT_SCOPE))
        self.assertTrue(all(call.args[0] == [BANK_RULE] for call in checked))

    def test_receipt_scope_preserves_empty_user_permissions(self):
        for rules in ({}, {"Company": [], "Bank Account": []}):
            with self.subTest(rules=rules):
                self.frappe.permissions.get_user_permissions.return_value = rules
                self.assertTrue(self.api._delivery_scope(self.frappe))
                self.assertTrue(self.api._batch_selector_complete_scope(self.frappe))
        self.frappe.permissions.get_allowed_docs_for_doctype.assert_not_called()

    def test_receipt_scope_rejects_unproven_user_permissions(self):
        for rules in (
            None, [], {"Bank Account": None}, {"Bank Account": (BANK_RULE,)},
            {"Bank Account": ["Clinic Bank"]},
            {"Bank Account": [{"applicable_for": "Bank Account"}]},
            {"Bank Account": [{**BANK_RULE, "doc": "Clinic Bank "}]},
            {"Bank Account": [{**BANK_RULE, "doc": "Clinic\x00Bank"}]},
            {"Bank Account": [{"doc": "Clinic Bank"}]},
            {"Bank Account": [BANK_RULE, {**BANK_RULE, "applicable_for": ""}]},
            {"Bank Account": [{**BANK_RULE, "applicable_for": "Purchase Receipt"}]},
            {"Bank Account": [{**BANK_RULE, "applicable_for": "Purchase Receipt Item"}]},
            {"Bank Account": [{**BANK_RULE, "applicable_for": "Serial and Batch Entry"}]},
            {"Bank Account": [{**BANK_RULE, "applicable_for": "Batch"}]},
            {"Bank Account": [{**BANK_RULE, "applicable_for": "Payment Entry"}]},
            {"Bank Account": [BANK_RULE], "Company": [{"doc": "Clinic"}]},
            {"Warehouse": [{"doc": "Stores", "applicable_for": "Purchase Receipt"}]},
        ):
            with self.subTest(rules=rules):
                self.frappe.permissions.get_user_permissions.return_value = rules
                self.assertFalse(self.api._delivery_scope(self.frappe))
                self.assertFalse(self.api._batch_selector_complete_scope(self.frappe))

    def test_bank_only_permission_requires_native_proof_from_each_doctype(self):
        permissions = self.frappe.permissions
        permissions.get_user_permissions.return_value = {"Bank Account": [BANK_RULE]}
        for doctype in RECEIPT_SCOPE:
            with self.subTest(doctype=doctype):
                permissions.get_allowed_docs_for_doctype.side_effect = (
                    lambda rules, target: ["Clinic Bank"] if target == doctype else []
                )
                self.assertFalse(self.api._delivery_scope(self.frappe))
                self.assertFalse(self.api._batch_selector_complete_scope(self.frappe))
        for uncertain in (None, "", {}, RuntimeError("native permission lookup failed")):
            with self.subTest(uncertain=uncertain):
                def uncertain_filter(rules, target):
                    if isinstance(uncertain, Exception):
                        raise uncertain
                    return uncertain

                permissions.get_allowed_docs_for_doctype.side_effect = uncertain_filter
                self.assertFalse(self.api._delivery_scope(self.frappe))
                self.assertFalse(self.api._batch_selector_complete_scope(self.frappe))

    def test_lot_options_search_finds_exact_id_outside_the_first_window(self):
        self.batch_rows[:] = [Row(name=f"LOT-{index:03d}", item="SKU",
                                  expiry_date="2027-11-30", disabled=0) for index in range(201)]
        self.batch_rows.append(Row(name="LOT-Z", item="SKU", expiry_date="2029-01-31", disabled=0))
        self.assertTrue(self.api.lot_options(self.gateway, {"item_code": "SKU"}, "token")["has_more"])
        found = self.api.lot_options(self.gateway, {"item_code": "SKU", "query": "lot-z"}, "token")
        self.assertEqual(found["lots"], [{"name": "LOT-Z", "expiry_date": "2029-01-31"}])
        self.assertFalse(found["has_more"])
        self.assertEqual(self.api.lot_options(
            self.gateway, {"item_code": "SKU", "query": "LOT-Z", "exact": True}, "token"
        )["lots"], found["lots"])

    def test_picker_admits_scan_limit_independently_of_hidden_name_matches(self):
        self.batch_rows[:] = [Row(name=f"PRIVATE-{i:03d}", item="SKU",
                                  expiry_date="2027-11-30", disabled=0) for i in range(200)]
        self.batch_rows.extend([Row(name="VISIBLE-A", item="SKU", expiry_date=None, disabled=0),
                                Row(name="VISIBLE-B", item="SKU", expiry_date=None, disabled=0)])
        self.frappe.has_permission.side_effect = lambda doctype, ptype, doc=None, **kw: not (
            doctype == "Batch" and ptype == "select" and doc is not None
            and doc.get("name").startswith("PRIVATE")
        )
        self.frappe.get_hooks.side_effect = lambda hook, **kw: (
            {"Batch": ["restricted_batch_hook"]} if hook == "has_permission" else {})
        first = self.api.lot_options(self.gateway, {"item_code": "SKU"}, "token")
        self.assertEqual(first["lots"], [{"name": "VISIBLE-A", "expiry_date": None}])
        self.assertFalse(first["has_more"])
        for query in ("PRIVATE", "NON-MATCH"):
            response = self.api.lot_options(self.gateway, {"item_code": "SKU", "query": query}, "token")
            self.assertEqual(response["lots"], [])
            self.assertFalse(response["has_more"])
            self.assertTrue(response["may_have_more"])
        self.assertTrue(first["may_have_more"])
        exact = self.api.lot_options(
            self.gateway, {"item_code": "SKU", "query": "VISIBLE-B", "exact": True}, "token")
        self.assertEqual(exact["lots"], [{"name": "VISIBLE-B", "expiry_date": None}])
        self.assertFalse(exact["may_have_more"])

    def test_restricted_picker_hint_does_not_flip_with_hidden_candidate_count(self):
        self.frappe.get_hooks.side_effect = lambda hook, **kw: (
            {"Batch": ["restricted_batch_hook"]} if hook == "has_permission" else {})
        self.frappe.has_permission.side_effect = lambda doctype, ptype, doc=None, **kw: not (
            doctype == "Batch" and ptype == "select" and doc is not None
        )
        def search():
            return self.api.lot_options(self.gateway, {"item_code": "SKU", "query": "PRIVATE"}, "token")

        before = search()
        self.assertEqual((before["lots"], before["has_more"], before["may_have_more"]), ([], False, True))
        self.batch_rows[:] = [Row(name=f"PRIVATE-{i:03d}", item="SKU", disabled=0) for i in range(201)]
        self.assertEqual(search(), before)

    def test_lot_options_marks_select_only_lots_without_expiry_and_hides_masked(self):
        self.select_only()
        result = self.api.lot_options(self.gateway, {"item_code": "SKU"}, "token")
        self.assertEqual(result["lots"], [{"name": "LOT-A", "expiry_date": None},
                                          {"name": "LOT-B", "expiry_date": None}])
        self.assertNotIn(("bundle", "SBB-1", False), self.events)
        self.frappe.has_permission.side_effect = None
        self.frappe.has_permission.return_value = True
        self.frappe.get_meta("Batch").get_masked_fields.return_value = [Row(fieldname="expiry_date")]
        masked = self.api.lot_options(self.gateway, {"item_code": "SKU"}, "token")
        self.assertEqual([lot["expiry_date"] for lot in masked["lots"]], [None, None])
        self.assertFalse(masked["has_more"])

    def test_lot_options_denies_serial_or_unreadable_item(self):
        self.item["has_serial_no"] = 1
        with self.assertRaises(Invalid):
            self.api.lot_options(self.gateway, {"item_code": "SKU"}, "token")
        self.item["has_serial_no"] = 0
        self.frappe.has_permission.side_effect = lambda _, ptype, **kw: ptype != "read" or "doc" not in kw
        with self.assertRaises(Denied):
            self.api.lot_options(self.gateway, {"item_code": "SKU"}, "token")

    def test_valid_actor_buying_default_reviews_and_round_trips_lot_draft(self):
        self.set_buying_default("Clinic Buying")
        self.doc.data.update(buying_price_list="Clinic Buying", price_list_currency="THB",
                             plc_conversion_rate=1)
        self.matching = ["PR-1"]
        review = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertTrue(review["can_save"])
        self.assertTrue(review["can_submit"])
        self.assertFalse({"buying_price_list", "price_list_currency", "plc_conversion_rate"}
                         & review.keys())
        edited = self.api.save_lot_draft(
            self.gateway, {**EDIT, "version": review["version"],
                           "lots": [{"batch_no": "LOT-A", "qty": 7},
                                    {"batch_no": "LOT-B", "qty": 3}]}, "token")
        self.assertEqual(edited["lots"], [
            {"batch_no": "LOT-A", "qty": 7, "expiry_date": "2027-11-30"},
            {"batch_no": "LOT-B", "qty": 3, "expiry_date": "2028-11-29"},
        ])
        self.assertEqual(self.doc.data.buying_price_list, "Clinic Buying")
        self.assertFalse({"buying_price_list", "price_list_currency", "plc_conversion_rate"}
                         & edited.keys())
        posted = self.api.submit_lot_draft(
            self.gateway, {"name": "PR-1", "version": edited["version"]}, "token")
        self.assertEqual((posted["docstatus"], posted["can_submit"]), (1, False))
        self.assertFalse({"buying_price_list", "price_list_currency", "plc_conversion_rate"}
                         & posted.keys())
        self.assertIn(("save", "PR-1"), self.events)
        self.assertIn(("submit", "PR-1"), self.events)
        self.assertNotIn("insert", [event[0] for event in self.events])
        self.frappe.db.commit.assert_not_called()

    def test_create_accepts_valid_actor_buying_default_without_returning_it(self):
        self.set_buying_default("Clinic Buying")
        insert_receipt = self.insert_receipt

        def insert_with_default(doc):
            insert_receipt(doc)
            doc.data.update(buying_price_list="Clinic Buying", price_list_currency="THB",
                            plc_conversion_rate=1)

        with patch.object(self, "insert_receipt", side_effect=insert_with_default):
            result = self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.assertEqual((result["name"], result["docstatus"]), ("PR-1", 0))
        self.assertFalse({"buying_price_list", "price_list_currency", "plc_conversion_rate"}
                         & result.keys())
        self.assertEqual(self.doc.data.buying_price_list, "Clinic Buying")
        self.assertIn("insert", [event[0] for event in self.events])
        self.assertNotIn("submit", [event[0] for event in self.events])
        self.assertEqual(self.ledger, [])
        self.frappe.db.commit.assert_not_called()

    def test_empty_buying_list_reviews_without_price_list_fields(self):
        review = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertTrue(review["can_save"])
        self.assertFalse({"buying_price_list", "price_list_currency", "plc_conversion_rate"}
                         & review.keys())

    def test_invalid_buying_list_is_rejected_in_lot_review_before_reads_or_writes(self):
        for source, field, value in (
            ("settings", "buying_default", "Other"),
            ("settings", "actor_default", "Other"),
            ("settings", "actor_default", None),
            ("lists", "Clinic Buying", None),
            ("list", "enabled", 0),
            ("list", "buying", 0),
            ("list", "currency", "USD"),
            ("doc", "price_list_currency", "USD"),
            ("doc", "plc_conversion_rate", 2),
            ("doc", "plc_conversion_rate", None),
        ):
            with self.subTest(source=source, field=field, value=value):
                self.price_lists.clear()
                self.set_buying_default("Clinic Buying")
                self.doc = self.make_receipt()
                self.doc.data.update(buying_price_list="Clinic Buying", price_list_currency="THB",
                                     plc_conversion_rate=1)
                if source == "settings":
                    setattr(self, field, value)
                else:
                    {"lists": self.price_lists, "list": self.price_lists["Clinic Buying"],
                     "doc": self.doc.data}[source][field] = value
                self.events.clear()
                self.ledger = []
                with self.assertRaises(Invalid):
                    self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
                self.assertFalse({"insert", "save", "submit", "allocate", "ledger_read"}
                                 & {event[0] for event in self.events})
                self.assertEqual(self.ledger, [])
                self.frappe.db.commit.assert_not_called()

    def test_invalid_buying_list_blocks_lot_edit_and_submit_before_any_write(self):
        for action in ("edit", "submit"):
            with self.subTest(action=action):
                self.price_lists.clear()
                self.set_buying_default("Clinic Buying")
                self.doc = self.make_receipt()
                self.bundle = self.make_bundle()
                self.bundle_docs = {"SBB-1": self.bundle}
                self.ledger = []
                self.matching = ["PR-1"]
                self.doc.data.update(buying_price_list="Clinic Buying", price_list_currency="THB",
                                     plc_conversion_rate=1)
                version = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")["version"]
                self.price_lists["Clinic Buying"].enabled = 0
                self.events.clear()
                with self.assertRaises(Invalid):
                    if action == "edit":
                        self.api.save_lot_draft(
                            self.gateway, {**EDIT, "version": version}, "token")
                    else:
                        self.api.submit_lot_draft(
                            self.gateway, {"name": "PR-1", "version": version}, "token")
                self.assertFalse({"insert", "save", "submit", "allocate", "ledger_read"}
                                 & {event[0] for event in self.events})
                self.assertEqual(self.ledger, [])
                self.frappe.db.commit.assert_not_called()

    # --- create ---------------------------------------------------------

    def test_create_standalone_draft_allocates_6_plus_4_and_adds_no_ledger(self):
        result = self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.assertEqual((result["name"], result["docstatus"]), ("PR-1", 0))
        self.assertEqual(result["lots"], [
            {"batch_no": "LOT-A", "qty": 6, "expiry_date": "2027-11-30"},
            {"batch_no": "LOT-B", "qty": 4, "expiry_date": "2028-11-29"},
        ])
        self.assertTrue(result["can_save"])
        self.assertNotIn("serial_and_batch_bundle", result)
        self.assertNotIn("bundle", result)
        new = next(event[1] for event in self.events if event[0] == "new")
        self.assertEqual((new["items"][0]["qty"], new["items"][0]["uom"]), (10, "Box"))
        self.assertIn(("allocate", DRAFT["lots"], "Stores", new["items"][0]), self.events)
        self.assertNotIn("submit", [event[0] for event in self.events])
        self.frappe.db.commit.assert_not_called()

    def test_create_accepts_select_only_batches_and_returns_no_expiry(self):
        self.select_only()
        result = self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.assertEqual([(lot["batch_no"], lot["expiry_date"]) for lot in result["lots"]],
                         [("LOT-A", None), ("LOT-B", None)])
        self.assertIn("insert", [event[0] for event in self.events])

    def test_51_lots_round_trip_create_reopen_edit_and_submit(self):
        lots = [{"batch_no": f"LOT-{idx}", "qty": 2} for idx in range(51)]
        self.batch_rows.extend(Row(name=lot["batch_no"], item="SKU", disabled=0) for lot in lots)
        draft = {**DRAFT, "qty": 102, "lots": lots}

        def allocation(result):
            return [{key: lot[key] for key in ("batch_no", "qty")} for lot in result["lots"]]

        created = self.api.save_lot_draft(self.gateway, draft, "token")
        self.assertEqual(allocation(created), lots)
        self.bundle = self.bundle_docs[self.doc.get("items")[0]["serial_and_batch_bundle"]]
        self.matching = ["PR-1"]
        reopened = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertEqual(reopened, created)

        duplicate = [*lots[:-1], dict(lots[-2])]
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(
                self.gateway, {**draft, "name": "PR-1", "version": reopened["version"], "lots": duplicate}, "token")

        edited_lots = [*lots[:-2], {**lots[-2], "qty": 1}, {**lots[-1], "qty": 3}]
        edited = self.api.save_lot_draft(
            self.gateway, {**draft, "name": "PR-1", "version": reopened["version"], "lots": edited_lots}, "token")
        self.assertEqual(allocation(edited), edited_lots)
        request = {"name": "PR-1", "version": edited["version"]}
        entries = self.bundle.get("entries")
        old_quantities = [entry["qty"] for entry in entries[-2:]]
        entries[-2]["qty"], entries[-1]["qty"] = old_quantities[::-1]
        self.assertEqual(self.api.submit_lot_draft(self.gateway, request, "token"), {"code": "STALE_VERSION"})
        self.assertNotIn("submit", [event[0] for event in self.events])
        entries[-2]["qty"], entries[-1]["qty"] = old_quantities

        submitted = self.api.submit_lot_draft(self.gateway, request, "token")
        self.assertEqual((submitted["docstatus"], submitted["can_submit"]), (1, False))
        self.assertEqual(allocation(submitted), edited_lots)

    def test_create_rejects_partial_and_over_allocated_sums(self):
        for lots in ([{"batch_no": "LOT-A", "qty": 6}, {"batch_no": "LOT-B", "qty": 2}],
                     [{"batch_no": "LOT-A", "qty": 6}, {"batch_no": "LOT-B", "qty": 6}]):
            with self.subTest(lots=lots):
                with self.assertRaises(Invalid):
                    self.api.save_lot_draft(self.gateway, {**DRAFT, "lots": lots}, "token")
        self.assertNotIn("new", [event[0] for event in self.events])

    def test_create_rejects_excess_native_stock_precision_before_bundle_write(self):
        lots = [{"batch_no": "LOT-A", "qty": 6.0000001}, {"batch_no": "LOT-B", "qty": 3.9999999}]
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(self.gateway, {**DRAFT, "lots": lots}, "token")
        self.assertNotIn("allocate", [event[0] for event in self.events])

    def test_masked_item_stock_uom_denies_picker_and_write(self):
        item = self.make_doc("Item", self.item)
        item.meta.get_masked_fields.return_value = [Row(fieldname="stock_uom")]
        self.frappe.get_doc.side_effect = lambda dt, *a, **kw: (
            item if dt == "Item" else self.get_doc(dt, *a, **kw))
        with self.assertRaises(Denied):
            self.api.lot_options(self.gateway, {"item_code": "SKU"}, "token")
        with self.assertRaises(Denied):
            self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.assertNotIn("allocate", [event[0] for event in self.events])

    def test_write_requires_native_batch_configuration_enrollment_and_csrf(self):
        self.batch_setting = 0
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.batch_setting = 1
        with self.assertRaises(Denied):
            self.api.save_lot_draft(self.gateway, DRAFT, "bad")
        self.auth.return_value = None
        with self.assertRaises(Denied):
            self.api.submit_lot_draft(self.gateway, {"name": "PR-1", "version": "old"}, "token")
        self.assertNotIn("allocate", [event[0] for event in self.events])

    def test_create_rejects_bad_quantities_duplicate_or_unknown_lots(self):
        for lots in (
            [], [{"batch_no": "LOT-A", "qty": 0}, {"batch_no": "LOT-B", "qty": 10}],
            [{"batch_no": "LOT-A", "qty": math.nan}, {"batch_no": "LOT-B", "qty": 10}],
            [{"batch_no": "LOT-A", "qty": math.inf}, {"batch_no": "LOT-B", "qty": 10}],
            [{"batch_no": "LOT-A", "qty": 5}, {"batch_no": "LOT-A", "qty": 5}],
            [{"batch_no": "LOT-X", "qty": 6}, {"batch_no": "LOT-B", "qty": 4}],
            [{"batch_no": "LOT-A", "qty": 6}, {"batch_no": "LOT-B", "qty": 4, "expiry_date": "2028-01-01"}],
        ):
            with self.subTest(lots=lots):
                with self.assertRaises((Invalid, Denied)):
                    self.api.save_lot_draft(self.gateway, {**DRAFT, "lots": lots}, "token")
        self.assertNotIn("new", [event[0] for event in self.events])
        self.assertNotIn("allocate", [event[0] for event in self.events])

    def test_create_requires_receipt_and_bundle_create_permissions(self):
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: not (
            ptype == "create" and doctype == "Serial and Batch Bundle")
        with self.assertRaises(Denied):
            self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: not (
            ptype == "create" and doctype == "Purchase Receipt")
        with self.assertRaises(Denied):
            self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.assertNotIn("new", [event[0] for event in self.events])

    def test_create_duplicate_delivery_key_never_inserts_a_second_receipt(self):
        self.matching = ["PR-1"]
        self.assertEqual(self.api.save_lot_draft(self.gateway, DRAFT, "token"),
                         {"code": "OPERATION_CONFLICT"})
        self.assertNotIn("insert", [event[0] for event in self.events])
        self.assertNotIn("allocate", [event[0] for event in self.events])

    def test_bank_only_permission_allows_recovery_but_preserves_duplicate_privacy(self):
        self.bank_only_user_permission()
        key = {field: DRAFT[field] for field in ("company", "supplier", "supplier_delivery_note")}
        self.assertIsNone(self.api.lot_status(self.gateway, key, "token"))
        self.matching = ["PR-1"]
        self.assertEqual(self.api.lot_status(self.gateway, key, "token")["name"], "PR-1")
        self.assertEqual(self.api.save_lot_draft(self.gateway, DRAFT, "token"),
                         {"code": "OPERATION_CONFLICT"})
        self.frappe.has_permission.side_effect = lambda doctype, ptype, doc=None, **kw: not (
            doctype == "Purchase Receipt" and ptype == "read" and doc is not None
        )
        with self.assertRaises(Denied):
            self.api.lot_status(self.gateway, key, "token")
        with self.assertRaises(Denied):
            self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.assertNotIn("insert", [event[0] for event in self.events])
        self.assertNotIn("allocate", [event[0] for event in self.events])

    def test_restricted_receipt_visibility_denies_key_create_and_recovery_before_lookup(self):
        key = {field: DRAFT[field] for field in ("company", "supplier", "supplier_delivery_note")}
        self.frappe.permissions.get_user_permissions.return_value = {"Company": [{"doc": "Clinic"}]}
        for candidates in ([], ["PR-1"]):
            with self.subTest(candidates=candidates):
                self.matching = candidates
                self.events.clear()
                with self.assertRaises(Denied):
                    self.api.save_lot_draft(self.gateway, DRAFT, "token")
                with self.assertRaises(Denied):
                    self.api.lot_status(self.gateway, key, "token")
                self.assertNotIn("delivery_key", [event[0] for event in self.events])
                self.assertNotIn("allocate", [event[0] for event in self.events])

    def test_absent_delivery_status_is_explicit_null_in_v1_response(self):
        frappe = ModuleType("frappe")
        frappe.whitelist = lambda **kw: lambda fn: fn
        frappe.local = self.frappe.local
        patients = ModuleType("clinic_ui.api.patients")
        patients._body, patients._csrf_token = lambda form: form, lambda form: "token"
        # Execute the real wrapper without replacing its canonical registration
        # or changing the api package's attribute, even if either is stale.
        path = Path(__file__).resolve().parents[2] / "clinic_ui" / "api" / "purchase_receipts.py"
        spec = importlib.util.spec_from_file_location("_receipt_lot_wire_test", path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"frappe": frappe, patients.__name__: patients}):
            spec.loader.exec_module(module)
            with patch.object(module, "Gateway", return_value=self.gateway):
                result = module.lot_status(company="Clinic", supplier="Supplier", supplier_delivery_note="DN-1")
        self.assertIsNone(result)
        self.assertEqual(frappe.local.response, {"message": None})

    def test_create_rejects_batch_of_another_item_and_unbatchable_item(self):
        self.batch_rows[0]["item"] = "OTHER"
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.batch_rows[0]["item"] = "SKU"
        self.item["has_batch_no"] = 0
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.assertNotIn("new", [event[0] for event in self.events])

    def test_create_fails_closed_for_unsupported_line_shapes(self):
        for field, value in (("quality_inspection", "QI-1"), ("rejected_qty", 1),
                             ("batch_no", "LOT-A"), ("serial_no", "SN-1")):
            with self.subTest(field=field):
                doc = self.make_receipt()
                doc.data["items"][0][field] = value

                def get_named(doctype, name=None, **kwargs):
                    if doctype == "Purchase Receipt" and name == "PR-1":
                        return doc
                    return self.get_doc(doctype, name, **kwargs)

                self.frappe.get_doc.side_effect = get_named
                with self.assertRaises(Invalid):
                    self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
                self.frappe.get_doc.side_effect = self.get_doc

    # --- edit -----------------------------------------------------------

    def test_edit_same_id_updates_bundle_and_keeps_one_receipt(self):
        self.matching = ["PR-1"]
        version = self.version()
        result = self.api.save_lot_draft(
            self.gateway, {**EDIT, "version": version,
                           "lots": [{"batch_no": "LOT-A", "qty": 7}, {"batch_no": "LOT-B", "qty": 3}]},
            "token")
        self.assertEqual((result["name"], result["docstatus"]), ("PR-1", 0))
        self.assertEqual([lot["qty"] for lot in result["lots"]], [7, 3])
        self.assertIn(("allocate", [{"batch_no": "LOT-A", "qty": 7}, {"batch_no": "LOT-B", "qty": 3}],
                       "Stores"), [event[:3] for event in self.events if event[0] == "allocate"])
        self.assertIn(("save", "PR-1"), self.events)
        self.assertNotIn("insert", [event[0] for event in self.events])
        self.assertNotIn("submit", [event[0] for event in self.events])
        order = self.events
        first = order.index(("receipt", "PR-1", False))
        lock = order.index(("supplier_lock", "Supplier", True))
        locked = order.index(("receipt", "PR-1", True))
        self.assertLess(first, lock)
        self.assertLess(lock, locked)

    def test_edit_stale_version_conflicts_before_any_write(self):
        self.assertEqual(self.api.save_lot_draft(self.gateway, {**EDIT, "version": "old"}, "token"),
                         {"code": "STALE_VERSION"})
        self.assertNotIn("allocate", [event[0] for event in self.events])
        self.assertNotIn("save", [event[0] for event in self.events])

    def test_buying_default_switch_invalidates_lot_version_with_same_rate(self):
        for action in ("edit", "submit"):
            with self.subTest(action=action):
                self.doc = self.make_receipt()
                self.bundle = self.make_bundle()
                self.bundle_docs = {"SBB-1": self.bundle}
                self.ledger = []
                self.matching = ["PR-1"]
                self.set_buying_default("Clinic Buying")
                self.doc.data.update(buying_price_list="Clinic Buying", price_list_currency="THB",
                                     plc_conversion_rate=1)
                review = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
                self.set_buying_default("Other Buying")
                self.doc.data.buying_price_list = "Other Buying"
                self.events.clear()
                if action == "edit":
                    result = self.api.save_lot_draft(
                        self.gateway, {**EDIT, "version": review["version"]}, "token")
                else:
                    result = self.api.submit_lot_draft(
                        self.gateway, {"name": "PR-1", "version": review["version"]}, "token")
                self.assertEqual(result, {"code": "STALE_VERSION"})
                self.assertFalse({"allocate", "save", "submit", "insert"}
                                 & {event[0] for event in self.events})
                self.assertEqual(self.ledger, [])
                self.frappe.db.commit.assert_not_called()

    def test_buying_list_change_during_lot_edit_raises_for_rollback(self):
        for before, after in ((None, "Clinic Buying"),
                              ("Clinic Buying", None),
                              ("Clinic Buying", "Other Buying")):
            with self.subTest(before=before, after=after):
                self.doc = self.make_receipt()
                self.bundle = self.make_bundle()
                self.bundle_docs = {"SBB-1": self.bundle}
                self.ledger = []
                self.matching = ["PR-1"]
                self.events.clear()
                self.set_header_buying_list(before)
                version = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")["version"]

                def save_then_change(doc):
                    self.save_receipt(doc)
                    self.set_header_buying_list(after)

                with patch.object(native, "save_draft", side_effect=save_then_change):
                    with self.assertRaises(Invalid):
                        self.api.save_lot_draft(
                            self.gateway, {**EDIT, "version": version}, "token")
                self.assertIn(("save", "PR-1"), self.events)
                self.assertNotIn("insert", [event[0] for event in self.events])
                self.assertNotIn("submit", [event[0] for event in self.events])
                self.assertEqual(self.ledger, [])
                self.frappe.db.commit.assert_not_called()

    def test_lost_edit_response_recovers_same_name_and_never_replays_old_version(self):
        self.matching = ["PR-1"]
        request = {**EDIT, "version": self.version(),
                   "lots": [{"batch_no": "LOT-A", "qty": 7}, {"batch_no": "LOT-B", "qty": 3}]}
        self.api.save_lot_draft(self.gateway, request, "token")
        recovered = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertEqual([lot["qty"] for lot in recovered["lots"]], [7, 3])
        self.assertEqual(self.api.save_lot_draft(self.gateway, request, "token"), {"code": "STALE_VERSION"})
        self.assertEqual([event[0] for event in self.events].count("allocate"), 1)
        self.assertNotIn("insert", [event[0] for event in self.events])

    def test_failed_parent_save_propagates_for_request_rollback_without_success_or_conflict(self):
        self.matching = ["PR-1"]
        version = self.version()
        with patch.object(native, "save_draft", side_effect=Invalid("parent validation")):
            with self.assertRaisesRegex(Invalid, "parent validation"):
                self.api.save_lot_draft(self.gateway, {**EDIT, "version": version}, "token")
        self.assertIn("allocate", [event[0] for event in self.events])
        self.assertNotIn("http_status_code", self.frappe.local.response)
        self.frappe.db.commit.assert_not_called()

    def test_bundle_child_fields_and_shared_bundle_references_fail_closed(self):
        self.frappe.get_meta("Serial and Batch Entry").get_masked_fields.return_value = [
            Row(fieldname="qty"),
        ]
        with self.assertRaises(Denied):
            self.version()
        self.frappe.get_meta("Serial and Batch Entry").get_masked_fields.return_value = []
        self.frappe.db.get_values.side_effect = lambda dt, *a, **kw: (
            [self.doc.data["items"][0], Row(parent="OTHER")]
            if dt == "Purchase Receipt Item" else self.get_values(dt, *a, **kw))
        with self.assertRaises(Invalid):
            self.version()

    def test_edit_rejects_identity_item_or_po_change_and_posted_replay(self):
        version = self.version()
        for change in ({"supplier": "Other"}, {"item_code": "OTHER"}, {"stock_uom": "Each"},
                       {"warehouse": "Other"}, {"purchase_order": "PO-1"}):
            with self.subTest(change=change):
                with self.assertRaises((Invalid, Denied)):
                    self.api.save_lot_draft(self.gateway, {**EDIT, "version": version, **change}, "token")
        self.doc.data["docstatus"] = 1
        with self.assertRaises((Invalid, Denied)):
            self.api.save_lot_draft(self.gateway, {**EDIT, "version": version}, "token")
        self.assertNotIn("allocate", [event[0] for event in self.events])

    def test_edit_keeps_qty_unless_explicitly_reduced(self):
        self.matching = ["PR-1"]
        version = self.version()
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(
                self.gateway, {**EDIT, "version": version,
                               "lots": [{"batch_no": "LOT-A", "qty": 6}]}, "token")
        self.assertNotIn("allocate", [event[0] for event in self.events])
        result = self.api.save_lot_draft(
            self.gateway, {**EDIT, "version": version, "qty": 6,
                           "lots": [{"batch_no": "LOT-A", "qty": 6}]}, "token")
        self.assertEqual((result["qty"], result["lots"]), (6, [
            {"batch_no": "LOT-A", "qty": 6, "expiry_date": "2027-11-30"}]))

    def test_edit_never_saves_an_empty_split_or_without_bundle_write_permission(self):
        version = self.version()
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(self.gateway, {**EDIT, "version": version, "lots": []}, "token")
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: not (
            doctype == "Serial and Batch Bundle" and ptype == "write")
        self.assertEqual(self.api.save_lot_draft(self.gateway, {**EDIT, "version": version}, "token"),
                         {"code": "STALE_VERSION"})
        readonly_version = self.version()
        with self.assertRaises(Denied):
            self.api.save_lot_draft(self.gateway, {**EDIT, "version": readonly_version}, "token")
        self.assertNotIn("save", [event[0] for event in self.events])
        self.assertNotIn("allocate", [event[0] for event in self.events])

    def test_edit_requires_doc_level_bundle_write_user_permission(self):
        version = self.version()
        self.frappe.permissions.has_user_permission.side_effect = lambda doc, **kw: (
            doc.get("doctype") != "Serial and Batch Bundle")
        with self.assertRaises(Denied):
            self.api.save_lot_draft(self.gateway, {**EDIT, "version": version}, "token")
        self.assertNotIn("save", [event[0] for event in self.events])

    # --- recovery and status --------------------------------------------

    def test_lot_status_recovers_exact_name_and_delivery_key_with_guard(self):
        self.assertIsNone(self.api.lot_status(
            self.gateway, {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"},
            "token"))
        self.matching = ["PR-1"]
        by_key = self.api.lot_status(
            self.gateway, {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"},
            "token")
        self.assertEqual(by_key["name"], "PR-1")
        self.other = self.make_receipt()
        self.other.data["name"] = "PR-2"
        self.matching = ["PR-1", "PR-2"]
        self.assertEqual(self.api.lot_status(
            self.gateway, {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"},
            "token"), {"code": "OPERATION_CONFLICT"})
        with self.assertRaises(Denied):
            self.api.lot_status(self.gateway, {"name": "MISSING"}, "token")
        self.assertNotIn("insert", [event[0] for event in self.events])

    def test_uncertain_create_recovery_cannot_authorize_action_on_identical_preexisting_draft(self):
        key = {field: DRAFT[field] for field in ("company", "supplier", "supplier_delivery_note")}
        self.matching = ["PR-1"]
        recovered = self.api.lot_status(self.gateway, key, "token")
        self.assertEqual((recovered["name"], recovered["can_save"], recovered["can_submit"]),
                         ("PR-1", False, False))
        exact = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertTrue(exact["can_save"])
        self.assertTrue(exact["can_submit"])
        self.assertNotEqual(recovered["version"], exact["version"])
        self.assertEqual(self.api.save_lot_draft(
            self.gateway, {**EDIT, "version": recovered["version"]}, "token"),
            {"code": "STALE_VERSION"})
        self.assertEqual(self.api.submit_lot_draft(
            self.gateway, {"name": "PR-1", "version": recovered["version"]}, "token"),
            {"code": "STALE_VERSION"})
        self.assertFalse({"allocate", "submit"} & {event[0] for event in self.events})

    def test_lot_review_exposes_native_date_and_expires_on_site_clock_change(self):
        self.matching = ["PR-1"]
        exact = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertEqual(exact["posting_date"], "2026-11-30")
        self.frappe.utils.nowdate.return_value = "2026-12-01"
        stale = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertEqual((stale["posting_date"], stale["can_save"], stale["can_submit"]),
                         ("2026-11-30", False, False))
        self.assertNotEqual(stale["version"], exact["version"])
        self.assertEqual(self.api.submit_lot_draft(
            self.gateway, {"name": "PR-1", "version": exact["version"]}, "token"),
            {"code": "STALE_VERSION"})
        self.assertNotIn("submit", [event[0] for event in self.events])

    def test_posted_receipt_is_read_only_and_requires_bound_ledger(self):
        self.doc.data["docstatus"] = 1
        self.bundle.data.update(docstatus=1, voucher_no="PR-1", voucher_detail_no="LINE")
        self.ledger = [Row(voucher_type="Purchase Receipt", voucher_no="PR-1",
                           voucher_detail_no="LINE", item_code="SKU", warehouse="Stores",
                           actual_qty=10, incoming_rate=50, serial_and_batch_bundle="SBB-1")]
        result = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertEqual((result["docstatus"], result["can_save"], result["can_submit"]), (1, False, False))
        for bad in ([], [Row(self.ledger[0], serial_and_batch_bundle="OTHER")],
                    [Row(self.ledger[0], voucher_detail_no="OTHER")],
                    [Row(self.ledger[0], actual_qty=6)]):
            with self.subTest(bad=bad):
                self.ledger = bad
                with self.assertRaises(Invalid):
                    self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertIn(("ledger_read", {"voucher_type": "Purchase Receipt", "voucher_no": "PR-1",
                                       "is_cancelled": 0}), self.events)

    # --- submit ---------------------------------------------------------

    def test_submit_posts_once_replays_readback_and_checks_stale_and_ledger(self):
        self.matching = ["PR-1"]
        version = self.version()
        stale = self.api.submit_lot_draft(self.gateway, {"name": "PR-1", "version": "old"}, "token")
        self.assertEqual(stale, {"code": "STALE_VERSION"})
        self.ledger = [Row(voucher_type="Purchase Receipt", voucher_no="PR-1",
                           voucher_detail_no="LINE")]
        with self.assertRaises(Invalid):
            self.api.submit_lot_draft(self.gateway, {"name": "PR-1", "version": version}, "token")
        self.ledger = []
        result = self.api.submit_lot_draft(self.gateway, {"name": "PR-1", "version": version}, "token")
        self.assertEqual((result["docstatus"], result["can_submit"]), (1, False))
        self.assertEqual([lot["batch_no"] for lot in result["lots"]], ["LOT-A", "LOT-B"])
        self.events.clear()
        for unverifiable in (version, result["version"], "wrong"):
            self.assertEqual(self.api.submit_lot_draft(
                self.gateway, {"name": "PR-1", "version": unverifiable}, "token"),
                {"code": "STALE_VERSION"})
        self.assertEqual(result, self.api.lot_status(self.gateway, {"name": "PR-1"}, "token"))
        self.assertNotIn("submit", [event[0] for event in self.events])
        self.assertNotIn("supplier_lock", [event[0] for event in self.events])

    def test_token_from_another_actor_or_source_and_read_only_review_cannot_post(self):
        self.matching = ["PR-1"]
        granted = self.version()
        self.frappe.session.user = "different-pha"
        self.assertEqual(self.api.submit_lot_draft(
            self.gateway, {"name": "PR-1", "version": granted}, "token"), {"code": "STALE_VERSION"})
        self.frappe.session.user = "pha@example.com"
        self.frappe.has_permission.side_effect = lambda dt, ptype, **kw: ptype != "submit"
        readonly = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertFalse(readonly["can_submit"])
        self.frappe.has_permission.side_effect = None
        self.frappe.has_permission.return_value = True
        self.assertEqual(self.api.submit_lot_draft(
            self.gateway, {"name": "PR-1", "version": readonly["version"]}, "token"), {"code": "STALE_VERSION"})
        original_version = self.version()
        # Move an otherwise identical draft and allocation to another receipt/line.
        self.doc.data.name = "PR-2"
        self.doc.data["items"][0].update(parent="PR-2", name="OTHER-LINE")
        self.other = self.doc
        self.assertEqual(self.api.submit_lot_draft(
            self.gateway, {"name": "PR-2", "version": original_version}, "token"), {"code": "STALE_VERSION"})
        self.assertNotIn("submit", [event[0] for event in self.events])

    def test_buying_list_change_during_lot_submit_raises_for_rollback(self):
        for before, after in ((None, "Clinic Buying"),
                              ("Clinic Buying", None),
                              ("Clinic Buying", "Other Buying")):
            with self.subTest(before=before, after=after):
                self.doc = self.make_receipt()
                self.bundle = self.make_bundle()
                self.bundle_docs = {"SBB-1": self.bundle}
                self.ledger = []
                self.matching = ["PR-1"]
                self.events.clear()
                self.set_header_buying_list(before)
                review = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
                native_post = self.doc.submit.side_effect

                def post_then_change():
                    native_post()
                    self.set_header_buying_list(after)

                self.doc.submit.side_effect = post_then_change
                with self.assertRaises(Invalid):
                    self.api.submit_lot_draft(
                        self.gateway, {"name": "PR-1", "version": review["version"]}, "token")
                self.doc.submit.assert_called_once_with()
                self.assertNotIn("insert", [event[0] for event in self.events])
                self.frappe.db.commit.assert_not_called()

    def test_submit_rejects_changed_bundle_and_wrong_site_date(self):
        self.matching = ["PR-1"]
        version = self.version()
        self.bundle.data["modified"] = "2026-11-30 10:22:30.000004"
        self.assertEqual(self.api.submit_lot_draft(self.gateway, {"name": "PR-1", "version": version},
                                                  "token"), {"code": "STALE_VERSION"})
        self.assertNotIn("submit", [event[0] for event in self.events])
        version = self.version()
        self.bundle.data["entries"] = self.bundle_entries(
            [{"batch_no": "LOT-A", "qty": 7}, {"batch_no": "LOT-B", "qty": 3}])
        self.assertEqual(self.api.submit_lot_draft(self.gateway, {"name": "PR-1", "version": version},
                                                  "token"), {"code": "STALE_VERSION"})
        self.assertNotIn("submit", [event[0] for event in self.events])
        with self.assertRaises(Invalid):
            self.bundle.data["entries"][0]["qty"] = 5
            self.api.submit_lot_draft(self.gateway, {"name": "PR-1", "version": self.version()},
                                      "token")
        self.assertNotIn("submit", [event[0] for event in self.events])

    # --- PO linkage -----------------------------------------------------

    def test_linked_direct_requests_require_po_configuration_and_current_actor(self):
        draft = self.api.save_lot_draft(self.gateway, PO_DRAFT, "token")
        self.matching[:] = ["PR-1"]
        self.events.clear()
        edit = {**PO_DRAFT, "name": "PR-1", "version": draft["version"]}
        submit = {field: edit[field] for field in ("name", "version")}
        recovery = {**PO_SOURCE, **{field: PO_DRAFT[field] for field in self.api.DELIVERY_KEY}}
        operations = (
            (self.api.save_lot_draft, {**PO_DRAFT, "supplier_delivery_note": "DN-2"}),
            (self.api.save_lot_draft, edit),
            (self.api.save_lot_draft, {**EDIT, "version": draft["version"]}),
            (self.api.submit_lot_draft, submit),
            (self.api.lot_status, {"name": "PR-1"}),
            (self.api.lot_status, recovery),
            (self.api.lot_status, {field: recovery[field] for field in self.api.DELIVERY_KEY}),
        )
        for enabled, deny_current_actor in ((False, False), (True, True)):
            self.settings["clinic_ui_receipt_batch_create_enabled"] = enabled
            self.auth.side_effect = lambda *args, **kwargs: (
                None if deny_current_actor and kwargs.get("current_actor") else self.auth.return_value
            )
            for call, payload in operations:
                with self.subTest(call=call.__name__, payload=payload, enabled=enabled):
                    with self.assertRaises(Denied):
                        call(self.gateway, payload, "token")
        self.assertTrue({"map", "allocate", "insert", "save", "submit"}.isdisjoint(
            event[0] for event in self.events
        ))

    def test_standalone_draft_does_not_require_linked_po_policy(self):
        self.settings.clear()
        self.auth.side_effect = lambda *args, **kwargs: (
            None if kwargs.get("current_actor") else self.auth.return_value
        )
        created = self.api.save_lot_draft(self.gateway, DRAFT, "token")
        self.assertIsNone(created["purchase_order"])
        self.assertTrue(created["can_submit"])

    def test_po_selector_filters_exact_native_name_instead_of_search_window(self):
        filters = {"name": "PO-1", "company": "Clinic", "supplier": "Supplier"}

        def select(doctype, query, scoped_filters, limit):
            if (doctype, query, scoped_filters) == ("Purchase Order", "", filters):
                return [{"value": "PO-1"}]
            return [{"value": f"PO-1-{i}"} for i in range(limit)]

        with patch.object(native, "select_link", side_effect=select) as lookup:
            self.assertTrue(self.api._po_selectable(self.gateway, self.po))
            lookup.assert_called_once_with("Purchase Order", "", filters, 1)
            lookup.side_effect = None
            for denied in ([], [{"value": "PO-10"}], [("po-1",)]):
                with self.subTest(denied=denied):
                    lookup.return_value = denied
                    self.assertFalse(self.api._po_selectable(self.gateway, self.po))
            lookup.side_effect = Denied()
            self.assertFalse(self.api._po_selectable(self.gateway, self.po))

    def test_exact_second_sku_posts_while_identical_sibling_is_pending(self):
        draft = self.api.save_lot_draft(self.gateway, PO_DRAFT, "token")
        self.assertIn(("map", "PO-1", {"filtered_children": ["POI-2"]}), self.events)
        self.assertNotIn("new", [event[0] for event in self.events])
        self.assertEqual({key: draft[key] for key in PO_SOURCE}, PO_SOURCE)
        self.assertEqual(self.ledger, [])
        self.matching[:] = ["PR-1"]
        self.assertEqual(self.api.save_lot_draft(self.gateway, PO_DRAFT, "token"),
                         {"code": "OPERATION_CONFLICT"})
        with patch.object(native, "_posting_boundary", return_value=None):
            with self.assertRaises(Invalid):
                self.api.submit_lot_draft(
                    self.gateway, {"name": "PR-1", "version": draft["version"]}, "token")
        self.assertNotIn("submit", [event[0] for event in self.events])
        with patch.object(native, "_posting_boundary", return_value=("reviewed",)):
            posted = self.api.submit_lot_draft(
                self.gateway, {"name": "PR-1", "version": draft["version"]}, "token")
        self.assertEqual((posted["docstatus"], self.po.status), (1, "To Receive"))
        self.assertEqual((self.po_item.received_qty, self.second_po_item.received_qty), (0, 10))
        self.assertEqual([event[0] for event in self.events].count("submit"), 1)

    def test_linked_lot_overage_reaches_native_submit(self):
        self.second_po_item.update(qty=7, received_qty=2)
        draft = self.api.save_lot_draft(self.gateway, {
            **PO_DRAFT, "qty": 5, "lots": [{"batch_no": "LOT-A", "qty": 5}],
        }, "token")
        self.matching[:] = [draft["name"]]
        edit = {
            **PO_DRAFT, "name": draft["name"], "version": draft["version"], "qty": 6,
            "lots": [{"batch_no": "LOT-A", "qty": 2}, {"batch_no": "LOT-B", "qty": 4}],
        }
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(self.gateway, {
                **edit, "lots": [{"batch_no": "LOT-A", "qty": 5}],
            }, "token")
        self.assertNotIn("save", [event[0] for event in self.events])
        edited = self.api.save_lot_draft(self.gateway, edit, "token")
        self.assertEqual((edited["qty"], edited["grand_total"], edited["can_submit"]), (6, 300, True))
        review = self.api.lot_status(self.gateway, {"name": draft["name"]}, "token")
        self.assertEqual(review, edited)
        self.assertEqual([lot["qty"] for lot in review["lots"]], [2, 4])
        self.assertEqual((self.second_po_item.received_qty, self.ledger), (2, []))

        with patch.object(native, "_posting_boundary", return_value=("reviewed",)):
            posted = self.api.submit_lot_draft(
                self.gateway, {"name": review["name"], "version": review["version"]}, "token",
            )
        self.doc.submit.assert_called_once_with()
        self.assertEqual((posted["qty"], posted["grand_total"], posted["docstatus"]), (6, 300, 1))
        self.assertEqual(posted["lots"], review["lots"])
        self.assertEqual((self.po_item.received_qty, self.second_po_item.received_qty), (0, 8))
        self.assertEqual([row["actual_qty"] for row in self.ledger], [6])
        self.frappe.db.commit.assert_not_called()

    def test_linked_lot_native_overage_rejection_leaves_draft_and_escapes_for_rollback(self):
        self.second_po_item["qty"] = 5
        draft = self.api.save_lot_draft(self.gateway, {
            **PO_DRAFT, "qty": 6,
            "lots": [{"batch_no": "LOT-A", "qty": 2}, {"batch_no": "LOT-B", "qty": 4}],
        }, "token")
        self.assertTrue(draft["can_submit"])
        self.matching[:] = [draft["name"]]
        self.doc.submit.side_effect = Invalid("native over-receipt rejected")
        with (patch.object(native, "_posting_boundary", return_value=("reviewed",)),
              self.assertRaisesRegex(Invalid, "^native over-receipt rejected$")):
            self.api.submit_lot_draft(
                self.gateway, {"name": draft["name"], "version": draft["version"]}, "token",
            )
        self.doc.submit.assert_called_once_with()
        self.assertEqual(self.api.lot_status(self.gateway, {"name": draft["name"]}, "token"), draft)
        self.assertEqual((self.second_po_item.received_qty, self.ledger), (0, []))
        self.frappe.db.commit.assert_not_called()

    def test_native_over_allowance_returns_sanitized_code_and_preserves_lot_submit_rollback(self):
        from clinic_ui.runtime import traceback as traceback_module

        class OverAllowanceError(Exception):
            http_status_code = 417

        error = OverAllowanceError("private overage detail")
        self.second_po_item["qty"] = 5
        draft = self.api.save_lot_draft(self.gateway, {
            **PO_DRAFT, "qty": 6,
            "lots": [{"batch_no": "LOT-A", "qty": 2}, {"batch_no": "LOT-B", "qty": 4}],
        }, "token")
        self.matching[:] = [draft["name"]]
        self.doc.submit.side_effect = error
        self.frappe.local.initialised = True
        self.frappe.local.request = Row(
            path="/api/method/clinic_ui.api.purchase_receipts.submit_lot_draft",
        )
        erpnext = ModuleType("erpnext")
        controllers = ModuleType("erpnext.controllers")
        status_updater = ModuleType("erpnext.controllers.status_updater")
        status_updater.OverAllowanceError = OverAllowanceError
        erpnext.controllers = controllers
        controllers.status_updater = status_updater
        with patch.dict(sys.modules, {
            "frappe": self.frappe,
            "erpnext": erpnext,
            "erpnext.controllers": controllers,
            "erpnext.controllers.status_updater": status_updater,
        }), patch.object(native, "_posting_boundary", return_value=("reviewed",)):
            with self.assertRaises(OverAllowanceError) as raised:
                self.api.submit_lot_draft(
                    self.gateway, {"name": draft["name"], "version": draft["version"]}, "token",
                )
        self.assertIs(raised.exception, error)
        self.doc.submit.assert_called_once_with()
        self.frappe.db.commit.assert_not_called()
        self.assertEqual((self.second_po_item.received_qty, self.ledger), (0, []))
        response = EnvelopeResponse()
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            traceback_module.sanitize_api_error_response(response=response)
        self.assertEqual(response.status_code, 417)
        self.assertEqual(json.loads(response.body), {"code": "OVER_RECEIPT_ALLOWANCE"})
        self.assertNotIn("private", response.body)
        self.assertIsNone(self.frappe.local.flags.clinic_ui_receipt_error_code)

    def test_full_receipt_recovers_exhausted_completed_order_read_only(self):
        single = {**PO_DRAFT, "purchase_order_item": "POI-1"}
        self.po_items = [self.po_item]
        draft = self.api.save_lot_draft(self.gateway, single, "token")
        self.matching[:] = ["PR-1"]
        submit = {"name": "PR-1", "version": draft["version"]}
        with patch.object(native, "_posting_boundary", return_value=("reviewed",)):
            posted = self.api.submit_lot_draft(self.gateway, submit, "token")
        self.assertEqual((posted["docstatus"], self.po.status), (1, "Completed"))
        self.assertEqual(self.po_item.received_qty, self.po_item.qty)
        recovery = {key: single[key] for key in (*PO_SOURCE, *self.api.DELIVERY_KEY)}
        recovered = self.api.lot_status(self.gateway, recovery, "token")
        self.assertEqual((recovered["name"], recovered["docstatus"], recovered["po_modified"]),
                         ("PR-1", 1, self.po.modified))
        self.assertFalse(recovered["can_submit"])
        self.assertEqual(self.api.lot_status(
            self.gateway, {**recovery, "purchase_order_item": "POI-2"}, "token"),
            {"code": "OPERATION_CONFLICT"})
        self.assertEqual(self.api.submit_lot_draft(self.gateway, submit, "token"),
                         {"code": "STALE_VERSION"})
        self.assertEqual([event[0] for event in self.events].count("submit"), 1)

    def test_linked_create_rejects_wrong_child_stale_closed_or_invalid_allocation(self):
        self.assertEqual(self.api.save_lot_draft(
            self.gateway, {**PO_DRAFT, "po_modified": "older"}, "token"),
            {"code": "STALE_VERSION"})
        for changes, payload in (
            ({"parent": "PO-OTHER"}, PO_DRAFT),
            ({"received_qty": 10}, PO_DRAFT),
            ({}, {**PO_DRAFT, "rate": 51}),
            ({}, {**PO_DRAFT, "lots": [{"batch_no": "LOT-A", "qty": 9}]}),
        ):
            with self.subTest(changes=changes, payload=payload):
                with patch.dict(self.second_po_item, changes), self.assertRaises(Invalid):
                    self.api.save_lot_draft(self.gateway, payload, "token")
        wrong_mapper = lambda name, **kwargs: self.map_receipt(
            name, args={"filtered_children": ["POI-1"]},
        )
        with patch.object(self.frappe, "get_attr", return_value=wrong_mapper), self.assertRaises(Invalid):
            self.api.save_lot_draft(self.gateway, PO_DRAFT, "token")
        self.po["status"] = "Closed"
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(self.gateway, PO_DRAFT, "token")
        self.assertTrue({"allocate", "insert"}.isdisjoint(event[0] for event in self.events))

    def test_linked_edit_and_submit_bind_reviewed_revision_and_require_open_child(self):
        draft = self.api.save_lot_draft(self.gateway, PO_DRAFT, "token")
        self.matching[:] = ["PR-1"]
        edit = {**PO_DRAFT, "name": "PR-1", "version": draft["version"]}
        submit = {key: edit[key] for key in ("name", "version")}
        self.po["modified"] = "2026-11-30 10:34:00.000000"
        self.assertEqual(self.api.save_lot_draft(self.gateway, edit, "token"),
                         {"code": "STALE_VERSION"})
        self.assertEqual(self.api.submit_lot_draft(self.gateway, submit, "token"),
                         {"code": "STALE_VERSION"})
        fresh = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertEqual(self.api.save_lot_draft(
            self.gateway, {**edit, "version": fresh["version"]}, "token"),
            {"code": "STALE_VERSION"})
        self.second_po_item["received_qty"] = 10
        closed = self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        self.assertFalse(closed["can_save"])
        self.assertFalse(closed["can_submit"])
        self.assertNotEqual(closed["version"], fresh["version"])
        edit.update(po_modified=closed["po_modified"], version=closed["version"])
        with self.assertRaises(Denied):
            self.api.save_lot_draft(self.gateway, edit, "token")
        with self.assertRaises(Denied):
            self.api.submit_lot_draft(
                self.gateway, {"name": "PR-1", "version": closed["version"]}, "token")
        self.assertTrue({"save", "submit"}.isdisjoint(event[0] for event in self.events))
        self.assertEqual(self.ledger, [])

    def test_post_with_wrong_native_child_progress_propagates_for_request_rollback(self):
        draft = self.api.save_lot_draft(self.gateway, PO_DRAFT, "token")
        self.matching[:] = ["PR-1"]

        def wrong_progress(doc):
            self.submit_receipt(doc)
            self.second_po_item["received_qty"] = 0
            self.po_item["received_qty"] = 10

        with (patch.object(native, "_posting_boundary", return_value=("reviewed",)),
              patch.object(native, "post_receipt", side_effect=wrong_progress)):
            with self.assertRaises(Invalid):
                self.api.submit_lot_draft(
                    self.gateway, {"name": "PR-1", "version": draft["version"]}, "token")
        self.assertIn(("submit", "PR-1"), self.events)
        self.frappe.db.commit.assert_not_called()

    def test_partial_po_link_is_rejected_and_edit_cannot_drop_it(self):
        for key in PO_SOURCE:
            with self.assertRaises(Invalid):
                self.api.save_lot_draft(
                    self.gateway, {k: v for k, v in PO_DRAFT.items() if k != key}, "token")
        draft = self.api.save_lot_draft(self.gateway, PO_DRAFT, "token")
        self.matching[:] = ["PR-1"]
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(self.gateway, {**EDIT, "version": draft["version"]}, "token")
        self.assertNotIn("save", [event[0] for event in self.events])

    def test_linked_review_and_mutations_require_current_child_and_batch_access(self):
        draft = self.api.save_lot_draft(self.gateway, PO_DRAFT, "token")
        self.matching[:] = ["PR-1"]
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: not (
            doctype == "Purchase Order Item" and ptype == "read")
        with self.assertRaises(Denied):
            self.api.lot_status(self.gateway, {"name": "PR-1"}, "token")
        with self.assertRaises(Denied):
            self.api.submit_lot_draft(
                self.gateway, {"name": "PR-1", "version": draft["version"]}, "token")
        self.frappe.has_permission.side_effect = None
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: not (
            doctype == "Batch" and ptype == "select")
        with self.assertRaises(Invalid):
            self.api.save_lot_draft(
                self.gateway, {**PO_DRAFT, "name": "PR-1", "version": draft["version"]}, "token")
        self.assertTrue({"save", "submit"}.isdisjoint(event[0] for event in self.events))


if __name__ == "__main__":
    unittest.main()
