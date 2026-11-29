import copy
import unittest
from datetime import date, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.production_linked_issue import (
    issue_capability, submit_locked_encounter,
)


def child(**values):
    return SimpleNamespace(**values)


class ProductionLinkedIssueTests(unittest.TestCase):
    def setUp(self):
        self.context = {
            "appointment": "APT-1", "patient": "PAT-1",
            "practitioner": "DOC-1", "company": "CO-1",
            "status": "Checked In", "_alternative": False,
        }
        self.appointment = child(
            name="APT-1", patient="PAT-1", practitioner="DOC-1",
            status="Checked In", creation="created", modified="apt-v2",
            docstatus=0, company="CO-1", check_permission=Mock(),
        )
        self.medication = child(
            name="MED-1", medication="FICTIONAL-SKINCARE",
            doctype="Drug Prescription", parent="ENC-1", parenttype="Patient Encounter", parentfield="drug_prescription",
            drug_code="FICTIONAL-SERUM", dosage="FICTIONAL-DOSE",
            period="FICTIONAL-PERIOD", dosage_form="FICTIONAL-FORM",
            medication_request=None, update_schedule=1,
            intent="FICTIONAL-MEDICATION-INTENT",
            priority="FICTIONAL-MEDICATION-PRIORITY",
        )
        self.procedure = child(
            name="PROC-1", procedure="FICTIONAL-FACIAL-PEEL",
            no_of_sessions=1, service_request=None,
            patient_care_type="FICTIONAL-CARE-TYPE",
            intent="FICTIONAL-PROCEDURE-INTENT",
            priority="FICTIONAL-PROCEDURE-PRIORITY",
        )
        self.encounter = child(
            name="ENC-1", appointment="APT-1", patient="PAT-1",
            practitioner="DOC-1", company="CO-1", docstatus=0,
            status="In Progress",
            creation="created", modified="enc-v1", submit_orders_on_save=0,
            encounter_date=date(2026, 11, 29),
            encounter_time=timedelta(hours=14, minutes=5),
            insurance_policy=None, insurance_coverage=None,
            drug_prescription=[self.medication],
            procedure_prescription=[self.procedure],
            lab_test_prescription=[], therapies=[], observations=[],
            submit=Mock(), check_permission=Mock(),
        )
        self.encounter.submit.side_effect = self.native_submit
        self.gateway = Mock()
        self.gateway._linked_fields.return_value = object()
        self.gateway._linked_medication_schema.return_value = set()
        self.gateway._linked_medication_supported.return_value = True
        self.gateway._linked_medication_pair.return_value = (object(), object())
        self.gateway._linked_procedure_schema.return_value = object()
        self.gateway._submit_linked_encounter_native.side_effect = lambda doc: doc.submit()
        self.gateway.frappe.get_doc.side_effect = self.get_doc
        self.gateway.frappe.db.sql.return_value = []
        self.gateway._linked_fields.side_effect = self.linked_fields
        self.order_overrides = {}

    def test_issue_capability_requires_flag_submit_authority_and_complete_rows(self):
        projection = {
            "encounter": {"id": "ENC-1", "modified": "enc-v1", "docstatus": 0},
            "medications": {
                "state": "available", "complete": True,
                "items": [{"supported": True, "medication_request": None}],
            },
            "procedures": {
                "state": "available", "complete": True,
                "items": [{"issued": False}],
            },
        }
        self.gateway.setting.return_value = True
        doc = child(
            name="ENC-1", modified="enc-v1", docstatus=0,
            creation="created", check_permission=Mock(),
        )
        self.assertTrue(issue_capability(self.gateway, doc, projection))
        doc.check_permission.assert_called_once_with("submit")

    def test_issue_capability_is_false_for_off_flag_unready_or_unauthorized(self):
        projection = {
            "encounter": {"id": "ENC-1", "modified": "enc-v1", "docstatus": 0},
            "medications": {
                "state": "available", "complete": True,
                "items": [{"supported": True, "medication_request": None}],
            },
            "procedures": {"state": "available", "complete": True, "items": []},
        }
        doc = child(
            name="ENC-1", modified="enc-v1", docstatus=0,
            creation="created", check_permission=Mock(),
        )
        self.gateway.setting.return_value = False
        self.assertFalse(issue_capability(self.gateway, doc, projection))
        self.gateway.setting.return_value = True
        incomplete = {**projection, "procedures": {
            "state": "unavailable", "complete": False, "items": [],
        }}
        self.assertFalse(issue_capability(self.gateway, doc, incomplete))
        doc.check_permission.side_effect = PermissionError()
        self.assertFalse(issue_capability(self.gateway, doc, projection))

    def get_doc(self, doctype, name, **kwargs):
        if doctype == "Patient Encounter":
            return self.encounter
        if doctype == "Medication":
            return child(name=name, disabled=0, is_orderable=1, check_permission=Mock())
        if doctype == "Clinical Procedure Template":
            return child(name=name, disabled=0, check_permission=Mock())
        if doctype in ("Prescription Dosage", "Prescription Duration", "Dosage Form"):
            return child(name=name, check_permission=Mock())
        if doctype in ("Code Value", "Patient Care Type"):
            return child(name=name, check_permission=Mock())
        if doctype in ("Medication Request", "Service Request"):
            result = self._order_doc(doctype, name)
            return result
        raise AssertionError(doctype)

    def linked_fields(self, doctype, fields, *args, **kwargs):
        options = {
            "intent": "Code Value", "priority": "Code Value",
            "patient_care_type": "Patient Care Type",
        }
        fieldtypes = {"encounter_date": "Date", "encounter_time": "Time"}
        return child(
            get_field=lambda name: child(
                fieldtype=fieldtypes.get(name, "Link"),
                options=options.get(name),
            )
        )

    def _order_doc(self, doctype, name):
        values = {
            "Medication Request": dict(
                name=name, docstatus=1, status="active-Medication Request Status",
                order_group="ENC-1", source_doc="Patient Encounter",
                patient="PAT-1", practitioner="DOC-1", company="CO-1",
                medication="FICTIONAL-SKINCARE", medication_item="FICTIONAL-SERUM",
                dosage="FICTIONAL-DOSE", dosage_form="FICTIONAL-FORM",
                period="FICTIONAL-PERIOD", order_date="2026-11-29",
                order_time=time(14, 5),
                intent="FICTIONAL-MEDICATION-INTENT",
                priority="FICTIONAL-MEDICATION-PRIORITY",
            ),
            "Service Request": dict(
                name=name, docstatus=1, status="active-Request Status",
                order_group="ENC-1", source_doc="Patient Encounter",
                patient="PAT-1", practitioner="DOC-1", company="CO-1",
                quantity=1, order_date=date(2026, 11, 29),
                order_time="14:05:00",
                template_dt="Clinical Procedure Template",
                template_dn="FICTIONAL-FACIAL-PEEL",
                patient_care_type="FICTIONAL-CARE-TYPE",
                intent="FICTIONAL-PROCEDURE-INTENT",
                priority="FICTIONAL-PROCEDURE-PRIORITY",
            ),
        }[doctype]
        values.update(self.order_overrides.get(doctype, {}))
        values["check_permission"] = Mock()
        return child(**values)

    def successful_submit(self):
        self.gateway.frappe.db.sql.side_effect = self.sql_group_requests

    def native_submit(self):
        self.encounter.modified = "enc-v2"
        self.encounter.docstatus = 1
        self.encounter.status = "Completed"
        self.medication.medication_request = "MR-1"
        self.procedure.service_request = "SR-1"

    def sql_group_requests(self, query, params):
        if "Medication Request" in query:
            names = ["MR-1"] if self.medication.medication_request else []
        else:
            names = ["SR-1"] if self.procedure.service_request else []
        return [(name,) for name in names]

    def test_mixed_orders_submit_and_verify_exactly_once(self):
        self.successful_submit()
        result = submit_locked_encounter(
            self.gateway, self.appointment, self.encounter,
            self.context, "ENC-1", "enc-v1",
        )
        self.assertIs(result, self.encounter)
        self.gateway._submit_linked_encounter_native.assert_called_once_with(
            self.encounter
        )

    def test_matching_native_strength_pair_is_issued(self):
        self.medication.strength = 0.1
        self.medication.strength_uom = "MG"
        self.medication.drug_name = "Fictional serum"
        self.medication.interval_uom = "Day"
        self.gateway._linked_medication_strength.return_value = (Decimal("0.1"), "MG")
        second = copy.deepcopy(self.medication)
        second.name = "MED-2"
        self.encounter.drug_prescription.append(second)
        def submit_both():
            self.native_submit()
            second.medication_request = "MR-2"
        self.encounter.submit.side_effect = submit_both
        def group_requests(query, params):
            if "Medication Request" in query:
                return [(row.medication_request,) for row in self.encounter.drug_prescription
                        if row.medication_request]
            return [("SR-1",)] if self.procedure.service_request else []
        self.gateway.frappe.db.sql.side_effect = group_requests
        self.assertIs(submit_locked_encounter(
            self.gateway, self.appointment, self.encounter,
            self.context, "ENC-1", "enc-v1",
        ), self.encounter)

    def test_native_submit_strength_mutation_fails_without_replay(self):
        self.medication.strength = 10
        self.medication.strength_uom = "MG"
        self.gateway._linked_medication_strength.return_value = (10, "MG")
        self.successful_submit()
        def mutate():
            self.native_submit()
            persisted = copy.deepcopy(self.encounter)
            persisted.drug_prescription[0].strength = 11
            original = self.get_doc
            self.gateway.frappe.get_doc.side_effect = lambda doctype, name, **kwargs: (
                persisted if doctype == "Patient Encounter" else original(doctype, name, **kwargs)
            )
        self.encounter.submit.side_effect = mutate
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_called_once()

    def test_persisted_derived_field_mutations_fail(self):
        for field, changed in (("drug_name", "Other"), ("interval_uom", "Hour")):
            with self.subTest(field=field):
                self.setUp()
                self.medication.strength = 0.1
                self.medication.strength_uom = "MG"
                self.medication.drug_name = "Fictional serum"
                self.medication.interval_uom = "Day"
                self.gateway._linked_medication_strength.return_value = (Decimal("0.1"), "MG")
                self.successful_submit()
                def submit_changed():
                    self.native_submit()
                    persisted = copy.deepcopy(self.encounter)
                    setattr(persisted.drug_prescription[0], field, changed)
                    original = self.get_doc
                    self.gateway.frappe.get_doc.side_effect = lambda doctype, name, **kwargs: (
                        persisted if doctype == "Patient Encounter" else original(doctype, name, **kwargs)
                    )
                self.encounter.submit.side_effect = submit_changed
                with self.assertRaises(LinkedEncounterError):
                    submit_locked_encounter(self.gateway, self.appointment, self.encounter,
                                            self.context, "ENC-1", "enc-v1")
                self.gateway._submit_linked_encounter_native.assert_called_once()

    def test_native_order_date_and_time_representations_match_encounter(self):
        self.order_overrides["Service Request"] = {
            "order_time": timedelta(hours=14, minutes=5)
        }
        self.successful_submit()
        self.assertIs(
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            ),
            self.encounter,
        )

    def test_encounter_date_and_time_string_and_time_objects_are_normalized(self):
        self.encounter.encounter_date = "2026-11-29"
        self.encounter.encounter_time = time(14, 5)
        self.successful_submit()
        self.assertIs(
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            ),
            self.encounter,
        )

    def test_explicit_intent_priority_and_care_type_are_verified(self):
        self.successful_submit()
        self.assertIs(
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            ),
            self.encounter,
        )
        self.order_overrides["Service Request"] = {
            "patient_care_type": "FICTIONAL-WRONG-CARE-TYPE"
        }
        self.encounter.docstatus = 0
        self.encounter.status = "In Progress"
        self.encounter.modified = "enc-v1"
        self.medication.medication_request = None
        self.procedure.service_request = None
        self.gateway._submit_linked_encounter_native.reset_mock()
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_called_once_with(
            self.encounter
        )

    def test_blank_native_metadata_does_not_assume_site_derived_defaults(self):
        self.medication.intent = None
        self.medication.priority = None
        self.procedure.patient_care_type = None
        self.procedure.intent = None
        self.procedure.priority = None
        self.successful_submit()
        self.assertIs(
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            ),
            self.encounter,
        )

    def test_wrong_date_or_time_on_either_order_type_never_returns_success(self):
        for doctype, field, value in (
            ("Medication Request", "order_date", "2026-11-28"),
            ("Medication Request", "order_time", time(14, 6)),
            ("Service Request", "order_date", date(2026, 11, 30)),
            ("Service Request", "order_time", timedelta(hours=14, minutes=6)),
        ):
            with self.subTest(doctype=doctype, field=field):
                self.encounter.docstatus = 0
                self.encounter.status = "In Progress"
                self.encounter.modified = "enc-v1"
                self.medication.medication_request = None
                self.procedure.service_request = None
                self.gateway._submit_linked_encounter_native.reset_mock()
                self.successful_submit()
                self.order_overrides[doctype] = {field: value}
                with self.assertRaises(LinkedEncounterError):
                    submit_locked_encounter(
                        self.gateway, self.appointment, self.encounter,
                        self.context, "ENC-1", "enc-v1",
                    )
                self.gateway._submit_linked_encounter_native.assert_called_once_with(
                    self.encounter
                )
                self.order_overrides.clear()

    def test_corrupt_encounter_date_or_time_denies_before_native_submit(self):
        self.encounter.encounter_date = "not-a-date"
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.encounter.docstatus = 0
        self.encounter.status = "In Progress"
        self.encounter.modified = "enc-v1"
        self.encounter.encounter_date = date(2026, 11, 29)
        self.encounter.encounter_time = timedelta(hours=25)
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_not_called()

    def test_corrupt_persisted_order_date_or_time_never_returns_success(self):
        for doctype, field, value in (
            ("Medication Request", "order_date", "not-a-date"),
            ("Service Request", "order_time", "not-a-time"),
        ):
            with self.subTest(doctype=doctype, field=field):
                self.encounter.docstatus = 0
                self.encounter.status = "In Progress"
                self.encounter.modified = "enc-v1"
                self.medication.medication_request = None
                self.procedure.service_request = None
                self.gateway._submit_linked_encounter_native.reset_mock()
                self.order_overrides[doctype] = {field: value}
                self.successful_submit()
                with self.assertRaises(LinkedEncounterError):
                    submit_locked_encounter(
                        self.gateway, self.appointment, self.encounter,
                        self.context, "ENC-1", "enc-v1",
                    )
                self.gateway._submit_linked_encounter_native.assert_called_once_with(
                    self.encounter
                )
                self.order_overrides.clear()

    def test_insurance_or_unsupported_native_rows_deny_before_submit(self):
        for field, value in (
            ("insurance_policy", "POLICY-1"),
            ("lab_test_prescription", [child(lab_test_code="FICTIONAL-LAB")]),
            ("therapies", [child(therapy_type="FICTIONAL-FACIAL")]),
            ("observations", [child(observation_template="FICTIONAL-OBS")]),
            ("submit_orders_on_save", 1),
        ):
            with self.subTest(field=field):
                setattr(self.encounter, field, value)
                with self.assertRaises(LinkedEncounterError):
                    submit_locked_encounter(
                        self.gateway, self.appointment, self.encounter,
                        self.context, "ENC-1", "enc-v1",
                    )
                self.gateway._submit_linked_encounter_native.assert_not_called()
                if field == "insurance_policy":
                    self.encounter.insurance_policy = None
                elif field in ("lab_test_prescription", "therapies", "observations"):
                    setattr(self.encounter, field, [])
                else:
                    self.encounter.submit_orders_on_save = 0

    def test_existing_child_order_link_denies_before_submit(self):
        self.medication.medication_request = "MR-OLD"
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_not_called()

    def test_existing_order_group_record_denies_before_submit(self):
        self.gateway.frappe.db.sql.return_value = [("MR-EXISTING",)]
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_not_called()

    def test_malformed_medication_and_multiple_procedure_sessions_deny_before_submit(self):
        self.medication.dosage = ""
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.assertEqual(self.encounter.submit.call_count, 0)
        self.medication.dosage = "FICTIONAL-DOSE"
        self.procedure.no_of_sessions = 2
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_not_called()

    def test_missing_or_mismatched_native_link_never_returns_success(self):
        self.successful_submit()
        def corrupt_native_submit():
            self.native_submit()
            self.procedure.service_request = "SR-WRONG"
        self.encounter.submit.side_effect = corrupt_native_submit
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_called_once_with(
            self.encounter
        )

    def test_missing_child_request_link_never_returns_success(self):
        self.successful_submit()
        def incomplete_native_submit():
            self.encounter.modified = "enc-v2"
            self.encounter.docstatus = 1
            self.encounter.status = "Completed"
            self.medication.medication_request = "MR-1"
            self.procedure.service_request = None
        self.encounter.submit.side_effect = incomplete_native_submit
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_called_once_with(
            self.encounter
        )

    def test_additional_order_group_request_never_returns_success(self):
        self.successful_submit()
        original = self.sql_group_requests
        def extra_request(query, params):
            rows = original(query, params)
            if "Service Request" in query and self.procedure.service_request:
                return rows + [("SR-UNEXPECTED",)]
            return rows
        self.gateway.frappe.db.sql.side_effect = extra_request
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_called_once_with(
            self.encounter
        )
