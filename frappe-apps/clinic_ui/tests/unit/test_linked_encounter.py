import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.endpoints import linked_encounter
from clinic_ui.endpoints import production_read
from clinic_ui.runtime.frappe_gateway import (
    Gateway as NativeGateway, LinkedFieldAccessError, LinkedNoteMismatch,
)


class Gateway:
    def __init__(self):
        self.encounter = None
        self.note = None
        self.calls = []
        self.fixture = set()

    def setting(self, key):
        return None

    def linked_resolve(self, ref):
        if ref in self.fixture:
            raise ValueError("fixture")
        return ref

    def linked_context(self, ref):
        return {"appointment": ref, "patient": "P1", "practitioner": "DR1", "status": "Closed" if self.encounter else "Open"}

    def linked_find(self, context):
        return self.encounter

    def linked_project(self, context, encounter, note_offset=0):
        return {"context": context, "encounter": encounter,
                "notes": {"state": "available", "items": [] if self.note is None else [self.note], "next_offset": None}}

    def linked_save(self, context, encounter, clinical):
        self.calls.append(("save", clinical))
        self.encounter = {"id": "E1", "modified": "v1", "docstatus": 0}
        if clinical.get("note"):
            self.note = {"id": "N1", "modified": "n1", "note": clinical["note"]["text"]}
        return self.encounter

    def linked_complete(self, context, encounter):
        self.calls.append(("submit", encounter["id"]))
        encounter = dict(encounter, modified="v2", docstatus=1)
        self.encounter = encounter
        return encounter


class LinkedEncounterTests(unittest.TestCase):
    def setUp(self):
        self.gateway = Gateway()

    def test_open_does_not_write_and_first_save_reopens(self):
        result = linked_encounter.open_for_appointment(self.gateway, "A1")
        self.assertIsNone(result["encounter"])
        self.assertEqual(self.gateway.calls, [])
        saved = linked_encounter.save_linked(self.gateway, {"appointment_ref": "A1", "expected_version": None, "clinical": {"note": {"text": "hello", "id": None, "modified": None}}})
        self.assertEqual(saved["encounter"]["id"], "E1")
        self.assertEqual(linked_encounter.open_for_appointment(self.gateway, "A1")["notes"]["items"][0]["id"], "N1")

    def test_fixture_alias_collision_rejected(self):
        self.gateway.fixture.add("A1")
        with self.assertRaises(ValueError):
            linked_encounter.open_for_appointment(self.gateway, "A1")
        self.assertEqual(self.gateway.calls, [])

    def test_rejects_extra_fields_and_stale_submit(self):
        with self.assertRaises(ValueError):
            linked_encounter.save_linked(self.gateway, {"appointment_ref": "A1", "expected_version": None, "clinical": {"patient": "other"}})
        self.gateway.encounter = {"id": "E1", "modified": "v1", "docstatus": 0}
        with self.assertRaises(ValueError):
            linked_encounter.complete_linked(self.gateway, {"appointment_ref": "A1", "encounter_id": "E1", "expected_version": "old"})
        self.assertEqual(self.gateway.calls, [])

    def test_submit_existing_draft_once(self):
        self.gateway.encounter = {"id": "E1", "modified": "v1", "docstatus": 0}
        payload = {"appointment_ref": "A1", "encounter_id": "E1", "expected_version": "v1"}
        result = linked_encounter.complete_linked(self.gateway, payload)
        self.assertEqual(result["encounter"]["docstatus"], 1)
        with self.assertRaises(ValueError):
            linked_encounter.complete_linked(self.gateway, payload)
        self.assertEqual(len(self.gateway.calls), 1)

    def test_native_resolution_never_reinterprets_fixture_collision(self):
        gateway = NativeGateway(SimpleNamespace())
        gateway.setting = lambda key: [{"workspace_appointment_id": "A1", "native_appointment_id": "A2"}]
        with self.assertRaises(ValueError):
            gateway.linked_resolve("A1")
        self.assertEqual(gateway.linked_resolve("A3"), "A3")

    def test_sealed_alias_is_cross_actor_identity_only_and_ambiguous_refuses(self):
        from clinic_ui.core import appointment_write, config
        alias = appointment_write.build_alias(b"x" * 32, "site", "reception", "appt-op-key-0002-0123456789")
        gateway = NativeGateway(SimpleNamespace(local=SimpleNamespace(site="site")))
        gateway.setting = lambda key: "x" * 32 if key == config.EPOCH_SECRET_KEY else []
        with patch("clinic_ui.endpoints.appointments.discover_booked") as discover:
            discover.return_value = [SimpleNamespace(workspace_appointment_id=alias, native_appointment_id="A1", creator="reception")]
            self.assertEqual(gateway.linked_resolve(alias), "A1")
            discover.return_value *= 2
            with self.assertRaises(ValueError):
                gateway.linked_resolve(alias)
        with self.assertRaises(ValueError):
            gateway.linked_resolve("wsa1_broken")

    def test_permission_failure_propagates_without_writes(self):
        gateway = Gateway()
        gateway.linked_context = Mock(side_effect=PermissionError("denied"))
        with self.assertRaises(PermissionError):
            linked_encounter.save_linked(gateway, {"appointment_ref": "A1", "expected_version": None, "clinical": {}})
        self.assertEqual(gateway.calls, [])

    def test_note_identity_and_version_are_mandatory_together(self):
        for note in ({"id": "N1", "modified": None, "text": "x"},
                     {"id": None, "modified": "v1", "text": "x"},
                     {"id": None, "modified": None, "text": ""}):
            with self.subTest(note=note), self.assertRaises(ValueError):
                linked_encounter.save_linked(self.gateway, {"appointment_ref": "A1", "expected_version": None, "clinical": {"note": note}})
        self.assertEqual(self.gateway.calls, [])

    def test_malformed_nested_values_rejected(self):
        for clinical in (None, [], {"symptoms": "pain"}, {"diagnoses": [None]},
                         {"note": {"id": "N1", "modified": "  ", "text": "x"}},
                         {"note": {"id": None, "modified": None, "text": "x", "extra": 1}}):
            with self.subTest(clinical=clinical), self.assertRaises(ValueError):
                linked_encounter.save_linked(self.gateway, {"appointment_ref": "A1", "expected_version": None, "clinical": clinical})

    def test_prescription_choices_are_bounded_and_use_linked_authority(self):
        self.gateway.prescription_choices = Mock(return_value={
            "items": [{"id": "FACIAL-SERUM", "label": "Fictional serum"}], "complete": True,
        })
        result = linked_encounter.prescription_choices(
            self.gateway, "A1", "serum", "FICTIONAL-SKINCARE"
        )
        self.assertEqual(result, {
            "items": [{"id": "FACIAL-SERUM", "label": "Fictional serum"}],
            "complete": True,
        })
        self.gateway.prescription_choices.assert_called_once_with(
            {"appointment": "A1", "patient": "P1", "practitioner": "DR1", "status": "Open"},
            "serum", "FICTIONAL-SKINCARE",
        )

    def test_procedure_choices_are_bounded_and_appointment_scoped(self):
        self.gateway.procedure_choices = Mock(return_value={
            "items": [{"id": "FACIAL-PEEL", "label": "Fictional facial peel"}],
            "complete": True,
        })
        result = linked_encounter.procedure_choices(self.gateway, "A1", "peel")
        self.assertEqual(result["items"][0]["id"], "FACIAL-PEEL")
        self.gateway.procedure_choices.assert_called_once_with(
            {"appointment": "A1", "patient": "P1", "practitioner": "DR1", "status": "Open"},
            "peel",
        )
    def test_lab_draft_write_remains_unavailable_in_unenrolled_lane(self):
        self.gateway.save_enabled = True
        with self.assertRaises(ValueError):
            linked_encounter.save_linked(self.gateway, {
                "appointment_ref": "A1", "expected_version": None,
                "clinical": {"lab_tests": ["LAB-TEMPLATE-1"]},
            })
        self.assertEqual(self.gateway.calls, [])

    def test_lab_choices_remain_unavailable_in_unenrolled_lane(self):
        self.gateway.deny = Mock(side_effect=ValueError("denied"))
        with patch.object(production_read, "authorize_if_selected", return_value=None) as authorize, \
                self.assertRaises(ValueError):
            linked_encounter.lab_choices(self.gateway, "A1", "blood")
        authorize.assert_called_once_with(
            self.gateway, frozenset({"DOC"}), strict_selection=True
        )
        self.gateway.deny.assert_called_once_with()
        self.assertFalse(hasattr(self.gateway, "lab_choices"))

    def test_enrolled_linked_save_passes_lab_template_ids_to_locked_writer(self):
        appointment = SimpleNamespace(name="A1", status="Checked In")
        encounter = SimpleNamespace(
            name="E1", modified="v1", creation="created", docstatus=0,
        )
        saved = SimpleNamespace(name="E1", modified="v2", docstatus=0)
        context = {
            "appointment": "A1", "patient": "P1", "practitioner": "DR1",
            "status": "Checked In", "_alternative": False,
        }
        gateway = SimpleNamespace(
            setting=lambda key: key == "clinic_ui_production_linked_draft_enabled",
            frappe=SimpleNamespace(
                db=SimpleNamespace(sql=Mock(return_value=[{
                    "isolation": "REPEATABLE-READ", "snapshot": 0,
                }])),
                get_doc=Mock(return_value=appointment),
            ),
        )
        lab_tests = ["LAB-TEMPLATE-1"]
        payload = {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"lab_tests": lab_tests},
        }
        with (
            patch.object(production_read, "authorize_if_selected", return_value=(None, SimpleNamespace(user="doctor@example.test"))) as authorize,
            patch("clinic_ui.runtime.production_linked.lock_current_linked", return_value=(appointment, encounter)),
            patch("clinic_ui.runtime.production_linked.read_context", return_value=(context, "P1")),
            patch("clinic_ui.runtime.production_linked_save.save_locked_draft", return_value=saved) as save,
            patch("clinic_ui.runtime.production_linked.project_saved_draft", return_value={"context": {"patient": "P1"}}),
            patch.object(linked_encounter, "_set_issue_capability"),
        ):
            linked_encounter.save_linked(gateway, payload)

        authorize.assert_called_once_with(
            gateway, frozenset({"DOC"}), strict_selection=True
        )
        self.assertEqual(save.call_args.args[-1], {"lab_tests": lab_tests})

    def test_procedure_payload_accepts_multiple_ids_and_rejects_invalid_rows(self):
        self.gateway.save_enabled = True
        procedures = ["FACIAL-PEEL", "LED-THERAPY"]
        result = linked_encounter.save_linked(self.gateway, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"procedures": procedures},
        })
        self.assertEqual(self.gateway.calls[0][1]["procedures"], procedures)
        for invalid in ("FACIAL-PEEL", ["", "LED-THERAPY"], ["x"] * 101):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                linked_encounter.save_linked(self.gateway, {
                    "appointment_ref": "A1", "expected_version": None,
                    "clinical": {"procedures": invalid},
                })

    def test_new_medication_rows_require_both_native_references(self):
        for add in (
            {"drug_code": "FACIAL-SERUM", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"},
            {"medication": "FICTIONAL-SKINCARE", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"},
        ):
            with self.subTest(add=add), self.assertRaises(ValueError):
                linked_encounter.save_linked(self.gateway, {
                    "appointment_ref": "A1", "expected_version": None,
                    "clinical": {"medications": {"add": [add], "edit": []}},
                })
        self.assertEqual(self.gateway.calls, [])

    def test_missing_ambiguous_and_failure_never_report_success(self):
        for error in (ValueError("missing"), ValueError("ambiguous"), RuntimeError("native failure")):
            gateway = Gateway()
            gateway.linked_find = Mock(side_effect=error)
            with self.subTest(error=error), self.assertRaises(type(error)):
                linked_encounter.save_linked(gateway, {"appointment_ref": "A1", "expected_version": None, "clinical": {}})
            self.assertEqual(gateway.calls, [])

    def test_submit_failure_propagates(self):
        gateway = Gateway()
        gateway.encounter = {"id": "E1", "modified": "v1", "docstatus": 0}
        gateway.linked_complete = Mock(side_effect=RuntimeError("submit failed"))
        with self.assertRaisesRegex(RuntimeError, "submit failed"):
            linked_encounter.complete_linked(gateway, {"appointment_ref": "A1", "encounter_id": "E1", "expected_version": "v1"})


class NativeAdapterTests(unittest.TestCase):
    def test_procedure_picker_returns_only_eligible_readable_pairs(self):
        template = SimpleNamespace(
            name="FICTIONAL-PEEL", template="Fictional facial peel", disabled=0,
            is_billable=1, consume_stock=0, item="ITEM-1", check_permission=Mock(),
        )
        item = SimpleNamespace(
            name="ITEM-1", disabled=0, is_stock_item=0, is_sales_item=1,
            check_permission=Mock(),
        )
        hidden = SimpleNamespace(
            **dict(vars(template), name="HIDDEN", template="Hidden label",
                   check_permission=Mock(side_effect=PermissionError("Hidden label"))),
        )
        frappe = SimpleNamespace(
            get_list=Mock(return_value=[{
                "name": "FICTIONAL-PEEL", "template": "Fictional facial peel",
            }, {"name": "HIDDEN", "template": "Hidden label"}]),
            get_doc=Mock(side_effect=lambda doctype, name: {
                ("Clinical Procedure Template", template.name): template,
                ("Clinical Procedure Template", hidden.name): hidden,
                ("Item", item.name): item,
            }[doctype, name]),
            PermissionError=PermissionError,
            DoesNotExistError=KeyError,
        )
        gateway = NativeGateway(frappe)
        checked = []
        template_fields = {
            "template": SimpleNamespace(fieldtype="Data"),
            "disabled": SimpleNamespace(fieldtype="Check"),
        }
        template_meta = SimpleNamespace(get_field=lambda name: template_fields.get(name))
        gateway._linked_fields = Mock(side_effect=lambda doctype, fields, *args, **kwargs:
                                      (checked.append((doctype, fields)), template_meta)[1])
        result = gateway.procedure_choices({"appointment": "A1"}, "peel")
        self.assertEqual(result["items"], [{
            "id": "FICTIONAL-PEEL", "label": "Fictional facial peel",
        }])
        self.assertIn((
            "Clinical Procedure Template", ("template", "disabled", "is_billable", "consume_stock"),
        ), checked)
        self.assertEqual(frappe.get_list.call_args.kwargs["fields"], ["name", "template"])
        self.assertIn("template", str(frappe.get_list.call_args.kwargs["or_filters"]))
        self.assertNotIn("procedure_name", str(frappe.get_list.call_args))
        template.check_permission.assert_called_once_with("read")
        item.check_permission.assert_called_once_with("read")

    def test_procedure_eligibility_returns_exact_docs_and_suppresses_hidden_data(self):
        template = SimpleNamespace(
            name="PROC", template="Procedure", disabled=0, is_billable=1,
            consume_stock=0, item="ITEM", check_permission=Mock(),
        )
        item = SimpleNamespace(
            name="ITEM", disabled=0, is_stock_item=0, is_sales_item=1,
            check_permission=Mock(),
        )
        frappe = SimpleNamespace(
            get_doc=Mock(side_effect=lambda doctype, name: {
                ("Clinical Procedure Template", "PROC"): template, ("Item", "ITEM"): item,
            }[doctype, name]),
            PermissionError=PermissionError, DoesNotExistError=KeyError,
            local=SimpleNamespace(message_log=[], response={}, flags=SimpleNamespace()),
        )
        gateway = NativeGateway(frappe)
        gateway._linked_fields = Mock()
        self.assertEqual(gateway.validate_procedure_template("PROC"), (template, item))
        for doc, field, value in (
            (template, "disabled", 1), (template, "is_billable", 0),
            (template, "consume_stock", 1), (template, "item", ""),
            (item, "disabled", 1), (item, "is_stock_item", 1),
            (item, "is_sales_item", 0), (item, "name", "WRONG-ITEM"),
        ):
            with self.subTest(field=field):
                original = getattr(doc, field)
                setattr(doc, field, value)
                with self.assertRaises(linked_encounter.LinkedEncounterError):
                    gateway.validate_procedure_template("PROC")
                setattr(doc, field, original)
        item.check_permission.side_effect = PermissionError("private item identity")
        frappe.local.message_log = ["private item identity"]
        with self.assertRaisesRegex(
            linked_encounter.LinkedEncounterError, "^procedure template unavailable$",
        ):
            gateway.validate_procedure_template("PROC")
        self.assertEqual(frappe.local.message_log, [])

    def test_procedure_schema_checks_writable_fields_separately_from_readonly_link(self):
        gateway = NativeGateway(ModelFrappe())
        calls = []
        original = gateway._linked_fields
        gateway._linked_fields = lambda *args, **kwargs: (
            calls.append((args, kwargs)), original(*args, **kwargs)
        )[1]
        child = gateway._linked_procedure_schema("write")
        self.assertEqual(child.get_field("procedure").options, "Clinical Procedure Template")
        self.assertEqual(calls[1][0][1:3], (("procedure", "no_of_sessions"), "write"))
        self.assertEqual(calls[2][0][1:3], (("service_request",), "read"))

    def test_procedure_schema_drift_fails_closed(self):
        frappe = ModelFrappe()
        original_get_meta = frappe.get_meta

        def drifted_meta(doctype):
            meta = original_get_meta(doctype)
            if doctype == "Procedure Prescription":
                original_get_field = meta.get_field
                meta.get_field = lambda name: (
                    SimpleNamespace(permlevel=0, fieldtype="Link",
                                    options="Clinical Procedure Template")
                    if name == "service_request" else original_get_field(name)
                )
            return meta

        frappe.get_meta = drifted_meta
        gateway = NativeGateway(frappe)
        with self.assertRaises(LinkedFieldAccessError):
            gateway._linked_procedure_schema("write")

    def test_procedure_projection_exposes_issued_boolean_not_service_request_name(self):
        row = {"name": "PROC-ROW-1", "procedure": "FICTIONAL-PEEL",
               "service_request": "SERVICE-REQUEST-PRIVATE"}
        template = SimpleNamespace(check_permission=Mock())
        gateway = NativeGateway(SimpleNamespace(
            get_doc=Mock(return_value=template),
            PermissionError=PermissionError,
            DoesNotExistError=KeyError,
        ))
        gateway._linked_procedure_schema = Mock()
        result = gateway._linked_procedures(SimpleNamespace(procedure_prescription=[row]))
        self.assertEqual(result, {
            "state": "available", "complete": True,
            "items": [{"id": "PROC-ROW-1", "procedure": "FICTIONAL-PEEL", "issued": True}],
        })

    def test_procedure_projection_fails_closed_for_missing_or_duplicate_child_ids(self):
        template = SimpleNamespace(check_permission=Mock())
        gateway = NativeGateway(SimpleNamespace(
            get_doc=Mock(return_value=template),
            PermissionError=PermissionError,
            DoesNotExistError=KeyError,
        ))
        gateway._linked_procedure_schema = Mock()
        for rows in (
            [{"name": "", "procedure": "FICTIONAL-PEEL", "service_request": None}],
            [{"name": "P" * 257, "procedure": "FICTIONAL-PEEL", "service_request": None}],
            [
                {"name": "PROC-ROW-1", "procedure": "FICTIONAL-PEEL", "service_request": None},
                {"name": "PROC-ROW-1", "procedure": "FICTIONAL-PEEL", "service_request": None},
            ],
        ):
            with self.subTest(rows=rows):
                result = gateway._linked_procedures(SimpleNamespace(procedure_prescription=rows))
                self.assertEqual(result, {"state": "unavailable", "items": [], "complete": False})

    def test_procedure_projection_fails_closed_for_invalid_native_metadata(self):
        gateway = NativeGateway(SimpleNamespace(
            PermissionError=PermissionError,
            DoesNotExistError=KeyError,
        ))
        gateway._linked_procedure_schema = Mock(side_effect=AttributeError("schema drift"))
        result = gateway._linked_procedures(SimpleNamespace(procedure_prescription=[]))
        self.assertEqual(result, {"state": "unavailable", "items": [], "complete": False})

    def test_procedure_append_revalidates_every_template_before_mutating(self):
        templates = {
            name: SimpleNamespace(
                name=name, disabled=0, is_billable=1, consume_stock=consuming,
                item="ITEM", check_permission=Mock(),
            )
            for name, consuming in (("FICTIONAL-PEEL", 0), ("FICTIONAL-LASER", 1))
        }
        item = SimpleNamespace(
            name="ITEM", disabled=0, is_stock_item=0, is_sales_item=1,
            check_permission=Mock(),
        )
        gateway = NativeGateway(SimpleNamespace(
            get_doc=lambda doctype, name: item if doctype == "Item" else templates[name],
            PermissionError=PermissionError,
            DoesNotExistError=KeyError,
        ))
        gateway._linked_procedure_schema = Mock()
        gateway._linked_fields = Mock()
        doc = SimpleNamespace(procedure_prescription=[])
        doc.append = Mock(side_effect=lambda field, row: doc.procedure_prescription.append(row))
        with self.assertRaises(ValueError):
            gateway._apply_linked_procedures(
                doc, ["FICTIONAL-PEEL", "FICTIONAL-LASER"]
            )
        self.assertEqual(doc.procedure_prescription, [])
        templates["FICTIONAL-LASER"].consume_stock = 0
        gateway._apply_linked_procedures(
            doc, ["FICTIONAL-PEEL", "FICTIONAL-LASER"]
        )
        self.assertEqual(doc.procedure_prescription, [
            {"procedure": "FICTIONAL-PEEL", "no_of_sessions": 1},
            {"procedure": "FICTIONAL-LASER", "no_of_sessions": 1},
        ])

    def test_existing_draft_preserves_orders_and_uses_native_save(self):
        doc = SimpleNamespace(name="E1", modified="v1", docstatus=0,
                              drug_prescription=[{"drug_code": "RX"}],
                              lab_test_prescription=[{"lab_test_code": "LAB"}],
                              procedure_prescription=[], therapies=[],
                              submit_orders_on_save=1)
        doc.check_permission = Mock()
        doc.save = Mock()
        gateway = NativeGateway(SimpleNamespace())
        gateway._linked_doc = Mock(return_value=doc)
        gateway._linked_fields = Mock()
        result = gateway.linked_save({"appointment": "A1"}, {"id": "E1", "modified": "v1"}, {})
        self.assertEqual(doc.drug_prescription, [{"drug_code": "RX"}])
        self.assertEqual(doc.lab_test_prescription, [{"lab_test_code": "LAB"}])
        self.assertEqual(doc.submit_orders_on_save, 0)
        doc.check_permission.assert_called_once_with("write")
        doc.save.assert_called_once_with()
        self.assertEqual(result["id"], "E1")

    def test_submit_disables_draft_order_dispatch_and_propagates_failure(self):
        doc = SimpleNamespace(modified="v1", docstatus=0, submit_orders_on_save=1)
        doc.submit = Mock(side_effect=RuntimeError("native failure"))
        gateway = NativeGateway(SimpleNamespace())
        gateway._linked_doc = Mock(return_value=doc)
        gateway._linked_fields = Mock()
        with self.assertRaisesRegex(RuntimeError, "native failure"):
            gateway.linked_complete({"appointment": "A1"}, {"id": "E1", "modified": "v1"})
        self.assertEqual(doc.submit_orders_on_save, 0)
        doc.submit.assert_called_once_with()

    def test_ambiguous_linked_encounters_refuse(self):
        frappe = SimpleNamespace(get_all=Mock(return_value=[{"name": "E1"}, {"name": "E2"}]))
        gateway = NativeGateway(frappe)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            gateway.linked_find({"appointment": "A1"})

    def test_unsaved_open_checks_native_mapper_authority(self):
        frappe = SimpleNamespace(get_all=Mock(return_value=[]))
        gateway = NativeGateway(frappe)
        gateway._linked_map = Mock(side_effect=PermissionError("no create"))
        with self.assertRaisesRegex(PermissionError, "no create"):
            gateway.linked_find({"appointment": "A1", "patient": "P1", "practitioner": "DR1",
                                 "status": "Open", "_alternative": False})


class ModelDoc:
    def __init__(self, model, doctype, **fields):
        self.model = model
        self.doctype = doctype
        self.__dict__.update(fields)

    def check_permission(self, operation):
        if ((self.doctype, operation) in self.model.denied
                or (self.doctype, operation, getattr(self, "name", None)) in self.model.denied):
            raise PermissionError("native denial")

    def set(self, field, value):
        setattr(self, field, value)

    def append(self, field, value):
        if field == "drug_prescription":
            value = dict(value, name=f"DRUG-{len(getattr(self, field)) + 1}")
        getattr(self, field).append(value)

    def insert(self):
        self.check_permission("create")
        self.name = "E1" if self.doctype == "Patient Encounter" else f"N{1 + sum(1 for kind, _ in self.model.docs if kind == 'Clinical Note')}"
        self.docstatus = 0
        self.modified = "1"
        self._persist()

    def save(self):
        self.check_permission("write")
        self.modified = str(int(self.modified) + 1)
        self._persist()

    def submit(self):
        self.check_permission("submit")
        self.docstatus = 1
        self.modified = str(int(self.modified) + 1)
        self._persist()
        if self.model.fail_submit:
            raise RuntimeError("native submit failure")

    def _persist(self):
        fields = {key: copy.deepcopy(value) for key, value in self.__dict__.items()
                  if key not in ("model", "doctype")}
        self.model.docs[(self.doctype, self.name)] = fields
        if self.doctype == "Patient Encounter":
            self.model.docs[("Patient Appointment", self.appointment)]["status"] = "Closed"


class ModelFrappe:
    PermissionError = PermissionError
    DoesNotExistError = KeyError

    def __init__(self):
        self.session = SimpleNamespace(user="doctor")
        self.denied = set()
        self.fail_submit = False
        self.docs = {
            ("Patient Appointment", "A1"): dict(name="A1", patient="P1", practitioner="DR1",
                                                status="Open", procedure_template=None, therapy_type=None,
                                                template_dt=None),
            ("Patient", "P1"): dict(name="P1"),
            ("Item", "ITEM-1"): dict(name="ITEM-1", item_name="Fictional facial-care serum", disabled=0, is_stock_item=1),
            ("Item", "FACIAL-SERUM"): dict(name="FACIAL-SERUM", item_name="Fictional facial serum", disabled=0, is_stock_item=1),
            ("Item", "FICTIONAL-FACIAL-MASK"): dict(name="FICTIONAL-FACIAL-MASK", item_name="Fictional facial mask", disabled=0, is_stock_item=0),
            ("Item", "FICTIONAL-DISABLED-CREAM"): dict(name="FICTIONAL-DISABLED-CREAM", item_name="Fictional disabled cream", disabled=1, is_stock_item=1),
            ("Medication", "FICTIONAL-SKINCARE"): dict(
                name="FICTIONAL-SKINCARE", generic_name="Fictional skincare serum",
                disabled=0, is_orderable=1,
                linked_items=[
                    dict(parent="FICTIONAL-SKINCARE", parenttype="Medication",
                         parentfield="linked_items", item="FACIAL-SERUM"),
                    dict(parent="FICTIONAL-SKINCARE", parenttype="Medication",
                         parentfield="linked_items", item="ITEM-1"),
                    dict(parent="FICTIONAL-SKINCARE", parenttype="Medication",
                         parentfield="linked_items", item="FICTIONAL-FACIAL-MASK"),
                    dict(parent="FICTIONAL-SKINCARE", parenttype="Medication",
                         parentfield="linked_items", item="FICTIONAL-DISABLED-CREAM"),
                ],
            ),
            ("Prescription Dosage", "DOS-1"): dict(name="DOS-1"),
            ("Prescription Dosage", "DOS-2"): dict(name="DOS-2"),
            ("Prescription Duration", "PER-1"): dict(name="PER-1"),
            ("Dosage Form", "FORM-1"): dict(name="FORM-1"),
            ("Medication Request", "REQ-1"): dict(name="REQ-1"),
            ("UOM", "UOM-1"): dict(name="UOM-1"),
            ("Code Value", "CV-1"): dict(name="CV-1"),
        }

    def get_doc(self, doctype, name):
        return ModelDoc(self, doctype, **copy.deepcopy(self.docs[(doctype, name)]))

    def new_doc(self, doctype):
        return ModelDoc(self, doctype, **({"clinical_note_type": None} if doctype == "Clinical Note" else {}))

    def get_meta(self, doctype):
        names = {
            "Medication": ("generic_name", "disabled", "is_orderable", "linked_items"),
            # Native child ownership columns are not configurable DocFields.
            "Medication Linked Item": ("item",),
            "Item": ("item_name", "disabled", "is_stock_item"),
            "Patient Encounter": ("symptoms", "diagnosis", "drug_prescription",
                                  "procedure_prescription", "submit_orders_on_save"),
            "Procedure Prescription": ("procedure", "no_of_sessions", "service_request"),
            "Clinical Procedure Template": ("template", "disabled"),
        }.get(doctype, (
            "drug_code", "drug_name", "dosage", "period", "dosage_form",
            "medication", "medication_request", "update_schedule",
            "comment", "interval", "interval_uom", "strength", "strength_uom",
            "dosage_by_interval", "number_of_repeats_allowed", "intent", "priority",
        ))
        fieldtypes = {
            "linked_items": "Table", "disabled": "Check", "is_orderable": "Check",
            "generic_name": "Data", "item_name": "Data", "is_stock_item": "Check",
            "template": "Data",
            "parent": "Link", "parenttype": "Link", "parentfield": "Data", "item": "Link",
            "drug_code": "Link", "medication": "Link", "dosage": "Link",
            "period": "Link", "dosage_form": "Link",
            "procedure": "Link", "no_of_sessions": "Int", "service_request": "Data",
        }
        options = {
            "linked_items": "Medication Linked Item", "parent": "Medication",
            "parenttype": "DocType", "item": "Item", "drug_code": "Item",
            "medication": "Medication", "dosage": "Prescription Dosage",
            "period": "Prescription Duration", "dosage_form": "Dosage Form",
            "procedure": "Clinical Procedure Template",
        }
        return SimpleNamespace(
            fields=[SimpleNamespace(fieldname=name, fieldtype=fieldtypes.get(name, {
                "strength_uom": "Link", "intent": "Link", "priority": "Link",
                "comment": "Small Text", "interval": "Int", "interval_uom": "Select",
                "strength": "Float", "dosage_by_interval": "Check", "number_of_repeats_allowed": "Float",
                "update_schedule": "Check",
                }.get(name, "Data")), reqd=1 if name == "procedure" else 0,
                options=options.get(name, {
                    "strength_uom": "UOM", "intent": "Code Value", "priority": "Code Value",
                }.get(name))) for name in names],
            get_permlevel_access=lambda *a, **kw: [0],
            get_masked_fields=lambda: [],
            get_field=lambda field: None if doctype == "Medication Linked Item" and field not in names else SimpleNamespace(permlevel=0, reqd=1 if field == "procedure" else 0,
                fieldtype=fieldtypes.get(field, {
                "symptoms": "Table", "diagnosis": "Table", "drug_prescription": "Table",
                "procedure_prescription": "Table",
            }.get(field)), options={
                "symptoms": "Patient Encounter Symptom",
                "diagnosis": "Patient Encounter Diagnosis",
                "drug_prescription": "Drug Prescription",
                "procedure_prescription": "Procedure Prescription",
                "procedure": "Clinical Procedure Template",
                "no_of_sessions": "Int",
                "service_request": "Data",
                "linked_items": "Medication Linked Item",
                "item": "Item", "parent": "Medication", "parenttype": "DocType",
            }.get(field)),
        )

    def get_all(self, doctype, filters, fields, limit_page_length):
        result = []
        for (kind, name), values in self.docs.items():
            if kind != doctype:
                continue
            if all((value != condition[1] if isinstance(condition, list) else value == condition)
                   for key, condition in filters.items() for value in [values.get(key)]):
                result.append({"name": name})
        return result[:limit_page_length]

    def get_list(self, doctype, filters, fields, page_length, start=0, order_by=None, or_filters=None):
        if (doctype, "read") in self.denied:
            raise PermissionError("native denial")
        rows = self.get_all(doctype, filters, fields, len(self.docs))
        projected = []
        for row in rows:
            values = self.docs[(doctype, row["name"])]
            if or_filters and not any(
                values.get(condition[1]) == condition[3]
                if len(condition) == 4 and condition[2] == "="
                else condition[3].strip("%").casefold() in str(values.get(condition[1], "")).casefold()
                for condition in or_filters
            ):
                continue
            projected.append({field: values.get(field) for field in fields})
        return projected[start:start + page_length]

    def request(self, function, *args):
        before = copy.deepcopy(self.docs)
        try:
            return function(*args)
        except Exception:
            self.docs = before
            raise


class NativeModelFlowTests(unittest.TestCase):
    def test_uom_denial_exposes_only_authorized_read_only_identity(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        row = self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"][0]
        row.update(doctype="Drug Prescription", parent="E1", parenttype="Patient Encounter", parentfield="drug_prescription", strength_uom="UOM-1")
        self.frappe.denied.add(("UOM", "read", "UOM-1"))
        before = copy.deepcopy(self.frappe.docs)
        result = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(result["medications"], {"state": "unavailable", "items": [], "complete": False,
            "display_items": [{"id": "DRUG-1", "medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1"}]})
        self.assertEqual(before, self.frappe.docs)
        rows = self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"]
        rows.insert(0, dict(row, name="DRUG-2", strength_uom=None, comment="SECRET DETAIL"))
        two = self.request(linked_encounter.open_for_appointment, "A1")["medications"]
        self.assertEqual(two["display_items"], [
            {"id": "DRUG-2", "medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1"},
            {"id": "DRUG-1", "medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1"}])
        self.assertNotIn("SECRET DETAIL", repr(two))
        rows.pop(0)
        strict = self.gateway._linked_medications(self.frappe.get_doc("Patient Encounter", "E1"))
        self.assertEqual(strict, {"state": "unavailable", "items": [], "complete": False})
        self.frappe.denied.add(("Prescription Dosage", "read", "DOS-1"))
        self.assertEqual(self.request(linked_encounter.open_for_appointment, "A1")["medications"],
                         {"state": "unavailable", "items": [], "complete": False})
        self.frappe.denied.remove(("Prescription Dosage", "read", "DOS-1"))
        row["drug_code"] = "FACIAL-SERUM"
        links = self.frappe.docs[("Medication", "FICTIONAL-SKINCARE")]["linked_items"]
        self.frappe.docs[("Medication", "FICTIONAL-SKINCARE")]["linked_items"] = []
        self.assertEqual(self.request(linked_encounter.open_for_appointment, "A1")["medications"],
                         {"state": "unavailable", "items": [], "complete": False})
        row["drug_code"] = "ITEM-1"
        self.frappe.docs[("Medication", "FICTIONAL-SKINCARE")]["linked_items"] = links
        row["parent"] = "OTHER"
        self.assertEqual(self.request(linked_encounter.open_for_appointment, "A1")["medications"],
                         {"state": "unavailable", "items": [], "complete": False})
    def setUp(self):
        self.frappe = ModelFrappe()
        self.gateway = NativeGateway(self.frappe)
        self.gateway.setting = lambda key: None

        def mapper(context):
            ModelDoc(self.frappe, "Patient Encounter").check_permission("create")
            return ModelDoc(self.frappe, "Patient Encounter", appointment=context["appointment"],
                            patient=context["patient"], practitioner=context["practitioner"],
                            symptoms=[], diagnosis=[], drug_prescription=[], lab_test_prescription=[],
                            procedure_prescription=[], therapies=[], submit_orders_on_save=0)

        self.gateway._linked_map = mapper

    def request(self, method, *args):
        return self.frappe.request(method, self.gateway, *args)

    def test_medications_add_edit_and_preserve_native_context(self):
        medication = {"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}
        result = self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [medication], "edit": []}}})
        row = result["medications"]["items"][0]
        self.assertEqual(row["id"], "DRUG-1")
        self.assertEqual(row["drug_code"], "ITEM-1")
        self.assertTrue(row["supported"])
        self.assertEqual(self.frappe.docs[("Patient Encounter", "E1")]["submit_orders_on_save"], 0)
        self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"][0]["medication"] = "FICTIONAL-SKINCARE"
        edit = {"id": "DRUG-1", "dosage": "DOS-2", "period": "PER-1", "dosage_form": "FORM-1"}
        with self.assertRaises(ValueError):
            self.request(linked_encounter.save_linked, {
                "appointment_ref": "A1", "expected_version": "old",
                "clinical": {"medications": {"add": [], "edit": [edit]}}})
        updated = self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": "1",
            "clinical": {"medications": {"add": [], "edit": [edit]}}})
        self.assertEqual(updated["medications"]["items"][0]["dosage"], "DOS-2")
        self.assertEqual(self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"][0]["medication"], "FICTIONAL-SKINCARE")
        self.assertEqual(updated["medications"]["items"][0]["medication"], "FICTIONAL-SKINCARE")
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": "2", "clinical": {}})
        self.assertEqual(len(self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"]), 1)

    def test_medication_choices_are_orderable_and_linked_stock_only(self):
        choices = self.gateway.prescription_choices(
            {"appointment": "A1", "patient": "P1", "practitioner": "DR1"},
            "", None,
        )
        self.assertEqual(choices, {
            "items": [{"id": "FICTIONAL-SKINCARE", "label": "Fictional skincare serum"}],
            "complete": True,
        })
        linked = self.gateway.prescription_choices(
            {"appointment": "A1", "patient": "P1", "practitioner": "DR1"},
            "", "FICTIONAL-SKINCARE",
        )
        self.assertEqual({item["id"] for item in linked["items"]}, {"FACIAL-SERUM", "ITEM-1"})
        self.frappe.docs[("Medication", "FICTIONAL-SKINCARE")]["linked_items"].append(
            dict(parent="OTHER-MEDICATION", parenttype="Medication",
                 parentfield="linked_items", item="FACIAL-SERUM")
        )
        self.assertEqual(len(linked["items"]), 2)

    def test_prescription_choice_pages_are_bounded_and_report_completeness(self):
        for index in range(21):
            name = f"FICTIONAL-FACE-CARE-{index:02d}"
            self.frappe.docs[("Medication", name)] = {
                "name": name, "generic_name": f"Fictional aesthetic treatment {index:02d}",
                "disabled": 0, "is_orderable": 1, "linked_items": [],
            }
        choices = self.gateway.prescription_choices(
            {"appointment": "A1", "patient": "P1", "practitioner": "DR1"},
            "Fictional aesthetic treatment", None,
        )
        self.assertEqual(len(choices["items"]), 20)
        self.assertFalse(choices["complete"])

    def test_duplicate_link_rows_produce_one_choice_and_one_valid_pair(self):
        medication = self.frappe.docs[("Medication", "FICTIONAL-SKINCARE")]
        medication["linked_items"].append(dict(
            parent="FICTIONAL-SKINCARE", parenttype="Medication",
            parentfield="linked_items", item="ITEM-1",
        ))
        choices = self.gateway.prescription_choices(
            {"appointment": "A1", "patient": "P1", "practitioner": "DR1"},
            "", "FICTIONAL-SKINCARE",
        )
        self.assertEqual(
            [row["id"] for row in choices["items"]].count("ITEM-1"), 1
        )
        saved = self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{
                "medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1",
                "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1",
            }], "edit": []}},
        })
        self.assertEqual(saved["medications"]["items"][0]["medication"], "FICTIONAL-SKINCARE")

    def test_linked_item_lookup_stops_after_21_distinct_eligible_matches(self):
        rows = []
        for index in range(24):
            name = f"FICTIONAL-SKIN-ITEM-{index:02d}"
            self.frappe.docs[("Item", name)] = {
                "name": name, "item_name": f"Fictional skincare item {index:02d}",
                "disabled": 0, "is_stock_item": 1,
            }
            rows.append(dict(parent="FICTIONAL-SKINCARE", parenttype="Medication",
                             parentfield="linked_items", item=name))
        rows.extend(rows[:3])
        self.frappe.docs[("Medication", "FICTIONAL-SKINCARE")]["linked_items"] = rows
        original_get_doc = self.frappe.get_doc
        item_reads = []

        def counted_get_doc(doctype, name):
            if doctype == "Item" and name.startswith("FICTIONAL-SKIN-ITEM-"):
                item_reads.append(name)
            return original_get_doc(doctype, name)

        self.frappe.get_doc = counted_get_doc
        choices = self.gateway.prescription_choices(
            {"appointment": "A1", "patient": "P1", "practitioner": "DR1"},
            "", "FICTIONAL-SKINCARE",
        )
        self.assertEqual(len(choices["items"]), 20)
        self.assertFalse(choices["complete"])
        self.assertEqual(len(item_reads), 21)
        self.assertEqual(len(set(item_reads)), 21)

    def test_two_additions_save_together_and_invalid_pair_rolls_back(self):
        operations = {"add": [
            {"medication": "FICTIONAL-SKINCARE", "drug_code": "FACIAL-SERUM",
             "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"},
            {"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1",
             "dosage": "DOS-2", "period": "PER-1", "dosage_form": "FORM-1"},
        ], "edit": []}
        result = self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": operations},
        })
        self.assertEqual(len(result["medications"]["items"]), 2)
        before = copy.deepcopy(self.frappe.docs)
        operations["add"][0]["drug_code"] = "FICTIONAL-UNLINKED-CREAM"
        with self.assertRaises(ValueError):
            self.request(linked_encounter.save_linked, {
                "appointment_ref": "A1", "expected_version": "1",
                "clinical": {"medications": operations},
            })
        self.assertEqual(self.frappe.docs, before)

    def test_legacy_drug_code_only_rows_are_not_rewritten(self):
        self.frappe.docs[("Patient Encounter", "E-LEGACY")] = {
            "name": "E-LEGACY", "modified": "v1", "docstatus": 0,
            "appointment": "A1", "patient": "P1", "practitioner": "DR1",
            "symptoms": [], "diagnosis": [],
            "drug_prescription": [{"name": "LEGACY-RX", "drug_code": "ITEM-1",
                                   "dosage": "DOS-1", "period": "PER-1",
                                   "dosage_form": "FORM-1"}],
            "submit_orders_on_save": 0,
        }
        encounter = {"id": "E-LEGACY", "modified": "v1", "docstatus": 0}
        projected = self.gateway.linked_project(
            self.gateway.linked_context("A1"), encounter
        )
        self.assertIsNone(projected["medications"]["items"][0]["medication"])
        self.assertEqual(
            self.frappe.docs[("Patient Encounter", "E-LEGACY")]["drug_prescription"][0]["drug_code"],
            "ITEM-1",
        )

    def test_removed_medication_item_link_blocks_issue(self):
        saved = self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{
                "medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1",
                "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1",
            }], "edit": []}},
        })
        self.frappe.docs[("Medication", "FICTIONAL-SKINCARE")]["linked_items"] = []
        before = copy.deepcopy(self.frappe.docs)
        with self.assertRaises(ValueError):
            self.request(linked_encounter.complete_linked, {
                "appointment_ref": "A1", "encounter_id": saved["encounter"]["id"],
                "expected_version": saved["encounter"]["modified"],
            })
        self.assertEqual(self.frappe.docs, before)
        self.assertEqual(self.frappe.docs[("Patient Encounter", "E1")]["docstatus"], 0)

    def test_medication_edit_refuses_issued_or_forged_or_item_override(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        before = copy.deepcopy(self.frappe.docs)
        for edit in (
            {"id": "OTHER", "dosage": "DOS-2", "period": "PER-1", "dosage_form": "FORM-1"},
            {"id": "DRUG-1", "drug_code": "ITEM-1", "dosage": "DOS-2", "period": "PER-1", "dosage_form": "FORM-1"},
        ):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": "1",
                    "clinical": {"medications": {"add": [], "edit": [edit]}}})
            self.assertEqual(self.frappe.docs, before)
        self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"][0]["medication_request"] = "REQ-1"
        projected = self.request(linked_encounter.open_for_appointment, "A1")["medications"]["items"][0]
        self.assertEqual(projected["medication_request"], "REQ-1")
        self.assertIs(projected["supported"], False)
        edit = {"id": "DRUG-1", "dosage": "DOS-2", "period": "PER-1", "dosage_form": "FORM-1"}
        with self.assertRaises(ValueError):
            self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": "1",
                "clinical": {"medications": {"add": [], "edit": [edit]}}})

    def test_medication_bad_schema_must_not_accept_links(self):
        original = self.frappe.get_meta
        def meta(doctype):
            result = original(doctype)
            if doctype == "Drug Prescription":
                result.fields[0].options = "OTHER"
            return result
        self.frappe.get_meta = meta
        with self.assertRaises(ValueError):
            self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
                "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})

    def test_medication_preserves_unsupported_desk_rows_and_rejects_edits(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        row = self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"][0]
        row["interval"] = 6
        result = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertIs(result["medications"]["items"][0]["supported"], False)
        self.assertEqual(result["medications"]["items"][0]["details"]["interval"], 6)
        before = copy.deepcopy(self.frappe.docs)
        with self.assertRaises(ValueError):
            self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": "1",
                "clinical": {"medications": {"add": [], "edit": [{"id": "DRUG-1", "dosage": "DOS-2", "period": "PER-1", "dosage_form": "FORM-1"}]}}})
        self.assertEqual(self.frappe.docs, before)
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": "1", "clinical": {}})
        self.assertEqual(self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"][0]["interval"], 6)

    def test_medication_link_denial_rolls_back_and_no_extra_links_accepted(self):
        self.frappe.denied.add(("Item", "read", "ITEM-1"))
        before = copy.deepcopy(self.frappe.docs)
        with self.assertRaises(PermissionError):
            self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
                "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        self.assertEqual(self.frappe.docs, before)
        with self.assertRaises(ValueError):
            self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
                "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1", "extra": "HIDDEN"}], "edit": []}}})

    def test_medication_edit_requires_persisted_draft(self):
        with self.assertRaises(ValueError):
            self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
                "clinical": {"medications": {"add": [], "edit": [{"id": "DRUG-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}]}}})
        self.assertNotIn(("Patient Encounter", "E1"), self.frappe.docs)

    def test_medication_hidden_field_returns_unavailable_without_values(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        original = self.gateway._linked_fields
        def fields(doctype, *args, **kwargs):
            if doctype == "Drug Prescription":
                raise LinkedFieldAccessError("masked")
            return original(doctype, *args, **kwargs)
        self.gateway._linked_fields = fields
        result = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(result["medications"], {"state": "unavailable", "items": [], "complete": False})
        self.assertNotIn("ITEM-1", repr(result["medications"]))

    def test_denied_medication_master_hides_section_and_blocks_edit(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"symptoms": ["Pain"], "note": {"id": None, "modified": None, "text": "note"},
                         "medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        self.frappe.denied.add(("Item", "read", "ITEM-1"))
        result = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(result["medications"], {"state": "unavailable", "items": [], "complete": False})
        self.assertEqual(result["encounter"]["symptoms"], ["Pain"])
        self.assertEqual(result["notes"]["items"][0]["text"], "note")
        before = copy.deepcopy(self.frappe.docs)
        with self.assertRaises(ValueError):
            self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": "1",
                "clinical": {"medications": {"add": [], "edit": [{"id": "DRUG-1", "dosage": "DOS-2", "period": "PER-1", "dosage_form": "FORM-1"}]}}})
        self.assertEqual(self.frappe.docs, before)

    def test_denied_request_and_detail_links_hide_medications(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        row = self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"][0]
        for field, value, doctype in (("medication_request", "REQ-1", "Medication Request"),
                                      ("strength_uom", "UOM-1", "UOM"),
                                      ("intent", "CV-1", "Code Value"),
                                      ("priority", "CV-1", "Code Value")):
            row[field] = value
            self.frappe.denied.add((doctype, "read", value))
            result = self.request(linked_encounter.open_for_appointment, "A1")
            with self.subTest(field=field):
                self.assertEqual(result["medications"]["state"], "unavailable")
                self.assertNotIn(value, repr(result["medications"]))
            self.frappe.denied.clear()
            row[field] = None

    def test_denied_standard_links_hide_medications(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        for doctype, name in (("Prescription Dosage", "DOS-1"), ("Prescription Duration", "PER-1"), ("Dosage Form", "FORM-1")):
            self.frappe.denied.add((doctype, "read", name))
            with self.subTest(doctype=doctype):
                result = self.request(linked_encounter.open_for_appointment, "A1")
                self.assertEqual(result["medications"]["state"], "unavailable")
                self.assertNotIn(name, repr(result["medications"]))
            self.frappe.denied.clear()

    def test_derived_drug_name_is_not_projected(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"][0]["drug_name"] = "SECRET NAME"
        result = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertNotIn("SECRET NAME", repr(result))
        self.assertNotIn("drug_name", result["medications"]["items"][0]["details"])

    def test_stale_detail_link_schema_makes_medications_unavailable(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        original = self.frappe.get_meta
        def meta(doctype):
            result = original(doctype)
            if doctype == "Drug Prescription":
                for field in result.fields:
                    if field.fieldname == "strength_uom":
                        field.options = "OTHER"
            return result
        self.frappe.get_meta = meta
        self.assertEqual(self.request(linked_encounter.open_for_appointment, "A1")["medications"]["state"], "unavailable")

    def test_malformed_prescription_metadata_is_unavailable(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        original = self.frappe.get_meta
        def meta(doctype):
            result = original(doctype)
            if doctype == "Drug Prescription":
                result.fields = None
            return result
        self.frappe.get_meta = meta
        self.assertEqual(self.request(linked_encounter.open_for_appointment, "A1")["medications"]["state"], "unavailable")

    def test_unexpected_reference_failure_propagates(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        original = self.frappe.get_doc
        def get_doc(doctype, name):
            if doctype == "Item":
                raise RuntimeError("unexpected native failure")
            return original(doctype, name)
        self.frappe.get_doc = get_doc
        with self.assertRaisesRegex(RuntimeError, "unexpected native failure"):
            self.request(linked_encounter.open_for_appointment, "A1")

    def test_duplicate_references_checked_once_per_projection(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        rows = self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"]
        rows.append(dict(rows[0], name="DRUG-2"))
        self.frappe.get_doc = Mock(wraps=self.frappe.get_doc)
        result = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(len(result["medications"]["items"]), 2)
        self.assertEqual(self.frappe.get_doc.call_args_list.count(unittest.mock.call("Item", "ITEM-1")), 1)

    def test_missing_request_is_unavailable_not_unissued(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"][0]["medication_request"] = "MISSING"
        self.assertEqual(self.request(linked_encounter.open_for_appointment, "A1")["medications"],
                         {"state": "unavailable", "items": [], "complete": False})

    def test_medication_projection_signals_incomplete_at_limit(self):
        self.request(linked_encounter.save_linked, {"appointment_ref": "A1", "expected_version": None,
            "clinical": {"medications": {"add": [{"medication": "FICTIONAL-SKINCARE", "drug_code": "ITEM-1", "dosage": "DOS-1", "period": "PER-1", "dosage_form": "FORM-1"}], "edit": []}}})
        rows = self.frappe.docs[("Patient Encounter", "E1")]["drug_prescription"]
        rows.extend(dict(rows[0], name=f"DRUG-{index}") for index in range(2, 102))
        result = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(len(result["medications"]["items"]), 100)
        self.assertIs(result["medications"]["complete"], False)

    def test_reception_appointment_save_note_update_reopen_and_submit(self):
        opened = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertIsNone(opened["encounter"])
        self.assertNotIn(("Patient Encounter", "E1"), self.frappe.docs)
        first = self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"symptoms": ["Pain"], "diagnoses": ["D1"],
                         "note": {"id": None, "modified": None, "text": "Assessment"}}})
        self.assertEqual(first["context"]["status"], "Closed")
        self.assertEqual(first["notes"]["items"][0]["id"], "N1")
        reopened = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(reopened["encounter"]["id"], "E1")
        second = self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": "1",
            "clinical": {"note": {"id": "N1", "modified": "1", "text": "Updated"}}})
        self.assertEqual(second["notes"]["items"][0]["modified"], "2")
        done = self.request(linked_encounter.complete_linked, {
            "appointment_ref": "A1", "encounter_id": "E1", "expected_version": "2"})
        self.assertEqual(done["encounter"]["docstatus"], 1)
        self.assertEqual(self.frappe.docs[("Clinical Note", "N1")]["note"], "Updated")

    def test_note_denial_and_submit_failure_roll_back_prior_writes(self):
        payload = {"appointment_ref": "A1", "expected_version": None,
                   "clinical": {"note": {"id": None, "modified": None, "text": "hello"}}}
        before = copy.deepcopy(self.frappe.docs)
        self.frappe.denied.add(("Clinical Note", "create"))
        with self.assertRaises(PermissionError):
            self.request(linked_encounter.save_linked, payload)
        self.assertEqual(self.frappe.docs, before)
        self.frappe.denied.clear()
        self.request(linked_encounter.save_linked, payload)
        before = copy.deepcopy(self.frappe.docs)
        self.frappe.fail_submit = True
        with self.assertRaises(RuntimeError):
            self.request(linked_encounter.complete_linked, {
                "appointment_ref": "A1", "encounter_id": "E1", "expected_version": "1"})
        self.assertEqual(self.frappe.docs, before)

    def test_patient_and_appointment_document_denial(self):
        for doctype in ("Patient", "Patient Appointment"):
            self.frappe.denied.add((doctype, "read"))
            with self.subTest(doctype=doctype), self.assertRaises(PermissionError):
                self.request(linked_encounter.open_for_appointment, "A1")
            self.frappe.denied.clear()
        self.assertNotIn(("Patient Encounter", "E1"), self.frappe.docs)

    def test_desk_alternatives_cannot_create_encounter(self):
        for value in ("Therapy Type", "Clinical Procedure Template", "Observation Template"):
            self.frappe.docs[("Patient Appointment", "A1")]["template_dt"] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "not eligible"):
                self.request(linked_encounter.open_for_appointment, "A1")

    def test_desk_statuses_and_closed_without_draft(self):
        for status in ("Open", "Checked In", "Confirmed", "Scheduled"):
            self.frappe.docs[("Patient Appointment", "A1")]["status"] = status
            with self.subTest(status=status):
                self.assertIsNone(self.request(linked_encounter.open_for_appointment, "A1")["encounter"])
        for status in ("Closed", "Cancelled", "No Show", "Checked Out"):
            self.frappe.docs[("Patient Appointment", "A1")]["status"] = status
            with self.subTest(status=status), self.assertRaises(ValueError):
                self.request(linked_encounter.open_for_appointment, "A1")

    def test_stale_note_rolls_back_encounter_save(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "hello"}}})
        before = copy.deepcopy(self.frappe.docs)
        with self.assertRaisesRegex(ValueError, "stale note"):
            self.request(linked_encounter.save_linked, {
                "appointment_ref": "A1", "expected_version": "1",
                "clinical": {"note": {"id": "N1", "modified": "old", "text": "changed"}}})
        self.assertEqual(self.frappe.docs, before)

    def test_multiple_notes_open_edit_one_and_create_another(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "one"}}})
        original = copy.deepcopy(self.frappe.docs[("Clinical Note", "N1")])
        self.frappe.docs[("Clinical Note", "N2")] = dict(original, name="N2", note="two")
        opened = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual([n["id"] for n in opened["notes"]["items"]], ["N1", "N2"])
        updated = self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": "1",
            "clinical": {"note": {"id": "N1", "modified": "1", "text": "edited"}}})
        self.assertEqual(self.frappe.docs[("Clinical Note", "N2")]["note"], "two")
        self.assertEqual(updated["notes"]["items"][0]["text"], "edited")
        result = self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": "2",
            "clinical": {"note": {"id": None, "modified": None, "text": "three"}}})
        self.assertEqual([n["id"] for n in result["notes"]["items"]], ["N1", "N2", "N3"])
        self.assertEqual(self.frappe.docs[("Clinical Note", "N2")]["note"], "two")

    def test_linked_notes_exclude_certificates_before_paging(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "ordinary"}}})
        original = self.frappe.docs[("Clinical Note", "N1")]
        self.frappe.docs[("Clinical Note", "CERT")] = dict(
            original, name="CERT", clinical_note_type="Medical Certificate")
        for index in range(20):
            name = f"NOTE-{index:02}"
            self.frappe.docs[("Clinical Note", name)] = dict(
                original, name=name, clinical_note_type=("", None, "Progress Note")[index % 3])
        first = self.request(linked_encounter.open_for_appointment, "A1")["notes"]
        self.assertEqual([item["id"] for item in first["items"]],
                         ["N1", *[f"NOTE-{index:02}" for index in range(19)]])
        self.assertEqual(first["next_offset"], 20)
        second = self.request(linked_encounter.open_for_appointment, "A1", 20)["notes"]
        self.assertEqual([item["id"] for item in second["items"]], ["NOTE-19"])
        self.assertIsNone(second["next_offset"])

    def test_explicit_certificate_read_and_edit_are_rejected(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "certificate"}}})
        self.frappe.docs[("Clinical Note", "N1")]["clinical_note_type"] = "Medical Certificate"
        with self.assertRaises(LinkedNoteMismatch):
            self.gateway._linked_note({"patient": "P1", "practitioner": "DR1"}, "E1", "N1")
        before = copy.deepcopy(self.frappe.docs)
        with self.assertRaises(LinkedNoteMismatch):
            self.request(linked_encounter.save_linked, {
                "appointment_ref": "A1", "expected_version": "1",
                "clinical": {"note": {"id": "N1", "modified": "1", "text": "changed"}}})
        self.assertEqual(self.frappe.docs, before)

    def test_linked_type_read_authority_precedes_classification_and_listing(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "ordinary"}}})
        context = {"patient": "P1", "practitioner": "DR1"}
        get_meta = self.frappe.get_meta
        for restriction in ("masked", "missing", "permlevel"):
            with self.subTest(restriction=restriction):
                meta = get_meta("Clinical Note")
                get_field = meta.get_field
                if restriction == "masked":
                    meta.get_masked_fields = lambda: [SimpleNamespace(fieldname="clinical_note_type")]
                else:
                    meta.get_field = lambda field: (
                        (None if restriction == "missing" else SimpleNamespace(permlevel=1))
                        if field == "clinical_note_type" else get_field(field))
                with patch.object(self.frappe, "get_meta", return_value=meta), \
                        patch.object(self.frappe, "get_list", wraps=self.frappe.get_list) as listing:
                    with self.assertRaises(LinkedFieldAccessError):
                        self.gateway._linked_note(context, "E1", "N1")
                    self.assertEqual(self.gateway._linked_notes(context, "E1", 0)["state"], "unavailable")
                    listing.assert_not_called()

    def test_linked_note_refuses_missing_and_masked_type_values(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "ordinary"}}})
        context = {"patient": "P1", "practitioner": "DR1"}
        row = self.frappe.docs[("Clinical Note", "N1")]
        row.pop("clinical_note_type")
        with self.assertRaises(LinkedNoteMismatch):
            self.gateway._linked_note(context, "E1", "N1")
        row["clinical_note_type"] = "XXXXXXXX"
        with self.assertRaises(LinkedNoteMismatch):
            self.gateway._linked_note(context, "E1", "N1")

    def test_legacy_insert_rolls_back_certificate_default_or_hook(self):
        new_doc = self.frappe.new_doc
        before = copy.deepcopy(self.frappe.docs)
        for when in ("default", "hook"):
            with self.subTest(when=when):
                self.frappe.docs = copy.deepcopy(before)
                def certificate_doc(doctype):
                    doc = new_doc(doctype)
                    if when == "default":
                        doc.clinical_note_type = "Medical Certificate"
                    else:
                        insert = doc.insert
                        def retype_and_insert():
                            doc.clinical_note_type = "Medical Certificate"
                            insert()
                        doc.insert = retype_and_insert
                    return doc
                with patch.object(self.frappe, "new_doc", side_effect=certificate_doc):
                    with self.assertRaises(LinkedNoteMismatch):
                        self.request(linked_encounter.save_linked, {
                            "appointment_ref": "A1", "expected_version": None,
                            "clinical": {"note": {"id": None, "modified": None, "text": "ordinary"}}})
                self.assertEqual(self.frappe.docs, before)

    def test_note_pagination_and_denied_document(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "one"}}})
        original = self.frappe.docs[("Clinical Note", "N1")]
        for index in range(2, 24):
            name = f"N{index}"
            self.frappe.docs[("Clinical Note", name)] = dict(original, name=name)
        first = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(len(first["notes"]["items"]), 20)
        self.assertEqual(first["notes"]["next_offset"], 20)
        second = self.request(linked_encounter.open_for_appointment, "A1", 20)
        self.assertEqual(len(second["notes"]["items"]), 3)
        self.assertIsNone(second["notes"]["next_offset"])
        self.frappe.denied.add(("Clinical Note", "read", "N1"))
        denied = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(denied["notes"], {"state": "unavailable", "items": [], "next_offset": None})

    def test_denied_lookahead_does_not_disclose_continuation(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "one"}}})
        original = self.frappe.docs[("Clinical Note", "N1")]
        for index in range(2, 22):
            name = f"N{index}"
            self.frappe.docs[("Clinical Note", name)] = dict(original, name=name)
        self.frappe.denied.add(("Clinical Note", "read", "N21"))
        result = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(len(result["notes"]["items"]), 20)
        self.assertIsNone(result["notes"]["next_offset"])
        self.assertNotIn("N21", [note["id"] for note in result["notes"]["items"]])

    def test_lookahead_missing_or_mismatched_hides_continuation_but_other_errors_propagate(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "one"}}})
        original_note = self.frappe.docs[("Clinical Note", "N1")]
        for index in range(2, 22):
            name = f"N{index}"
            self.frappe.docs[("Clinical Note", name)] = dict(original_note, name=name)
        original = self.gateway._linked_note
        for error in (KeyError("missing"), LinkedNoteMismatch("mismatch"),
                      LinkedFieldAccessError("masked")):
            def read(context, encounter_id, note_id, failure=error):
                if note_id == "N21":
                    raise failure
                return original(context, encounter_id, note_id)
            self.gateway._linked_note = read
            with self.subTest(error=error):
                result = self.request(linked_encounter.open_for_appointment, "A1")
                self.assertEqual(len(result["notes"]["items"]), 20)
                self.assertIsNone(result["notes"]["next_offset"])
        def broken(context, encounter_id, note_id):
            if note_id == "N21":
                raise RuntimeError("unexpected")
            return original(context, encounter_id, note_id)
        self.gateway._linked_note = broken
        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            self.request(linked_encounter.open_for_appointment, "A1")

    def test_unexpected_note_list_failure_propagates(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None, "clinical": {}})
        for error in (RuntimeError("database error"), ValueError("unexpected native error")):
            self.frappe.get_list = Mock(side_effect=error)
            with self.subTest(error=error), self.assertRaises(type(error)):
                self.request(linked_encounter.open_for_appointment, "A1")

    def test_masked_note_fields_return_unavailable(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None, "clinical": {}})
        original = self.gateway._linked_fields
        def fields(doctype, *args, **kwargs):
            if doctype == "Clinical Note":
                raise LinkedFieldAccessError("masked")
            return original(doctype, *args, **kwargs)
        self.gateway._linked_fields = fields
        result = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(result["notes"], {"state": "unavailable", "items": [], "next_offset": None})

    def test_denied_note_read_does_not_block_encounter_read_or_submit(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "secret"}}})
        self.frappe.denied.add(("Clinical Note", "read"))
        opened = self.request(linked_encounter.open_for_appointment, "A1")
        self.assertEqual(opened["notes"], {"state": "unavailable", "items": [], "next_offset": None})
        done = self.request(linked_encounter.complete_linked, {
            "appointment_ref": "A1", "encounter_id": "E1", "expected_version": "1"})
        self.assertEqual(done["encounter"]["docstatus"], 1)
        self.assertEqual(done["notes"]["state"], "unavailable")

    def test_denied_explicit_note_edit_rolls_back_encounter(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "one"}}})
        self.frappe.denied.add(("Clinical Note", "write"))
        before = copy.deepcopy(self.frappe.docs)
        with self.assertRaises(PermissionError):
            self.request(linked_encounter.save_linked, {
                "appointment_ref": "A1", "expected_version": "1",
                "clinical": {"note": {"id": "N1", "modified": "1", "text": "changed"}}})
        self.assertEqual(self.frappe.docs, before)

    def test_note_create_with_read_denied_and_plain_save_no_duplicate(self):
        self.frappe.denied.add(("Clinical Note", "read"))
        result = self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "new"}}})
        self.assertEqual(result["notes"]["state"], "unavailable")
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": "1", "clinical": {}})
        self.assertEqual([name for kind, name in self.frappe.docs if kind == "Clinical Note"], ["N1"])

    def test_note_from_other_context_cannot_be_updated(self):
        self.request(linked_encounter.save_linked, {
            "appointment_ref": "A1", "expected_version": None,
            "clinical": {"note": {"id": None, "modified": None, "text": "original"}}})
        self.frappe.docs[("Clinical Note", "N1")]["patient"] = "OTHER"
        before = copy.deepcopy(self.frappe.docs)
        with self.assertRaisesRegex(ValueError, "note identity mismatch"):
            self.request(linked_encounter.save_linked, {
                "appointment_ref": "A1", "expected_version": "1",
                "clinical": {"note": {"id": "N1", "modified": "1", "text": "changed"}}})
        self.assertEqual(self.frappe.docs, before)
