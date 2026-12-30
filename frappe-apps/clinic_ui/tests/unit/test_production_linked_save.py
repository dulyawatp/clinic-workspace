import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, call

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.frappe_gateway import Gateway, LinkedFieldAccessError
from clinic_ui.runtime.production_linked_save import save_locked_draft


class Doc(SimpleNamespace):
    def as_dict(self):
        return {key: deepcopy(value) for key, value in vars(self).items()
                if key != "permissions"}

    def check_permission(self, permission):
        self.permissions.append(permission)

    def set(self, field, value):
        setattr(self, field, value)

    def append(self, field, value):
        getattr(self, field).append(value)

    def insert(self):
        self.name, self.modified = "ENC-1", "v1"
        self.operation = "insert"

    def save(self):
        self.modified = "v2"
        self.operation = "save"


class LinkedSaveTests(unittest.TestCase):
    def setUp(self):
        values = dict(name="APT-1", modified="a1", creation="created", docstatus=0, patient="PAT-1",
                      practitioner="DOC-1", status="Checked In",
                      procedure_template=None, therapy_type=None, template_dt=None,
                      department="D", patient_sex="Female", invoiced=0,
                      company="C", appointment_type="T", insurance_policy=None,
                      insurance_coverage=None)
        self.appointment = Doc(**values, permissions=[])
        self.snapshot = Doc(**values, permissions=[])
        self.context = dict(appointment="APT-1", patient="PAT-1",
                            practitioner="DOC-1", status="Checked In",
                            _alternative=False)
        self.mapped = Doc(name=None, modified=None, docstatus=0,
                          appointment="APT-1", patient="PAT-1", practitioner="DOC-1",
                          medical_department="D", patient_sex="Female", invoiced=0,
                          company="C", appointment_type="T", insurance_policy=None,
                          insurance_coverage=None, permissions=[])
        self.gateway = SimpleNamespace(
            frappe=SimpleNamespace(get_doc=lambda *args: self.snapshot),
            _linked_map=lambda context: self.mapped,
            _linked_fields=lambda *args: object(),
            _persist_linked_draft=lambda doc, is_new: Gateway._persist_linked_draft(
                self.gateway, doc, is_new),
        )

    def test_insert_uses_native_mapping(self):
        result = save_locked_draft(self.gateway, self.appointment, None,
                                   self.context, None, {"symptoms": ["Pain"]})
        self.assertIs(result, self.mapped)
        self.assertEqual((result.name, result.modified, result.docstatus),
                         ("ENC-1", "v1", 0))
        self.assertEqual(self.mapped.symptoms, [{"complaint": "Pain"}])
        self.assertEqual(self.mapped.operation, "insert")
        self.assertEqual(self.mapped.submit_orders_on_save, 0)

    def test_rejects_stale_snapshot_and_unsafe_payload(self):
        self.snapshot.modified = "stale"
        with self.assertRaises(LinkedEncounterError):
            save_locked_draft(self.gateway, self.appointment, None,
                              self.context, None, {"symptoms": []})
        with self.assertRaises(LinkedEncounterError):
            save_locked_draft(self.gateway, self.appointment, None,
                              self.context, None, {"note": {}})

    def test_existing_draft_uses_locked_doc_and_checks_version(self):
        doc = self.mapped
        doc.name, doc.modified, doc.creation = "ENC-1", "v1", "created"
        rows = [{"procedure": "PEEL", "no_of_sessions": 2, "service_request": "SR-1"}]
        doc.procedure_prescription = deepcopy(rows)
        self.appointment.status = self.context["status"] = "Closed"
        with self.assertRaises(LinkedEncounterError):
            save_locked_draft(self.gateway, self.appointment, doc, self.context,
                              "old", {"diagnoses": ["D"]})
        result = save_locked_draft(self.gateway, self.appointment, doc, self.context,
                                   "v1", {"diagnoses": ["D"]})
        self.assertIs(result, doc)
        self.assertEqual((result.name, result.modified, result.docstatus),
                         ("ENC-1", "v2", 0))
        self.assertEqual(doc.diagnosis, [{"diagnosis": "D"}])
        self.assertEqual(doc.procedure_prescription, rows)
        self.assertEqual(doc.permissions, ["read", "write"])
        self.assertEqual(doc.operation, "save")

    def test_enrolled_draft_applies_medications_under_locked_mapping(self):
        additions = [
            {"medication": "FICTIONAL-SKINCARE", "drug_code": "FACIAL-SERUM",
             "dosage": "FICTIONAL-DOSE", "period": "FICTIONAL-PERIOD",
             "dosage_form": "FICTIONAL-FORM"},
            {"medication": "FICTIONAL-SKINCARE", "drug_code": "FACIAL-MASK",
             "dosage": "FICTIONAL-DOSE", "period": "FICTIONAL-PERIOD",
             "dosage_form": "FICTIONAL-FORM"},
        ]
        self.mapped.drug_prescription = []
        applied = []
        self.gateway._apply_linked_medications = (
            lambda doc, operations, is_new: applied.append((doc, operations, is_new))
        )
        result = save_locked_draft(
            self.gateway, self.appointment, None, self.context, None,
            {"medications": {"add": additions, "edit": []}},
        )
        self.assertIs(result, self.mapped)
        self.assertEqual(applied, [(self.mapped, {"add": additions, "edit": []}, True)])
        self.assertEqual(self.mapped.operation, "insert")

    def test_enrolled_draft_saves_lab_template_ids_to_native_child_writer(self):
        self.mapped.lab_test_prescription = []
        applied = []
        self.gateway._apply_linked_labs = (
            lambda doc, values: applied.append((doc, values))
        )
        lab_tests = ["CBC-1", "CHEM-2"]

        result = save_locked_draft(
            self.gateway, self.appointment, None, self.context, None,
            {"lab_tests": lab_tests},
        )

        self.assertIs(result, self.mapped)
        self.assertEqual(applied, [(self.mapped, lab_tests)])
        self.assertEqual(self.mapped.operation, "insert")

    def test_procedure_draft_appends_one_session_without_dispatching_orders(self):
        self.mapped.procedure_prescription = []
        self.mapped.lab_test_prescription = [{"lab_test_code": "LAB-1"}]
        template = SimpleNamespace(
            name="PEEL", disabled=0, is_billable=1, consume_stock=0,
            item="SERVICE", check_permission=Mock(),
        )
        item = SimpleNamespace(
            name="SERVICE", disabled=0, is_sales_item=1, is_stock_item=0,
            check_permission=Mock(),
        )
        gateway = Gateway(frappe_module=SimpleNamespace(
            get_doc=Mock(side_effect=lambda doctype, name: {
                ("Patient Appointment", "APT-1"): self.snapshot,
                ("Clinical Procedure Template", "PEEL"): template,
                ("Item", "SERVICE"): item,
            }[doctype, name]),
            PermissionError=PermissionError,
            DoesNotExistError=KeyError,
        ))
        gateway._linked_map = self.gateway._linked_map
        gateway._linked_fields = Mock()
        gateway._linked_procedure_schema = Mock()
        result = save_locked_draft(
            gateway, self.appointment, None, self.context, None, {"procedures": ["PEEL"]},
        )
        self.assertEqual(result.procedure_prescription, [{"procedure": "PEEL", "no_of_sessions": 1}])
        self.assertEqual(result.lab_test_prescription, [{"lab_test_code": "LAB-1"}])
        self.assertEqual((result.docstatus, result.submit_orders_on_save, result.operation), (0, 0, "insert"))
        self.assertEqual(gateway.frappe.get_doc.call_args_list, [
            call("Patient Appointment", "APT-1"), call("Clinical Procedure Template", "PEEL"),
            call("Item", "SERVICE"),
        ])

    def test_mapped_binding_mismatch_and_field_permission_fail_closed(self):
        self.mapped.company = "wrong"
        with self.assertRaises(LinkedEncounterError):
            save_locked_draft(self.gateway, self.appointment, None, self.context,
                              None, {"symptoms": []})
        self.mapped.company = "C"
        def denied(*args):
            raise PermissionError("denied")
        self.gateway._linked_fields = denied
        with self.assertRaises(PermissionError):
            save_locked_draft(self.gateway, self.appointment, None, self.context,
                              None, {"symptoms": []})
        self.assertFalse(hasattr(self.mapped, "operation"))

    def test_rejects_implicit_field_or_child_snapshot_difference_before_mapping(self):
        for field, locked, stale in (
            ("unlisted_field", "current", "old"),
            ("children", [{"value": "current"}], [{"value": "old"}]),
        ):
            with self.subTest(field=field):
                setattr(self.appointment, field, locked)
                setattr(self.snapshot, field, stale)
                calls = []
                self.gateway._linked_map = lambda context: calls.append(context)
                with self.assertRaises(LinkedEncounterError):
                    save_locked_draft(self.gateway, self.appointment, None,
                                      self.context, None, {"symptoms": []})
                self.assertEqual(calls, [])
                self.assertFalse(hasattr(self.mapped, "operation"))
                delattr(self.appointment, field)
                delattr(self.snapshot, field)

    def test_rejects_unavailable_full_preimage(self):
        self.snapshot.as_dict = lambda: None
        with self.assertRaises(LinkedEncounterError):
            save_locked_draft(self.gateway, self.appointment, None,
                              self.context, None, {"symptoms": []})


class LinkedNoteSaveTests(unittest.TestCase):
    fields = ("patient", "practitioner", "reference_doc", "reference_name", "note")
    text = '<div class="ql-editor read-mode"><p><strong>First &amp; second</strong></p></div>'

    def setUp(self):
        draft = LinkedSaveTests()
        draft.setUp()
        self.appointment, self.context, self.encounter = (
            draft.appointment, draft.context, draft.mapped
        )
        self.note = SimpleNamespace(
            name="N1", modified="n1", patient="PAT-1", practitioner="DOC-1",
            reference_doc="Patient Encounter", reference_name="ENC-1", note="Original", clinical_note_type=None,
            check_permission=Mock(), insert=Mock(), save=Mock(),
        )
        self.note.insert.side_effect = self.note.save.side_effect = (
            lambda: setattr(self.note, "modified", "n2")
        )
        self.frappe = SimpleNamespace(
            get_doc=Mock(side_effect=lambda doctype, name, **kwargs:
                         self.note if doctype == "Clinical Note" else draft.snapshot),
            new_doc=Mock(return_value=self.note),
        )
        self.gateway = Gateway(self.frappe)
        self.gateway._linked_map = draft.gateway._linked_map
        self.gateway._linked_fields = Mock()

    def save(self, note_id="N1", version="n1", *, new_encounter=False,
             clinical_fields=None, encounter_version="v1"):
        if not new_encounter:
            self.encounter.name, self.encounter.modified, self.encounter.creation = "ENC-1", "v1", "created"
        return save_locked_draft(
            self.gateway, self.appointment,
            None if new_encounter else self.encounter, self.context,
            None if new_encounter else encounter_version,
            {**(clinical_fields or {}),
             "note": {"id": note_id, "modified": version, "text": self.text}},
        )

    def test_creates_note_with_mapped_native_links_and_preserves_formatted_text(self):
        self.note.patient, self.note.practitioner = "OTHER-PAT", "OTHER-DOC"
        self.note.reference_doc, self.note.reference_name = "Other DocType", "OTHER-ENC"
        self.save(None, None, new_encounter=True, clinical_fields={"symptoms": ["Pain"]})
        self.assertEqual((self.note.patient, self.note.practitioner,
                          self.note.reference_doc, self.note.reference_name, self.note.note),
                         ("PAT-1", "DOC-1", "Patient Encounter", "ENC-1", self.text))
        self.note.insert.assert_called_once_with()
        self.assertEqual(self.note.check_permission.call_args_list, [call("create"), call("read")])
        self.assertIn(call("Clinical Note", self.fields, "write"), self.gateway._linked_fields.call_args_list)
        self.assertIn(call("Clinical Note", self.fields, "read"), self.gateway._linked_fields.call_args_list)
        self.assertEqual(self.encounter.operation, "insert")

    def test_note_only_create_writes_no_encounter_fields_or_version(self):
        self.encounter.submit_orders_on_save = 1
        self.note.reference_name = "OTHER-ENC"
        result = self.save(None, None)
        self.assertIs(result, self.encounter)
        self.assertEqual(result.modified, "v1")
        self.assertEqual(result.submit_orders_on_save, 1)
        self.assertFalse(hasattr(result, "operation"))
        self.assertNotIn(call("Patient Encounter", ("submit_orders_on_save",), "write"),
                         self.gateway._linked_fields.call_args_list)
        self.assertEqual(self.note.reference_name, "ENC-1")
        self.note.insert.assert_called_once_with()

    def test_updates_only_text_on_exact_locked_note(self):
        result = self.save()
        self.assertIs(result, self.encounter)
        self.assertEqual(result.modified, "v1")
        self.assertFalse(hasattr(result, "operation"))
        self.frappe.get_doc.assert_called_once_with("Clinical Note", "N1", for_update=True)
        self.assertEqual((self.note.patient, self.note.practitioner,
                          self.note.reference_doc, self.note.reference_name, self.note.note),
                         ("PAT-1", "DOC-1", "Patient Encounter", "ENC-1", self.text))
        self.note.save.assert_called_once_with()
        self.assertEqual(self.note.check_permission.call_args_list, [call("read"), call("write")])
        self.assertIn(call("Clinical Note", ("note",), "write"), self.gateway._linked_fields.call_args_list)
        self.frappe.new_doc.assert_not_called()

    def test_locked_certificate_edit_is_rejected_without_mutating_note(self):
        self.note.clinical_note_type = "Medical Certificate"
        with self.assertRaises(LinkedEncounterError):
            self.save()
        self.frappe.get_doc.assert_called_once_with("Clinical Note", "N1", for_update=True)
        self.note.save.assert_not_called()
        self.assertEqual(self.note.note, "Original")

    def test_locked_create_rejects_certificate_default_before_insert(self):
        self.note.clinical_note_type = "Medical Certificate"
        with self.assertRaises(LinkedEncounterError):
            self.save(None, None)
        self.note.insert.assert_not_called()

    def test_locked_create_rejects_certificate_from_insert_hook(self):
        self.note.insert.side_effect = lambda: setattr(self.note, "clinical_note_type", "Medical Certificate")
        with self.assertRaises(LinkedEncounterError):
            self.save(None, None)
        self.note.insert.assert_called_once_with()

    def test_mixed_save_persists_encounter_and_note(self):
        result = self.save(clinical_fields={"symptoms": ["Pain"]})
        self.assertEqual(result.modified, "v2")
        self.assertEqual(result.symptoms, [{"complaint": "Pain"}])
        self.assertEqual(result.operation, "save")
        self.note.save.assert_called_once_with()

    def test_stale_or_mismatched_note_never_updates(self):
        for field, changed in (("modified", "stale"), ("name", "OTHER-NOTE"),
                               ("patient", "OTHER-PAT"), ("practitioner", "OTHER-DOC"),
                               ("reference_doc", "Other DocType"), ("reference_name", "OTHER-ENC")):
            with self.subTest(field=field):
                current = getattr(self.note, field)
                setattr(self.note, field, changed)
                with self.assertRaisesRegex(LinkedEncounterError, "stale note|note identity mismatch"):
                    self.save()
                setattr(self.note, field, current)
        self.note.save.assert_not_called()
        self.assertEqual(self.note.note, "Original")

    def test_edit_of_note_without_existing_encounter_is_rejected_before_insert(self):
        with self.assertRaisesRegex(LinkedEncounterError, "stale note"):
            self.save(new_encounter=True)
        self.assertFalse(hasattr(self.encounter, "operation"))
        self.frappe.new_doc.assert_not_called()

    def test_note_only_create_without_existing_encounter_is_rejected(self):
        with self.assertRaisesRegex(LinkedEncounterError, "stale encounter"):
            self.save(None, None, new_encounter=True)
        self.assertFalse(hasattr(self.encounter, "operation"))
        self.frappe.new_doc.assert_not_called()

    def test_stale_or_missing_encounter_version_blocks_note_only_writes(self):
        for encounter_version in (None, "stale"):
            for operation in ((None, None), ("N1", "n1")):
                with self.subTest(encounter_version=encounter_version, operation=operation):
                    with self.assertRaisesRegex(LinkedEncounterError, "stale encounter"):
                        self.save(*operation, encounter_version=encounter_version)
        self.assertFalse(hasattr(self.encounter, "operation"))
        self.frappe.new_doc.assert_not_called()
        self.frappe.get_doc.assert_not_called()

    def test_native_permission_denial_blocks_explicit_note_write(self):
        for action, permission in (("create", "create"), ("edit", "read"), ("edit", "write")):
            with self.subTest(action=action, permission=permission):
                def check(operation):
                    if operation == permission:
                        raise PermissionError("native denial")
                self.note.check_permission.side_effect = check
                with self.assertRaisesRegex(PermissionError, "native denial"):
                    if action == "create":
                        self.save(None, None)
                    else:
                        self.save()
        self.note.insert.assert_not_called()
        self.note.save.assert_not_called()

    def test_create_propagates_read_denial_from_persisted_note(self):
        def check(operation):
            if operation == "read":
                raise PermissionError("native denial")
        self.note.check_permission.side_effect = check
        with self.assertRaisesRegex(PermissionError, "native denial"):
            self.save(None, None)
        self.note.insert.assert_called_once_with()

    def test_note_field_denial_blocks_explicit_note_write(self):
        for note_id, version in ((None, None), ("N1", "n1")):
            for denied in ("read", "write"):
                with self.subTest(note_id=note_id, denied=denied):
                    def fields(doctype, names, ptype="read"):
                        if doctype == "Clinical Note" and ptype == denied:
                            raise LinkedFieldAccessError("field access denied")
                    self.gateway._linked_fields.side_effect = fields
                    with self.assertRaisesRegex(LinkedFieldAccessError, "field access denied"):
                        self.save(note_id, version)
        self.note.insert.assert_not_called()
        self.note.save.assert_not_called()
