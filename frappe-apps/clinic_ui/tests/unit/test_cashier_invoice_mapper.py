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
