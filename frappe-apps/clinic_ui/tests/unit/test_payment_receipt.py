import unittest
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from clinic_ui.endpoints import payment_receipt


def payment():
    return SimpleNamespace(
        doctype="Payment Entry", name="PAY-1", docstatus=1, payment_type="Receive",
        mode_of_payment="Cash", posting_date="2026-11-29",
        paid_from_account_currency="THB", paid_to_account_currency="THB",
        paid_amount=100, received_amount=100,
        references=[SimpleNamespace(reference_doctype="Sales Invoice",
                                    reference_name="INV-1", allocated_amount=100)],
    )


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.doc = payment()
        self.format = SimpleNamespace(name="Clinic Payment Receipt", disabled=0,
                                      module="Clinic UI", doc_type="Payment Entry",
                                      standard="Yes", raw_printing=0, html=None,
                                      custom_format=1, print_format_type="Jinja")
        self.gateway = Mock()
        self.gateway.frappe.flags.ignore_print_permissions = False
        self.gateway.frappe.local.request.headers = {}
        self.gateway.frappe.db.get_value.return_value = 1
        self.gateway.frappe.has_permission.return_value = True
        self.gateway.frappe.get_doc.side_effect = lambda dt, name: (
            self.doc if dt == "Payment Entry" else self.format
        )
        self.gateway.deny.side_effect = PermissionError
        self.render = Mock(return_value="<p>Receipt</p>")
        self.audit = Mock()
        self.auth = patch.object(payment_receipt.production_read, "authorize_if_selected",
                                 return_value=(None, SimpleNamespace(sid="sid", user="cashier@example.test"), "CAS"))
        self.browser = patch.object(payment_receipt.production_read, "require_browser_session")
        self.auth.start()
        self.browser.start()
        self.addCleanup(self.auth.stop)
        self.addCleanup(self.browser.stop)

    def run_receipt(self, name="PAY-1"):
        return payment_receipt.render_receipt(self.gateway, name, self.render, self.audit)

    def test_success_uses_native_renderer_and_native_audit(self):
        self.assertEqual(self.run_receipt(), "<p>Receipt</p>")
        self.gateway.mark_no_store.assert_called_once()
        self.gateway.suppress_traceback.assert_called_once()
        self.assertEqual(self.gateway.frappe.has_permission.call_args_list, [
            call("Payment Entry", ptype="read", doc=self.doc, user="cashier@example.test", ignore_share_permissions=True),
            call("Payment Entry", ptype="print", doc=self.doc, user="cashier@example.test", ignore_share_permissions=True),
        ])
        self.render.assert_called_once_with(self.doc, print_format=self.format,
                                            no_letterhead=True, trigger_print=False)
        self.audit.assert_called_once_with(doctype="Payment Entry", document="PAY-1",
                                           file_type="PDF", method="Print",
                                           page="Print Format: Clinic Payment Receipt")
    def test_native_read_and_print_both_required_before_receipt_fields(self):
        for denied in ("read", "print"):
            with self.subTest(denied=denied):
                self.doc = payment()
                self.gateway.frappe.has_permission.side_effect = (
                    lambda doctype, *, ptype, doc, user, ignore_share_permissions=False: ptype != denied
                )
                self.gateway.frappe.get_doc.reset_mock()
                with self.assertRaises(PermissionError):
                    self.run_receipt()
                self.gateway.frappe.get_doc.assert_called_once_with("Payment Entry", "PAY-1")
                self.render.assert_not_called()
                self.audit.assert_not_called()

    def test_share_only_permission_does_not_authorize_receipt(self):
        for shared in ("read", "print"):
            with self.subTest(shared=shared):
                self.gateway.frappe.has_permission.reset_mock()
                self.gateway.frappe.has_permission.side_effect = (
                    lambda doctype, *, ptype, doc, user, ignore_share_permissions=False:
                    ptype != shared or not ignore_share_permissions
                )
                with self.assertRaises(PermissionError):
                    self.run_receipt()
                self.gateway.frappe.has_permission.assert_any_call(
                    "Payment Entry", ptype=shared, doc=self.doc,
                    user="cashier@example.test", ignore_share_permissions=True,
                )
                self.render.assert_not_called()
                self.audit.assert_not_called()

    def test_versioned_format_has_native_sync_metadata(self):
        root = Path(__file__).resolve().parents[2] / "clinic_ui" / "clinic_ui" / "print_format" / "clinic_payment_receipt"
        metadata = json.loads((root / "clinic_payment_receipt.json").read_text())
        self.assertEqual(metadata["doctype"], "Print Format")
        self.assertEqual(metadata["name"], "Clinic Payment Receipt")
        self.assertEqual(metadata["standard"], "Yes")
        self.assertEqual(metadata["print_format_type"], "Jinja")
        self.assertTrue(metadata["modified"])
        self.assertTrue((root / "clinic_payment_receipt.html").is_file())

    def test_invalid_data_never_renders(self):
        cases = [
            ("docstatus", 0), ("payment_type", "Pay"), ("paid_amount", float("nan")),
            ("received_amount", 99), ("paid_from_account_currency", "USD"),
            ("mode_of_payment", "Wire"), ("references", []),
            ("references", [SimpleNamespace(reference_doctype="Sales Invoice",
                                             reference_name="INV-1", allocated_amount=99)]),
            ("references", [SimpleNamespace(reference_doctype="Journal Entry",
                                             reference_name="INV-1", allocated_amount=100)]),
        ]
        for field, value in cases:
            with self.subTest(field=field):
                self.doc = payment()
                setattr(self.doc, field, value)
                with self.assertRaises(PermissionError):
                    self.run_receipt()
                self.render.assert_not_called()
                self.audit.assert_not_called()

    def test_invalid_format_and_legacy_lane_fail_closed(self):
        for field, value in (("disabled", 1), ("module", "Other"),
                             ("doc_type", "Sales Invoice"), ("standard", "No"),
                             ("custom_format", 0), ("print_format_type", "JS"),
                             ("html", "<script>bad</script>")):
            with self.subTest(field=field):
                original = getattr(self.format, field)
                setattr(self.format, field, value)
                with self.assertRaises(PermissionError):
                    self.run_receipt()
                setattr(self.format, field, original)
        payment_receipt.production_read.authorize_if_selected.return_value = None
        with self.assertRaises(PermissionError):
            self.run_receipt()
        self.render.assert_not_called()

    def test_missing_app_template_refuses_standard_fallback(self):
        with patch.object(payment_receipt.Path, "is_file", return_value=False):
            with self.assertRaises(PermissionError):
                self.run_receipt()
        self.render.assert_not_called()

    def test_unknown_or_disabled_currency_is_rejected(self):
        for enabled in (None, 0):
            self.gateway.frappe.db.get_value.return_value = enabled
            with self.assertRaises(PermissionError):
                self.run_receipt()
        self.render.assert_not_called()

    def test_browser_workspace_headers_and_permission_bypass_rejected(self):
        for headers in ({"X-Clinic-Workspace": "CAS"}, {"X-Clinic-Session-Epoch": "x"}):
            self.gateway.frappe.local.request.headers = headers
            with self.assertRaises(PermissionError):
                self.run_receipt()
        self.gateway.frappe.local.request.headers = {}
        self.gateway.frappe.flags.ignore_print_permissions = True
        with self.assertRaises(PermissionError):
            self.run_receipt()
        self.render.assert_not_called()
        self.assertEqual(self.gateway.mark_no_store.call_count, 3)

    def test_bad_identifier_and_render_failure_do_not_audit(self):
        with self.assertRaises(PermissionError):
            self.run_receipt("../PAY")
        self.render.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.run_receipt()
        self.audit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
