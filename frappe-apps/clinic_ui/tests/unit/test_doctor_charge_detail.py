import unittest
from unittest.mock import Mock, patch

from clinic_ui.endpoints import linked_encounter


class DoctorChargeDetailTest(unittest.TestCase):
    def test_restricted_identity_is_unpriced_and_incomplete(self):
        projection = {"encounter": {"id": "ENC-1"},
            "medications": {"state": "unavailable", "complete": False, "items": [],
                "display_items": [{"id": "MED-1", "medication": "M1", "drug_code": "I1"}]},
            "procedures": {"state": "available", "complete": True, "items": []}}
        result = linked_encounter.charge_detail_for_appointment(self.project(projection), "APT-1")
        self.assertEqual(result["medications"], {"state": "available", "complete": False,
            "source": "restricted_identity", "items": [
                {"id": "MED-1", "medication": "M1", "item": "I1", "state": "unpriced"}]})
    def setUp(self):
        auth = patch.object(linked_encounter.production_read, "authorize_if_selected", return_value=(None, Mock()))
        auth.start()
        self.addCleanup(auth.stop)
        context = patch("clinic_ui.runtime.production_linked.read_context", return_value=({"appointment": "APT-1"}, "opaque"))
        self.context = context.start()
        self.addCleanup(context.stop)

    def project(self, projection):
        gateway = Mock()
        gateway.linked_find.return_value = projection["encounter"]
        gateway._linked_doc.return_value = Mock(name="document", docstatus=0)
        gateway._linked_doc.return_value.name = "ENC-1"
        gateway._linked_medications.return_value = projection["medications"]
        gateway._linked_procedures.return_value = projection["procedures"]
        return gateway

    def test_saved_rows_are_unpriced_without_invented_quantities_or_totals(self):
        projection = {
            "encounter": {"id": "ENC-1"},
            "medications": {"state": "available", "complete": True, "items": [
                {"id": "MED-1", "medication": "M1", "drug_code": "I1", "supported": True},
                {"id": "MED-2", "medication": "M2", "drug_code": "I2", "supported": False},
            ]},
            "procedures": {"state": "available", "complete": True, "items": [
                {"id": "PROC-1", "procedure": "P1", "issued": False},
            ]},
        }
        gateway = self.project(projection)
        result = linked_encounter.charge_detail_for_appointment(gateway, "APT-1")
        gateway.linked_find.assert_called_once_with({"appointment": "APT-1"})
        self.assertEqual(result, {
            "appointment": "APT-1",
            "encounter": "ENC-1",
            "medications": {"state": "available", "complete": True, "items": [
                {"id": "MED-1", "medication": "M1", "item": "I1", "state": "unpriced"},
                {"id": "MED-2", "medication": "M2", "item": "I2", "state": "unsupported"},
            ]},
            "procedures": {"state": "available", "complete": True, "items": [
                {"id": "PROC-1", "procedure": "P1", "state": "unpriced"},
            ]},
            "posted_details": {"state": "unavailable"},
        })

    def test_linked_read_denial_propagates(self):
        self.context.side_effect = linked_encounter.LinkedEncounterError("denied")
        with self.assertRaises(linked_encounter.LinkedEncounterError):
            linked_encounter.charge_detail_for_appointment(Mock(), "APT-2")

    def test_unavailable_and_incomplete_rows_are_not_presented_as_complete(self):
        projection = {
            "encounter": {"id": "ENC-1"},
            "medications": {"state": "unavailable", "complete": False, "items": []},
            "procedures": {"state": "available", "complete": False, "items": []},
        }
        result = linked_encounter.charge_detail_for_appointment(self.project(projection), "APT-1")
        self.assertEqual(result["medications"], projection["medications"])
        self.assertEqual(result["procedures"], projection["procedures"])

    def test_legacy_selection_is_denied_before_linked_read(self):
        gateway = Mock()
        gateway.deny.side_effect = PermissionError("denied")
        with patch.object(linked_encounter.production_read, "authorize_if_selected", return_value=None) as auth:
            with self.assertRaises(PermissionError):
                linked_encounter.charge_detail_for_appointment(gateway, "APT-1")
        auth.assert_called_once_with(gateway, frozenset({"DOC"}), strict_selection=True)
        self.context.assert_not_called()

    def test_duplicate_saved_row_identity_makes_section_unavailable(self):
        projection = {
            "encounter": {"id": "ENC-1"},
            "medications": {"state": "available", "complete": True, "items": [
                {"id": "MED-1", "medication": "M1", "drug_code": "I1", "supported": True},
                {"id": "MED-1", "medication": "M1", "drug_code": "I1", "supported": True},
            ]},
            "procedures": {"state": "available", "complete": True, "items": []},
        }
        result = linked_encounter.charge_detail_for_appointment(self.project(projection), "APT-1")
        self.assertEqual(result["medications"], {"state": "unavailable", "complete": False, "items": []})
