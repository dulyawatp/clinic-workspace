import importlib
import sys
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch


class CashierPreviewApiTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.fail_cleanup = False
        frappe = SimpleNamespace(whitelist=lambda **options: lambda fn: fn)
        patients = SimpleNamespace(
            _body=lambda form: {"appointment_number": form["appointment_number"]},
            _csrf_token=lambda form: form["csrf_token"],
        )
        with patch.dict(sys.modules, {"frappe": frappe, "clinic_ui.api.patients": patients}):
            sys.modules.pop("clinic_ui.api.cashier_billing_handoff", None)
            self.api = importlib.import_module("clinic_ui.api.cashier_billing_handoff")

    @contextmanager
    def transaction(self, frappe):
        self.assertIs(frappe, self.api.frappe)
        self.events.append("begin")
        try:
            yield
        finally:
            self.events.append("restore")
            if self.fail_cleanup:
                raise RuntimeError("private database error")

    def preview(self, *, fail_mapping=False):
        outer = Mock()
        outer.deny.side_effect = PermissionError("denied")
        outer.strip_message_channels.side_effect = lambda: self.events.append("clear")
        inner = object()

        def mapped(gateway, body, csrf):
            self.assertIs(gateway, inner)
            self.assertEqual(body, {"appointment_number": "A1"})
            self.assertEqual(csrf, "token")
            self.events.append("map")
            if fail_mapping:
                raise RuntimeError("private invoice details")
            return {"state": "ready"}

        with patch.object(self.api, "Gateway", side_effect=[outer, inner]), \
                patch.object(self.api, "invoice_review_transaction", self.transaction), \
                patch.object(self.api.endpoint, "preview", mapped):
            return self.api.preview(appointment_number="A1", csrf_token="token")

    def test_mapping_is_inside_transaction_and_messages_cleared_after_restore(self):
        self.assertEqual(self.preview(), {"state": "ready"})
        self.assertEqual(self.events, ["begin", "map", "restore", "clear"])

    def test_cleanup_error_does_not_return_prices(self):
        self.fail_cleanup = True
        with self.assertRaisesRegex(PermissionError, "^denied$"):
            self.preview()
        self.assertEqual(self.events, ["begin", "map", "restore", "clear"])

    def test_endpoint_error_is_sanitized_and_original_connection_restored(self):
        with self.assertRaisesRegex(PermissionError, "^denied$"):
            self.preview(fail_mapping=True)
        self.assertEqual(self.events, ["begin", "map", "restore", "clear"])
