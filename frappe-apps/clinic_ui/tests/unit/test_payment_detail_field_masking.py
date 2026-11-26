"""Caller-facing payment detail must not decide on unreadable invoice fields."""

import unittest
from unittest import mock

from clinic_ui.core import finance_contract
from clinic_ui.endpoints import finance_write
from clinic_ui.runtime import frappe_gateway

from .test_endpoints_finance_write import CSRF, gateway, payment_body, payment_detail

PAYLOAD = {"invoice": "SINV-1", "mode_of_payment": "Cash"}
INVOICE = {
    "exists": True,
    "docstatus": 1,
    "status": "Unpaid",
    "outstanding_amount": 50.0,
    "grand_total": 50.0,
    "customer": "CUST-1",
    "debit_to": "Debtors",
}


def gw_with(readable):
    gw = frappe_gateway.Gateway()
    gw._purchase_company_currency = mock.Mock(return_value=("Company", "USD"))
    gw._finance_company_defaults = mock.Mock(return_value={"default_currency": "USD"})
    gw._finance_invoice_state = mock.Mock(return_value=dict(INVOICE))
    gw._finance_mode_of_payment = mock.Mock(return_value={"accepted": True})
    gw.site_today = mock.Mock(return_value="2026-11-21")
    gw._finance_payment_recorded = mock.Mock(return_value=False)
    gw._finance_field_readable = mock.Mock(side_effect=lambda doctype, field: readable[field])
    return gw


class CallerFacingInvoiceMaskingTests(unittest.TestCase):
    def test_unreadable_status_nulls_caller_facing_status_and_outstanding(self):
        gw = gw_with({"status": False, "outstanding_amount": True})
        invoice = gw.shared_sit_finance_payment_detail(PAYLOAD)["invoice"]
        self.assertTrue(invoice["exists"])
        self.assertIsNone(invoice["status"])
        self.assertIsNone(invoice["outstanding_amount"])
        self.assertEqual(invoice["debit_to"], "Debtors")

    def test_unreadable_outstanding_nulls_both_caller_facing_fields(self):
        gw = gw_with({"status": True, "outstanding_amount": False})
        invoice = gw.shared_sit_finance_payment_detail(PAYLOAD)["invoice"]
        self.assertIsNone(invoice["status"])
        self.assertIsNone(invoice["outstanding_amount"])

    def test_readable_fields_keep_caller_facing_values(self):
        gw = gw_with({"status": True, "outstanding_amount": True})
        invoice = gw.shared_sit_finance_payment_detail(PAYLOAD)["invoice"]
        self.assertEqual(invoice["status"], "Unpaid")
        self.assertEqual(invoice["outstanding_amount"], 50.0)

    def test_permission_probe_failure_fails_closed(self):
        gw = gw_with({"status": True, "outstanding_amount": True})
        gw._finance_field_readable = mock.Mock(side_effect=RuntimeError("meta"))
        invoice = gw.shared_sit_finance_payment_detail(PAYLOAD)["invoice"]
        self.assertIsNone(invoice["status"])
        self.assertIsNone(invoice["outstanding_amount"])

    def test_masked_detail_is_refused_by_the_existing_payment_problems(self):
        gw = gw_with({"status": False, "outstanding_amount": True})
        detail = gw.shared_sit_finance_payment_detail(PAYLOAD)
        payload = finance_contract.validate_payment(payment_body())
        problems = finance_contract.payment_problems(detail, payload)
        self.assertTrue(problems)

    def test_internal_legacy_detail_keeps_full_values_unchanged(self):
        gw = gw_with({"status": False, "outstanding_amount": False})
        invoice = gw.native_finance_payment_detail(PAYLOAD)["invoice"]
        self.assertEqual(invoice["status"], "Unpaid")
        self.assertEqual(invoice["outstanding_amount"], 50.0)


class MaskedReceiveEndpointTests(unittest.TestCase):
    def test_receive_refuses_masked_status_before_any_dispatch(self):
        fake = gateway()
        masked = payment_detail()
        masked["invoice"]["status"] = None
        masked["invoice"]["outstanding_amount"] = None
        fake.finance_detail_sequence = [masked]
        result = finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertEqual(result["code"], finance_write.VALIDATION_CODE)
        self.assertEqual(fake.write_responses[-1][0], finance_contract.HTTP_REFUSED)
        self.assertNotIn("finance_dispatch", fake.call_order)
        self.assertEqual(fake.finance_payment_calls, [])
        self.assertEqual(fake.commit_calls, 0)


if __name__ == "__main__":
    unittest.main()
