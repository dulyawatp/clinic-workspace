import sys
import types
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch


class ProductionLinkedTest(unittest.TestCase):
    def setUp(self):
        self.gateway = Mock()
        self.gateway.frappe.session.user = "doctor@example.com"
        self.gateway.frappe.get_list.side_effect = self.list_rows
        self.gateway._fields_readable.return_value = True
        self.gateway.frappe.get_meta.return_value.get_masked_fields.return_value = []
        self.gateway.linked_context.return_value = {
            "appointment": "APT-1", "patient": "PAT-1",
            "practitioner": "HP-1", "status": "Checked In", "_alternative": False,
        }
        self.gateway._production_encounter_patient_ref.return_value = "opaque"
        self.practitioners = [{"name": "HP-1", "user_id": "doctor@example.com", "status": "Active"}]
        self.witness = Mock(return_value=True)
        state = types.ModuleType("clinic_photos.visit.state")
        state.has_checkin_witness = self.witness
        self.modules = patch.dict(sys.modules, {
            "clinic_photos": types.ModuleType("clinic_photos"),
            "clinic_photos.visit": types.ModuleType("clinic_photos.visit"),
            "clinic_photos.visit.state": state,
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def list_rows(self, doctype, **kwargs):
        if doctype == "Patient Appointment":
            return [{"name": "APT-1"}]
        if doctype == "Healthcare Practitioner":
            return self.practitioners
        return []

    def test_checked_in_witnessed_context(self):
        from clinic_ui.runtime.production_linked import read_context
        context, ref = read_context(self.gateway, "APT-1", "doctor@example.com")
        self.assertEqual(context, self.gateway.linked_context.return_value)
        self.assertEqual(ref, "opaque")
        self.witness.assert_called_once_with("APT-1", "PAT-1")

    def test_locked_context_uses_current_document_not_legacy_snapshot(self):
        from clinic_ui.runtime.production_linked import read_context

        locked = Mock()
        locked.name = "APT-1"
        patient = Mock()
        patient.name, patient.creation = "PAT-CURRENT", datetime(2025, 1, 1)
        practitioner = Mock()
        practitioner.name, practitioner.status, practitioner.user_id = "HP-1", "Active", "doctor@example.com"
        self.gateway.frappe.get_doc.side_effect = [patient, practitioner]
        current = dict(self.gateway.linked_context.return_value, patient="PAT-CURRENT")
        self.gateway._linked_context_from_doc.return_value = current
        self.gateway.linked_context.side_effect = AssertionError("stale snapshot")
        with patch("clinic_ui.core.production_patient_ref.encode", return_value="opaque"), \
             patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=b"key"):
            context, ref = read_context(
                self.gateway, "APT-1", "doctor@example.com", locked_appointment=locked
            )
        self.assertEqual(context, current)
        self.assertEqual(ref, "opaque")
        self.gateway._linked_context_from_doc.assert_called_once_with(locked)
        self.gateway.linked_context.assert_not_called()
        self.witness.assert_called_once_with("APT-1", "PAT-CURRENT")
        self.gateway._production_encounter_patient_ref.assert_called_once_with("PAT-CURRENT")
        self.assertEqual(self.gateway.frappe.get_doc.call_args_list, [
            unittest.mock.call("Patient", "PAT-CURRENT", for_update=True),
            unittest.mock.call("Healthcare Practitioner", "HP-1", for_update=True),
        ])
        patient.check_permission.assert_called_once_with("read")
        practitioner.check_permission.assert_called_once_with("read")

    def test_locked_context_denies_patient_creation_drift_and_current_practitioner_change(self):
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
        from clinic_ui.runtime.production_linked import read_context

        locked = Mock(name="appointment")
        locked.name = "APT-1"
        patient = Mock()
        patient.name, patient.creation = "PAT-1", datetime(2025, 1, 1)
        practitioner = Mock()
        practitioner.name, practitioner.status, practitioner.user_id = "HP-1", "Inactive", "doctor@example.com"
        self.gateway._linked_context_from_doc.return_value = self.gateway.linked_context.return_value
        for encoded in ("changed", "opaque"):
            self.gateway.frappe.get_doc.side_effect = [patient, practitioner]
            with patch("clinic_ui.core.production_patient_ref.encode", return_value=encoded), \
                 patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=b"key"):
                with self.assertRaises(LinkedEncounterError):
                    read_context(self.gateway, "APT-1", "doctor@example.com", locked_appointment=locked)

    def test_submit_identity_checks_locked_assignment_without_photo_or_patient_reference(self):
        from clinic_ui.runtime.production_linked import _appointment_identity

        actor = "doctor@example.com"
        locked = SimpleNamespace(name="APT-1")
        patient = SimpleNamespace(name="PAT-1", creation="created", check_permission=Mock())
        practitioner = SimpleNamespace(
            name="HP-1", user_id=actor, status="Active", check_permission=Mock(),
        )
        self.gateway._linked_context_from_doc.return_value = self.gateway.linked_context.return_value
        self.gateway.frappe.get_doc.side_effect = [patient, practitioner, patient, practitioner]
        self.witness.return_value = False
        context, ref = _appointment_identity(
            self.gateway, "APT-1", actor, locked_appointment=locked, need_patient_ref=False,
        )
        self.assertEqual(context, self.gateway.linked_context.return_value)
        self.assertIsNone(ref)
        practitioner.user_id = "different@example.com"
        with self.assertRaises(ValueError):
            _appointment_identity(
                self.gateway, "APT-1", actor, locked_appointment=locked, need_patient_ref=False,
            )
        self.witness.assert_not_called()
        self.gateway._production_encounter_patient_ref.assert_not_called()

    def test_locked_context_rejects_mismatched_appointment(self):
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
        from clinic_ui.runtime.production_linked import read_context

        locked = Mock()
        locked.name = "OTHER"
        with self.assertRaises(LinkedEncounterError):
            read_context(self.gateway, "APT-1", "doctor@example.com", locked_appointment=locked)
        self.gateway.linked_context.assert_not_called()
        self.witness.assert_not_called()

    def test_refuses_unwitnessed_or_mismatched_context(self):
        from clinic_ui.runtime.production_linked import read_context
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
        for mutation in ("witness", "practitioner", "actor", "status", "mask"):
            with self.subTest(mutation=mutation):
                self.setUp()
                actor = "doctor@example.com"
                if mutation == "witness":
                    self.witness.return_value = False
                elif mutation == "practitioner":
                    self.practitioners = []
                elif mutation == "actor":
                    actor = "other@example.com"
                elif mutation == "status":
                    self.gateway.linked_context.return_value["status"] = "Open"
                else:
                    self.gateway._fields_readable.return_value = False
                with self.assertRaises(LinkedEncounterError):
                    read_context(self.gateway, "APT-1", actor)

    def test_current_lock_serializes_appointment_and_bounded_encounter_lookup(self):
        from clinic_ui.runtime.production_linked import lock_current_linked

        appointment = Mock(name="appointment", name_value="unused")
        appointment.name, appointment.patient, appointment.practitioner = "APT-1", "PAT-1", "HP-1"
        encounter = Mock()
        encounter.name, encounter.appointment = "ENC-1", "APT-1"
        encounter.patient, encounter.practitioner = "PAT-1", "HP-1"
        encounter.docstatus, encounter.creation = 0, "created"
        self.gateway.frappe.db.get_values.return_value = [("ENC-1",)]
        self.gateway.frappe.get_doc.side_effect = [encounter, appointment]
        locked, current = lock_current_linked(self.gateway, "APT-1")
        self.assertIs(locked, appointment)
        self.assertIs(current, encounter)
        appointment.check_permission.assert_called_once_with("read")
        encounter.check_permission.assert_called_once_with("read")
        self.assertEqual(self.gateway.frappe.mock_calls, [
            unittest.mock.call.db.get_values(
                "Patient Encounter", {"appointment": "APT-1", "docstatus": ["!=", 2]},
                "name", order_by="name asc", cache=False, for_update=True, limit=2),
            unittest.mock.call.get_doc("Patient Encounter", "ENC-1", for_update=True),
            unittest.mock.call.get_doc("Patient Appointment", "APT-1", for_update=True),
        ])

    def test_current_lock_empty_scans_before_appointment(self):
        from clinic_ui.runtime.production_linked import lock_current_linked

        appointment = self.gateway.frappe.get_doc.return_value
        appointment.name, appointment.patient, appointment.practitioner = "APT-1", "PAT-1", "HP-1"
        self.gateway.frappe.db.get_values.return_value = []
        self.assertEqual(lock_current_linked(self.gateway, "APT-1"), (appointment, None))
        self.assertEqual(self.gateway.frappe.mock_calls, [
            unittest.mock.call.db.get_values(
                "Patient Encounter", {"appointment": "APT-1", "docstatus": ["!=", 2]},
                "name", order_by="name asc", cache=False, for_update=True, limit=2),
            unittest.mock.call.get_doc("Patient Appointment", "APT-1", for_update=True),
            unittest.mock.call.get_doc().check_permission("read"),
        ])

    def test_current_lock_rejects_ambiguous_and_malformed_links(self):
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
        from clinic_ui.runtime.production_linked import lock_current_linked

        for rows, error in (
            ([("ENC-1",), ("ENC-2",)], "ambiguous linked encounter"),
            ([("ENC-1", "extra")], "linked visit unavailable"),
            ([(None,)], "linked visit unavailable"),
            ("bad", "ambiguous linked encounter"),
        ):
            with self.subTest(rows=rows):
                self.gateway.frappe.db.get_values.return_value = rows
                with self.assertRaisesRegex(LinkedEncounterError, f"^{error}$"):
                    lock_current_linked(self.gateway, "APT-1")
        self.gateway.frappe.get_doc.assert_not_called()

    def test_current_lock_stops_if_encounter_read_is_denied(self):
        from clinic_ui.runtime.production_linked import lock_current_linked

        self.gateway.frappe.db.get_values.return_value = [("ENC-1",)]
        encounter = self.gateway.frappe.get_doc.return_value
        encounter.check_permission.side_effect = PermissionError("read denied")
        with self.assertRaisesRegex(PermissionError, "^read denied$"):
            lock_current_linked(self.gateway, "APT-1")
        self.gateway.frappe.get_doc.assert_called_once_with("Patient Encounter", "ENC-1", for_update=True)
        encounter.check_permission.assert_called_once_with("read")

    def test_current_lock_rejects_mismatched_locked_identity(self):
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
        from clinic_ui.runtime.production_linked import lock_current_linked

        encounter = Mock()
        encounter.name, encounter.appointment = "ENC-1", "APT-1"
        encounter.patient, encounter.practitioner = "PAT-1", "HP-1"
        encounter.docstatus, encounter.creation = 0, "created"
        appointment = Mock()
        appointment.name, appointment.patient, appointment.practitioner = "APT-1", "OTHER", "HP-1"
        self.gateway.frappe.db.get_values.return_value = [("ENC-1",)]
        self.gateway.frappe.get_doc.side_effect = [encounter, appointment]
        with self.assertRaisesRegex(LinkedEncounterError, "^linked visit unavailable$"):
            lock_current_linked(self.gateway, "APT-1")
        appointment.check_permission.assert_called_once_with("read")


class ProductionOpenTest(unittest.TestCase):
    def setUp(self):
        from clinic_ui.core import production_enrollment, production_patient_ref
        from .fake_gateway import session_view
        from .test_production_read_adapter import gateway, REF_KEY
        self.gateway = gateway(clinic_ui_production_role_map={"DOC": ["Physician"]})
        self.gateway.current_session = session_view(user="doctor@example.com", roles=("Physician",))
        self.gateway.frappe.session = types.SimpleNamespace(user="doctor@example.com")
        self.context = {"appointment": "APT-1", "patient": "PAT-1",
                        "practitioner": "HP-1", "status": "Checked In", "_alternative": False}
        self.gateway.frappe.get_list = Mock(side_effect=lambda doctype, **kwargs:
            [{"name": "APT-1"}] if doctype == "Patient Appointment" else
            [{"name": "HP-1", "user_id": "doctor@example.com", "status": "Active"}])
        self.gateway.frappe.get_meta = Mock()
        self.gateway.frappe.get_meta.return_value.get_masked_fields.return_value = []
        self.gateway._fields_readable = Mock(return_value=True)
        self.gateway.linked_context = Mock(return_value=self.context)
        self.gateway.linked_resolve = Mock(side_effect=AssertionError("legacy resolution"))
        self.ref = production_patient_ref.encode(REF_KEY, "client.example", "PAT-1", datetime(2025, 1, 1))
        self.gateway._production_encounter_patient_ref = Mock(return_value=self.ref)
        self.gateway.linked_find = Mock(return_value={"id": "ENC-1", "modified": "v1", "docstatus": 0})
        def project(context, encounter, offset=0, *, include_labs=False):
            result = {
                "context": {k: v for k, v in context.items() if not k.startswith("_")},
                "encounter": encounter, "notes": {"state": "unavailable"},
                "medications": {"state": "unavailable"},
            }
            if include_labs:
                result["lab_tests"] = {
                    "state": "available", "items": [], "complete": True,
                }
            return result

        self.gateway.linked_project = Mock(side_effect=project)
        self.witness = Mock(return_value=True)
        state = types.ModuleType("clinic_photos.visit.state")
        state.has_checkin_witness = self.witness
        self.stack = [
            patch.object(production_enrollment, "verify_production_enrollment", return_value=True),
            patch.dict(sys.modules, {"clinic_photos": types.ModuleType("clinic_photos"),
                                    "clinic_photos.visit": types.ModuleType("clinic_photos.visit"),
                                    "clinic_photos.visit.state": state}),
        ]
        for item in self.stack:
            item.start()
            self.addCleanup(item.stop)

    def test_production_open_witnessed_uses_opaque_patient(self):
        from clinic_ui.endpoints.linked_encounter import open_for_appointment
        result = open_for_appointment(self.gateway, "APT-1")
        self.assertEqual(result["context"]["patient"], self.ref)
        self.assertNotIn("PAT-1", repr(result))
        self.assertEqual(result["notes"]["state"], "unavailable")
        self.assertEqual(result["medications"]["state"], "unavailable")
        self.assertEqual(result["lab_tests"]["state"], "available")
        self.gateway.linked_project.assert_called_once_with(
            self.context, self.gateway.linked_find.return_value, 0, include_labs=True
        )
        self.gateway.linked_resolve.assert_not_called()
        self.witness.assert_called_once_with("APT-1", "PAT-1")
    def test_charge_detail_uses_same_witness_and_exact_linked_projection(self):
        from clinic_ui.endpoints import production_read
        from clinic_ui.endpoints.linked_encounter import charge_detail_for_appointment
        doc = types.SimpleNamespace(name="ENC-1", docstatus=0)
        self.gateway._linked_doc = Mock(return_value=doc)
        self.gateway._linked_medications = Mock(return_value={"state": "available", "complete": True, "items": [
            {"id": "ROW-1", "medication": "MED-1", "drug_code": "ITEM-1", "supported": True},
        ]})
        self.gateway._linked_procedures = Mock(return_value={"state": "available", "complete": True, "items": []})
        authorize = production_read.authorize_if_selected
        with patch.object(production_read, "authorize_if_selected", side_effect=lambda *args, **kwargs:
                          (None, self.gateway.current_session, "DOC") if kwargs.get("strict_selection")
                          else authorize(*args, **kwargs)):
            result = charge_detail_for_appointment(self.gateway, "APT-1")
        self.assertEqual(result["encounter"], "ENC-1")
        self.assertEqual(result["medications"]["items"][0]["id"], "ROW-1")
        self.gateway.linked_find.assert_called_once_with(self.context)
        self.witness.assert_called_once_with("APT-1", "PAT-1")
    def test_charge_detail_denies_unwitnessed_visit_before_projection(self):
        from clinic_ui.endpoints import production_read
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError, charge_detail_for_appointment
        self.witness.return_value = False
        authorize = production_read.authorize_if_selected
        with patch.object(production_read, "authorize_if_selected", side_effect=lambda *args, **kwargs:
                          (None, self.gateway.current_session, "DOC") if kwargs.get("strict_selection")
                          else authorize(*args, **kwargs)):
            with self.assertRaises(LinkedEncounterError):
                charge_detail_for_appointment(self.gateway, "APT-1")
        self.gateway.linked_find.assert_not_called()
        self.gateway.linked_project.assert_not_called()
    def test_charge_detail_reads_closed_submitted_encounter(self):
        from clinic_ui.endpoints import production_read
        from clinic_ui.endpoints.linked_encounter import charge_detail_for_appointment
        self.context["status"] = "Closed"
        self.gateway.linked_find.return_value = {"id": "ENC-1", "modified": "v2", "docstatus": 1}
        self.gateway._linked_doc = Mock(return_value=types.SimpleNamespace(name="ENC-1", docstatus=1))
        self.gateway._linked_medications = Mock(return_value={"state": "available", "complete": True, "items": [
            {"id": "ROW-1", "medication": "MED-1", "drug_code": "ITEM-1", "supported": True},
        ]})
        self.gateway._linked_procedures = Mock(return_value={"state": "available", "complete": True, "items": []})
        authorize = production_read.authorize_if_selected
        with patch.object(production_read, "authorize_if_selected", side_effect=lambda *args, **kwargs:
                          (None, self.gateway.current_session, "DOC") if kwargs.get("strict_selection")
                          else authorize(*args, **kwargs)):
            result = charge_detail_for_appointment(self.gateway, "APT-1")
        self.assertEqual(result["encounter"], "ENC-1")
        self.assertEqual(result["medications"]["items"][0]["id"], "ROW-1")
        self.gateway._linked_doc.assert_called_once_with(self.context, "ENC-1")

    def test_closed_allows_existing_draft_or_read_only_submitted_encounter(self):
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError, open_for_appointment
        self.context["status"] = "Closed"
        result = open_for_appointment(self.gateway, "APT-1")
        self.assertEqual(result["context"]["patient"], self.ref)
        self.gateway.linked_find.return_value = {"id": "ENC-1", "modified": "v2", "docstatus": 1}
        submitted = open_for_appointment(self.gateway, "APT-1")
        self.assertEqual(submitted["context"]["patient"], self.ref)
        self.assertIs(submitted["can_issue"], False)
        for encounter in (None, {"id": "ENC-1", "modified": "v1", "docstatus": 2}):
            self.gateway.linked_find.return_value = encounter
            with self.assertRaises(LinkedEncounterError):
                open_for_appointment(self.gateway, "APT-1")

    def test_unwitnessed_never_projects_raw_patient(self):
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError, open_for_appointment
        self.witness.return_value = False
        with self.assertRaises(LinkedEncounterError):
            open_for_appointment(self.gateway, "APT-1")
        self.gateway.linked_project.assert_not_called()

    def test_unexpected_projected_patient_is_not_returned(self):
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError, open_for_appointment
        self.gateway.linked_project.return_value = {"context": {"patient": "OTHER"}}
        self.gateway.linked_project.side_effect = None
        with self.assertRaises(LinkedEncounterError):
            open_for_appointment(self.gateway, "APT-1")

    def test_production_writes_remain_denied(self):
        from clinic_ui.endpoints.linked_encounter import complete_linked, save_linked
        from .fake_gateway import Denied
        for action in (save_linked, complete_linked):
            with self.assertRaises(Denied):
                action(self.gateway, {})


class LinkedContextProjectionTest(unittest.TestCase):
    def test_saved_projection_uses_locked_document_and_opaque_patient(self):
        from clinic_ui.runtime.production_linked import project_saved_draft

        gateway = Mock()
        context = {"appointment": "APT-1", "patient": "PAT-1", "practitioner": "HP-1"}
        doc = Mock()
        doc.name, doc.appointment, doc.patient, doc.practitioner = "ENC-1", "APT-1", "PAT-1", "HP-1"
        doc.docstatus, doc.modified = 0, "v1"
        gateway._linked_project_doc.return_value = {
            "context": dict(context), "encounter": {"id": "ENC-1"},
            "notes": {"state": "unavailable"}, "medications": {"state": "unavailable"},
        }
        result = project_saved_draft(gateway, context, "opaque", doc)
        self.assertEqual(result["context"]["patient"], "opaque")
        self.assertNotIn("PAT-1", repr(result))
        gateway._linked_project_doc.assert_called_once_with(
            context, {"id": "ENC-1", "modified": "v1", "docstatus": 0}, doc,
            include_labs=True,
        )
        gateway.linked_project.assert_not_called()

    def test_saved_projection_rejects_wrong_identity_and_nondraft(self):
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
        from clinic_ui.runtime.production_linked import project_saved_draft

        gateway = Mock()
        context = {"appointment": "APT-1", "patient": "PAT-1", "practitioner": "HP-1"}
        doc = Mock()
        doc.name, doc.appointment, doc.patient, doc.practitioner = "ENC-1", "APT-1", "PAT-1", "HP-1"
        doc.docstatus, doc.modified = 0, "v1"
        for field, value in (("patient", "OTHER"), ("appointment", "OTHER"),
                             ("practitioner", "OTHER"), ("docstatus", 1), ("modified", None)):
            old = getattr(doc, field)
            setattr(doc, field, value)
            with self.subTest(field=field), self.assertRaises(LinkedEncounterError):
                project_saved_draft(gateway, context, "opaque", doc)
            setattr(doc, field, old)
        gateway._linked_project_doc.assert_not_called()

    def test_saved_projection_uses_native_read_checked_document(self):
        from clinic_ui.runtime.frappe_gateway import Gateway
        from clinic_ui.runtime.production_linked import project_saved_draft

        frappe = Mock()
        frappe.PermissionError = PermissionError
        frappe.DoesNotExistError = KeyError
        gateway = Gateway(frappe)
        procedure_fields = {
            "procedure": SimpleNamespace(
                permlevel=0, fieldtype="Link", options="Clinical Procedure Template", reqd=1
            ),
            "no_of_sessions": SimpleNamespace(permlevel=0, fieldtype="Int", options=None),
            "service_request": SimpleNamespace(permlevel=0, fieldtype="Data", options=None),
        }
        parent_meta = SimpleNamespace(
            get_field=lambda field: (
                SimpleNamespace(permlevel=0, fieldtype="Table", options="Procedure Prescription")
                if field == "procedure_prescription"
                else SimpleNamespace(permlevel=0, fieldtype="Data", options=None)
            ),
            get_permlevel_access=lambda *args, **kwargs: [0],
            get_masked_fields=lambda: [],
        )
        child_meta = SimpleNamespace(
            get_field=lambda field: procedure_fields[field],
            get_permlevel_access=lambda *args, **kwargs: [0],
            get_masked_fields=lambda: [],
        )
        gateway._linked_fields = Mock(side_effect=lambda doctype, *args, **kwargs:
                                      parent_meta if doctype == "Patient Encounter" else child_meta)
        gateway._encounter_read_children = Mock(return_value=[])
        gateway._linked_medications = Mock(return_value={"state": "unavailable"})
        gateway._linked_notes = Mock(return_value={"state": "unavailable"})
        context = {"appointment": "APT-1", "patient": "PAT-1", "practitioner": "HP-1"}
        doc = Mock()
        doc.name, doc.appointment, doc.patient, doc.practitioner = "ENC-1", "APT-1", "PAT-1", "HP-1"
        doc.docstatus, doc.modified = 0, "v1"
        doc.procedure_prescription = []
        result = project_saved_draft(gateway, context, "opaque", doc)
        self.assertEqual(result["encounter"]["modified"], "v1")
        self.assertEqual(result["context"]["patient"], "opaque")
        self.assertEqual(result["notes"]["state"], "unavailable")
        self.assertEqual(result["procedures"], {
            "state": "available", "items": [], "complete": True,
        })
        doc.check_permission.assert_called_once_with("read")
        frappe.get_doc.assert_not_called()

    def test_native_projection_uses_same_checks_with_or_without_existing_doc(self):
        from clinic_ui.runtime.frappe_gateway import Gateway

        frappe = Mock()
        gateway = Gateway(frappe)
        gateway._linked_fields = Mock()
        appointment, patient = Mock(), Mock()
        appointment.name, appointment.patient, appointment.practitioner = "APT-1", "PAT-1", "HP-1"
        appointment.status = "Checked In"
        appointment.procedure_template = appointment.therapy_type = appointment.template_dt = None
        frappe.get_doc.side_effect = [appointment, patient, patient]
        legacy = gateway.linked_context("APT-1")
        current = gateway._linked_context_from_doc(appointment)
        self.assertEqual(legacy, current)
        self.assertEqual(appointment.check_permission.call_args_list,
                         [unittest.mock.call("read"), unittest.mock.call("read")])
        self.assertEqual(patient.check_permission.call_args_list,
                         [unittest.mock.call("read"), unittest.mock.call("read")])
        self.assertEqual(frappe.get_doc.call_args_list, [
            unittest.mock.call("Patient Appointment", "APT-1"),
            unittest.mock.call("Patient", "PAT-1"),
            unittest.mock.call("Patient", "PAT-1"),
        ])
        self.assertEqual(gateway._linked_fields.call_count, 2)
