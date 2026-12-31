"""Focused tests for the enrolled PHA automatic-batch PO receipt lane."""

import importlib
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from clinic_ui.endpoints import po_receipts, production_read
from clinic_ui.runtime import po_receipts as runtime_po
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


class RowDoc(Row):
    def get_permlevel_access(self, ptype="read"):
        return [0]


class EnvelopeResponse:
    def __init__(self, status=417):
        self.status_code = status
        self.body = ""
        self.mimetype = "application/json"

    def set_data(self, value):
        self.body = value


BASE = {
    "purchase_order": "PO-1",
    "purchase_order_item": "POI-1",
    "po_modified": "2026-12-17 09:00:00.000000",
    "company": "Clinic",
    "supplier": "Supplier",
    "item_code": "MED-1",
}
SAVE_INPUT = {
    **BASE,
    "supplier_delivery_note": "DN-1",
    "qty": 3,
    "warehouse": "WH-1",
}
SUBMIT_INPUT = {
    **SAVE_INPUT,
    "name": "PR-1",
    "modified": "2026-12-17 10:00:00.123456",
}


def _has_permission(
    doctype=None, ptype="read", doc=None, user=None, throw=False, *,
    parent_doctype=None, debug=False, ignore_share_permissions=False,
):
    return True


class PoReceiptTest(unittest.TestCase):
    def setUp(self):
        self.frappe = Mock(
            PermissionError=Denied, ValidationError=Invalid, DoesNotExistError=Missing,
        )
        self.frappe.local.response = {}
        self.frappe.local.response_headers = {}
        self.frappe.local.flags = Row()
        self.frappe.local.message_log = []
        self.frappe.session.user = "pha@example.com"
        self.frappe._dict = Row
        self.frappe.has_permission = Mock(side_effect=self.has_permission)
        self.deny_permissions = set()
        self.frappe.permissions.has_user_permission.return_value = True
        self.frappe.permissions.get_user_permissions.return_value = {}
        self.frappe.permissions.get_role_permissions.return_value = {
            "read": 1, "if_owner": {},
        }
        self.frappe.permissions.get_allowed_docs_for_doctype.return_value = []
        self.frappe.get_hooks.return_value = {}
        self.frappe.db.exists.return_value = False
        self.frappe.db.commit = Mock()
        self.masked = {}
        self.frappe.get_meta.side_effect = self.get_meta
        self.frappe.get_list.side_effect = self.get_list
        self.frappe.db.get_value.side_effect = self.get_value
        self.frappe.db.get_values.side_effect = self.get_values
        self.frappe.get_doc.side_effect = self.get_doc
        self.frappe.throw.side_effect = self.throw
        self.frappe.utils.nowdate.return_value = "2026-12-17"
        self.frappe.utils.flt.side_effect = lambda value, places=6: round(float(value), places)
        self.events = []
        self.matching = []
        self.docs = {}
        self.settings = {
            "clinic_ui_receipt_batch_create_enabled": True,
            "clinic_ui_po_receipt_submit_enabled": True,
        }
        self.gateway = Gateway(self.frappe)
        self.gateway.setting = lambda key: self.settings.get(key)
        self.gateway.csrf_token_valid = lambda token: token == "token"
        self.auth = patch.object(
            production_read, "authorize_if_selected",
            return_value=(None, Row(user="pha@example.com"), "PHA"),
        )
        self.auth_mock = self.auth.start()
        self.addCleanup(self.auth.stop)
        self.po = RowDoc(
            name="PO-1", doctype="Purchase Order", docstatus=1,
            status="To Receive and Bill", company="Clinic", supplier="Supplier",
            modified="2026-12-17 09:00:00.000000", currency="THB", items=[],
            owner="maker@example.com",
        )
        self.poi = RowDoc(
            name="POI-1", parent="PO-1", parenttype="Purchase Order", parentfield="items",
            docstatus=1, item_code="MED-1", uom="Box", conversion_factor=1,
            qty=5, received_qty=0, returned_qty=0, rate=10,
        )
        self.item = RowDoc(
            name="MED-1", stock_uom="Box", has_batch_no=1, create_new_batch=1,
            batch_number_series="BATCH-.YYYY.-", has_serial_no=0,
            has_expiry_date=1, shelf_life_in_days=30, disabled=0,
            is_stock_item=1, is_purchase_item=1, is_fixed_asset=0, has_variants=0,
            inspection_required_before_purchase=0, taxes=[],
        )
        self.map_calls = []
        self.insert_calls = []
        self.post_calls = []
        patchers = [
            patch.object(runtime_po, "map_receipt", side_effect=self.map_receipt),
            patch.object(runtime_po, "post_and_verify", side_effect=self.post_and_verify),
            patch.object(native, "insert_draft", side_effect=self.insert_draft),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def throw(message, exc):
        raise exc(message)

    def has_permission(self, doctype=None, ptype="read", doc=None, **kwargs):
        return (doctype, ptype) not in self.deny_permissions

    def get_meta(self, doctype):
        meta = Mock()
        meta.get_masked_fields.side_effect = lambda parenttype=None: [
            Row(fieldname=field) for field in self.masked.get(doctype, set())
        ]
        meta.get_field.side_effect = lambda field: Row(permlevel=0)
        meta.get_permitted_fieldnames.return_value = ["currency"]
        return meta

    def get_list(self, doctype, *, filters, fields, **kwargs):
        rows = {
            "Company": [Row(name="Clinic")],
            "Supplier": [Row(name="Supplier", disabled=0, is_internal_supplier=0)],
            "Warehouse": [Row(name="WH-1", company="Clinic", is_group=0, disabled=0)],
            "Item": [Row(name="MED-1", stock_uom="Box")],
        }[doctype]
        result = []
        for row in rows:
            if filters.get("name") is not None and row.get("name") != filters["name"]:
                continue
            if any(
                key != "name" and row.get(key) != value
                for key, value in filters.items()
                if key in row
            ):
                continue
            result.append(Row({field: row.get(field) for field in fields}))
        return result

    def get_value(self, doctype, filters, *fields, **kwargs):
        if doctype == "Company":
            return "THB"
        if doctype == "Purchase Taxes and Charges Template":
            return None
        if doctype == "Supplier":
            self.events.append(("supplier_lock", filters, kwargs.get("for_update")))
            return filters
        raise AssertionError(doctype)

    def get_values(self, doctype, filters, *fields, **kwargs):
        if doctype == "Purchase Receipt":
            self.events.append(("delivery_key", dict(filters), kwargs.get("for_update", False)))
            return list(self.matching)
        raise AssertionError(doctype)

    def get_doc(self, doctype, name=None, **kwargs):
        if isinstance(doctype, dict):
            return self.new_mapped()
        if doctype == "Item":
            return self.item
        if doctype == "Purchase Order":
            self.events.append(("purchase_order", name, kwargs.get("for_update", False)))
            return self.po
        if doctype == "Purchase Order Item":
            self.events.append(("purchase_order_item", name, kwargs.get("for_update", False)))
            return self.poi
        if doctype == "Purchase Receipt":
            self.events.append(("receipt", name, kwargs.get("for_update", False)))
            if name not in self.docs:
                raise Missing()
            return self.docs[name]
        raise AssertionError(doctype)

    def new_mapped(self):
        return RowDoc(
            doctype="Purchase Receipt", docstatus=0, company="Clinic", supplier="Supplier",
            supplier_delivery_note=None, currency="THB", conversion_rate=1,
            is_return=0, return_against=None, is_subcontracted=0, supplied_items=[],
            items=[RowDoc(
                name=None, item_code="MED-1", warehouse="WH-1", uom="Box", stock_uom="Box",
                conversion_factor=1, qty=5, stock_qty=5, received_qty=5, rate=10,
                purchase_order="PO-1", purchase_order_item="POI-1",
                batch_no=None, serial_no=None, serial_and_batch_bundle=None,
            )],
        )

    def map_receipt(self, frappe, order, line):
        self.map_calls.append((frappe, order, line))
        self.events.append(("map", order, line))
        return self.new_mapped()

    def insert_draft(self, doc):
        self.insert_calls.append(doc)
        self.events.append(("insert", doc.get("doctype")))
        doc["name"] = "PR-1"
        doc["modified"] = "2026-12-17 10:00:00.123456"
        doc["owner"] = self.frappe.session.user
        doc["docstatus"] = 0
        doc["items"][0]["name"] = "PRI-1"
        self.docs["PR-1"] = doc

    def post_and_verify(self, gateway, doc, po, poi):
        self.post_calls.append((gateway, doc, po, poi))
        self.events.append(("post", doc.get("name")))
        doc["docstatus"] = 1
        doc["modified"] = "2026-12-17 10:05:00.123456"
        doc["items"][0]["serial_and_batch_bundle"] = "BUNDLE"
        self.docs["PR-1"] = doc
        return doc

    def saved_doc(self):
        doc = self.new_mapped()
        doc.update(
            name="PR-1", modified="2026-12-17 10:00:00.123456", docstatus=0,
            owner=self.frappe.session.user, supplier_delivery_note="DN-1",
        )
        doc["items"][0].update(
            name="PRI-1", qty=3, stock_qty=3, received_qty=3,
        )
        self.docs["PR-1"] = doc
        return doc

    # --- preview --------------------------------------------------------
    def test_preview_returns_exact_flat_dto_and_mapped_remaining(self):
        self.poi["received_qty"] = 2
        for doc in (self.new_mapped(),):
            doc["items"][0].update(qty=3, stock_qty=3, received_qty=3)
        self.map_calls.clear()
        with patch.object(runtime_po, "map_receipt", side_effect=lambda f, o, l: (
            self.map_calls.append((f, o, l)) or self._preview_mapped(remaining=3)
        )):
            result = po_receipts.preview(self.gateway, dict(BASE), "token")
        self.assertEqual(set(result), {
            *BASE, "supplier_delivery_note", "name", "modified", "docstatus",
            "qty", "warehouse", "uom", "can_submit",
        })
        self.assertEqual(result, {
            **BASE, "supplier_delivery_note": None, "name": None, "modified": None,
            "docstatus": 0, "qty": 3.0, "warehouse": "WH-1", "uom": "Box",
            "can_submit": False,
        })
        self.assertEqual(self.map_calls, [(self.frappe, "PO-1", "POI-1")])
        self.assertNotIn("insert", [event[0] for event in self.events])
        self.assertNotIn("post", [event[0] for event in self.events])
        self.frappe.db.commit.assert_not_called()
        self.auth_mock.assert_called_once_with(
            self.gateway, ("PHA",), begun=True, strict_selection=True,
            current_actor=True,
        )

    def _preview_mapped(self, remaining):
        doc = self.new_mapped()
        doc["items"][0].update(qty=remaining, stock_qty=remaining, received_qty=remaining)
        return doc

    def test_mapped_received_zero_placeholder_allowed_but_persisted_zero_and_bad_types_rejected(self):
        def with_received(value, quantity=5):
            doc = self.new_mapped()
            doc["items"][0].update(
                qty=quantity, stock_qty=quantity, received_qty=value,
            )
            return doc

        self.poi["received_qty"] = 0
        with patch.object(
            runtime_po, "map_receipt",
            side_effect=lambda f, o, l: with_received(0.0),
        ):
            preview = po_receipts.preview(self.gateway, dict(BASE), "token")
        self.assertEqual(preview["qty"], 5.0)

        self.matching = []
        with patch.object(
            runtime_po, "map_receipt",
            side_effect=lambda f, o, l: with_received(0),
        ):
            po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.assertEqual(
            self.insert_calls[-1]["items"][0]["received_qty"], 3,
        )

        self.poi["qty"] = 1
        for bad in (True, False, "0", "1", 4, 0.5):
            with self.subTest(bad=bad):
                with patch.object(
                    runtime_po, "map_receipt",
                    side_effect=lambda f, o, l, bad=bad: with_received(bad, quantity=1),
                ):
                    with self.assertRaises(Invalid):
                        po_receipts.preview(self.gateway, dict(BASE), "token")
        self.poi["qty"] = 5

        for value in (0, 0.0, 4):
            with self.subTest(persisted=value):
                doc = self.saved_doc()
                doc["items"][0]["received_qty"] = value
                self.matching = ["PR-1"]
                with self.assertRaises(Invalid):
                    po_receipts.status(
                        self.gateway, {**BASE, "supplier_delivery_note": "DN-1"}, "token",
                    )
                with self.assertRaises(Invalid):
                    po_receipts.submit_order_receipt(
                        self.gateway, dict(SUBMIT_INPUT), "token",
                    )
        self.assertEqual(len(self.post_calls), 0)

    def test_tiny_positive_quantity_with_zero_received_or_stock_is_rejected_exactly(self):
        for status in (0, 1):
            for field in ("received_qty", "stock_qty"):
                with self.subTest(docstatus=status, field=field):
                    doc = self.saved_doc()
                    doc["docstatus"] = status
                    line = doc["items"][0]
                    line.update(qty=1e-10, stock_qty=1e-10, received_qty=1e-10)
                    self.matching = ["PR-1"]
                    query = {**BASE, "supplier_delivery_note": "DN-1"}
                    self.assertEqual(po_receipts.status(self.gateway, query, "token")["qty"], 1e-10)
                    line[field] = 0
                    with self.assertRaises(Invalid):
                        po_receipts.status(self.gateway, query, "token")

    def test_preview_requires_enrolled_current_actor_csrf_flag_and_native_reads(self):
        bad_auth = self.auth_mock
        bad_auth.return_value = None
        with self.assertRaises(Denied):
            po_receipts.preview(self.gateway, dict(BASE), "token")
        bad_auth.return_value = (None, Row(user="pha@example.com"), "PHA")
        with self.assertRaises(Denied):
            po_receipts.preview(self.gateway, dict(BASE), "wrong")
        self.settings["clinic_ui_receipt_batch_create_enabled"] = True
        with patch.object(self.gateway, "setting", return_value=1):
            with self.assertRaises(Denied):
                po_receipts.preview(self.gateway, dict(BASE), "token")
        self.settings["clinic_ui_receipt_batch_create_enabled"] = True
        self.deny_permissions.add(("Purchase Order", "read"))
        with self.assertRaises(Denied):
            po_receipts.preview(self.gateway, dict(BASE), "token")
        self.deny_permissions.clear()
        self.assertEqual(self.map_calls, [])
        self.frappe.db.commit.assert_not_called()

    def test_preview_rejects_extra_fields_non_text_and_stale_po(self):
        for payload in (
            {**BASE, "rate": 5}, {k: v for k, v in BASE.items() if k != "supplier"},
            {**BASE, "company": " "}, {**BASE, "item_code": "MED-1\n"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(Invalid):
                    po_receipts.preview(self.gateway, payload, "token")
        self.po["modified"] = "2026-12-17 09:30:00.000000"
        self.assertEqual(
            po_receipts.preview(self.gateway, dict(BASE), "token"),
            {"code": "STALE_VERSION"},
        )
        self.assertEqual(
            self.frappe.local.response["http_status_code"], 409,
        )
        self.assertEqual(self.map_calls, [])

    def test_manual_preview_exposes_exact_mapped_price_without_enabling_automatic_save(self):
        self.item["create_new_batch"] = 0
        self.item["batch_number_series"] = ""
        self.item["shelf_life_in_days"] = 0
        self.item["meta"] = self.get_meta("Item")
        self.frappe.db.get_single_value.side_effect = lambda dt, field, **kw: (
            1 if field == "enable_serial_and_batch_no_for_item" else None
        )
        with patch.object(native, "select_link", return_value=[{"value": "PO-1"}]):
            preview = po_receipts.preview(self.gateway, dict(BASE), "token")
        self.assertEqual(
            {field: preview[field] for field in (
                "batch_mode", "rate", "currency", "warehouse", "uom", "can_submit",
            )},
            {"batch_mode": "manual", "rate": 10.0, "currency": "THB",
             "warehouse": "WH-1", "uom": "Box", "can_submit": False},
        )
        with self.assertRaises(Invalid):
            po_receipts.save_draft_from_order(
                self.gateway, {**BASE, "qty": 3, "warehouse": "WH-1",
                               "supplier_delivery_note": "DN-1"}, "token",
            )
        self.assertEqual(self.map_calls, [(self.frappe, "PO-1", "POI-1")])
        self.assertEqual(self.insert_calls, [])

    def test_preview_requires_automatic_batch_series_no_serial_and_price_safety(self):
        self.item["batch_number_series"] = ""
        with self.assertRaises(Invalid):
            po_receipts.preview(self.gateway, dict(BASE), "token")
        self.item["batch_number_series"] = "BATCH-.YYYY.-"
        self.item["has_serial_no"] = 1
        with self.assertRaises(Invalid):
            po_receipts.preview(self.gateway, dict(BASE), "token")
        self.item["has_serial_no"] = 0
        with patch.object(po_receipts.receipts, "_item_price_safe", return_value=False):
            with self.assertRaises(Invalid):
                po_receipts.preview(self.gateway, dict(BASE), "token")
        self.assertEqual(self.map_calls, [])

    def test_preview_refuses_masked_po_item_or_receipt_fields_and_bad_choices(self):
        self.masked["Item"] = {"batch_number_series"}
        with self.assertRaises(Denied):
            po_receipts.preview(self.gateway, dict(BASE), "token")
        self.masked.clear()
        self.masked["Purchase Receipt Item"] = {"warehouse"}
        with self.assertRaises(Denied):
            po_receipts.preview(self.gateway, dict(BASE), "token")
        self.masked.clear()
        self.frappe.permissions.has_user_permission.return_value = False
        with self.assertRaises(Denied):
            po_receipts.preview(self.gateway, dict(BASE), "token")

    def test_preview_rejects_mismatched_mapped_doc_links_qty_or_extra_rows(self):
        for mutate in (
            lambda d: d.update(company="Other"),
            lambda d: d.update(supplier="Other"),
            lambda d: d.update(is_return=1),
            lambda d: d.update(items=[d["items"][0], RowDoc(d["items"][0])]),
            lambda d: d["items"][0].update(purchase_order="PO-2"),
            lambda d: d["items"][0].update(purchase_order_item="POI-2"),
            lambda d: d["items"][0].update(item_code="OTHER"),
            lambda d: d["items"][0].update(warehouse="WH-2"),
            lambda d: d["items"][0].update(qty=4),
            lambda d: d["items"][0].update(batch_no="LOT-1"),
            lambda d: d["items"][0].update(conversion_factor=2),
        ):
            doc = self.new_mapped()
            mutate(doc)
            with patch.object(runtime_po, "map_receipt", return_value=doc):
                with self.assertRaises((Invalid, Denied)):
                    po_receipts.preview(self.gateway, dict(BASE), "token")

    # --- save -----------------------------------------------------------
    def test_save_inserts_one_mutated_native_draft_and_returns_exact_dto(self):
        result = po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.assertEqual(len(self.insert_calls), 1)
        inserted = self.insert_calls[0]
        self.assertEqual(inserted["supplier_delivery_note"], "DN-1")
        self.assertEqual(inserted["items"][0]["qty"], 3)
        self.assertEqual(inserted["items"][0]["stock_qty"], 3)
        self.assertEqual(inserted["items"][0]["received_qty"], 3)
        self.assertEqual(inserted["items"][0]["warehouse"], "WH-1")
        self.assertEqual(len(self.docs), 1)
        self.assertEqual(result, {
            **BASE, "supplier_delivery_note": "DN-1", "name": "PR-1",
            "modified": "2026-12-17 10:00:00.123456", "docstatus": 0,
            "qty": 3.0, "warehouse": "WH-1", "uom": "Box", "can_submit": True,
        })
        self.assertNotIn("post", [event[0] for event in self.events])
        self.frappe.db.commit.assert_not_called()
        self.assertIn(("receipt", "PR-1", True), self.events)

    def test_save_locks_supplier_first_then_delivery_key_then_po_and_child(self):
        po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        kinds = [event for event in self.events if event[0] in (
            "supplier_lock", "delivery_key", "purchase_order", "purchase_order_item", "insert",
        )]
        self.assertLess(
            kinds.index(("supplier_lock", "Supplier", True)),
            kinds.index(("delivery_key", {
                "company": "Clinic", "supplier": "Supplier",
                "supplier_delivery_note": "DN-1",
            }, True)),
        )
        self.assertLess(
            kinds.index(("delivery_key", {
                "company": "Clinic", "supplier": "Supplier",
                "supplier_delivery_note": "DN-1",
            }, True)),
            kinds.index(("purchase_order", "PO-1", True)),
        )
        self.assertLess(
            kinds.index(("purchase_order", "PO-1", True)),
            kinds.index(("purchase_order_item", "POI-1", True)),
        )
        self.assertLess(
            kinds.index(("purchase_order_item", "POI-1", True)),
            kinds.index(("insert", "Purchase Receipt")),
        )

    def test_save_duplicate_delivery_key_conflicts_before_map_or_insert(self):
        self.matching = ["PR-9"]
        self.docs["PR-9"] = RowDoc(
            name="PR-9", doctype="Purchase Receipt", docstatus=0, company="Clinic",
            supplier="Supplier", supplier_delivery_note="DN-1", modified="v",
            items=[RowDoc(item_code="MED-1", warehouse="WH-1", uom="Box", qty=1,
                          purchase_order="PO-1", purchase_order_item="POI-1")],
        )
        result = po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.assertEqual(result, {"code": "OPERATION_CONFLICT"})
        self.assertEqual(self.frappe.local.response["http_status_code"], 409)
        self.assertEqual(self.map_calls, [])
        self.assertEqual(self.insert_calls, [])

    def test_save_validates_quantity_remaining_warehouse_payload_and_create_right(self):
        for payload in (
            {**SAVE_INPUT, "qty": 0}, {**SAVE_INPUT, "qty": -1},
            {**SAVE_INPUT, "qty": float("inf")}, {**SAVE_INPUT, "qty": True},
            {**SAVE_INPUT, "supplier_delivery_note": ""},
            {**SAVE_INPUT, "extra": "x"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(Invalid):
                    po_receipts.save_draft_from_order(self.gateway, payload, "token")
        with self.assertRaises(Denied):
            po_receipts.save_draft_from_order(self.gateway, {**SAVE_INPUT, "warehouse": "WH-2"}, "token")
        self.assertEqual(self.insert_calls, [])
        self.deny_permissions.add(("Purchase Receipt", "create"))
        with self.assertRaises(Denied):
            po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.deny_permissions.clear()
        self.poi["received_qty"] = 2
        with self.assertRaises(Invalid):
            po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.assertEqual(self.insert_calls, [])

    def test_save_enforces_price_item_and_mapped_link_checks_and_can_submit(self):
        with patch.object(po_receipts.receipts, "_item_price_safe", return_value=False):
            with self.assertRaises(Invalid):
                po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.settings["clinic_ui_po_receipt_submit_enabled"] = False
        result = po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.assertFalse(result["can_submit"])
        self.settings["clinic_ui_po_receipt_submit_enabled"] = True
        self.deny_permissions.add(("Purchase Receipt", "submit"))
        result = po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.assertFalse(result["can_submit"])
        self.deny_permissions.clear()

    def test_save_mutation_after_insert_failure_escapes_without_commit(self):
        def broken_insert(doc):
            self.insert_calls.append(doc)
            raise Invalid("native save rejected")

        with patch.object(native, "insert_draft", side_effect=broken_insert):
            with self.assertRaises(Invalid):
                po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.frappe.db.commit.assert_not_called()

    def test_save_readback_mismatch_or_foreign_owner_escapes_for_rollback(self):
        original = self.insert_draft

        def mismatched(doc):
            original(doc)
            doc["items"][0]["warehouse"] = "WH-9"

        with patch.object(native, "insert_draft", side_effect=mismatched):
            with self.assertRaises((Invalid, Denied)):
                po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.frappe.db.commit.assert_not_called()

        def foreign_owner(doc):
            original(doc)
            doc["owner"] = "someone@example.com"

        with patch.object(native, "insert_draft", side_effect=foreign_owner):
            with self.assertRaises(Invalid):
                po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.frappe.db.commit.assert_not_called()

        def missing_owner(doc):
            original(doc)
            del doc["owner"]

        with patch.object(native, "insert_draft", side_effect=missing_owner):
            with self.assertRaises(Invalid):
                po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.frappe.db.commit.assert_not_called()

    # --- status ---------------------------------------------------------
    def test_status_returns_null_when_no_exact_delivery_match(self):
        payload = {**BASE, "supplier_delivery_note": "DN-1"}
        self.assertIsNone(po_receipts.status(self.gateway, payload, "token"))
        self.assertNotIn("insert", [event[0] for event in self.events])
        self.assertNotIn("post", [event[0] for event in self.events])
        self.frappe.db.commit.assert_not_called()

    def test_status_recovers_draft_with_current_po_version_even_when_stale(self):
        doc = self.saved_doc()
        self.matching = ["PR-1"]
        self.po["modified"] = "2026-12-17 11:00:00.000000"
        result = po_receipts.status(
            self.gateway, {**BASE, "supplier_delivery_note": "DN-1"}, "token",
        )
        self.assertEqual(result, {
            **BASE, "po_modified": "2026-12-17 11:00:00.000000",
            "supplier_delivery_note": "DN-1", "name": "PR-1",
            "modified": "2026-12-17 10:00:00.123456", "docstatus": 0,
            "qty": 3.0, "warehouse": "WH-1", "uom": "Box", "can_submit": False,
        })
        self.assertEqual(doc["docstatus"], 0)
        self.assertNotIn("insert", [event[0] for event in self.events])
        self.assertNotIn("post", [event[0] for event in self.events])
        self.assertNotIn("supplier_lock", [event[0] for event in self.events])
        self.frappe.db.commit.assert_not_called()

    def test_status_submitted_receipt_is_read_only_and_can_submit_false(self):
        doc = self.saved_doc()
        doc["docstatus"] = 1
        doc["items"][0]["serial_and_batch_bundle"] = "BUNDLE"
        self.matching = ["PR-1"]
        self.po["status"] = "Completed"
        result = po_receipts.status(
            self.gateway, {**BASE, "supplier_delivery_note": "DN-1"}, "token",
        )
        self.assertEqual((result["docstatus"], result["can_submit"]), (1, False))
        self.assertNotIn("post", [event[0] for event in self.events])

    def test_status_requires_delivery_scope_and_exact_identity_without_conflicts(self):
        payload = {**BASE, "supplier_delivery_note": "DN-1"}
        self.matching = ["PR-1", "PR-2"]
        doc1 = self.saved_doc()
        doc2 = RowDoc(doc1)
        doc2["name"] = "PR-2"
        self.docs["PR-1"] = doc1
        self.docs["PR-2"] = doc2
        self.assertEqual(
            po_receipts.status(self.gateway, payload, "token"),
            {"code": "OPERATION_CONFLICT"},
        )
        self.frappe.permissions.get_role_permissions.return_value = {
            "read": 1, "if_owner": {"read": 1},
        }
        with self.assertRaises(Denied):
            po_receipts.status(self.gateway, payload, "token")

    def test_status_rejects_tampered_links_or_masked_fields(self):
        self.saved_doc()
        self.matching = ["PR-1"]
        payload = {**BASE, "supplier_delivery_note": "DN-1"}
        self.docs["PR-1"]["items"][0]["purchase_order"] = "PO-2"
        with self.assertRaises(Invalid):
            po_receipts.status(self.gateway, payload, "token")
        self.docs["PR-1"]["items"][0]["purchase_order"] = "PO-1"
        self.masked["Purchase Receipt"] = {"supplier_delivery_note"}
        with self.assertRaises(Denied):
            po_receipts.status(self.gateway, payload, "token")

    # --- submit ---------------------------------------------------------
    def test_submit_posts_once_and_returns_pre_submit_po_version_and_new_modified(self):
        self.saved_doc()
        self.matching = ["PR-1"]
        result = po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
        self.assertEqual(len(self.post_calls), 1)
        gateway, doc, po, poi = self.post_calls[0]
        self.assertIs(gateway, self.gateway)
        self.assertIs(doc, self.docs["PR-1"])
        self.assertIs(po, self.po)
        self.assertIs(poi, self.poi)
        self.assertEqual(result, {
            **BASE, "supplier_delivery_note": "DN-1", "name": "PR-1",
            "modified": "2026-12-17 10:05:00.123456", "docstatus": 1,
            "qty": 3.0, "warehouse": "WH-1", "uom": "Box", "can_submit": False,
        })
        self.assertEqual(result["po_modified"], BASE["po_modified"])
        self.frappe.db.commit.assert_not_called()

    def test_submit_requires_dedicated_flag_native_rights_and_current_po_version(self):
        self.saved_doc()
        self.matching = ["PR-1"]
        self.settings["clinic_ui_po_receipt_submit_enabled"] = False
        with self.assertRaises(Denied):
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
        self.settings["clinic_ui_po_receipt_submit_enabled"] = True
        self.deny_permissions.add(("Purchase Receipt", "submit"))
        with self.assertRaises(Denied):
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
        self.deny_permissions.clear()
        self.po["modified"] = "2026-12-17 09:30:00.000000"
        self.assertEqual(
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token"),
            {"code": "STALE_VERSION"},
        )
        self.assertEqual(self.post_calls, [])

    def test_submit_stale_version_and_submitted_replay_do_not_post(self):
        doc = self.saved_doc()
        self.matching = ["PR-1"]
        stale = {**SUBMIT_INPUT, "modified": "2026-12-17 09:59:59.000000"}
        self.assertEqual(
            po_receipts.submit_order_receipt(self.gateway, stale, "token"),
            {"code": "STALE_VERSION"},
        )
        doc["docstatus"] = 1
        self.assertEqual(
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token"),
            {"code": "STALE_VERSION"},
        )
        self.assertEqual(self.post_calls, [])

    def test_submit_duplicate_or_conflicting_delivery_and_bad_links_do_not_post(self):
        self.saved_doc()
        self.matching = ["PR-1", "PR-2"]
        self.docs["PR-2"] = RowDoc(self.saved_doc())
        self.docs["PR-2"]["name"] = "PR-2"
        self.assertEqual(
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token"),
            {"code": "OPERATION_CONFLICT"},
        )
        self.matching = ["PR-1"]
        doc = self.docs["PR-1"]
        doc["items"][0]["purchase_order_item"] = "POI-2"
        with self.assertRaises(Invalid):
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
        self.assertEqual(self.post_calls, [])

    def test_submit_rejects_bad_payload_changed_fields_fulfilled_child_and_owner(self):
        self.saved_doc()
        self.matching = ["PR-1"]
        for payload in (
            {**SUBMIT_INPUT, "extra": "x"}, {**SUBMIT_INPUT, "qty": 0},
            {**SUBMIT_INPUT, "qty": 4}, {**SUBMIT_INPUT, "warehouse": "WH-2"},
            {**SUBMIT_INPUT, "modified": ""},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(Invalid):
                    po_receipts.submit_order_receipt(self.gateway, payload, "token")
        self.assertEqual(
            po_receipts.submit_order_receipt(
                self.gateway, {**SUBMIT_INPUT, "name": "PR-9"}, "token",
            ),
            {"code": "OPERATION_CONFLICT"},
        )
        self.docs["PR-1"]["owner"] = "other@example.com"
        self.assertEqual(
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token"),
            {"code": "STALE_VERSION"},
        )
        del self.docs["PR-1"]["owner"]
        self.assertEqual(
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token"),
            {"code": "STALE_VERSION"},
        )
        self.docs["PR-1"]["owner"] = self.frappe.session.user
        self.poi["received_qty"] = 5
        with self.assertRaises(Invalid):
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
        self.assertEqual(self.post_calls, [])

    def test_missing_delivery_lookup_cannot_authorize_submit(self):
        self.saved_doc()
        self.matching = []
        self.assertEqual(
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token"),
            {"code": "OPERATION_CONFLICT"},
        )
        self.assertEqual(self.post_calls, [])
        self.frappe.db.commit.assert_not_called()

    def test_unsupported_receipt_shape_and_owner_are_not_advertised_or_submitted(self):
        for mutate in (
            lambda d: d.update(is_return=1),
            lambda d: d.update(return_against="PR-0"),
            lambda d: d.update(is_subcontracted=1),
            lambda d: d.update(supplied_items=[Row(item_code="MED-1")]),
            lambda d: d["items"][0].update(rejected_qty=1),
            lambda d: d["items"][0].update(rejected_warehouse="WH-1"),
            lambda d: d["items"][0].update(received_qty=2),
        ):
            with self.subTest(mutate=self):
                self.matching = ["PR-1"]
                doc = self.saved_doc()
                mutate(doc)
                with self.assertRaises(Invalid):
                    po_receipts.status(
                        self.gateway, {**BASE, "supplier_delivery_note": "DN-1"}, "token",
                    )
                with self.assertRaises((Invalid, Denied)):
                    po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
                self.assertEqual(self.post_calls, [])
        self.matching = ["PR-1"]
        doc = self.saved_doc()
        del doc["owner"]
        with self.assertRaises(Invalid):
            po_receipts.status(
                self.gateway, {**BASE, "supplier_delivery_note": "DN-1"}, "token",
            )
        self.assertEqual(
            po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token"),
            {"code": "STALE_VERSION"},
        )

    def test_rate_or_currency_native_edit_disables_submit_and_rejects_readback(self):
        self.matching = ["PR-1"]
        for field, value in (("rate", 11), ("currency", "USD")):
            with self.subTest(field=field):
                doc = self.saved_doc()
                if field == "currency":
                    doc["currency"] = value
                else:
                    doc["items"][0]["rate"] = value
                receipt = po_receipts.status(
                    self.gateway, {**BASE, "supplier_delivery_note": "DN-1"}, "token",
                )
                self.assertFalse(receipt["can_submit"])
                with self.assertRaises((Invalid, Denied)):
                    po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
                self.assertEqual(self.post_calls, [])

        original = self.insert_draft

        def edited_after_insert(doc):
            original(doc)
            doc["items"][0]["rate"] = 11

        with patch.object(native, "insert_draft", side_effect=edited_after_insert):
            self.matching = []
            with self.assertRaises(Invalid):
                po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.frappe.db.commit.assert_not_called()

    def test_item_requires_expiry_and_positive_shelf_life(self):
        self.matching = ["PR-1"]
        self.saved_doc()
        for field, value in (
            ("has_expiry_date", 0), ("shelf_life_in_days", 0),
            ("shelf_life_in_days", -1), ("shelf_life_in_days", None),
            ("shelf_life_in_days", True),
        ):
            with self.subTest(field=field, value=value):
                original = self.item.get(field)
                self.item[field] = value
                with self.assertRaises(Invalid):
                    po_receipts.preview(self.gateway, dict(BASE), "token")
                self.matching = []
                with self.assertRaises(Invalid):
                    po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
                self.matching = ["PR-1"]
                with self.assertRaises(Invalid):
                    po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
                if original is None:
                    self.item.pop(field, None)
                else:
                    self.item[field] = original
        self.assertEqual(self.post_calls, [])

    def test_entry_read_is_checked_via_parent_bundle_not_standalone_grant(self):
        calls = []

        def parent_scoped_entry(doctype, ptype="read", doc=None, parent_doctype=None, **kwargs):
            calls.append((doctype, ptype, parent_doctype, doc is not None))
            if doctype == "Serial and Batch Entry":
                return ptype == "read" and parent_doctype == "Serial and Batch Bundle"
            return True

        self.matching = []
        with patch.object(self.frappe, "has_permission", side_effect=parent_scoped_entry):
            saved = po_receipts.save_draft_from_order(
                self.gateway, dict(SAVE_INPUT), "token",
            )
        self.assertEqual(saved["name"], "PR-1")
        self.assertIn(
            ("Serial and Batch Entry", "read", "Serial and Batch Bundle", False),
            calls,
        )
        self.assertFalse(
            any(call[0] == "Serial and Batch Entry" and call[2] is None for call in calls)
        )

        calls.clear()
        self.matching = ["PR-1"]
        with patch.object(self.frappe, "has_permission", side_effect=parent_scoped_entry):
            posted = po_receipts.submit_order_receipt(
                self.gateway, dict(SUBMIT_INPUT), "token",
            )
        self.assertEqual(posted["docstatus"], 1)
        self.assertIn(
            ("Serial and Batch Entry", "read", "Serial and Batch Bundle", False),
            calls,
        )
        self.assertEqual(len(self.post_calls), 1)

        def denied_entry(doctype, ptype="read", doc=None, parent_doctype=None, **kwargs):
            if doctype == "Serial and Batch Entry":
                return False
            return True

        self.matching = []
        with patch.object(self.frappe, "has_permission", side_effect=denied_entry):
            with self.assertRaises(Denied):
                po_receipts.preview(self.gateway, dict(BASE), "token")
        self.assertEqual(len(self.insert_calls), 1)

    def test_batch_read_create_and_document_specific_authorities_are_enforced(self):
        self.matching = ["PR-1"]
        self.saved_doc()
        for denied, call, expected in (
            (("Batch", "read"), lambda: po_receipts.preview(
                self.gateway, dict(BASE), "token"), Denied),
            (("Batch", "create"), lambda: po_receipts.save_draft_from_order(
                self.gateway, dict(SAVE_INPUT), "token"), Denied),
            (("Serial and Batch Bundle", "create"), lambda: po_receipts.submit_order_receipt(
                self.gateway, dict(SUBMIT_INPUT), "token"), Denied),
        ):
            with self.subTest(denied=denied):
                self.deny_permissions = {denied}
                with self.assertRaises(expected):
                    call()
                self.deny_permissions = set()
        self.assertEqual(self.insert_calls, [])
        self.assertEqual(self.post_calls, [])

        def no_doc_create(doctype, ptype="read", doc=None, **kwargs):
            return not (doctype == "Purchase Receipt" and ptype == "create" and doc is not None)

        self.matching = []
        with patch.object(self.frappe, "has_permission", side_effect=no_doc_create):
            with self.assertRaises(Denied):
                po_receipts.save_draft_from_order(self.gateway, dict(SAVE_INPUT), "token")
        self.assertEqual(self.insert_calls, [])

        def no_doc_submit(doctype, ptype="read", doc=None, **kwargs):
            return not (doctype == "Purchase Receipt" and ptype == "submit" and doc is not None)

        self.matching = ["PR-1"]
        with patch.object(self.frappe, "has_permission", side_effect=no_doc_submit):
            with self.assertRaises(Denied):
                po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
        self.assertEqual(self.post_calls, [])

    def test_submit_locks_supplier_first_delivery_po_child_and_post_failure_rolls_back(self):
        self.saved_doc()
        self.matching = ["PR-1"]
        po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
        kinds = [event for event in self.events if event[0] in (
            "supplier_lock", "delivery_key", "receipt", "purchase_order",
            "purchase_order_item", "post",
        )]
        self.assertLess(
            kinds.index(("supplier_lock", "Supplier", True)),
            kinds.index(("delivery_key", {
                "company": "Clinic", "supplier": "Supplier",
                "supplier_delivery_note": "DN-1",
            }, True)),
        )
        self.assertLess(
            kinds.index(("delivery_key", {
                "company": "Clinic", "supplier": "Supplier",
                "supplier_delivery_note": "DN-1",
            }, True)),
            kinds.index(("receipt", "PR-1", True)),
        )
        self.assertLess(
            kinds.index(("receipt", "PR-1", True)),
            kinds.index(("purchase_order", "PO-1", True)),
        )
        self.assertLess(
            kinds.index(("purchase_order", "PO-1", True)),
            kinds.index(("purchase_order_item", "POI-1", True)),
        )
        self.assertLess(
            kinds.index(("purchase_order_item", "POI-1", True)),
            kinds.index(("post", "PR-1")),
        )

    def test_open_po_overage_reaches_native_submit(self):
        preview = po_receipts.preview(self.gateway, BASE, "token")
        self.assertEqual(preview["qty"], 5)
        draft = po_receipts.save_draft_from_order(self.gateway, {**SAVE_INPUT, "qty": 6}, "token")
        self.assertEqual((draft["qty"], draft["docstatus"], draft["can_submit"]), (6, 0, True))

        self.matching = [draft["name"]]
        status = po_receipts.status(
            self.gateway, {**BASE, "supplier_delivery_note": "DN-1"}, "token",
        )
        self.assertEqual(status, draft)
        posted = po_receipts.submit_order_receipt(
            self.gateway, {**SUBMIT_INPUT, "qty": draft["qty"]}, "token",
        )
        self.assertEqual((posted["qty"], posted["docstatus"], posted["can_submit"]), (6, 1, False))
        runtime_po.post_and_verify.assert_called_once_with(
            self.gateway, self.docs["PR-1"], self.po, self.poi,
        )
        self.frappe.db.commit.assert_not_called()

    def test_native_over_allowance_returns_sanitized_code_and_preserves_auto_submit_rollback(self):
        from clinic_ui.runtime import traceback as traceback_module

        class OverAllowanceError(Exception):
            http_status_code = 417

        error = OverAllowanceError("private overage detail")
        self.saved_doc()
        self.matching = ["PR-1"]
        self.docs["PR-1"]["submit"] = Mock(side_effect=error)
        self.frappe.local.initialised = True
        self.frappe.local.request = Row(
            path="/api/method/clinic_ui.api.po_receipts.submit",
        )
        erpnext = types.ModuleType("erpnext")
        controllers = types.ModuleType("erpnext.controllers")
        status_updater = types.ModuleType("erpnext.controllers.status_updater")
        status_updater.OverAllowanceError = OverAllowanceError
        erpnext.controllers = controllers
        controllers.status_updater = status_updater
        with patch.dict(sys.modules, {
            "frappe": self.frappe,
            "erpnext": erpnext,
            "erpnext.controllers": controllers,
            "erpnext.controllers.status_updater": status_updater,
        }), patch.object(
            runtime_po, "post_and_verify",
            side_effect=lambda gateway, doc, po, poi: native.post_receipt(doc),
        ):
            with self.assertRaises(OverAllowanceError) as raised:
                po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
        self.assertIs(raised.exception, error)
        self.frappe.db.commit.assert_not_called()
        response = EnvelopeResponse()
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            traceback_module.sanitize_api_error_response(response=response)
        self.assertEqual(response.status_code, 417)
        self.assertEqual(json.loads(response.body), {"code": "OVER_RECEIPT_ALLOWANCE"})
        self.assertNotIn("private", response.body)
        self.assertIsNone(self.frappe.local.flags.clinic_ui_receipt_error_code)

    def test_submit_post_readback_mismatch_or_native_error_escapes_for_rollback(self):
        self.saved_doc()
        self.matching = ["PR-1"]

        def broken(doc):
            self.post_calls.append(doc)
            raise Invalid("post readback mismatch")

        with patch.object(runtime_po, "post_and_verify", side_effect=lambda g, d, p, i: broken(d)):
            with self.assertRaises(Invalid):
                po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
        self.frappe.db.commit.assert_not_called()

        def unchanged_modified(gateway, doc, po, poi):
            self.post_calls.append(doc)
            doc["docstatus"] = 1
            doc["modified"] = SUBMIT_INPUT["modified"]
            doc["items"][0]["serial_and_batch_bundle"] = "BUNDLE"
            return doc

        with patch.object(runtime_po, "post_and_verify", side_effect=unchanged_modified):
            with self.assertRaises(Invalid):
                po_receipts.submit_order_receipt(self.gateway, dict(SUBMIT_INPUT), "token")
        self.frappe.db.commit.assert_not_called()


class PoReceiptApiTests(unittest.TestCase):
    def setUp(self):
        self.registered = {}

        def whitelist(**options):
            def decorate(function):
                self.registered[function.__name__] = options
                return function

            return decorate

        frappe = types.ModuleType("frappe")
        frappe.whitelist = whitelist
        frappe.local = types.SimpleNamespace(response={})
        patients = types.ModuleType("clinic_ui.api.patients")
        patients._body = lambda form: {
            key: value for key, value in form.items() if key not in {"csrf_token", "cmd"}
        }
        patients._csrf_token = lambda form: form.get("csrf_token")
        with patch.dict(sys.modules, {
            "frappe": frappe,
            "clinic_ui.api.patients": patients,
        }):
            self.api = importlib.import_module("clinic_ui.api.po_receipts")
        self.gateway = object()
        gateway_patch = patch.object(self.api, "Gateway", return_value=self.gateway)
        gateway_patch.start()
        self.addCleanup(gateway_patch.stop)
        self.frappe = frappe

    def test_all_four_are_post_and_delegate_payload_and_csrf(self):
        endpoints = {
            "preview": "preview",
            "save": "save_draft_from_order",
            "status": "status",
            "submit": "submit_order_receipt",
        }
        for wrapper, helper in endpoints.items():
            delegate = Mock(return_value={"ok": wrapper})
            form = {"domain": "x", "csrf_token": "csrf", "cmd": "ignored"}
            with patch.object(self.api.po_receipts, helper, delegate):
                self.assertEqual(
                    getattr(self.api, wrapper)(**form), {"ok": wrapper},
                )
            self.assertEqual(self.registered[wrapper], {"methods": ["POST"]})
            delegate.assert_called_once_with(self.gateway, {"domain": "x"}, "csrf")

    def test_status_none_sets_explicit_v1_message_null(self):
        with patch.object(self.api.po_receipts, "status", Mock(return_value=None)):
            self.assertIsNone(self.api.status(domain="x", csrf_token="csrf"))
        self.assertEqual(self.frappe.local.response, {"message": None})


if __name__ == "__main__":
    unittest.main()
