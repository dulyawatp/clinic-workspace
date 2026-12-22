from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from clinic_ui.runtime.frappe_gateway import Gateway


class CashierInvoiceMapperTests(TestCase):
    def setUp(self):
        self.doc = Mock(spec_set=["update", "check_permission", "set_healthcare_services"])
        self.frappe = Mock(spec_set=["get_meta", "new_doc"])
        self.frappe.new_doc.return_value = self.doc
        self.gateway = Gateway(self.frappe)
        self.fields = self.enterContext(patch.object(self.gateway, "_fields_readable", return_value=True))

    def map_invoice(self):
        return self.gateway.map_cashier_invoice(
            company="Clinic", patient="Patient", customer="Buyer", today="2026-12-17",
            price_list="Retail", lines=[
                {"reference_dt": "Patient Appointment", "reference_dn": "APT", "item_code": "VISIT",
                 "qty": 1, "rate": 999, "amount": 999},
                {"reference_dt": "Service Request", "reference_dn": "SR", "item_code": "TEST",
                 "qty": 2, "rate": 999, "amount": 1998},
            ],
        )

    def test_medication_mapping_disables_stock_before_passing_only_source_fields(self):
        mapped = self.gateway.map_cashier_invoice(
            company="Clinic", patient="Patient", customer="Buyer", today="2026-12-17",
            price_list="Retail", lines=[
                {"reference_dt": "Patient Appointment", "reference_dn": "APT", "item_code": "VISIT",
                 "qty": 1, "rate": 999, "amount": 999},
            ] + [
                {"reference_dt": "Medication Request", "reference_dn": ref, "item_code": "MED",
                 "qty": qty, "rate": 999, "amount": 999 * qty}
                for ref, qty in (("MR-A", 2), ("MR-B", 1))
            ],
        )
        self.assertIs(mapped, self.doc)
        self.doc.assert_has_calls([
            call.update({"update_stock": 0}),
            call.set_healthcare_services([
                {"dt": "Patient Appointment", "dn": "APT", "item": "VISIT", "qty": 1},
                {"dt": "Medication Request", "dn": "MR-A", "item": "MED", "qty": 2},
                {"dt": "Medication Request", "dn": "MR-B", "item": "MED", "qty": 1},
            ]),
            call.check_permission("read"),
        ])

    def test_maps_only_native_source_fields_on_unsaved_estimate(self):
        self.assertIs(self.map_invoice(), self.doc)
        self.frappe.new_doc.assert_called_once_with("Sales Invoice")
        self.assertEqual(self.doc.mock_calls, [
            call.update({
                "company": "Clinic", "patient": "Patient", "customer": "Buyer", "posting_date": "2026-12-17",
                "selling_price_list": "Retail", "currency": "THB", "price_list_currency": "THB",
                "conversion_rate": 1, "plc_conversion_rate": 1, "items": [], "taxes": [],
                "advances": [], "payments": [],
            }),
            call.check_permission("read"),
            call.set_healthcare_services([
                {"dt": "Patient Appointment", "dn": "APT", "item": "VISIT", "qty": 1},
                {"dt": "Service Request", "dn": "SR", "item": "TEST", "qty": 2},
            ]),
            call.check_permission("read"),
        ])

    def test_unreadable_fields_do_not_create_document(self):
        self.fields.side_effect = [True, False]
        self.assertIsNone(self.map_invoice())
        self.frappe.new_doc.assert_not_called()

    def test_read_denial_before_mapping_blocks_native_call(self):
        self.doc.check_permission.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.map_invoice()
        self.doc.set_healthcare_services.assert_not_called()

    def test_read_denial_after_mapping_blocks_return(self):
        self.doc.check_permission.side_effect = [None, PermissionError]
        with self.assertRaises(PermissionError):
            self.map_invoice()
        self.doc.set_healthcare_services.assert_called_once()

    def test_explicit_free_medication_preserves_native_mapping(self):
        self.doc.mock_add_spec([
            "update", "check_permission", "set_healthcare_services", "calculate_taxes_and_totals",
            "doctype", "docstatus", "name", "is_new", "items", "company", "patient", "customer",
            "update_stock",
        ], spec_set=True)
        self.doc.doctype = "Sales Invoice"
        self.doc.docstatus = 0
        self.doc.update_stock = 0
        self.doc.name = None
        self.doc.is_new.return_value = True
        self.doc.company, self.doc.patient, self.doc.customer = "Clinic", "Patient", "Buyer"
        native_item = SimpleNamespace(
            reference_dt="Medication Request", reference_dn="MR-FREE", item_code="MED",
            qty=2.0, uom="Each", stock_uom="Each", conversion_factor=1,
            is_free_item=0, rate=25, price_list_rate=30,
        )
        self.doc.set_healthcare_services.side_effect = lambda _: setattr(self.doc, "items", [native_item])
        mapped = self.gateway.map_cashier_invoice(
            company="Clinic", patient="Patient", customer="Buyer", today="2026-12-17",
            price_list="Retail", lines=[
                {"reference_dt": "Medication Request", "reference_dn": "MR-FREE", "item_code": "MED",
                 "qty": 2, "uom": "Each", "stock_uom": "Each", "conversion_factor": 1,
                 "is_free_item": 1, "rate": 0, "price_list_rate": 0},
            ],
        )
        self.assertIs(mapped, self.doc)
        self.assertIs(mapped.items[0], native_item)
        self.assertEqual((native_item.is_free_item, native_item.rate, native_item.price_list_rate), (0, 25, 30))
        self.doc.set_healthcare_services.assert_called_once_with([
            {"dt": "Medication Request", "dn": "MR-FREE", "item": "MED", "qty": 2},
        ])
        self.doc.calculate_taxes_and_totals.assert_not_called()


class CashierIssueDefaultsTests(TestCase):
    def setUp(self):
        self.gateway = Gateway()
        self.doc = Mock(spec_set=[
            "doctype", "docstatus", "name", "items", "is_new", "check_permission",
            "set_qty_as_per_stock_uom", "set_missing_item_details", "calculate_taxes_and_totals",
        ])
        self.doc.doctype = "Sales Invoice"
        self.doc.docstatus = 0
        self.doc.name = None
        self.doc.is_new.return_value = True
        self.doc.items = [
            SimpleNamespace(stock_qty=0, price_list_rate=0.0, qty=1, rate=50),
            SimpleNamespace(stock_qty=0.0, price_list_rate=0, qty=2, rate=75),
        ]

    def test_prepares_both_zero_defaults_using_native_methods(self):
        def set_stock_qty():
            self.assertEqual([row.price_list_rate for row in self.doc.items], [0.0, 0])
            for row in self.doc.items:
                row.stock_qty = row.qty

        def fill_prices(*, for_validate):
            self.assertEqual(
                [(row.stock_qty, row.price_list_rate, row.qty, row.rate) for row in self.doc.items],
                [(1, None, 1, 50), (2, None, 2, 75)],
            )
            for row in self.doc.items:
                row.price_list_rate = row.rate

        self.doc.set_qty_as_per_stock_uom.side_effect = set_stock_qty
        self.doc.set_missing_item_details.side_effect = fill_prices
        self.assertIs(self.gateway.prepare_cashier_issue_defaults(self.doc), self.doc)
        self.assertEqual(self.doc.mock_calls, [
            call.check_permission("read"),
            call.is_new(),
            call.set_qty_as_per_stock_uom(),
            call.set_missing_item_details(for_validate=True),
            call.calculate_taxes_and_totals(),
            call.check_permission("read"),
        ])
        self.assertEqual([row.price_list_rate for row in self.doc.items], [50, 75])

    def test_rejects_ineligible_documents_without_native_preparation(self):
        for field, value in (
            ("doctype", "Purchase Invoice"), ("name", "INV-001"), ("docstatus", 1),
            ("docstatus", 2), ("docstatus", False), ("is_new", False),
            ("items", []), ("items", None),
        ):
            with self.subTest(field=field, value=value):
                target, key = (self.doc.is_new, "return_value") if field == "is_new" else (self.doc, field)
                with patch.object(target, key, value):
                    self.doc.reset_mock()
                    self.assertIsNone(self.gateway.prepare_cashier_issue_defaults(self.doc))
                    self.assert_not_prepared()

    def test_rejects_any_row_without_both_strict_numeric_zeros(self):
        for field in ("stock_qty", "price_list_rate"):
            for value in (None, False, "0", 1, -0.5):
                with self.subTest(field=field, value=value):
                    with patch.object(self.doc.items[1], field, value):
                        self.assert_not_prepared_or_mutated()
            with self.subTest(field=field, missing=True):
                row = self.doc.items[1]
                value = getattr(row, field)
                delattr(row, field)
                try:
                    self.assert_not_prepared_or_mutated()
                finally:
                    setattr(row, field, value)

    def assert_not_prepared_or_mutated(self):
        self.doc.reset_mock()
        before = [vars(row).copy() for row in self.doc.items]
        self.assertIsNone(self.gateway.prepare_cashier_issue_defaults(self.doc))
        self.assert_not_prepared()
        self.assertEqual([vars(row) for row in self.doc.items], before)

    def assert_not_prepared(self):
        self.doc.check_permission.assert_called_once_with("read")
        self.doc.set_qty_as_per_stock_uom.assert_not_called()
        self.doc.set_missing_item_details.assert_not_called()
        self.doc.calculate_taxes_and_totals.assert_not_called()

    def test_read_denial_before_preparation_propagates(self):
        self.doc.check_permission.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.gateway.prepare_cashier_issue_defaults(self.doc)
        self.assertEqual(self.doc.mock_calls, [call.check_permission("read")])

    def test_read_denial_after_preparation_propagates(self):
        self.doc.check_permission.side_effect = [None, PermissionError]
        with self.assertRaises(PermissionError):
            self.gateway.prepare_cashier_issue_defaults(self.doc)
        self.assertEqual(self.doc.mock_calls[-2:], [
            call.calculate_taxes_and_totals(), call.check_permission("read"),
        ])
