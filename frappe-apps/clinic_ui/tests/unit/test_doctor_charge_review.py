import datetime
import importlib
from decimal import Decimal
import sys
import types
import unittest
from unittest.mock import Mock, patch

from clinic_ui.endpoints import linked_encounter
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from tests.unit.test_billing_strict_authorizer import gateway, epoch


class ChargeReviewTest(unittest.TestCase):
    def setUp(self):
        from clinic_ui.runtime.production_linked import billing_appointment
        self.real_billing_appointment = billing_appointment
        self.gw = gateway({"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": epoch()})
        self.gw.frappe.session.user = "doctor@example.com"
        self.doc = types.SimpleNamespace(
            name="APT-1", doctype="Patient Appointment", appointment_date=datetime.date(2026, 11, 29),
            status="Checked In", practitioner="HP-1", company="Clinic", invoiced=0,
            patient="PAT-1", paid_amount=0,
            inpatient_record=None, insurance_coverage=None, insurance_policy=None,
            insurance_payor=None, template_dt=None, template_dn=None,
            procedure_template=None, therapy_type=None, ref_sales_invoice=None,
            check_permission=Mock(),
        )
        self.gw.frappe.get_doc.return_value = self.doc
        self.gw.frappe.db.get_value.side_effect = self.db_value
        self.gw.site_today.return_value = "2026-11-29"
        self.native = Mock(return_value={"service_item": "UAT-1129-CONSULT", "practitioner_charge": 100})
        self.followup = Mock(return_value=False)
        modules = {
            "healthcare": types.ModuleType("healthcare"),
            "healthcare.healthcare": types.ModuleType("healthcare.healthcare"),
            "healthcare.healthcare.utils": types.ModuleType("healthcare.healthcare.utils"),
            "healthcare.healthcare.doctype": types.ModuleType("healthcare.healthcare.doctype"),
            "healthcare.healthcare.doctype.fee_validity": types.ModuleType("healthcare.healthcare.doctype.fee_validity"),
            "healthcare.healthcare.doctype.fee_validity.fee_validity": types.ModuleType("healthcare.healthcare.doctype.fee_validity.fee_validity"),
        }
        modules["healthcare.healthcare.utils"].get_appointment_billing_item_and_rate = self.native
        modules["healthcare.healthcare.doctype.fee_validity.fee_validity"].is_free_follow_up_enabled = self.followup
        patches = [
            patch.dict(sys.modules, modules),
            patch("clinic_ui.endpoints.production_read.common", Mock()),
            patch("clinic_ui.endpoints.production_read.production_enrollment.verify_production_enrollment", return_value=True),
            patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=b"key"),
            patch("clinic_ui.runtime.production_linked.billing_appointment", return_value="APT-1"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def db_value(self, doctype, name, fields, **kwargs):
        if doctype == "Healthcare Practitioner":
            return ("UAT-1129-CONSULT", 100)
        if doctype == "Company":
            return "THB"
        if doctype == "Currency":
            return 1
        if doctype == "Patient":
            return "CUSTOMER-1"
        if doctype == "Customer":
            return ("CUSTOMER-1", None)
        if doctype == "Item":
            return ("UAT-1129-CONSULT", 0, 1, 0, None, datetime.date(2099, 12, 31))
        raise AssertionError(doctype)

    def review(self):
        return linked_encounter.billing_preview_for_appointment(self.gw, "APT-1")

    def test_exact_billable_projection(self):
        self.assertEqual(self.review(), {
            "appointment": "APT-1", "date": "2026-11-29", "status": "Checked In",
            "state": "billable", "service": "UAT-1129-CONSULT", "amount": 100, "currency": "THB",
        })
        self.native.assert_called_once_with(self.doc)
        self.gw.frappe.db.set_value.assert_not_called()
        self.gw.linked_find.assert_not_called()

    def test_invoiced_is_not_billable(self):
        self.doc.invoiced = 1
        self.assertEqual(self.review(), {
            "appointment": "APT-1", "date": "2026-11-29", "status": "Checked In",
            "state": "not_billable", "service": None, "amount": None, "currency": None,
        })
        self.native.assert_not_called()

    def test_native_decimal_amount_is_supported(self):
        self.gw.frappe.db.get_value.side_effect = lambda doctype, name, fields: (
            ("UAT-1129-CONSULT", Decimal("100.00")) if doctype == "Healthcare Practitioner"
            else self.db_value(doctype, name, fields)
        )
        self.native.return_value["practitioner_charge"] = Decimal("100.00")
        self.assertEqual(self.review()["amount"], 100)

    def test_invalid_currency_and_date_are_unavailable(self):
        for currency, enabled in (("thb", 1), ("THBB", 1), ("THB", 0), (None, 1)):
            with self.subTest(currency=currency, enabled=enabled):
                self.gw.frappe.db.get_value.side_effect = lambda doctype, name, fields: (
                    ("UAT-1129-CONSULT", 100) if doctype == "Healthcare Practitioner"
                    else currency if doctype == "Company" else enabled if doctype == "Currency"
                    else self.db_value(doctype, name, fields)
                )
                with self.assertRaises(LinkedEncounterError):
                    self.review()
        self.gw.frappe.db.get_value.side_effect = self.db_value
        for value in ("2026-02-30", "2026-1-01", None, datetime.datetime(2026, 1, 1)):
            with self.subTest(value=value), self.assertRaises(LinkedEncounterError):
                self.doc.appointment_date = value
                self.review()

    def test_paid_amount_must_be_unset_or_numeric_zero(self):
        for value in (None, 0, 0.0, Decimal("0.00")):
            with self.subTest(value=value):
                self.doc.paid_amount = value
                self.assertEqual(self.review()["state"], "billable")
        for value in (1, -1, "0", True, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(LinkedEncounterError):
                self.doc.paid_amount = value
                self.review()

    def test_item_requires_exact_active_sales_nonvariant_and_valid_date(self):
        good = ("UAT-1129-CONSULT", 0, 1, 0, None, "2099-12-31")
        invalid = [
            None, ("OTHER", 0, 1, 0, None, None), ("UAT-1129-CONSULT", 1, 1, 0, None, None),
            ("UAT-1129-CONSULT", 0, 0, 0, None, None),
            ("UAT-1129-CONSULT", 0, 1, 1, None, None),
            ("UAT-1129-CONSULT", 0, 1, 0, "PARENT", None),
            ("UAT-1129-CONSULT", "0", 1, 0, None, None),
            ("UAT-1129-CONSULT", 0, 1, 0, None, "2026-11-28"),
            ("UAT-1129-CONSULT", 0, 1, 0, None, "2026-11-29"),
            ("UAT-1129-CONSULT", 0, 1, 0, None, "nonsense"),
        ]
        for item in [good] + invalid:
            with self.subTest(item=item):
                self.gw.frappe.db.get_value.side_effect = lambda dt, name, fields: (
                    item if dt == "Item" else self.db_value(dt, name, fields)
                )
                if item == good:
                    self.assertEqual(self.review()["state"], "billable")
                else:
                    with self.assertRaises(LinkedEncounterError):
                        self.review()

    def test_customer_link_and_currency_override_must_match(self):
        for customer, row, ok in (
            ("CUSTOMER-1", ("CUSTOMER-1", None), True),
            ("CUSTOMER-1", ("CUSTOMER-1", "THB"), True),
            ("CUSTOMER-1", ("CUSTOMER-1", "USD"), False),
            ("CUSTOMER-1", ("OTHER", "THB"), False),
            ("CUSTOMER-1", None, False),
            (None, None, False),
        ):
            with self.subTest(customer=customer, row=row):
                self.gw.frappe.db.get_value.side_effect = lambda dt, name, fields: (
                    customer if dt == "Patient" else row if dt == "Customer"
                    else self.db_value(dt, name, fields)
                )
                if ok:
                    self.assertEqual(self.review()["state"], "billable")
                else:
                    with self.assertRaises(LinkedEncounterError):
                        self.review()

    def test_native_exception_suppresses_native_message_before_generic_error(self):
        from clinic_ui.runtime.frappe_gateway import Gateway
        def fail(doc):
            self.gw.frappe.local.message_log = ["sensitive native message"]
            raise RuntimeError("sensitive native message")
        self.gw.frappe.local.flags = types.SimpleNamespace(disable_traceback=False, error_message="secret")
        self.gw.frappe.local.response = {"_server_messages": "secret", "_error_message": "secret"}
        self.gw.suppress_traceback.side_effect = lambda: Gateway.suppress_traceback(self.gw)
        self.native.side_effect = fail
        with self.assertRaisesRegex(LinkedEncounterError, "^charge review unavailable$"):
            self.review()
        self.gw.suppress_traceback.assert_called_once()
        self.assertEqual(self.gw.frappe.local.message_log, [])
        self.assertTrue(self.gw.frappe.local.flags.disable_traceback)
        self.assertNotIn("_server_messages", self.gw.frappe.local.response)

    def test_api_converts_native_failure_to_generic_validation_error(self):
        class ValidationError(Exception):
            http_status_code = 417
        def throw(message, error):
            raise error(message)
        frappe = types.SimpleNamespace(
            whitelist=lambda **kwargs: lambda fn: fn,
            ValidationError=ValidationError, throw=throw,
        )
        self.native.side_effect = RuntimeError("sensitive native message")
        with patch.dict(sys.modules, {"frappe": frappe}):
            api = importlib.import_module("clinic_ui.api.encounters")
            with patch.object(api, "Gateway", return_value=self.gw), \
                 self.assertRaisesRegex(ValidationError, "^charge review unavailable$") as raised:
                api.billing_preview_for_appointment("APT-1")
            self.assertEqual(raised.exception.http_status_code, 417)
        sys.modules.pop("clinic_ui.api.encounters", None)

    def test_unsupported_appointment_variants_fail_closed(self):
        for field in ("insurance_coverage", "insurance_policy", "insurance_payor", "template_dt",
                      "template_dn", "procedure_template", "therapy_type", "inpatient_record",
                      "ref_sales_invoice"):
            with self.subTest(field=field):
                setattr(self.doc, field, "present")
                with self.assertRaises(LinkedEncounterError):
                    self.review()
                setattr(self.doc, field, None)

    def test_followup_and_invalid_native_results_are_unavailable(self):
        self.followup.return_value = True
        with self.assertRaises(LinkedEncounterError):
            self.review()
        self.followup.return_value = False
        for result in (None, {}, {"service_item": "X", "practitioner_charge": 0},
                       {"service_item": "X", "practitioner_charge": float("nan")},
                       {"service_item": "X", "practitioner_charge": 100}):
            with self.subTest(result=result):
                self.native.return_value = result
                with self.assertRaises(LinkedEncounterError):
                    self.review()
        self.native.side_effect = RuntimeError("native failure")
        with self.assertRaises(LinkedEncounterError):
            self.review()

    def test_identity_failures_are_uniform_permission_denial(self):
        for message in ("not found", "unreadable", "wrong practitioner", "wrong status"):
            with self.subTest(message=message), patch(
                "clinic_ui.runtime.production_linked.billing_appointment",
                side_effect=LinkedEncounterError(message),
            ), self.assertRaisesRegex(PermissionError, "denied"):
                self.review()
        self.native.assert_not_called()

    def test_wrong_workspace_stale_epoch_and_cookie_are_denied(self):
        for headers, cookie in (
            ({"X-Clinic-Workspace": "NUR", "X-Clinic-Session-Epoch": epoch()}, "sid-1"),
            ({"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": epoch("old")}, "sid-1"),
            ({"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": epoch()}, "other"),
            ({}, "sid-1"),
        ):
            with self.subTest(headers=headers, cookie=cookie), self.assertRaises(PermissionError):
                linked_encounter.billing_preview_for_appointment(gateway(headers, cookie), "APT-1")

    def test_real_billing_identity_denies_unreadable_and_wrong_practitioner(self):
        self.gw.linked_context.return_value = {
            "appointment": "APT-1", "patient": "PAT-1", "practitioner": "HP-1",
            "status": "Checked In", "_alternative": False,
        }
        self.gw._fields_readable.return_value = True
        self.gw.frappe.get_meta.return_value.get_masked_fields.return_value = []
        self.gw.frappe.get_list.return_value = [
            {"name": "HP-2", "user_id": "doctor@example.com", "status": "Active"}
        ]
        with patch("clinic_ui.runtime.production_linked.billing_appointment", self.real_billing_appointment):
            for readable in (False, True):
                with self.subTest(readable=readable), patch(
                    "clinic_ui.runtime.production_linked.exact_readable", return_value=readable
                ), self.assertRaisesRegex(PermissionError, "denied"):
                    self.review()
        self.native.assert_not_called()
        self.gw.frappe.get_doc.assert_not_called()

    def test_non_doctor_role_is_denied(self):
        self.gw.fresh_user_roles.return_value = ("Nurse",)
        with self.assertRaises(PermissionError):
            self.review()
        self.native.assert_not_called()


if __name__ == "__main__":
    unittest.main()
