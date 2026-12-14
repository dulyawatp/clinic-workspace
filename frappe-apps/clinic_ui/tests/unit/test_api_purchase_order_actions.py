import importlib
import sys
import types
import unittest
from unittest.mock import Mock, patch


class PurchaseOrderActionApiTests(unittest.TestCase):
    def setUp(self):
        self.registered = {}

        def whitelist(**options):
            def decorate(function):
                self.registered[function.__name__] = options
                return function
            return decorate

        frappe = types.ModuleType("frappe")
        frappe.whitelist = whitelist

        patients = types.ModuleType("clinic_ui.api.patients")
        patients._body = lambda form: {
            key: value for key, value in form.items() if key not in {"csrf_token", "cmd"}
        }
        patients._csrf_token = lambda form: form.get("csrf_token")

        with patch.dict(sys.modules, {
            "frappe": frappe,
            "clinic_ui.api.patients": patients,
        }):
            self.api = importlib.import_module("clinic_ui.api.purchase_order_actions")
        self.gateway = object()
        self.gateway_patch = patch.object(self.api, "Gateway", return_value=self.gateway)
        self.gateway_patch.start()
        self.addCleanup(self.gateway_patch.stop)

    def test_form_is_get_and_delegates_to_read_only_form_projection(self):
        delegate = Mock(return_value={"purchase_order": "PO-1"})
        with patch.object(self.api, "load_form", delegate):
            self.assertEqual(self.api.form("PO-1"), {"purchase_order": "PO-1"})
        self.assertEqual(self.registered["form"], {"methods": ["GET"]})
        delegate.assert_called_once_with(self.gateway, "PO-1")

    def test_save_is_post_and_delegates_payload_and_csrf_to_adapter(self):
        delegate = Mock(return_value={"name": "PO-1"})
        form = {"purchase_order": "PO-1", "csrf_token": "csrf", "cmd": "ignored"}
        with patch.object(self.api, "edit_draft", delegate):
            self.assertEqual(self.api.save(**form), {"name": "PO-1"})
        self.assertEqual(self.registered["save"], {"methods": ["POST"]})
        delegate.assert_called_once_with(self.gateway, {"purchase_order": "PO-1"}, "csrf")

    def test_submit_is_post_and_delegates_payload_and_csrf(self):
        delegate = Mock(return_value={"name": "PO-1"})
        form = {"purchase_order": "PO-1", "csrf_token": "csrf"}
        with patch.object(self.api, "submit_order", delegate):
            self.assertEqual(self.api.submit(**form), {"name": "PO-1"})
        self.assertEqual(self.registered["submit"], {"methods": ["POST"]})
        delegate.assert_called_once_with(self.gateway, {"purchase_order": "PO-1"}, "csrf")


if __name__ == "__main__":
    unittest.main()
