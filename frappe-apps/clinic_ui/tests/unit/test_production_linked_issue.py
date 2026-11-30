import copy
import sqlite3
import unittest
from contextlib import closing
from datetime import date, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, call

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
            doctype="Procedure Prescription", parent="ENC-1",
            parenttype="Patient Encounter", parentfield="procedure_prescription",
            procedure_name="Fictional facial peel",
            practitioner="DOC-1",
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
                "items": [{"id": "PROC-1", "procedure": self.procedure.procedure,
                           "issued": False}],
            },
        }
        self.gateway.setting.return_value = True
        doc = self.encounter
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
            labels = {
                "FICTIONAL-FACIAL-PEEL": "Fictional facial peel",
                "FICTIONAL-LASER": "Fictional laser",
            }
            return child(name=name, template=labels.get(name, name),
                         disabled=0, modified="template-v1", check_permission=Mock())
        if doctype == "Healthcare Practitioner":
            return child(name=name, check_permission=Mock())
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
            "practitioner": "Healthcare Practitioner",
            "referred_to_practitioner": "Healthcare Practitioner",
        }
        fieldtypes = {
            "encounter_date": "Date", "encounter_time": "Time",
            "procedure_name": "Data", "template": "Data", "disabled": "Check",
        }
        return child(
            get_field=lambda name: child(
                fieldtype=fieldtypes.get(name, "Link"),
                options=options.get(name),
                fetch_from="procedure.template" if name == "procedure_name" else None,
            )
        )

    def _order_doc(self, doctype, name):
        values = {
            "Medication Request": dict(
                name=name, docstatus=1, status="active-Medication Request Status",
                order_group="ENC-1", source_doc="Patient Encounter",
                patient="PAT-1", practitioner="DOC-1", company="CO-1",
                medication="FICTIONAL-SKINCARE",
                medication_item={"MR-1": "FICTIONAL-SERUM",
                                 "MR-2": "FICTIONAL-CREAM"}.get(
                                     name, "FICTIONAL-SERUM"),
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
                template_dn={"SR-1": "FICTIONAL-FACIAL-PEEL",
                             "SR-2": "FICTIONAL-LASER"}.get(
                                 name, "FICTIONAL-FACIAL-PEEL"),
                referred_to_practitioner="DOC-1",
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
        for index, row in enumerate(self.encounter.drug_prescription, 1):
            row.medication_request = f"MR-{index}"
        for index, row in enumerate(self.encounter.procedure_prescription, 1):
            row.service_request = f"SR-{index}"

    def sql_group_requests(self, query, params):
        if "Medication Request" in query:
            return [(f"MR-{index}",) for index, row in enumerate(
                self.encounter.drug_prescription, 1) if row.medication_request]
        return [(f"SR-{index}",) for index, row in enumerate(
            self.encounter.procedure_prescription, 1) if row.service_request]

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
        second.drug_code = "FICTIONAL-CREAM"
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

    def add_second_orders(self):
        second_medication = copy.deepcopy(self.medication)
        second_medication.name = "MED-2"
        second_medication.drug_code = "FICTIONAL-CREAM"
        self.encounter.drug_prescription.append(second_medication)
        second_procedure = copy.deepcopy(self.procedure)
        second_procedure.name = "PROC-2"
        second_procedure.procedure = "FICTIONAL-LASER"
        second_procedure.procedure_name = "Fictional laser"
        self.encounter.procedure_prescription.append(second_procedure)
        return second_medication, second_procedure

    def persisted_with(self, mutate):
        original = self.get_doc
        def get_doc(doctype, name, **kwargs):
            if doctype == "Patient Encounter":
                persisted = copy.copy(self.encounter)
                persisted.drug_prescription = [
                    copy.copy(row) for row in self.encounter.drug_prescription
                ]
                persisted.procedure_prescription = [
                    copy.copy(row) for row in self.encounter.procedure_prescription
                ]
                mutate(persisted)
                return persisted
            return original(doctype, name, **kwargs)
        self.gateway.frappe.get_doc.side_effect = get_doc

    def test_native_shaped_two_medications_and_two_procedures_submit_once(self):
        self.medication.strength = 0.1
        self.medication.strength_uom = "MG"
        self.medication.drug_name = "Fictional serum"
        self.medication.interval_uom = "Day"
        self.gateway._linked_medication_strength.return_value = (Decimal("0.1"), "MG")
        second_medication, _ = self.add_second_orders()
        second_medication.drug_name = "Fictional cream"
        self.successful_submit()
        self.persisted_with(lambda doc: None)
        self.assertIs(
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            ),
            self.encounter,
        )
        self.gateway._submit_linked_encounter_native.assert_called_once_with(
            self.encounter
        )
        self.assertEqual(
            [item for item in self.gateway.frappe.get_doc.call_args_list
             if item.args[0] == "Clinical Procedure Template" and item.kwargs],
            [call("Clinical Procedure Template", self.procedure.procedure, for_update=True),
             call("Clinical Procedure Template", "FICTIONAL-LASER", for_update=True)],
        )
        with self.assertRaisesRegex(LinkedEncounterError, "stale encounter"):
            submit_locked_encounter(self.gateway, self.appointment, self.encounter,
                                    self.context, "ENC-1", "enc-v1")
        self.gateway._submit_linked_encounter_native.assert_called_once()

    def test_procedure_template_name_or_referral_mismatch_denies_before_submit(self):
        for field, value in (
            ("procedure_name", "Other facial peel"),
            ("procedure_name", " Fictional facial peel"),
            ("practitioner", "DOC-2"),
            ("practitioner", " DOC-1"),
            ("procedure", "FICTIONAL-LASER"),
        ):
            with self.subTest(field=field, value=value):
                self.setUp()
                setattr(self.procedure, field, value)
                with self.assertRaises(LinkedEncounterError):
                    submit_locked_encounter(
                        self.gateway, self.appointment, self.encounter,
                        self.context, "ENC-1", "enc-v1",
                    )
                self.gateway._submit_linked_encounter_native.assert_not_called()

    def test_unsupported_procedure_row_extras_still_deny_before_submit(self):
        self.procedure.department = "FICTIONAL-DEPARTMENT"
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_not_called()

    def test_procedure_schema_drift_denies_before_submit(self):
        for field, attribute, value in (
            ("procedure_name", "fetch_from", "procedure.description"),
            ("practitioner", "options", "User"),
            ("referred_to_practitioner", "options", "User"),
            ("template", "fieldtype", "Text"),
        ):
            with self.subTest(field=field):
                self.setUp()
                def drifted(doctype, fields, *args, **kwargs):
                    meta = self.linked_fields(doctype, fields, *args, **kwargs)
                    def definition(name):
                        result = meta.get_field(name)
                        if name == field:
                            setattr(result, attribute, value)
                        return result
                    return child(get_field=definition)
                self.gateway._linked_fields.side_effect = drifted
                with self.assertRaisesRegex(LinkedEncounterError, "procedure order schema"):
                    submit_locked_encounter(self.gateway, self.appointment, self.encounter,
                                            self.context, "ENC-1", "enc-v1")
                self.gateway._submit_linked_encounter_native.assert_not_called()

    def test_procedure_unreadable_reference_or_disabled_template_denies_before_submit(self):
        for blocked in ("Clinical Procedure Template", "Healthcare Practitioner", "disabled"):
            with self.subTest(blocked=blocked):
                self.setUp()
                def blocked_doc(doctype, name, **kwargs):
                    doc = self.get_doc(doctype, name, **kwargs)
                    if doctype == blocked:
                        doc.check_permission.side_effect = PermissionError("read denied")
                    if doctype == "Clinical Procedure Template" and blocked == "disabled":
                        doc.disabled = 1
                    return doc
                self.gateway.frappe.get_doc.side_effect = blocked_doc
                with self.assertRaises((LinkedEncounterError, PermissionError)):
                    submit_locked_encounter(self.gateway, self.appointment, self.encounter,
                                            self.context, "ENC-1", "enc-v1")
                self.gateway._submit_linked_encounter_native.assert_not_called()

    def test_locked_template_must_match_native_transaction_snapshot(self):
        def stale_doc(doctype, name, **kwargs):
            doc = self.get_doc(doctype, name, **kwargs)
            if doctype == "Clinical Procedure Template" and not kwargs.get("for_update"):
                doc.modified = "template-older"
            return doc
        self.gateway.frappe.get_doc.side_effect = stale_doc
        with self.assertRaisesRegex(LinkedEncounterError, "procedure template changed"):
            submit_locked_encounter(self.gateway, self.appointment, self.encounter,
                                    self.context, "ENC-1", "enc-v1")
        self.gateway._submit_linked_encounter_native.assert_not_called()

    def test_persisted_service_request_referral_must_match_row(self):
        self.add_second_orders()
        self.successful_submit()
        self.order_overrides["Service Request"] = {
            "referred_to_practitioner": "DOC-2",
        }
        # Simulate request-owned commit/rollback with an offline transaction.
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE encounter (docstatus INTEGER)")
            db.execute("CREATE TABLE orders (name TEXT)")
            db.execute("INSERT INTO encounter VALUES (0)")
            db.commit()

            def stage_native_changes():
                self.native_submit()
                db.execute("UPDATE encounter SET docstatus = 1")
                db.executemany("INSERT INTO orders VALUES (?)",
                               [("MR-1",), ("MR-2",), ("SR-1",), ("SR-2",)])
            self.encounter.submit.side_effect = stage_native_changes
            with self.assertRaisesRegex(LinkedEncounterError, "issued order readback mismatch"):
                with db:
                    submit_locked_encounter(
                        self.gateway, self.appointment, self.encounter,
                        self.context, "ENC-1", "enc-v1",
                    )
            self.assertEqual(db.execute("SELECT docstatus FROM encounter").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM orders").fetchone(), (0,))
        self.gateway._submit_linked_encounter_native.assert_called_once_with(
            self.encounter
        )
        self.gateway.frappe.db.commit.assert_not_called()

    def test_empty_procedure_referral_persists_and_reads_back_empty(self):
        self.procedure.practitioner = None
        self.successful_submit()
        self.order_overrides["Service Request"] = {
            "referred_to_practitioner": None,
        }
        self.assertIs(
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            ),
            self.encounter,
        )
        self.encounter.docstatus = 0
        self.encounter.status = "In Progress"
        self.encounter.modified = "enc-v1"
        self.medication.medication_request = None
        self.procedure.service_request = None
        self.gateway._submit_linked_encounter_native.reset_mock()
        self.successful_submit()
        self.order_overrides["Service Request"] = {
            "referred_to_practitioner": "DOC-1",
        }
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )

    def test_persisted_procedure_membership_and_metadata_are_verified(self):
        def change_parent(doc):
            doc.procedure_prescription[0].parent = "ENC-OTHER"
        def change_parentfield(doc):
            doc.procedure_prescription[0].parentfield = "drug_prescription"
        def change_name(doc):
            doc.procedure_prescription[0].procedure_name = "Other peel"
        def change_referral(doc):
            doc.procedure_prescription[0].practitioner = "DOC-2"
        def change_care_type(doc):
            doc.procedure_prescription[0].patient_care_type = "OTHER-CARE"
        def drop_link(doc):
            doc.procedure_prescription[0].service_request = None
        def duplicate_row(doc):
            duplicate = copy.deepcopy(doc.procedure_prescription[0])
            duplicate.name = "PROC-1"
            doc.procedure_prescription.append(duplicate)
        for mutate in (
            change_parent, change_parentfield, change_name, change_referral,
            change_care_type, drop_link, duplicate_row,
        ):
            with self.subTest(mutation=mutate.__name__):
                self.setUp()
                self.successful_submit()
                self.persisted_with(mutate)
                with self.assertRaises(LinkedEncounterError):
                    submit_locked_encounter(
                        self.gateway, self.appointment, self.encounter,
                        self.context, "ENC-1", "enc-v1",
                    )
                self.gateway._submit_linked_encounter_native.assert_called_once_with(
                    self.encounter
                )

    def test_persisted_duplicate_procedure_order_links_deny(self):
        self.add_second_orders()
        self.successful_submit()
        def duplicate_links(doc):
            doc.procedure_prescription[1].service_request = "SR-1"
        self.persisted_with(duplicate_links)
        with self.assertRaises(LinkedEncounterError):
            submit_locked_encounter(
                self.gateway, self.appointment, self.encounter,
                self.context, "ENC-1", "enc-v1",
            )
        self.gateway._submit_linked_encounter_native.assert_called_once_with(
            self.encounter
        )

    def test_issue_capability_checks_native_procedure_rows_without_exposing_extras(self):
        self.gateway.setting.return_value = True
        projection = {
            "encounter": {"id": "ENC-1", "modified": "enc-v1", "docstatus": 0},
            "medications": {
                "state": "available", "complete": True,
                "items": [{"supported": True, "medication_request": None}],
            },
            "procedures": {
                "state": "available", "complete": True,
                "items": [{"id": "PROC-1", "procedure": self.procedure.procedure,
                           "issued": False}],
            },
        }
        self.assertTrue(issue_capability(self.gateway, self.encounter, projection))
        for field, value in (("department", "D1"), ("date", date(2026, 11, 29)),
                             ("procedure_name", "Other"), ("practitioner", "DOC-2")):
            with self.subTest(field=field):
                original = getattr(self.procedure, field, None)
                setattr(self.procedure, field, value)
                self.assertFalse(issue_capability(self.gateway, self.encounter, projection))
                setattr(self.procedure, field, original)
        self.assertFalse(any(call.kwargs for call in self.gateway.frappe.get_doc.call_args_list))
