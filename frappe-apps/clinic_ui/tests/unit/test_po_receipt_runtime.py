import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from clinic_ui.runtime import po_receipts as runtime


class Receipt(dict):
    def check_permission(self, action):
        if action not in ("read", "submit"):
            raise AssertionError(action)


class AutomaticReceiptTests(unittest.TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.gateway = Mock(frappe=self.frappe)
        self.po = {"name": "PO-1"}
        self.poi = {"name": "LINE-2", "received_qty": 2, "qty": 6}
        self.doc = Receipt(
            name="PR-1", supplier="S", company="C", supplier_delivery_note="DN",
            docstatus=0, posting_date="2026-12-17", items=[{
                "name": "PRI", "item_code": "I", "qty": 3, "stock_qty": 3,
                "warehouse": "W", "purchase_order": "PO-1", "purchase_order_item": "LINE-2",
            }],
        )
        self.posted = deepcopy(self.doc)
        self.posted["docstatus"] = 1
        self.posted["items"][0]["serial_and_batch_bundle"] = "BUNDLE"
        self.frappe.get_doc.return_value = self.posted
        self.frappe.db.get_values.return_value = []
        self.frappe.db.get_value.return_value = 5
        self.batch = {"item": "I", "reference_doctype": "Purchase Receipt", "reference_name": "PR-1",
                      "manufacturing_date": "2026-12-17", "expiry_date": "2027-12-17", "disabled": 0}
        self.frappe.db.get_value.side_effect = lambda dt, *args, **kwargs: (
            self.batch if dt == "Batch" else 365 if dt == "Item" else self.frappe.db.get_value.return_value
        )
        for name, value in (
            ("native._posting_boundary", True), ("native.post_receipt", None),
            ("receipts._lot_ledger_matches", True), ("receipts._lot_bundle", {"name": "BUNDLE"}),
            ("receipts._lot_allocations", [{"batch_no": "B", "qty": 3, "expiry_date": "2027-12-17"}]),
        ):
            mocked = patch(f"clinic_ui.runtime.po_receipts.{name}", return_value=value)
            setattr(self, name.split(".")[-1], mocked.start())
            self.addCleanup(mocked.stop)

    def post(self):
        return runtime.post_and_verify(self.gateway, self.doc, self.po, self.poi)

    def test_map_only_selected_child(self):
        runtime.map_receipt(self.frappe, "PO-1", "LINE-2")
        self.frappe.get_attr.return_value.assert_called_once_with(
            "PO-1", args={"filtered_children": ["LINE-2"]},
        )

    def test_partial_native_submission_readback(self):
        self.assertIs(self.post(), self.posted)
        self.native_post_once()
        self.frappe.get_doc.assert_called_once_with("Purchase Receipt", "PR-1", for_update=True)
        self._lot_ledger_matches.assert_called_once_with(
            self.frappe, self.posted, self.posted["items"][0], posted=True,
        )

    def native_post_once(self):
        self.post_receipt.assert_called_once_with(self.doc)
        self.frappe.db.commit.assert_not_called()

    def test_open_child_overage_dispatches_and_verifies_actual_progress(self):
        self.poi.update(qty=7, received_qty=2)
        for doc in (self.doc, self.posted):
            doc["items"][0].update(qty=6, stock_qty=6)
        self._lot_allocations.return_value[0]["qty"] = 6
        self.frappe.db.get_value.return_value = 8
        self.assertIs(self.post(), self.posted)
        self.native_post_once()
        self.frappe.db.get_value.assert_any_call(
            "Purchase Order Item", {"name": "LINE-2", "parent": "PO-1"},
            "received_qty", for_update=True,
        )

    def test_native_overage_rejection_escapes_without_posted_readback_or_commit(self):
        self.poi.update(qty=7, received_qty=2)
        self.doc["items"][0].update(qty=6, stock_qty=6)
        self.post_receipt.side_effect = ValueError("native over-receipt rejected")
        with self.assertRaisesRegex(ValueError, "^native over-receipt rejected$"):
            self.post()
        self.native_post_once()
        self.frappe.get_doc.assert_not_called()

    def test_fulfilled_child_rejected_before_dispatch(self):
        self.poi["received_qty"] = self.poi["qty"]
        with self.assertRaises(ValueError):
            self.post()
        self.post_receipt.assert_not_called()

    def test_new_concurrent_receipt_or_stock_invoice_prevents_stale_posting(self):
        for source in ("Purchase Receipt Item", "Purchase Invoice Item"):
            with self.subTest(source=source):
                def rows(dt, filters, fields, **kwargs):
                    if dt == source and kwargs.get("for_update"):
                        return [("competing-line", "new-version", 1)]
                    return []

                self.frappe.db.get_values.side_effect = rows
                with self.assertRaises(ValueError):
                    self.post()
                self.post_receipt.assert_not_called()

    def test_prior_invoice_stock_setting_changed_before_lock(self):
        def rows(dt, filters, fields, **kwargs):
            if dt == "Purchase Invoice Item":
                return [("item", "PI", 1, 1, 1, "v1")]
            if dt == "Purchase Invoice":
                return [("PI", int(kwargs.get("for_update", False)))]
            return []

        self.frappe.db.get_values.side_effect = rows
        with self.assertRaises(ValueError):
            self.post()
        self.post_receipt.assert_not_called()

    def assert_rollback(self):
        with self.assertRaises(ValueError):
            self.post()
        self.native_post_once()

    def test_wrong_child_of_same_order(self):
        self.posted["items"][0]["purchase_order_item"] = "LINE-1"
        self.assert_rollback()

    def test_wrong_order_progress(self):
        self.frappe.db.get_value.return_value = 4
        self.assert_rollback()

    def test_missing_ledger(self):
        self._lot_ledger_matches.return_value = False
        self.assert_rollback()

    def test_wrong_batch_source(self):
        self.batch["reference_name"] = "PR-2"
        self.assert_rollback()

    def test_missing_expiry(self):
        self.batch["expiry_date"] = None
        self.assert_rollback()

    def test_expiry_must_match_native_shelf_life_even_when_bundle_agrees(self):
        self.batch["expiry_date"] = "2027-12-16"
        self._lot_allocations.return_value[0]["expiry_date"] = "2027-12-16"
        self.assert_rollback()

    def test_wrong_manufacturing_date(self):
        self.batch["manufacturing_date"] = "2026-12-16"
        self.assert_rollback()

    def test_wrong_bundle_quantity(self):
        self._lot_allocations.return_value[0]["qty"] = 2
        self.assert_rollback()
