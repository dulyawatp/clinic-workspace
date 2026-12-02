from hashlib import sha256
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, mock_open, patch

from clinic_ui.core import purchase_contract
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime import purchase_receipts


class NativePostingBoundaryTests(TestCase):
    medical_record = (
        "healthcare.healthcare.doctype.patient_history_settings.patient_history_settings.create_medical_record"
    )

    def active_hooks(self):
        frappe = Mock()
        wildcard = {
            "after_delete": ["frappe.core.doctype.permission_log.permission_log.make_perm_log"],
            "after_rename": ["frappe.desk.notifications.clear_doctype_notifications"],
            "on_trash": ["frappe.files", "healthcare.cleanup"],
            "on_cancel": ["frappe.workflow", "healthcare.cancel"],
            "on_update_after_submit": ["frappe.workflow", "healthcare.update"],
            "on_submit": [self.medical_record],
        }
        frappe.get_hooks.return_value = {"doc_events": {"*": wildcard}}
        frappe.get_installed_apps.return_value = ("frappe", "erpnext", "healthcare", "clinic_ui")
        frappe.get_app_path.return_value = "/native/healthcare/healthcare/doctype/patient_history_settings/patient_history_settings.py"
        frappe.get_meta.side_effect = lambda doctype: SimpleNamespace(module="Accounts" if doctype == "GL Entry" else "Stock")
        return frappe, wildcard

    def reviewed_medical_source(self, frappe, *, source=b"reviewed"):
        with (patch.object(Gateway, "native_purchase_boundary_problem", return_value=None),
              patch("builtins.open", mock_open(read_data=source)),
              patch("importlib.util.find_spec", return_value=SimpleNamespace(origin=frappe.get_app_path.return_value)),
              patch.object(purchase_receipts, "_MEDICAL_RECORD_SOURCE_SHA256",
                           sha256(b"reviewed").hexdigest(), create=True)):
            return purchase_receipts._posting_boundary(frappe)

    def test_accepts_standard_wildcard_shape_with_pinned_non_healthcare_submit_callback(self):
        frappe, _ = self.active_hooks()
        result = self.reviewed_medical_source(frappe)
        self.assertIsNotNone(result)
        self.assertIn(sha256(b"reviewed").hexdigest(), repr(result))
        for doctype in ("Purchase Receipt", "Serial and Batch Bundle", "Stock Ledger Entry", "GL Entry"):
            frappe.get_meta.assert_any_call(doctype)

    def test_rejects_unknown_submit_handler_changed_source_and_healthcare_document(self):
        frappe, wildcard = self.active_hooks()
        wildcard["on_submit"].append("custom.on_submit")
        self.assertIsNone(self.reviewed_medical_source(frappe))
        wildcard["on_submit"].pop()
        self.assertIsNone(self.reviewed_medical_source(frappe, source=b"changed"))
        frappe.get_meta.side_effect = lambda dt: SimpleNamespace(module="Healthcare" if dt == "GL Entry" else "Stock")
        self.assertIsNone(self.reviewed_medical_source(frappe))

    def test_rejects_participating_before_submit_and_direct_hooks(self):
        frappe, wildcard = self.active_hooks()
        wildcard["before_submit"] = ["custom.before_submit"]
        self.assertIsNone(self.reviewed_medical_source(frappe))
        del wildcard["before_submit"]
        frappe.get_hooks.return_value["doc_events"]["GL Entry"] = {"on_submit": ["custom.gl"]}
        self.assertIsNone(self.reviewed_medical_source(frappe))

    def test_accepts_erpnext_only_empty_submit_hook_without_waiving_other_baseline_checks(self):
        frappe, wildcard = self.active_hooks()
        wildcard["on_submit"] = []
        frappe.get_installed_apps.return_value = ("frappe", "erpnext", "clinic_ui")
        snapshot = {
            "versions": dict(purchase_contract.REVIEWED_VERSIONS, healthcare=None),
            "source_sha256": purchase_contract.REVIEWED_SOURCE_SHA256,
            "controller_mro": purchase_contract.REVIEWED_MRO,
            "submittable": {"Purchase Order": 1, "Purchase Receipt": 1},
            "enabled_server_scripts": 0, "doc_events": {},
            "wildcard_doc_events": purchase_contract.REVIEWED_WILDCARD_EVENTS,
            "scheduler_purchase_jobs": (), "class_overrides": {},
            "fence_kinds": purchase_contract.PURCHASE_KINDS,
        }
        with (patch.object(Gateway, "native_purchase_boundary_problem", return_value="versions drift for healthcare"),
              patch.object(Gateway, "_collect_purchase_boundary_snapshot", return_value=snapshot)):
            result = purchase_receipts._posting_boundary(frappe)
            self.assertIsNotNone(result)
            self.assertNotIn("16.6.1", repr(result))
            snapshot["enabled_server_scripts"] = 1
            self.assertIsNone(purchase_receipts._posting_boundary(frappe))
        frappe.get_app_path.assert_not_called()

    def test_rejects_extra_regional_receipt_gl_hook(self):
        frappe = Mock()
        frappe.get_hooks.return_value = {"regional_overrides": {"Country": {
            "erpnext.stock.doctype.purchase_receipt.purchase_receipt.update_regional_gl_entries": "custom.hook",
        }}}
        with patch.object(Gateway, "native_purchase_boundary_problem", return_value=None):
            self.assertIsNone(purchase_receipts._posting_boundary(frappe))
