"""Unit proof for production Patient receipt readback without endpoint wiring."""

import base64
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, call, patch

from clinic_ui.core import production_patient_ref


class PatientRegistrationReceiptTests(unittest.TestCase):
    name = "Patient-native-secret-001"
    creation = datetime(2026, 12, 3, 11, 12, 13, 123456)
    key = bytes(range(64))
    site = "clinic.example"

    def setUp(self):
        self.gateway = Mock()
        self.gateway.site = self.site
        self.gateway.frappe.get_list.return_value = [{"name": self.name}]
        self.gateway.native_patient_can_read.return_value = True
        self.gateway.native_patient_view.return_value = {"patient_name": "private detail"}
        self.gateway.frappe.db.get_value.side_effect = self.read_native_value
        self.gateway.setting.return_value = (
            base64.urlsafe_b64encode(self.key).rstrip(b"=").decode("ascii")
        )
        self.row = {"name": self.name, "creation": self.creation, "modified": self.creation}

    def read_native_value(self, doctype, filters, fields, **kwargs):
        if filters == "Patient":
            return None  # Native scalar filter matching doctype misses this row.
        self.assertEqual((doctype, filters, fields), ("Patient", {"name": self.name}, ["name", "creation"]))
        self.assertEqual(kwargs, {"as_dict": True, "cache": False, "order_by": None})
        return {field: self.row[field] for field in fields}

    def read(self, **overrides):
        from clinic_ui.runtime.patient_registration_receipt import read_receipt_reference

        inputs = {"native_patient_id": self.name, "saved_creation": self.creation}
        return read_receipt_reference(self.gateway, **(inputs | overrides))

    def assert_refused_without_derivation(self, **overrides):
        with patch.object(production_patient_ref, "encode", wraps=production_patient_ref.encode) as encode:
            self.assertIsNone(self.read(**overrides))
            encode.assert_not_called()
        self.gateway.setting.assert_not_called()

    def test_matches_production_route_ref_at_full_precision_across_edits(self):
        ref = self.read()
        self.assertEqual(
            ref, production_patient_ref.encode(self.key, self.site, self.name, self.creation)
        )
        self.assertEqual(
            production_patient_ref.decode(self.key, self.site, ref),
            (self.name, self.creation),
        )
        self.assertNotIn(self.name, ref)
        self.assertNotIn("private detail", ref)
        self.row["modified"] = datetime(2026, 12, 4, 1, 2, 3, 654321)
        self.assertEqual(self.read(), ref)
        expected_calls = [
            call.frappe.get_list(
                "Patient", filters={"name": self.name}, fields=["name"], limit_page_length=2
            ),
            call.native_patient_can_read(self.name),
            call.frappe.db.get_value(
                "Patient", {"name": self.name}, ["name", "creation"],
                as_dict=True, cache=False, order_by=None,
            ),
            call.native_patient_view(self.name),
            call.setting("clinic_ui_production_patient_ref_key"),
        ]
        self.assertEqual(self.gateway.mock_calls, expected_calls * 2)

    def test_literal_patient_name_seals_only_exact_generation(self):
        self.name = self.row["name"] = "Patient"
        self.gateway.frappe.get_list.return_value = [{"name": self.name}]
        ref = self.read()
        self.assertEqual(
            production_patient_ref.decode(self.key, self.site, ref),
            ("Patient", self.creation),
        )
        self.assertNotIn("Patient", ref)
        self.assertNotIn("private detail", ref)

    def test_mismatched_generation_row_name_refused_before_profile(self):
        self.row["name"] = "other-native-patient"
        self.assert_refused_without_derivation()
        self.gateway.native_patient_view.assert_not_called()

    def test_rename_or_nonexact_membership_refused_before_unfiltered_creation(self):
        for rows in ([], [{"name": self.name + "-renamed"}], [{"name": self.name}] * 2):
            with self.subTest(rows=rows):
                self.gateway.frappe.get_list.return_value = rows
                self.assert_refused_without_derivation()
                self.gateway.native_patient_can_read.assert_not_called()
                self.gateway.frappe.db.get_value.assert_not_called()
                self.gateway.native_patient_view.assert_not_called()

    def test_lost_native_permission_refused_before_unfiltered_creation(self):
        for result in (False, 1):
            with self.subTest(result=result):
                self.gateway.native_patient_can_read.return_value = result
                self.assert_refused_without_derivation()
                self.gateway.frappe.db.get_value.assert_not_called()
                self.gateway.native_patient_view.assert_not_called()

    def test_same_name_reused_with_different_creation_refused(self):
        self.row["creation"] = self.creation.replace(microsecond=123457)
        self.assert_refused_without_derivation()
        self.gateway.native_patient_view.assert_not_called()

    def test_invalid_saved_or_current_creation_refused(self):
        for invalid in (None, self.creation.isoformat(), self.creation.replace(tzinfo=timezone.utc)):
            with self.subTest(invalid=invalid):
                self.row["creation"] = invalid
                self.assert_refused_without_derivation()
                self.assert_refused_without_derivation(saved_creation=invalid)
                self.gateway.native_patient_view.assert_not_called()

    def test_unavailable_native_view_refused_despite_valid_acl_and_creation(self):
        self.gateway.native_patient_view.return_value = None
        self.assert_refused_without_derivation()
        self.gateway.native_patient_view.assert_called_once_with(self.name)

    def test_native_read_errors_refused(self):
        for method in (
            self.gateway.frappe.get_list,
            self.gateway.native_patient_can_read,
            self.gateway.frappe.db.get_value,
            self.gateway.native_patient_view,
        ):
            with self.subTest(method=method):
                with patch.object(method, "side_effect", RuntimeError(self.name)):
                    self.assert_refused_without_derivation()

    def test_missing_or_unavailable_enrolled_key_refused(self):
        self.gateway.setting.return_value = None
        self.assertIsNone(self.read())
        self.gateway.setting.side_effect = RuntimeError(self.name)
        self.assertIsNone(self.read())

    def test_malformed_name_refused_before_native_reads(self):
        self.assert_refused_without_derivation(native_patient_id=["like", "%"])
        self.gateway.frappe.get_list.assert_not_called()
