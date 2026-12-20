"""Socket-free tests of the enrolled native Purchase Receipt lane."""

import importlib
import unittest
from unittest.mock import Mock, create_autospec, patch

from clinic_ui.endpoints import production_read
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


def _has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, *,
                    parent_doctype=None, debug=False, ignore_share_permissions=False):
    """Signature of the public Frappe v16.54.0 API."""


PAYLOAD = {
    "company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1",
    "item_code": "SKU", "stock_uom": "Box", "warehouse": "Stores",
    "qty": 2, "rate": 12.5,
}


class PurchaseReceiptTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.find_spec("clinic_ui.endpoints.purchase_receipts")
        self.assertIsNotNone(spec, "Native Purchase Receipt endpoints missing")
        self.api = importlib.import_module(spec.name)
        self.frappe = Mock(PermissionError=Denied, ValidationError=Invalid, DoesNotExistError=Missing)
        self.frappe.local.response = {}
        self.frappe.local.flags = Row()
        self.frappe.has_permission = create_autospec(_has_permission, return_value=True)
        self.frappe.permissions.has_user_permission.return_value = True
        self.frappe.permissions.get_user_permissions.return_value = {}
        self.frappe.permissions.get_role_permissions.return_value = {"read": 1}
        self.frappe.get_hooks.return_value = {}
        self.frappe.db.exists.return_value = False
        self.frappe.get_meta.return_value.get_permitted_fieldnames.return_value = ["currency"]
        self.frappe.get_meta.return_value.get_masked_fields.return_value = []
        self.frappe.get_meta.return_value.get_field.return_value = Row(permlevel=0)
        self.auto_price = False
        self.batch_setting = 1
        self.buying_default = None
        self.actor_default = None
        self.static_default = None
        self.price_lists = {}
        self.frappe.get_attr.side_effect = {
            "frappe.model.create_new.make_new_doc": lambda doctype: Row(
                buying_price_list=self.actor_default or self.static_default,
            ),
            "frappe.model.create_new.get_user_default_value": lambda *args: self.actor_default,
        }.__getitem__
        self.frappe.permissions.filter_allowed_docs_for_doctype.return_value = ([], None)
        self.frappe.db.get_single_value.side_effect = lambda doctype, field, cache: (
            self.auto_price if (doctype, field) == ("Stock Settings", "auto_insert_price_list_rate_if_missing")
            else self.batch_setting if (doctype, field) == (
                 "Stock Settings", "enable_serial_and_batch_no_for_item")
            else self.buying_default if (doctype, field) == ("Buying Settings", "buying_price_list")
            else None
        )
        self.frappe.utils.nowdate.return_value = "2026-11-30"
        self.frappe.utils.flt.side_effect = lambda value, places: round(float(value), places)
        self.frappe.throw.side_effect = self.throw
        self.frappe.get_list.side_effect = self.list_rows
        self.frappe.db.get_value.side_effect = self.get_value
        self.frappe.db.get_values.side_effect = self.get_values
        self.frappe.get_doc.side_effect = self.get_doc
        self.gateway = Gateway(self.frappe)
        self.gateway.mark_no_store = Mock()
        self.gateway.csrf_token_valid = lambda token: token == "token"
        auth = patch.object(production_read, "authorize_if_selected", return_value=(None, Row(user="pha"), "PHA"))
        self.auth = auth.start()
        self.addCleanup(auth.stop)
        self.events = []
        self.matching = []
        self.ledger_result = None
        self.denied_choices = set()
        self.default_tax = None
        self.item = Row(stock_uom="Box", is_stock_item=1, is_purchase_item=1)
        self.doc = self.make_doc()

    @staticmethod
    def throw(message, exc):
        raise exc(message)

    def list_rows(self, doctype, *, filters, fields, **kwargs):
        rows = {
            "Company": [Row(name="Clinic")],
            "Warehouse": [Row(name="Stores", company="Clinic")],
            "Supplier": [Row(name="Supplier")],
            "Item": [Row(name="SKU", stock_uom="Box")],
        }[doctype]
        return [
            Row({field: row.get(field) for field in fields})
            for row in rows
            if row.name not in self.denied_choices and filters.get("name", row.name) == row.name
        ]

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
        raise AssertionError(doctype)

    def get_values(self, doctype, filters, *fields, **kwargs):
        if doctype == "Purchase Receipt":
            self.events.append(("delivery_key", filters, kwargs.get("for_update", False)))
            return self.matching
        if doctype == "Stock Ledger Entry":
            self.events.append(("ledger_read", filters))
            if self.ledger_result is not None:
                return self.ledger_result
            return [] if self.doc.data.docstatus == 0 else [
                Row(voucher_type="Purchase Receipt", voucher_no="PR-1", item_code="SKU",
                    warehouse="Stores", voucher_detail_no="LINE", actual_qty=2, incoming_rate=12.5),
            ]
        raise AssertionError(doctype)

    def get_doc(self, doctype, name=None, **kwargs):
        if doctype == "Item":
            return self.item
        if isinstance(doctype, dict):
            self.events.append(("new", doctype))
            return self.doc
        self.assertEqual(doctype, "Purchase Receipt")
        self.events.append(("receipt", name, kwargs.get("for_update", False)))
        if name == "PR-2":
            return self.other_doc
        if name != "PR-1":
            raise Missing()
        return self.doc

    def make_doc(self):
        line = Row(name="LINE", item_code="SKU", stock_uom="Box", uom="Box", conversion_factor=1,
                   warehouse="Stores", qty=2, received_qty=2, stock_qty=2, rate=12.5, net_rate=12.5,
                   amount=25, base_amount=25, net_amount=25, base_net_amount=25, valuation_rate=12.5)
        row = Row(name="PR-1", modified="2026-11-30 10:20:30.000001", docstatus=0,
                  company="Clinic", currency="THB", conversion_rate=1, supplier="Supplier",
                  supplier_delivery_note="DN-1", total_qty=2, total=25, base_total=25,
                  net_total=25, base_net_total=25, grand_total=25, base_grand_total=25,
                  posting_date="2026-11-30", items=[line])
        doc = Mock(data=row)
        doc.get.side_effect = row.get
        doc.precision.return_value = 6
        doc.meta.get_field.side_effect = lambda field: (
            Row(permlevel=0, fieldname=field, fieldtype="Link", options="Price List", parent="Purchase Receipt")
            if field == "buying_price_list" else Row(permlevel=0)
        )
        doc.meta.get_masked_fields.return_value = []
        doc.get_permlevel_access.return_value = [0]
        doc.insert.side_effect = lambda: self.events.append(("insert",))

        def post():
            self.events.append(("post",))
            row.docstatus = 1
            row.modified = "2026-11-30 10:21:30.000001"

        doc.submit.side_effect = post
        return doc

    def test_options_enrolled_permission_filtered_and_read_only(self):
        self.frappe.has_permission.side_effect = lambda _, ptype, **kw: ptype == "read"
        self.assertEqual(self.api.options(self.gateway, {"company": "Clinic"}, "token"), {
            "companies": [{"name": "Clinic", "currency": "THB"}],
            "suppliers": [{"name": "Supplier"}],
            "warehouses": [{"name": "Stores", "company": "Clinic"}],
            "items": [{"name": "SKU", "stock_uom": "Box"}],
            "can_create": False,
            "can_assign_receipt_lots": False,
            "supplier_creation": None,
        })
        self.auth.assert_called_once_with(self.gateway, ("PHA",), begun=True, strict_selection=True)
        self.gateway.mark_no_store.assert_called_once()
        self.assertFalse(self.events)
        self.frappe.db.commit.assert_not_called()

    def test_options_will_not_expose_masked_transaction_currency(self):
        self.frappe.get_meta.return_value.get_masked_fields.return_value = [Row(fieldname="currency")]
        with self.assertRaises(Denied):
            self.api.options(self.gateway, {}, "token")
        self.frappe.db.get_value.assert_not_called()

    def test_lot_capability_requires_verified_configuration_and_native_permissions(self):
        self.assertTrue(self.api.options(self.gateway, {}, "token")["can_assign_receipt_lots"])
        self.batch_setting = 0
        self.assertFalse(self.api.options(self.gateway, {}, "token")["can_assign_receipt_lots"])
        self.batch_setting = 1
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: not (
            doctype == "Serial and Batch Bundle" and ptype == "create")
        self.assertFalse(self.api.options(self.gateway, {}, "token")["can_assign_receipt_lots"])
        self.frappe.has_permission.side_effect = None
        self.frappe.has_permission.return_value = True
        self.auto_price = True
        self.assertFalse(self.api.options(self.gateway, {}, "token")["can_assign_receipt_lots"])

    def test_wrong_scope_csrf_or_native_create_no_lookup_or_write(self):
        self.auth.return_value = None
        with self.assertRaises(Denied):
            self.api.create_draft(self.gateway, PAYLOAD, "token")
        self.auth.return_value = (None, Row(user="pha"), "PHA")
        with self.assertRaises(Denied):
            self.api.create_draft(self.gateway, PAYLOAD, "wrong")
        self.frappe.has_permission.side_effect = lambda _, ptype, **kw: ptype == "read"
        with self.assertRaises(Denied):
            self.api.create_draft(self.gateway, PAYLOAD, "token")
        self.assertFalse(self.events)

    def test_create_serializes_by_supplier_then_current_key_and_inserts_no_ledger(self):
        result = self.api.create_draft(self.gateway, PAYLOAD, "token")
        self.assertEqual((result["name"], result["docstatus"], result["grand_total"]), ("PR-1", 0, 25))
        self.assertEqual(self.events[:2], [
            ("supplier_lock", "Supplier", True),
            ("delivery_key", {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"}, True),
        ])
        new = self.events[2][1]
        self.assertEqual((new["currency"], new["conversion_rate"]), ("THB", 1))
        self.assertEqual(
            {field: new["items"][0][field] for field in ("qty", "rate", "warehouse", "uom", "conversion_factor")},
            {"qty": 2, "rate": 12.5, "warehouse": "Stores", "uom": "Box", "conversion_factor": 1},
        )
        self.assertNotIn("selling_price_list", new)
        self.doc.insert.assert_called_once_with()
        self.doc.submit.assert_not_called()
        self.frappe.db.commit.assert_not_called()

    def test_existing_key_requires_read_and_never_inserts_another_receipt(self):
        self.matching = ["PR-1"]
        self.frappe.has_permission.side_effect = lambda _, ptype, **kw: not (ptype == "read" and "doc" in kw)
        with self.assertRaises(Denied):
            self.api.create_draft(self.gateway, PAYLOAD, "token")
        self.frappe.has_permission.side_effect = None
        self.assertEqual(self.api.create_draft(self.gateway, PAYLOAD, "token"), {"code": "OPERATION_CONFLICT"})
        self.doc.insert.assert_not_called()

    def test_delivery_key_guard_refuses_owner_restricted_or_hooked_roles_but_exact_read_stays_safe(self):
        key = {field: PAYLOAD[field] for field in ("company", "supplier", "supplier_delivery_note")}
        for hooked in (False, True):
            with self.subTest(hooked=hooked):
                self.frappe.permissions.get_role_permissions.return_value = {
                    "read": 1, "if_owner": {} if hooked else {"read": 1},
                }
                self.frappe.get_hooks.side_effect = lambda hook, **kw: (
                    {"Purchase Receipt": ["restricted_hook"]}
                    if hooked and hook == "has_permission" else {})
                for candidates in ([], ["PR-1"]):
                    self.events.clear()
                    self.matching = candidates
                    with self.assertRaises(Denied):
                        self.api.create_draft(self.gateway, PAYLOAD, "token")
                    with self.assertRaises(Denied):
                        self.api.status(self.gateway, key, "token")
                    self.assertNotIn("delivery_key", [event[0] for event in self.events])
                self.assertEqual(self.api.status(self.gateway, {"name": "PR-1"}, "token")["name"], "PR-1")
        self.doc.insert.assert_not_called()

    def test_waiting_create_reads_competing_commit_not_old_snapshot(self):
        def current_values(doctype, *args, **kwargs):
            if doctype == "Purchase Receipt" and kwargs.get("for_update"):
                self.assertEqual(self.events[0], ("supplier_lock", "Supplier", True))
                return ["PR-1"]
            return self.get_values(doctype, *args, **kwargs)

        self.frappe.db.get_values.side_effect = current_values
        self.assertEqual(self.api.create_draft(self.gateway, PAYLOAD, "token"), {"code": "OPERATION_CONFLICT"})
        self.doc.insert.assert_not_called()

    def test_status_exact_key_is_read_only_and_missing_key_is_null(self):
        key = {field: PAYLOAD[field] for field in ("company", "supplier", "supplier_delivery_note")}
        self.assertIsNone(self.api.status(self.gateway, key, "token"))
        with self.assertRaises(Invalid):
            self.api.status(self.gateway, {"supplier": "Supplier", "supplier_delivery_note": "DN-1"}, "token")
        self.matching = ["PR-1"]
        self.assertEqual(self.api.status(self.gateway, key, "token")["name"], "PR-1")
        self.assertIn(("delivery_key", key, False), self.events)
        self.doc.insert.assert_not_called()
        self.doc.submit.assert_not_called()

    def test_submitted_status_by_name_requires_ledger_without_writing(self):
        self.doc.data.docstatus = 1
        request = {"name": "PR-1"}
        self.assertEqual(self.api.status(self.gateway, request, "token")["docstatus"], 1)
        self.ledger_result = []
        with self.assertRaises(Invalid):
            self.api.status(self.gateway, request, "token")
        self.doc.insert.assert_not_called()
        self.doc.submit.assert_not_called()
        self.frappe.db.commit.assert_not_called()

    def test_submitted_delivery_recovery_rejects_wrong_or_extra_ledger_rows(self):
        key = {field: PAYLOAD[field] for field in ("company", "supplier", "supplier_delivery_note")}
        self.doc.data.docstatus = 1
        self.matching = ["PR-1"]
        ledger = self.get_values("Stock Ledger Entry", {})[0]
        for bad in (
            [ledger, ledger], [Row(ledger, voucher_type="Purchase Invoice")],
            [Row(ledger, voucher_no="pr-1")], [Row(ledger, voucher_detail_no="OTHER")],
            [Row(ledger, warehouse="Other")], [Row(ledger, actual_qty=0)],
            [Row(ledger, actual_qty=1)], [Row(ledger, incoming_rate=8)],
        ):
            with self.subTest(bad=bad):
                self.ledger_result = bad
                with self.assertRaises(Invalid):
                    self.api.status(self.gateway, key, "token")
        self.ledger_result = [ledger]
        self.assertEqual(self.api.status(self.gateway, key, "token")["docstatus"], 1)
        self.doc.insert.assert_not_called()
        self.doc.submit.assert_not_called()
        self.frappe.db.commit.assert_not_called()

    def test_status_never_discloses_receipt_for_inaccessible_company_or_warehouse(self):
        self.denied_choices.add("Stores")
        with self.assertRaises(Denied):
            self.api.status(self.gateway, {"name": "PR-1"}, "token")
        self.denied_choices.clear()
        self.frappe.permissions.has_user_permission.return_value = False
        with self.assertRaises(Denied):
            self.api.status(self.gateway, {"name": "PR-1"}, "token")

    def test_status_will_not_expose_masked_line_rate(self):
        self.frappe.get_meta.return_value.get_masked_fields.return_value = [Row(fieldname="rate")]
        with self.assertRaises(Denied):
            self.api.status(self.gateway, {"name": "PR-1"}, "token")

    def test_ambiguous_delivery_key_is_conflict_only_if_both_matches_are_readable(self):
        key = {field: PAYLOAD[field] for field in ("company", "supplier", "supplier_delivery_note")}
        self.other_doc = self.make_doc()
        self.other_doc.data.name = "PR-2"
        self.matching = ["PR-1", "PR-2"]
        self.assertEqual(self.api.status(self.gateway, key, "token"), {"code": "OPERATION_CONFLICT"})
        self.frappe.has_permission.side_effect = lambda _, ptype, **kw: kw.get("doc") is not self.other_doc
        with self.assertRaises(Denied):
            self.api.status(self.gateway, key, "token")
        self.doc.insert.assert_not_called()

    def test_submit_locks_name_rejects_stale_and_posts_only_once(self):
        stale = self.api.submit_receipt(self.gateway, {"name": "PR-1", "version": "old"}, "token")
        self.assertEqual(stale, {"code": "STALE_VERSION"})
        self.doc.submit.assert_not_called()
        version = self.api.status(self.gateway, {"name": "PR-1"}, "token")["version"]
        request = {"name": "PR-1", "version": version}
        self.matching = ["PR-1"]
        result = self.api.submit_receipt(self.gateway, request, "token")
        self.assertEqual((result["docstatus"], result["can_submit"]), (1, False))
        self.matching = ["PR-1", "PR-2"]
        self.events.clear()
        self.assertEqual(result, self.api.submit_receipt(self.gateway, request, "token"))
        self.assertIn(("receipt", "PR-1", True), self.events)
        self.assertNotIn("supplier_lock", [event[0] for event in self.events])
        self.assertNotIn("delivery_key", [event[0] for event in self.events])
        self.doc.submit.assert_called_once_with()
        self.frappe.db.commit.assert_not_called()

    def test_submit_locks_supplier_first_and_never_loads_conflicting_sibling(self):
        self.other_doc = self.make_doc()
        self.other_doc.data.name = "PR-2"
        self.frappe.has_permission.side_effect = lambda _, ptype, **kw: kw.get("doc") is not self.other_doc
        version = self.api.status(self.gateway, {"name": "PR-1"}, "token")["version"]
        request = {"name": "PR-1", "version": version}
        self.matching = ["PR-1", "PR-2"]
        for status in (0, 1):
            with self.subTest(status=status):
                self.other_doc.data.docstatus = status
                self.events.clear()
                self.assertEqual(self.api.submit_receipt(self.gateway, request, "token"),
                                 {"code": "OPERATION_CONFLICT"})
                self.assertEqual(self.frappe.local.response["http_status_code"], 409)
                self.assertEqual(self.events, [
                    ("receipt", "PR-1", False), ("supplier_lock", "Supplier", True),
                    ("receipt", "PR-1", True),
                    ("delivery_key", {"company": "Clinic", "supplier": "Supplier",
                                      "supplier_delivery_note": "DN-1"}, True),
                ])
                self.doc.submit.assert_not_called()
                self.other_doc.submit.assert_not_called()
        self.frappe.db.commit.assert_not_called()

    def test_submit_rechecks_changed_delivery_identity_on_locked_reread(self):
        self.doc.data.supplier = "Changed Supplier"
        version = self.api.status(self.gateway, {"name": "PR-1"}, "token")["version"]
        self.doc.data.supplier = "Supplier"
        original_read = self.get_doc

        def change_on_lock(doctype, name=None, **kwargs):
            doc = original_read(doctype, name, **kwargs)
            if doctype == "Purchase Receipt" and kwargs.get("for_update"):
                doc.data.supplier = "Changed Supplier"
            return doc

        self.frappe.get_doc.side_effect = change_on_lock
        self.assertEqual(self.api.submit_receipt(self.gateway, {"name": "PR-1", "version": version}, "token"),
                         {"code": "STALE_VERSION"})
        self.assertIn(("supplier_lock", "Supplier", True), self.events)
        self.assertNotIn("delivery_key", [event[0] for event in self.events])
        self.doc.submit.assert_not_called()

    def test_read_only_user_cannot_post_but_can_recover_submitted_by_name(self):
        self.frappe.has_permission.side_effect = lambda _, ptype, **kw: ptype == "read"
        review = self.api.status(self.gateway, {"name": "PR-1"}, "token")
        self.assertFalse(review["can_submit"])
        request = {"name": "PR-1", "version": review["version"]}
        with self.assertRaises(Denied):
            self.api.submit_receipt(self.gateway, request, "token")
        self.doc.data.docstatus = 1
        self.assertEqual(self.api.submit_receipt(self.gateway, request, "token")["docstatus"], 1)
        self.assertIn(("ledger_read", {
            "voucher_type": "Purchase Receipt", "voucher_no": "PR-1", "is_cancelled": 0,
        }), self.events)
        self.ledger_result = []
        with self.assertRaises(Invalid):
            self.api.submit_receipt(self.gateway, request, "token")
        self.doc.insert.assert_not_called()
        self.doc.submit.assert_not_called()
        self.frappe.db.commit.assert_not_called()

    def test_rejects_native_shapes_that_would_hide_material_values(self):
        for field, value, child in (
            ("taxes", [Row(rate=7)], False), ("taxes_and_charges", "VAT", False),
            ("items", [Row(), Row()], False), ("additional_discount_percentage", 3, False),
            ("grand_total", 27, False), ("conversion_rate", 2, False),
            ("purchase_order", "PO-1", True), ("quality_inspection", "QI-1", True),
            ("serial_and_batch_bundle", "BUNDLE-1", True), ("valuation_rate", 8, True),
            ("stock_qty", 1, True), ("conversion_factor", 2, True),
        ):
            with self.subTest(field=field):
                self.doc = self.make_doc()
                target = self.doc.data["items"][0] if child else self.doc.data
                target[field] = value
                with self.assertRaises(Invalid):
                    self.api.submit_receipt(self.gateway, {"name": "PR-1", "version": "old"}, "token")
                self.doc.submit.assert_not_called()

    def test_rejects_changed_stock_uom_batch_or_company_tax_default_before_insert(self):
        for field, value in (("stock_uom", "Each"), ("has_batch_no", 1), ("inspection_required_before_purchase", 1)):
            with self.subTest(field=field):
                self.item[field] = value
                with self.assertRaises(Invalid):
                    self.api.create_draft(self.gateway, PAYLOAD, "token")
                del self.item[field]
                self.item.stock_uom = "Box"
        self.default_tax = "VAT"
        with self.assertRaises(Invalid):
            self.api.create_draft(self.gateway, PAYLOAD, "token")
        self.doc.insert.assert_not_called()

    def test_post_valuation_mismatch_raises_into_framework_rollback(self):
        self.matching = ["PR-1"]
        original = self.get_values

        def broken_ledger(doctype, *args, **kwargs):
            data = original(doctype, *args, **kwargs)
            if doctype == "Stock Ledger Entry" and data:
                data[0].incoming_rate = 1
            return data

        self.frappe.db.get_values.side_effect = broken_ledger
        review = self.api.status(self.gateway, {"name": "PR-1"}, "token")
        with self.assertRaises(Invalid):
            self.api.submit_receipt(self.gateway, {"name": "PR-1", "version": review["version"]}, "token")
        self.doc.submit.assert_called_once_with()
        self.frappe.db.commit.assert_not_called()

    def test_create_fails_if_native_validation_changes_explicit_rate(self):
        def insert():
            self.doc.data["items"][0].rate = 13

        self.doc.insert.side_effect = insert
        with self.assertRaises(Invalid):
            self.api.create_draft(self.gateway, PAYLOAD, "token")
        self.doc.insert.assert_called_once_with()
        self.frappe.db.commit.assert_not_called()

    def test_auto_price_permits_receipt_when_native_price_write_is_denied(self):
        self.auto_price = True
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: (
            (doctype, ptype) != ("Item Price", "write")
        )
        options = self.api.options(self.gateway, {}, "token")
        self.assertTrue(options["can_create"])
        self.assertTrue(options["can_assign_receipt_lots"])
        draft = self.api.create_draft(self.gateway, PAYLOAD, "token")
        self.assertEqual(draft["docstatus"], 0)
        self.matching = ["PR-1"]
        review = self.api.status(self.gateway, {"name": "PR-1"}, "token")
        self.assertTrue(review["can_submit"])
        posted = self.api.submit_receipt(
            self.gateway, {"name": "PR-1", "version": review["version"]}, "token",
        )
        self.assertEqual(posted["docstatus"], 1)
        self.doc.submit.assert_called_once_with()

    def test_auto_price_rechecks_write_permission_after_preview(self):
        self.auto_price = "1"
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: doctype != "Item Price"
        self.assertTrue(self.api.options(self.gateway, {}, "token")["can_create"])
        review = self.api.status(self.gateway, {"name": "PR-1"}, "token")
        self.frappe.has_permission.side_effect = None
        with self.assertRaises(Invalid):
            self.api.create_draft(self.gateway, PAYLOAD, "token")
        with self.assertRaises(Invalid):
            self.api.submit_receipt(self.gateway, {"name": "PR-1", "version": review["version"]}, "token")
        self.doc.insert.assert_not_called()
        self.doc.submit.assert_not_called()

    def test_auto_price_unknown_write_authority_is_not_denial(self):
        self.auto_price = 1
        for answer in (None, 0, RuntimeError("unavailable")):
            with self.subTest(answer=answer):
                self.frappe.has_permission.side_effect = [answer]
                self.assertFalse(self.api._purchase_settings_supported(self.frappe))

    def test_automatic_item_price_configuration_blocks_draft_and_reviewed_submit(self):
        review = self.api.status(self.gateway, {"name": "PR-1"}, "token")
        self.auto_price = True
        self.assertFalse(self.api.options(self.gateway, {}, "token")["can_create"])
        with self.assertRaises(Invalid):
            self.api.create_draft(self.gateway, PAYLOAD, "token")
        with self.assertRaises(Invalid):
            self.api.submit_receipt(self.gateway, {"name": "PR-1", "version": review["version"]}, "token")
        self.doc.insert.assert_not_called()
        self.doc.submit.assert_not_called()

    def test_same_day_review_expires_when_native_site_date_crosses_midnight(self):
        review = self.api.status(self.gateway, {"name": "PR-1"}, "token")
        self.frappe.utils.nowdate.return_value = "2026-12-01"
        self.assertFalse(self.api.status(self.gateway, {"name": "PR-1"}, "token")["can_submit"])
        self.assertEqual(
            self.api.submit_receipt(self.gateway, {"name": "PR-1", "version": review["version"]}, "token"),
            {"code": "STALE_VERSION"},
        )
        self.doc.submit.assert_not_called()

    def test_native_mid_submit_date_drift_raises_into_framework_rollback(self):
        self.matching = ["PR-1"]
        review = self.api.status(self.gateway, {"name": "PR-1"}, "token")
        native_post = self.doc.submit.side_effect

        def post():
            native_post()
            self.doc.data.posting_date = "2026-12-01"

        self.doc.submit.side_effect = post
        with self.assertRaises(Invalid):
            self.api.submit_receipt(self.gateway, {"name": "PR-1", "version": review["version"]}, "token")
        self.frappe.db.commit.assert_not_called()

    def test_draft_does_not_allow_native_buying_price_list_to_appear(self):
        self.doc.insert.side_effect = lambda: self.doc.data.update(buying_price_list="Standard Buying")
        with self.assertRaises(Invalid):
            self.api.create_draft(self.gateway, PAYLOAD, "token")
        self.frappe.db.commit.assert_not_called()

    def set_buying_default(self, name):
        self.buying_default = self.actor_default = name
        self.price_lists[name] = Row(enabled=1, buying=1, currency="THB")

    def test_native_buying_default_can_create_review_and_submit(self):
        self.set_buying_default("Clinic Buying")
        self.doc.insert.side_effect = lambda: self.doc.data.update(
            buying_price_list="Clinic Buying", price_list_currency="THB", plc_conversion_rate=1,
        )
        draft = self.api.create_draft(self.gateway, PAYLOAD, "token")
        self.assertEqual((draft["docstatus"], draft["rate"], draft["grand_total"]), (0, 12.5, 25))
        self.assertFalse({"buying_price_list", "price_list_currency", "plc_conversion_rate"} & draft.keys())
        self.assertNotIn("buying_price_list", next(event[1] for event in self.events if event[0] == "new"))
        self.assertEqual(self.doc.data.buying_price_list, "Clinic Buying")
        self.matching = ["PR-1"]
        self.assertEqual(self.api.status(self.gateway, {"name": "PR-1"}, "token"), draft)
        posted = self.api.submit_receipt(
            self.gateway, {"name": "PR-1", "version": draft["version"]}, "token",
        )
        self.assertEqual((posted["docstatus"], posted["rate"], posted["grand_total"]), (1, 12.5, 25))
        self.doc.submit.assert_called_once_with()

    def test_buying_default_must_match_settings_actor_and_same_currency_active_buying_list(self):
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
            ("doc", "taxes", [Row(tax_amount=1)]),
            ("line", "discount_percentage", 10),
            ("line", "net_rate", 13),
        ):
            with self.subTest(source=source, field=field, value=value):
                self.set_buying_default("Clinic Buying")
                self.doc = self.make_doc()
                self.doc.data.update(buying_price_list="Clinic Buying", price_list_currency="THB",
                                     plc_conversion_rate=1)
                if source == "settings":
                    setattr(self, field, value)
                else:
                    {"lists": self.price_lists, "list": self.price_lists["Clinic Buying"],
                     "doc": self.doc.data, "line": self.doc.data["items"][0]}[source][field] = value
                with self.assertRaises(Invalid):
                    self.api.status(self.gateway, {"name": "PR-1"}, "token")

    def test_empty_buying_list_keeps_previous_review_version(self):
        review = self.api.status(self.gateway, {"name": "PR-1"}, "token")
        self.assertEqual(review["version"], "a0acd416e167ead093806cab9668099f3478ae16f4435fd5d123f55e2f1a8b1e")

    def test_static_field_default_is_not_a_native_actor_default(self):
        self.set_buying_default("Clinic Buying")
        self.static_default, self.actor_default = self.buying_default, None
        self.doc.data.update(buying_price_list="Clinic Buying", price_list_currency="THB",
                             plc_conversion_rate=1)
        with self.assertRaises(Invalid):
            self.api.status(self.gateway, {"name": "PR-1"}, "token")

    def test_buying_default_switch_invalidates_version_without_receipt_timestamp_change(self):
        self.set_buying_default("Clinic Buying")
        self.doc.data.update(buying_price_list="Clinic Buying", price_list_currency="THB",
                             plc_conversion_rate=1)
        review = self.api.status(self.gateway, {"name": "PR-1"}, "token")
        self.set_buying_default("Other Buying")
        self.doc.data.buying_price_list = "Other Buying"
        self.assertEqual(
            self.api.submit_receipt(self.gateway, {"name": "PR-1", "version": review["version"]}, "token"),
            {"code": "STALE_VERSION"},
        )
        self.doc.submit.assert_not_called()

    def test_buying_list_switch_during_native_submit_raises_into_framework_rollback(self):
        for before, after in ((None, "Clinic Buying"), ("Clinic Buying", None),
                              ("Clinic Buying", "Other Buying")):
            with self.subTest(before=before, after=after):
                self.doc = self.make_doc()
                self.matching = ["PR-1"]

                def set_header(name):
                    if name:
                        self.set_buying_default(name)
                    self.doc.data.update(buying_price_list=name, price_list_currency="THB",
                                         plc_conversion_rate=1)

                set_header(before)
                review = self.api.status(self.gateway, {"name": "PR-1"}, "token")
                native_post = self.doc.submit.side_effect

                def post():
                    native_post()
                    set_header(after)

                self.doc.submit.side_effect = post
                with self.assertRaises(Invalid):
                    self.api.submit_receipt(self.gateway, {"name": "PR-1", "version": review["version"]}, "token")
                self.doc.submit.assert_called_once_with()
                self.frappe.db.commit.assert_not_called()
