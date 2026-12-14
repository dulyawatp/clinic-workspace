import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from clinic_ui.endpoints import linked_encounter


class ProductionLinkedEndpointSaveBase(unittest.TestCase):
    def setUp(self):
        self.gateway = Mock()
        self.gateway.setting.return_value = True
        self.gateway.frappe.db.sql.return_value = [{"isolation": "REPEATABLE-READ", "snapshot": 0}]
        self.actor = SimpleNamespace(user="doctor")
        self.payload = {"appointment_ref": "APT-1", "expected_version": None, "clinical": {"symptoms": ["Pain"]}}
        self.appointment = SimpleNamespace(name="APT-1")
        self.saved = object()
        self.context = {"appointment": "APT-1", "patient": "PAT-1", "practitioner": "DOC-1", "status": "Checked In", "_alternative": False}
        self.projected = {"context": {"patient": "opaque"}}
        self.patches = [
            patch("clinic_ui.endpoints.linked_encounter.production_read.authorize_if_selected", return_value=(None, self.actor, "DOC")),
            patch("clinic_ui.runtime.production_linked.lock_current_linked", return_value=(self.appointment, None)),
            patch("clinic_ui.runtime.production_linked.read_context", return_value=(self.context, "opaque")),
            patch("clinic_ui.runtime.production_linked_save.save_locked_draft", return_value=self.saved),
            patch("clinic_ui.runtime.production_linked.project_saved_draft", return_value=self.projected),
        ]
        self.auth, self.lock, self.read, self.save, self.project = [p.start() for p in self.patches]
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])
        self.gateway.frappe.get_doc.return_value = self.appointment


class ProductionLinkedEndpointSaveTest(ProductionLinkedEndpointSaveBase):
    def test_saves_once_and_projects_actual_saved_document_after_revalidation(self):
        self.assertIs(linked_encounter.save_linked(self.gateway, self.payload), self.projected)
        self.auth.assert_called_once_with(
            self.gateway, frozenset({"DOC"}), strict_selection=False
        )
        self.lock.assert_called_once_with(self.gateway, "APT-1")
        self.save.assert_called_once_with(self.gateway, self.appointment, None, self.context, None, self.payload["clinical"])
        self.assertEqual(self.read.call_count, 2)
        self.gateway.frappe.get_doc.assert_called_once_with("Patient Appointment", "APT-1", for_update=True)
        self.project.assert_called_once_with(self.gateway, self.context, "opaque", self.saved)

    def test_valid_medications_reach_the_enrolled_locked_save(self):
        medications = {"add": [{
            "medication": "FICTIONAL-SKINCARE", "drug_code": "FACIAL-SERUM",
            "dosage": "FICTIONAL-DOSE", "period": "FICTIONAL-PERIOD",
            "dosage_form": "FICTIONAL-FORM",
        }], "edit": []}
        clinical = {"medications": medications}
        self.assertIs(linked_encounter.save_linked(
            self.gateway, {**self.payload, "clinical": clinical}
        ), self.projected)
        self.save.assert_called_once_with(
            self.gateway, self.appointment, None, self.context, None, clinical
        )

    def test_note_operations_reach_the_enrolled_locked_save_unchanged(self):
        encounter = SimpleNamespace(name="ENC-1", modified="enc-v1", docstatus=0)
        self.lock.return_value = (self.appointment, encounter)
        self.save.return_value = encounter
        self.projected["encounter"] = {"id": "ENC-1", "modified": "enc-v1", "docstatus": 0}
        for note_id, version in ((None, None), ("N1", "note-v1")):
            with self.subTest(note_id=note_id):
                self.save.reset_mock()
                self.project.reset_mock()
                clinical = {"note": {"id": note_id, "modified": version,
                                     "text": '<div class="ql-editor read-mode"><p>One &amp; two</p></div>'}}
                self.assertIs(linked_encounter.save_linked(
                    self.gateway, {**self.payload, "expected_version": "enc-v1", "clinical": clinical}
                ), self.projected)
                self.save.assert_called_once_with(
                    self.gateway, self.appointment, encounter, self.context, "enc-v1", clinical
                )
                self.project.assert_called_once_with(
                    self.gateway, self.context, "opaque", encounter
                )

    def test_enrolled_prescription_choices_use_authenticated_visit_context(self):
        self.gateway.prescription_choices.return_value = {
            "items": [{"id": "FACIAL-SERUM", "label": "Fictional facial serum"}],
            "complete": True,
        }
        result = linked_encounter.prescription_choices(
            self.gateway, "APT-1", "serum", "FICTIONAL-SKINCARE"
        )
        self.assertEqual(result, self.gateway.prescription_choices.return_value)
        self.auth.assert_called_with(self.gateway, frozenset({"DOC"}))
        self.read.assert_called_once_with(self.gateway, "APT-1", "doctor")
        self.gateway.prescription_choices.assert_called_once_with(
            self.context, "serum", "FICTIONAL-SKINCARE"
        )

    def test_unsupported_payload_never_mutates(self):
        for clinical in (
            {"note": {}},
            {"note": {"id": "N1", "modified": None, "text": "Note"}},
            {"note": {"id": None, "modified": "v1", "text": "Note"}},
            {"note": {"id": None, "modified": None, "text": " "}},
            {"note": {"id": None, "modified": None, "text": "Note", "patient": "OTHER"}},
            {"medications": {}},
            {"symptoms": [1]},
        ):
            with self.subTest(clinical=clinical):
                with self.assertRaises(linked_encounter.LinkedEncounterError):
                    linked_encounter.save_linked(self.gateway, {**self.payload, "clinical": clinical})
        self.save.assert_not_called()
        self.lock.assert_not_called()

    def test_first_save_projects_current_closed_status(self):
        current = {**self.context, "status": "Closed"}
        self.read.side_effect = [(self.context, "opaque"), (current, "opaque")]
        self.assertIs(linked_encounter.save_linked(self.gateway, self.payload), self.projected)
        self.save.assert_called_once()
        self.project.assert_called_once_with(self.gateway, current, "opaque", self.saved)

    def test_changed_binding_reference_or_invalid_status_transition_aborts(self):
        cases = (
            (self.context, {**self.context, "practitioner": "DOC-2"}, "opaque"),
            (self.context, self.context, "other"),
            ({**self.context, "status": "Closed"}, self.context, "opaque"),
            (self.context, {**self.context, "status": "Cancelled"}, "opaque"),
        )
        for initial, current, patient_ref in cases:
            with self.subTest(initial=initial, current=current, patient_ref=patient_ref):
                self.read.side_effect = [(initial, "opaque"), (current, patient_ref)]
                with self.assertRaises(linked_encounter.LinkedEncounterError):
                    linked_encounter.save_linked(self.gateway, self.payload)
        self.assertEqual(self.save.call_count, len(cases))
        self.project.assert_not_called()


class ProductionLinkedIssueEndpointTest(unittest.TestCase):
    def setUp(self):
        self.gateway = Mock()
        self.actor = SimpleNamespace(user="doctor")
        self.appointment = SimpleNamespace(
            name="APT-1", patient="PAT-1", practitioner="DOC-1", company="CO-1",
        )
        self.encounter = SimpleNamespace(
            name="ENC-1", appointment="APT-1", patient="PAT-1", practitioner="DOC-1",
            company="CO-1", modified="enc-v1", docstatus=0, creation="created",
            check_permission=Mock(),
        )
        self.context = {
            "appointment": "APT-1", "patient": "PAT-1",
            "practitioner": "DOC-1", "status": "Checked In",
            "_alternative": False,
        }
        self.payload = {
            "appointment_ref": "APT-1", "encounter_id": "ENC-1",
            "expected_version": "enc-v1",
        }
        self.gateway.setting.return_value = True
        self.submit = self.gateway._submit_linked_encounter_native
        self.submit.side_effect = self.submit_native
        self.patches = [
            patch(
                "clinic_ui.endpoints.linked_encounter.production_read.authorize_if_selected",
                return_value=(None, self.actor, "DOC"),
            ),
            patch(
                "clinic_ui.runtime.production_linked.lock_current_linked",
                return_value=(self.appointment, self.encounter),
            ),
            patch(
                "clinic_ui.runtime.production_linked.read_context",
                return_value=(self.context, "opaque"),
            ),
            patch(
                "clinic_ui.runtime.production_linked._appointment_identity",
                return_value=(self.context, None),
            ),
        ]
        self.auth, self.lock, self.read, self.identity = [
            patcher.start() for patcher in self.patches
        ]
        self.addCleanup(lambda: [patcher.stop() for patcher in reversed(self.patches)])

    def submit_native(self, encounter):
        encounter.docstatus = 1
        encounter.modified = "enc-v2"
        return encounter

    def test_production_issue_gate_denies_before_locks_when_off(self):
        self.gateway.setting.return_value = False
        self.gateway.deny.side_effect = PermissionError()
        with self.assertRaises(PermissionError):
            linked_encounter.complete_linked(self.gateway, self.payload)
        self.lock.assert_not_called()
        self.submit.assert_not_called()

    def test_production_issue_returns_only_native_acknowledgment(self):
        result = linked_encounter.complete_linked(self.gateway, self.payload)
        self.auth.assert_called_once_with(
            self.gateway, frozenset({"DOC"}), strict_selection=True
        )
        self.lock.assert_called_once_with(self.gateway, "APT-1")
        self.assertEqual(self.identity.call_args_list, [
            call(self.gateway, "APT-1", "doctor", need_patient_ref=False),
            call(self.gateway, "APT-1", "doctor", locked_appointment=self.appointment,
                 need_patient_ref=False),
        ])
        self.read.assert_not_called()
        self.gateway.frappe.db.sql.assert_not_called()
        self.gateway.frappe.get_doc.assert_not_called()
        self.gateway._linked_project_doc.assert_not_called()
        self.gateway.frappe.db.commit.assert_not_called()
        self.submit.assert_called_once_with(self.encounter)
        self.assertEqual(result, {"appointment": "APT-1", "encounter": "ENC-1", "docstatus": 1})

    def test_stale_encounter_denies_before_native_writer(self):
        self.encounter.modified = "old-version"
        with self.assertRaises(linked_encounter.LinkedEncounterError):
            linked_encounter.complete_linked(self.gateway, self.payload)
        self.submit.assert_not_called()

    def test_unassigned_appointment_never_submits(self):
        self.identity.side_effect = ValueError()
        with self.assertRaises(linked_encounter.LinkedEncounterError):
            linked_encounter.complete_linked(self.gateway, self.payload)
        self.lock.assert_not_called()
        self.submit.assert_not_called()

    def test_wrong_target_or_replay_never_submits(self):
        for name, status in (("ENC-OTHER", 0), ("ENC-1", 1)):
            with self.subTest(name=name, status=status):
                self.encounter.name, self.encounter.docstatus = name, status
                with self.assertRaises(linked_encounter.LinkedEncounterError):
                    linked_encounter.complete_linked(self.gateway, self.payload)
                self.submit.assert_not_called()

    def test_successful_attempt_cannot_be_replayed(self):
        linked_encounter.complete_linked(self.gateway, self.payload)
        with self.assertRaisesRegex(linked_encounter.LinkedEncounterError, "stale encounter"):
            linked_encounter.complete_linked(self.gateway, self.payload)
        self.submit.assert_called_once_with(self.encounter)

    def test_native_submit_error_is_not_swallowed(self):
        failure = PermissionError("native submit denied")
        self.submit.side_effect = failure
        with self.assertRaises(PermissionError) as raised:
            linked_encounter.complete_linked(self.gateway, self.payload)
        self.assertIs(raised.exception, failure)
        self.gateway.frappe.db.commit.assert_not_called()

    def test_status_reconciles_submitted_identity_without_private_projection(self):
        self.context["status"] = "Closed"
        self.encounter.docstatus = 1
        self.encounter.modified = "enc-v2"
        self.gateway.linked_find.return_value = {"id": "ENC-1", "docstatus": 1, "modified": "enc-v2"}
        self.gateway._linked_doc.return_value = self.encounter
        result = linked_encounter.linked_status(self.gateway, "APT-1", "ENC-1")
        self.assertEqual(result, {
            "appointment": "APT-1", "encounter": "ENC-1", "docstatus": 1,
            "modified": "enc-v2", "can_issue": False,
        })
        self.identity.assert_called_once_with(self.gateway, "APT-1", "doctor", need_patient_ref=False)
        self.read.assert_not_called()
        self.lock.assert_not_called()
        self.gateway.linked_project.assert_not_called()
        self.gateway._linked_project_doc.assert_not_called()
        with self.assertRaises(linked_encounter.LinkedEncounterError):
            linked_encounter.linked_status(self.gateway, "APT-1", "ENC-OTHER")

    def test_status_rejects_unassigned_or_non_enrolled_actor_before_encounter_lookup(self):
        self.identity.side_effect = ValueError()
        with self.assertRaises(linked_encounter.LinkedEncounterError):
            linked_encounter.linked_status(self.gateway, "APT-1", "ENC-1")
        self.auth.return_value = None
        self.gateway.deny.side_effect = PermissionError()
        with self.assertRaises(PermissionError):
            linked_encounter.linked_status(self.gateway, "APT-1", "ENC-1")
        self.gateway.linked_find.assert_not_called()

    def test_open_enrolled_projection_advertises_issue_only_for_ready_native_draft(self):
        self.encounter.appointment = "APT-1"
        self.encounter.patient = "PAT-1"
        self.encounter.practitioner = "DOC-1"
        self.encounter.creation = "created"
        self.encounter.check_permission = Mock()
        self.gateway.linked_find.return_value = {
            "id": "ENC-1", "modified": "enc-v1", "docstatus": 0,
        }
        self.gateway.frappe.get_doc.return_value = self.encounter
        self.gateway.linked_project.return_value = {
            "context": {"patient": "PAT-1"},
            "encounter": {"id": "ENC-1", "modified": "enc-v1", "docstatus": 0},
            "medications": {
                "state": "unavailable", "complete": False,
            },
            "procedures": {
                "state": "unavailable", "complete": False,
            },
        }
        result = linked_encounter.open_for_appointment(self.gateway, "APT-1")
        self.assertTrue(result["can_issue"])
        self.assertEqual(result["context"]["patient"], "opaque")
        self.assertEqual(
            self.encounter.check_permission.call_args_list,
            [call("read"), call("submit")],
        )


class ProductionLinkedEndpointSaveRemainingTests(ProductionLinkedEndpointSaveBase):
    def test_saved_enrolled_projection_advertises_issue_capability_when_ready(self):
        saved = SimpleNamespace(
            name="ENC-1", modified="v2", docstatus=0, creation="created",
            appointment="APT-1", patient="PAT-1", practitioner="DOC-1",
            check_permission=Mock(),
        )
        self.gateway.setting.return_value = True
        self.save.return_value = saved
        self.project.return_value = {
            "context": {"patient": "opaque"},
            "encounter": {"id": "ENC-1", "modified": "v2", "docstatus": 0},
            "medications": {
                "state": "available", "complete": True,
                "items": [{"supported": True, "medication_request": None}],
            },
            "procedures": {
                "state": "available", "complete": True, "items": [],
            },
        }
        result = linked_encounter.save_linked(self.gateway, self.payload)
        self.assertTrue(result["can_issue"])
        saved.check_permission.assert_called_once_with("submit")

    def test_disabled_flag_or_bad_isolation_never_saves(self):
        for flag, profile in [(1, {"isolation": "REPEATABLE-READ", "snapshot": 0}), (True, {"isolation": "READ-COMMITTED", "snapshot": 0}), (True, {"isolation": "REPEATABLE-READ", "snapshot": 1})]:
            with self.subTest(flag=flag, profile=profile):
                self.gateway.setting.return_value = flag
                self.gateway.deny.side_effect = PermissionError()
                self.gateway.frappe.db.sql.return_value = [profile]
                with self.assertRaises((PermissionError, linked_encounter.LinkedEncounterError)):
                    linked_encounter.save_linked(self.gateway, self.payload)
        self.save.assert_not_called()

    def test_witness_revalidation_failure_never_projects_or_replays(self):
        self.read.side_effect = [(self.context, "opaque"), linked_encounter.LinkedEncounterError("linked visit unavailable")]
        with self.assertRaises(linked_encounter.LinkedEncounterError):
            linked_encounter.save_linked(self.gateway, self.payload)
        self.save.assert_called_once()
        self.project.assert_not_called()

    def test_unknown_save_result_is_not_replayed(self):
        self.save.side_effect = RuntimeError("unknown result")
        with self.assertRaisesRegex(RuntimeError, "unknown result"):
            linked_encounter.save_linked(self.gateway, self.payload)
        self.save.assert_called_once()
        self.project.assert_not_called()
