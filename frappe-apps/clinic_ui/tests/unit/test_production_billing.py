import sys
import types
import unittest
from unittest.mock import Mock, patch

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError

DOCTOR = "doctor@example.com"


class ProductionBillingTest(unittest.TestCase):
    def setUp(self):
        self.gateway = Mock()
        self.gateway.frappe.session.user = DOCTOR
        self.gateway.frappe.get_list.side_effect = self.list_rows
        self.gateway._fields_readable.return_value = True
        self.gateway.frappe.get_meta.return_value.get_masked_fields.return_value = []
        self.gateway.linked_context.return_value = {
            "appointment": "APT-1", "patient": "PAT-1",
            "practitioner": "HP-1", "status": "Checked In", "_alternative": False,
        }
        self.gateway._production_encounter_patient_ref.return_value = "opaque"
        self.practitioners = [{"name": "HP-1", "user_id": DOCTOR, "status": "Active"}]
        self.witness = Mock(return_value=True)
        state = types.ModuleType("clinic_photos.visit.state")
        state.has_checkin_witness = self.witness
        modules = patch.dict(sys.modules, {
            "clinic_photos": types.ModuleType("clinic_photos"),
            "clinic_photos.visit": types.ModuleType("clinic_photos.visit"),
            "clinic_photos.visit.state": state,
        })
        modules.start()
        self.addCleanup(modules.stop)
        readable = patch("clinic_ui.runtime.production_linked.exact_readable", return_value=True)
        self.readable = readable.start()
        self.addCleanup(readable.stop)

    def list_rows(self, doctype, **kwargs):
        if doctype == "Patient Appointment":
            return [{"name": "APT-1"}]
        if doctype == "Healthcare Practitioner":
            return self.practitioners
        return []

    def billing(self, actor=DOCTOR, appointment="APT-1"):
        from clinic_ui.runtime.production_linked import billing_appointment

        return billing_appointment(self.gateway, appointment, actor)

    def test_billing_returns_only_the_verified_native_appointment_id(self):
        self.assertEqual(self.billing(), "APT-1")
        self.witness.assert_not_called()
        for clinical in ("linked_find", "linked_project", "linked_save", "linked_complete", "_linked_project_doc",
                         "_production_encounter_patient_ref"):
            getattr(self.gateway, clinical).assert_not_called()

    def test_billing_accepts_checked_in_and_closed_only(self):
        for status in ("Checked In", "Closed"):
            with self.subTest(status=status):
                self.gateway.linked_context.return_value = dict(
                    self.gateway.linked_context.return_value, status=status)
                self.assertEqual(self.billing(), "APT-1")
        for status in ("Open", "Cancelled", "", None):
            with self.subTest(status=status), self.assertRaises(LinkedEncounterError):
                self.gateway.linked_context.return_value = dict(
                    self.gateway.linked_context.return_value, status=status)
                self.billing()
        self.witness.assert_not_called()

    def test_billing_rejects_foreign_actor_and_unreadable_appointment(self):
        with self.assertRaises(LinkedEncounterError):
            self.billing(actor="other@example.com")
        self.readable.return_value = False
        with self.assertRaises(LinkedEncounterError):
            self.billing()
        self.witness.assert_not_called()

    def test_billing_rejects_inactive_or_foreign_practitioner_mapping(self):
        for rows in ([], [{"name": "HP-1", "user_id": "other@example.com", "status": "Active"}],
                     [{"name": "HP-2", "user_id": DOCTOR, "status": "Active"}]):
            with self.subTest(rows=rows), self.assertRaises(LinkedEncounterError):
                self.practitioners = rows
                self.billing()
        self.witness.assert_not_called()

    def test_clinical_read_still_requires_the_clinical_witness(self):
        from clinic_ui.runtime.production_linked import read_context

        context, ref = read_context(self.gateway, "APT-1", DOCTOR)
        self.assertEqual((context["appointment"], ref), ("APT-1", "opaque"))
        self.witness.assert_called_once_with("APT-1", "PAT-1")

        self.witness.reset_mock()
        self.witness.return_value = False
        with self.assertRaises(LinkedEncounterError):
            read_context(self.gateway, "APT-1", DOCTOR)
        self.witness.assert_called_once_with("APT-1", "PAT-1")


class BillingEndpointTest(unittest.TestCase):
    def setUp(self):
        self.gateway = Mock()
        self.view = Mock(user=DOCTOR)

    def test_enrolled_doctor_gets_only_the_appointment_id(self):
        from clinic_ui.endpoints import linked_encounter

        with patch("clinic_ui.endpoints.linked_encounter.production_read.authorize_if_selected",
                   return_value=(None, self.view, "DOC", ["DOC"])), \
             patch("clinic_ui.runtime.production_linked.billing_appointment", return_value="APT-1") as billing:
            result = linked_encounter.open_billing_for_appointment(self.gateway, "APT-1")
        self.assertEqual(result, {"appointment": "APT-1"})
        billing.assert_called_once_with(self.gateway, "APT-1", DOCTOR)

    def test_legacy_lane_is_denied_without_reading_anything(self):
        from clinic_ui.endpoints import linked_encounter

        self.gateway.deny.side_effect = PermissionError("denied")
        with patch("clinic_ui.endpoints.linked_encounter.production_read.authorize_if_selected",
                   return_value=None), \
             patch("clinic_ui.runtime.production_linked.billing_appointment") as billing:
            with self.assertRaises(PermissionError):
                linked_encounter.open_billing_for_appointment(self.gateway, "APT-1")
        billing.assert_not_called()
        self.gateway.linked_context.assert_not_called()

    def test_invalid_reference_is_rejected_before_authorized_reads(self):
        from clinic_ui.endpoints import linked_encounter

        with patch("clinic_ui.endpoints.linked_encounter.production_read.authorize_if_selected") as auth:
            for ref in (None, "", " APT-1 ", 7):
                with self.subTest(ref=ref), self.assertRaises(LinkedEncounterError):
                    linked_encounter.open_billing_for_appointment(self.gateway, ref)
        auth.assert_not_called()


if __name__ == "__main__":
    unittest.main()
