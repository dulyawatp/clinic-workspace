"""Fixture-only tests for one explicitly selected posted invoice."""

import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from clinic_ui.core.epoch import session_epoch
from clinic_ui.core.policy import SessionView
from clinic_ui.endpoints import cashier_appointment_billing as endpoint, production_read
from clinic_ui.runtime import cashier_posted_charges as runtime
from clinic_ui.runtime.frappe_gateway import Gateway


ACTOR = "cashier@example.test"
VISIT = {"appointment": "APT-1", "ref": "opaque-visit"}


def document(doctype, name, **fields):
    return SimpleNamespace(doctype=doctype, name=name, **fields)


def item(name, ref_type="Patient Appointment", ref="APT-1", item_code="ITEM-C", **fields):
    values = {
        "parent": "INV-1", "parenttype": "Sales Invoice", "parentfield": "items",
        "reference_dt": ref_type, "reference_dn": ref, "item_code": item_code,
        "qty": 2, "rate": Decimal("137.05"), "amount": Decimal("274.01"),
        "discount_percentage": 8, "discount_amount": Decimal("12.34"),
    }
    values.update(fields)
    return document("Sales Invoice Item", name, **values)


def prescription(name, request):
    return document(
        "Lab Prescription", name, parent="ENC-1", parenttype="Patient Encounter",
        parentfield="lab_test_prescription", lab_test_code="TPL-LAB",
        service_request=request, observation_template=None,
    )


class Meta:
    def __init__(self, doctype, fields):
        self.fields = [
            SimpleNamespace(fieldname=name, fieldtype=kind, options=options, permlevel=0)
            for name, kind, options in fields
        ]
        self.doctype = doctype
        self.masked = set()

    def get_field(self, name):
        return next((field for field in self.fields if field.fieldname == name), None)

    def get_permlevel_access(self, ptype, parenttype=None, *, user):
        assert ptype == "read" and user == ACTOR
        if self.doctype in ("Sales Invoice Item", "Lab Prescription", "Procedure Prescription", "Drug Prescription"):
            assert parenttype == {
                "Sales Invoice Item": "Sales Invoice", "Lab Prescription": "Patient Encounter",
                "Procedure Prescription": "Patient Encounter",
                "Drug Prescription": "Patient Encounter",
            }[self.doctype]
        return [0]

    def get_masked_fields(self, parenttype=None):
        return [self.get_field(name) for name in self.masked]


class ReadFrappe:
    def __init__(self, invoice, encounter, request, template):
        self.session = SimpleNamespace(user=ACTOR)
        self.docs = {
            (doc.doctype, doc.name): doc for doc in [
                invoice, encounter, request, template,
                document(
                    "Patient Appointment", "APT-1", patient="PAT-PRIVATE", company="CO-1",
                    template_dt=None, template_dn=None,
                ),
                document("Patient", "PAT-PRIVATE", customer="CUST-PRIVATE"),
                document("Customer", "CUST-PRIVATE"),
            ]
        }
        fields = {
            "Sales Invoice": (
                "patient customer company status is_return return_against items currency "
                "net_total total_taxes_and_charges grand_total outstanding_amount"
            ),
            "Sales Invoice Item": (
                "reference_dt reference_dn item_code qty rate amount discount_percentage discount_amount"
            ),
            "Patient Appointment": "patient company template_dt template_dn",
            "Patient": "customer",
            "Customer": "",
            "Patient Encounter": "appointment patient company lab_test_prescription procedure_prescription drug_prescription",
            "Service Request": "patient company source_doc order_group template_dt template_dn quantity",
            "Lab Prescription": "service_request lab_test_code observation_template",
            "Lab Test Template": "item",
            "Procedure Prescription": "service_request procedure no_of_sessions",
            "Clinical Procedure Template": "item consume_stock",
            "Medication Request": "patient company order_group medication_item",
            "Drug Prescription": "medication_request drug_code",
        }
        typed = {
            ("Sales Invoice", "patient"): ("Link", "Patient"),
            ("Sales Invoice", "items"): ("Table", "Sales Invoice Item"),
            ("Sales Invoice Item", "reference_dt"): ("Link", "DocType"),
            ("Sales Invoice Item", "reference_dn"): ("Dynamic Link", "reference_dt"),
            ("Patient Encounter", "procedure_prescription"): ("Table", "Procedure Prescription"),
            ("Procedure Prescription", "procedure"): ("Link", "Clinical Procedure Template"),
            ("Procedure Prescription", "service_request"): ("Data", None),
            ("Procedure Prescription", "no_of_sessions"): ("Int", None),
            ("Service Request", "quantity"): ("Int", None),
            ("Clinical Procedure Template", "item"): ("Link", "Item"),
            ("Clinical Procedure Template", "consume_stock"): ("Check", None),
            ("Patient Encounter", "drug_prescription"): ("Table", "Drug Prescription"),
            ("Medication Request", "order_group"): ("Link", "Patient Encounter"),
            ("Medication Request", "medication_item"): ("Link", "Item"),
            ("Drug Prescription", "medication_request"): ("Data", None),
            ("Drug Prescription", "drug_code"): ("Link", "Item"),
        }
        self.metas = {
            doctype: Meta(doctype, [
                (name, *typed.get((doctype, name), ("Data", None))) for name in names.split()
            ])
            for doctype, names in fields.items()
        }
        self.denied = set()
        self.encounters = [{"name": "ENC-1"}]
        self.appointments = [{"name": "APT-1"}]
        self.list_calls = []
        self.doc_calls = []

    def get_meta(self, doctype):
        return self.metas[doctype]

    def get_doc(self, doctype, name):
        self.doc_calls.append((doctype, name))
        return self.docs[(doctype, name)]

    def has_permission(self, doctype, ptype, doc, user):
        assert ptype == "read" and user == ACTOR and doc.doctype == doctype
        return (doctype, doc.name) not in self.denied

    def get_list(self, doctype, *, filters, fields, limit_page_length):
        self.list_calls.append((doctype, filters))
        assert fields == ["name"] and limit_page_length == 2
        if doctype == "Patient Appointment":
            assert filters == {"name": "APT-1"}
            return self.appointments[:limit_page_length]
        assert doctype == "Patient Encounter"
        assert filters == {"appointment": "APT-1", "docstatus": 1}
        return self.encounters[:limit_page_length]


class _InvoiceFixture(unittest.TestCase):
    def setUp(self):
        self.consult = item("ROW-1")
        self.lab = item("ROW-2", "Service Request", "SR-1", "ITEM-LAB")
        self.invoice = document(
            "Sales Invoice", "INV-1", docstatus=1, status="Partly Paid",
            is_return=0, return_against=None, patient="PAT-PRIVATE",
            customer="CUST-PRIVATE", company="CO-1", currency="THB",
            net_total=Decimal("263.33"), total_taxes_and_charges=Decimal("7.41"),
            grand_total=Decimal("272.18"), outstanding_amount=Decimal("11.25"),
            items=[self.consult],
        )
        self.encounter = document(
            "Patient Encounter", "ENC-1", docstatus=1, appointment="APT-1",
            patient="PAT-PRIVATE", company="CO-1",
            lab_test_prescription=[prescription("LAB-ROW-1", "SR-1")],
        )
        self.request = document(
            "Service Request", "SR-1", docstatus=1, patient="PAT-PRIVATE", company="CO-1",
            source_doc="Patient Encounter", order_group="ENC-1", template_dt="Lab Test Template",
            template_dn="TPL-LAB", billing_status="Invoiced",
        )
        self.template = document("Lab Test Template", "TPL-LAB", item="ITEM-LAB")
        self.frappe = ReadFrappe(self.invoice, self.encounter, self.request, self.template)
        self.gateway = Gateway(self.frappe)

    def read(self, invoice="INV-1", visit=VISIT):
        return runtime.read_posted_charges(self.gateway, visit, invoice)


class PostedChargesTests(_InvoiceFixture):
    def test_partial_visit_invoice_without_header_link_returns_stored_single_invoice_facts(self):
        # Encounter has a lab order. This selected consult invoice does not cover it.
        self.assertFalse(hasattr(self.invoice, "appointment"))
        self.assertEqual(
            self.read(),
            {
                "scope": "single_invoice",
                "currency": "THB",
                "net_total": 263.33,
                "taxes_and_charges": 7.41,
                "grand_total": 272.18,
                "outstanding_amount": 11.25,
                "lines": [{
                    "kind": "consultation", "item_code": "ITEM-C",
                    "qty": 2.0, "rate": 137.05, "amount": 274.01,
                    "discount_percentage": 8.0, "discount_amount": 12.34,
                }],
            },
        )
        self.assertEqual(self.frappe.list_calls, [])
        self.assertEqual(
            {doctype for doctype, _ in self.frappe.doc_calls},
            {"Patient Appointment", "Patient", "Customer", "Sales Invoice"},
        )

    def test_consult_anchor_with_exact_lab_request_and_unique_child_is_readable(self):
        self.invoice.items.append(self.lab)
        result = self.read()
        self.assertIsNotNone(result)
        self.assertEqual([line["kind"] for line in result["lines"]], ["consultation", "lab"])
        self.assertEqual(result["grand_total"], 272.18)
        self.assertEqual(result["lines"][1]["item_code"], "ITEM-LAB")
        self.assertNotIn("SR-1", repr(result))

    def test_same_item_and_price_under_sibling_appointment_reference_is_rejected(self):
        self.invoice.items.append(item("ROW-2", ref="APT-2"))
        self.assertIsNone(self.read())

    def test_same_item_sibling_lab_cannot_be_included_even_with_target_consult(self):
        self.invoice.items.append(self.lab)
        self.encounter.appointment = "APT-2"
        self.frappe.encounters = []
        self.assertIsNone(self.read())

    def test_lab_only_invoice_does_not_have_required_direct_visit_anchor(self):
        self.invoice.items = [self.lab]
        self.assertIsNone(self.read())
        self.assertEqual(self.frappe.list_calls, [])

    def test_procedure_appointment_reference_does_not_prove_consultation(self):
        appointment = self.frappe.docs[("Patient Appointment", "APT-1")]
        appointment.template_dt = "Clinical Procedure Template"
        appointment.template_dn = "PROC-TPL"
        self.assertIsNone(self.read())

    def test_appointment_type_template_can_still_prove_direct_consultation(self):
        appointment = self.frappe.docs[("Patient Appointment", "APT-1")]
        appointment.template_dt = "Appointment Type"
        appointment.template_dn = "APPT-TPL"
        self.assertIsNotNone(self.read())

    def test_optional_appointment_link_must_corroborate_child_references(self):
        self.frappe.metas["Sales Invoice"].fields.append(SimpleNamespace(
            fieldname="custom_visit", fieldtype="Link", options="Patient Appointment", permlevel=0,
        ))
        self.invoice.custom_visit = "APT-1"
        self.assertIsNotNone(self.read())
        self.invoice.custom_visit = "APT-2"
        self.assertIsNone(self.read())
        self.invoice.custom_visit = "APT-1"
        self.frappe.metas["Sales Invoice"].masked.add("custom_visit")
        self.assertIsNone(self.read())

    def test_denied_invoice_child_fields_refuse_whole_invoice(self):
        for field in ("reference_dn", "item_code", "discount_amount", "amount"):
            with self.subTest(field=field):
                self.frappe.metas["Sales Invoice Item"].masked = {field}
                self.assertIsNone(self.read())

    def test_row_permission_denial_refuses_entire_invoice(self):
        self.invoice.items.append(self.lab)
        self.frappe.denied.add(("Sales Invoice Item", "ROW-2"))
        self.assertIsNone(self.read())

    def test_lab_source_field_or_child_denial_refuses_entire_invoice(self):
        self.invoice.items.append(self.lab)
        self.frappe.metas["Lab Prescription"].masked.add("service_request")
        self.assertIsNone(self.read())
        self.frappe.metas["Lab Prescription"].masked.clear()
        self.frappe.denied.add(("Lab Prescription", "LAB-ROW-1"))
        self.assertIsNone(self.read())

    def test_masked_encounter_binding_is_not_used_to_discover_encounters(self):
        self.invoice.items.append(self.lab)
        self.frappe.metas["Patient Encounter"].masked.add("appointment")
        self.assertIsNone(self.read())
        self.assertEqual(self.frappe.list_calls, [])

    def test_unreadable_source_or_invoice_is_unavailable(self):
        self.invoice.items.append(self.lab)
        for key in self.frappe.docs:
            with self.subTest(document=key):
                self.frappe.denied = {key}
                self.assertIsNone(self.read())

    def test_duplicate_encounters_and_duplicate_prescriptions_are_ambiguous(self):
        self.invoice.items.append(self.lab)
        self.frappe.encounters.append({"name": "ENC-2"})
        self.assertIsNone(self.read())
        self.frappe.encounters.pop()
        self.encounter.lab_test_prescription.append(prescription("LAB-ROW-2", "SR-1"))
        self.assertIsNone(self.read())

    def test_empty_missing_unlinked_or_unknown_item_cannot_be_omitted(self):
        for items in (
            [], None, [self.consult, item("ROW-2", ref=None)],
            [self.consult, item("ROW-2", ref_type="Clinical Procedure", ref="PROC-1")],
            [self.consult, item("ROW-2", ref_type="Service Request", ref="SR-MISSING")],
            [self.consult, item("ROW-2", parent="INV-2")],
        ):
            with self.subTest(items=items):
                self.invoice.items = items
                self.assertIsNone(self.read())

    def test_draft_cancelled_and_return_invoices_fail_closed(self):
        for field, value in (
            ("docstatus", 0), ("docstatus", 2), ("status", "Cancelled"),
            ("is_return", 1), ("return_against", "INV-0"), ("status", "Return"),
        ):
            with self.subTest(field=field, value=value):
                original = getattr(self.invoice, field)
                setattr(self.invoice, field, value)
                self.assertIsNone(self.read())
                setattr(self.invoice, field, original)

    def test_crossed_invoice_header_fails_even_with_exact_consult_reference(self):
        for field in ("patient", "customer", "company"):
            with self.subTest(field=field):
                original = getattr(self.invoice, field)
                setattr(self.invoice, field, "OTHER")
                self.assertIsNone(self.read())
                setattr(self.invoice, field, original)

    def test_lab_template_item_and_request_provenance_must_match(self):
        self.invoice.items.append(self.lab)
        for doc, field, value in (
            (self.template, "item", "WRONG-ITEM"), (self.request, "docstatus", 0),
            (self.request, "source_doc", "Patient Appointment"),
            (self.request, "company", "OTHER"),
            (self.request, "order_group", "ENC-OTHER"),
            (self.encounter, "appointment", "APT-2"),
            (self.encounter.lab_test_prescription[0], "lab_test_code", "TPL-OTHER"),
        ):
            with self.subTest(field=field, value=value):
                original = getattr(doc, field)
                setattr(doc, field, value)
                self.assertIsNone(self.read())
                setattr(doc, field, original)

    def test_missing_native_amount_is_unavailable_not_zero(self):
        self.invoice.outstanding_amount = None
        self.assertIsNone(self.read())
        self.invoice.outstanding_amount = 0
        result = self.read()
        self.assertIsNotNone(result)
        self.assertEqual(result["outstanding_amount"], 0)
        self.assertNotIn("paid_amount", result)

    def test_missing_explicit_selection_does_not_discover_invoices(self):
        self.assertIsNone(self.read(invoice=None))
        self.assertEqual(self.frappe.doc_calls, [])
        self.assertEqual(self.frappe.list_calls, [])


class _ProcedureFixture(_InvoiceFixture):
    def setUp(self):
        super().setUp()
        self.procedure = item(
            "ROW-3", "Service Request", "SR-PROC", "ITEM-PROC",
            qty=1, amount=Decimal("131.02"),
        )
        self.invoice.items.extend((self.lab, self.procedure))
        self.child = document(
            "Procedure Prescription", "PROC-ROW", parent="ENC-1", parenttype="Patient Encounter",
            parentfield="procedure_prescription", procedure="PROC-TPL",
            service_request="SR-PROC", no_of_sessions=5,
        )
        self.encounter.procedure_prescription = [self.child]
        self.proc_request = document(
            "Service Request", "SR-PROC", docstatus=1, patient="PAT-PRIVATE", company="CO-1",
            source_doc="Patient Encounter", order_group="ENC-1", template_dt="Clinical Procedure Template",
            template_dn="PROC-TPL", quantity=5, qty_invoiced=3, billing_status="Partly Invoiced",
        )
        self.proc_template = document(
            "Clinical Procedure Template", "PROC-TPL", item="ITEM-PROC", consume_stock=0,
        )
        for doc in (self.proc_request, self.proc_template):
            self.frappe.docs[(doc.doctype, doc.name)] = doc


class PostedProcedureTests(_ProcedureFixture):
    def test_consult_lab_and_procedure_on_exact_encounter_keep_stored_invoice_values(self):
        result = self.read()
        self.assertIsNotNone(result)
        self.assertEqual(
            [(line["kind"], line["item_code"], line["rate"]) for line in result["lines"]],
            [("consultation", "ITEM-C", 137.05), ("lab", "ITEM-LAB", 137.05),
             ("procedure", "ITEM-PROC", 137.05)],
        )
        self.assertEqual(result["lines"][2]["qty"], 1)
        self.assertEqual(result["lines"][2]["amount"], 131.02)
        self.assertEqual(result["grand_total"], 272.18)
        self.assertNotIn("PROC-TPL", repr(result))
        self.assertNotIn("SR-PROC", repr(result))

    def test_procedure_order_quantity_checks_do_not_use_remaining_sessions(self):
        self.invoice.items.remove(self.lab)
        before = self.read()
        self.assertIsNotNone(before)
        self.proc_request.qty_invoiced = 5
        self.proc_request.billing_status = "Invoiced"
        self.assertEqual(self.read(), before)
        for value in (1.5, 0, 6):
            with self.subTest(qty=value):
                self.procedure.qty = value
                self.assertIsNone(self.read())
        self.procedure.qty = 1
        self.child.no_of_sessions = 4
        self.assertIsNone(self.read())

    def test_equal_price_swapped_lab_and_procedure_references_are_not_attributed(self):
        self.procedure.reference_dn, self.lab.reference_dn = self.lab.reference_dn, self.procedure.reference_dn
        self.assertIsNone(self.read())

    def test_procedure_must_be_from_exact_encounter_patient_and_company(self):
        for field, value in (
            ("order_group", "ENC-OTHER"), ("patient", "PAT-OTHER"), ("company", "OTHER"),
            ("docstatus", 0), ("source_doc", "Patient Appointment"), ("template_dn", "TPL-LAB"),
        ):
            with self.subTest(field=field):
                original = getattr(self.proc_request, field)
                setattr(self.proc_request, field, value)
                self.assertIsNone(self.read())
                setattr(self.proc_request, field, original)

    def test_masked_procedure_provenance_or_denied_child_blocks_whole_invoice(self):
        for doctype, field in (
            ("Patient Encounter", "procedure_prescription"), ("Procedure Prescription", "service_request"),
            ("Procedure Prescription", "no_of_sessions"), ("Service Request", "quantity"),
            ("Clinical Procedure Template", "consume_stock"), ("Clinical Procedure Template", "item"),
        ):
            with self.subTest(doctype=doctype, field=field):
                self.frappe.metas[doctype].masked.add(field)
                self.assertIsNone(self.read())
                self.frappe.metas[doctype].masked.clear()
        for key in (
            ("Procedure Prescription", "PROC-ROW"), ("Service Request", "SR-PROC"),
            ("Clinical Procedure Template", "PROC-TPL"),
        ):
            with self.subTest(document=key):
                self.frappe.denied = {key}
                self.assertIsNone(self.read())

    def test_duplicate_procedure_children_or_invoice_request_lines_are_ambiguous(self):
        duplicate = document(
            "Procedure Prescription", "PROC-DUP", parent="ENC-1", parenttype="Patient Encounter",
            parentfield="procedure_prescription", procedure="PROC-TPL", service_request="SR-PROC",
            no_of_sessions=5,
        )
        self.encounter.procedure_prescription.append(duplicate)
        self.assertIsNone(self.read())
        self.encounter.procedure_prescription.pop()
        self.invoice.items.append(item("ROW-4", "Service Request", "SR-PROC", "ITEM-PROC", qty=1))
        self.assertIsNone(self.read())

    def test_stock_consumption_or_separate_consumable_line_is_not_double_counted(self):
        self.proc_template.consume_stock = 1
        self.assertIsNone(self.read())
        self.proc_template.consume_stock = 0
        for ref_type in ("Clinical Procedure", "Medication Request"):
            with self.subTest(ref_type=ref_type):
                self.invoice.items.append(item("ROW-4", ref_type, "CP-1", "ITEM-PROC"))
                self.assertIsNone(self.read())
                self.invoice.items.pop()


class PostedMedicationTests(_ProcedureFixture):
    def setUp(self):
        super().setUp()
        self.medication = item(
            "ROW-4", "Medication Request", "MR-1", "ITEM-MED", qty=4, amount=Decimal("158.71"),
        )
        self.invoice.items.append(self.medication)
        self.drug_child = document(
            "Drug Prescription", "DRUG-ROW", parent="ENC-1", parenttype="Patient Encounter",
            parentfield="drug_prescription", medication_request="MR-1", drug_code="ITEM-MED",
            dosage="PRIVATE-DOSAGE",
        )
        self.encounter.drug_prescription = [self.drug_child]
        # Stock MR lacks source_doc; its order_group already links to Patient Encounter.
        self.med_request = document(
            "Medication Request", "MR-1", docstatus=1, patient="PAT-PRIVATE", company="CO-1",
            order_group="ENC-1", medication_item="ITEM-MED", quantity=15, qty_invoiced=11,
            dosage="PRIVATE-DOSAGE",
        )
        self.frappe.docs[("Medication Request", "MR-1")] = self.med_request

    def test_mixed_supported_families_project_stored_medication_not_prescription_balance(self):
        result = self.read()
        self.assertIsNotNone(result)
        self.assertEqual(
            [(line["kind"], line["item_code"]) for line in result["lines"]],
            [("consultation", "ITEM-C"), ("lab", "ITEM-LAB"), ("procedure", "ITEM-PROC"),
             ("medication", "ITEM-MED")],
        )
        self.assertEqual(result["lines"][3]["qty"], 4)
        self.assertEqual(result["lines"][3]["amount"], 158.71)
        self.assertEqual(result["grand_total"], 272.18)
        self.med_request.qty_invoiced = 15
        self.assertEqual(self.read(), result)
        for private in ("MR-1", "DRUG-ROW", "PRIVATE-DOSAGE", "dispensed", "paid_amount"):
            self.assertNotIn(private, repr(result))

    def test_medication_item_code_alone_cannot_attribute_a_generic_or_unissued_line(self):
        self.medication.reference_dt = self.medication.reference_dn = None
        self.assertIsNone(self.read())
        self.medication.reference_dt = "Medication Request"
        self.medication.reference_dn = "MR-1"
        self.med_request.docstatus = 0
        self.assertIsNone(self.read())

    def test_equal_price_and_item_cannot_substitute_medication_from_other_visit(self):
        sibling = document(
            "Medication Request", "MR-OTHER", docstatus=1, patient="PAT-PRIVATE", company="CO-1",
            order_group="ENC-OTHER", medication_item="ITEM-MED",
        )
        self.frappe.docs[("Medication Request", "MR-OTHER")] = sibling
        self.medication.reference_dn = "MR-OTHER"
        self.assertIsNone(self.read())

    def test_medication_requires_exact_patient_company_and_child_item(self):
        for doc, field, value in (
            (self.med_request, "patient", "OTHER"), (self.med_request, "company", "OTHER"),
            (self.med_request, "medication_item", "ITEM-WRONG"),
            (self.drug_child, "medication_request", "MR-OTHER"),
            (self.drug_child, "drug_code", "ITEM-WRONG"),
        ):
            with self.subTest(field=field):
                original = getattr(doc, field)
                setattr(doc, field, value)
                self.assertIsNone(self.read())
                setattr(doc, field, original)

    def test_medication_requires_unmasked_fields_and_actor_read_rights(self):
        for doctype, field in (
            ("Patient Encounter", "drug_prescription"), ("Medication Request", "order_group"),
            ("Medication Request", "medication_item"), ("Drug Prescription", "medication_request"),
            ("Drug Prescription", "drug_code"),
        ):
            with self.subTest(doctype=doctype, field=field):
                self.frappe.metas[doctype].masked = {field}
                self.assertIsNone(self.read())
                self.frappe.metas[doctype].masked.clear()
        for key in (("Medication Request", "MR-1"), ("Drug Prescription", "DRUG-ROW")):
            with self.subTest(document=key):
                self.frappe.denied = {key}
                self.assertIsNone(self.read())

    def test_duplicate_medication_child_or_charge_is_not_attributed(self):
        duplicate = document(
            "Drug Prescription", "DUP", parent="ENC-1", parenttype="Patient Encounter",
            parentfield="drug_prescription", medication_request="MR-1", drug_code="ITEM-MED",
        )
        self.encounter.drug_prescription.append(duplicate)
        self.assertIsNone(self.read())
        self.encounter.drug_prescription.pop()
        self.invoice.items.append(item("ROW-5", "Medication Request", "MR-1", "ITEM-MED"))
        self.assertIsNone(self.read())

    def test_aggregate_consumable_amount_on_procedure_is_not_historical_invoice_item_proof(self):
        self.frappe.docs[("Clinical Procedure", "CP-1")] = document(
            "Clinical Procedure", "CP-1", docstatus=1, patient="PAT-PRIVATE", company="CO-1",
            prescription="PROC-ROW", procedure_template="PROC-TPL", status="Completed",
            consume_stock=1, invoice_separately_as_consumables=1, consumption_invoiced=1,
            consumable_total_amount=Decimal("137.05"),
        )
        self.invoice.items.append(item("ROW-5", "Clinical Procedure", "CP-1", "AGGREGATE-ITEM"))
        self.assertIsNone(self.read())
        self.assertNotIn(("Clinical Procedure", "CP-1"), self.frappe.doc_calls)


class PostedEndpointTests(_InvoiceFixture):
    def setUp(self):
        super().setUp()
        site = "marley-sit.local"
        sid = "sid-1"
        secret = "s" * 40
        self.frappe.local = SimpleNamespace(
            site=site,
            request=SimpleNamespace(
                headers={
                    "X-Clinic-Workspace": "CAS",
                    "X-Clinic-Session-Epoch": session_epoch(secret.encode(), site, sid),
                },
                cookies={"sid": sid},
            ),
        )
        self.frappe.get_site_path = lambda _directory: "/test/private"
        settings = {
            production_read.ENABLED: True,
            "clinic_ui_production_site": site,
            "clinic_ui_production_marker_sha256": "marker",
            "clinic_ui_production_role_map": {"CAS": ["Cashier"], "DOC": ["Doctor"]},
            "clinic_ui_production_epoch_secret": secret,
        }
        self.gateway.setting = settings.get
        self.gateway.fresh_user_roles = Mock(return_value=("Cashier", "Doctor"))
        self.gateway.deny = Mock(side_effect=PermissionError("denied"))
        self.gateway.csrf_token_valid = Mock(return_value=False)
        self.gateway.native_finance_can_write = Mock(return_value=False)
        patches = (
            patch.object(Gateway, "current_session", new_callable=PropertyMock, return_value=SessionView(
                sid=sid, user=ACTOR, full_name="Cashier", enabled=True, roles=("Cashier", "Doctor"),
            )),
            patch.object(production_read.production_enrollment, "verify_production_enrollment", return_value=True),
            patch.object(production_read, "patient_ref_key", return_value=b"key"),
        )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def posted(self, invoice="INV-1"):
        return endpoint.posted(self.gateway, invoice)

    def test_no_header_get_uses_exact_native_appointment_and_returns_no_identifiers(self):
        with patch("clinic_ui.endpoints.appointments.resolve_read",
                   side_effect=AssertionError("native reference must not resolve as alias")) as resolve:
            result = self.posted()
        resolve.assert_not_called()
        self.assertEqual(result, {"state": "ready", **self.read()})
        for identifier in ("INV-1", "APT-1", "PAT-PRIVATE", "CUST-PRIVATE"):
            self.assertNotIn(identifier, repr(result))
        self.assertEqual(self.frappe.list_calls, [("Patient Appointment", {"name": "APT-1"})])
        self.assertEqual(self.frappe.local.response_headers["Cache-Control"], "no-store")
        self.gateway.csrf_token_valid.assert_not_called()
        self.gateway.native_finance_can_write.assert_not_called()

    def test_missing_or_denied_invoice_is_indistinguishable(self):
        missing = self.posted("INV-MISSING")
        self.frappe.denied.add(("Sales Invoice", "INV-1"))
        self.assertEqual(self.posted(), missing)
        self.assertEqual(missing, {"state": "unavailable"})
        self.assertEqual(self.frappe.list_calls, [])

    def test_invalid_identifier_does_not_read_any_document(self):
        for value in (None, [], True, " INV-1"):
            with self.subTest(value=value):
                self.assertEqual(self.posted(value), {"state": "unavailable"})
        self.assertEqual(self.frappe.doc_calls, [])

    def test_requires_current_enrolled_cashier_before_any_document_read(self):
        headers = self.frappe.local.request.headers
        for key, bad in (("X-Clinic-Workspace", "DOC"), ("X-Clinic-Session-Epoch", "stale")):
            with self.subTest(key=key):
                original = headers[key]
                headers[key] = bad
                with self.assertRaises(PermissionError):
                    self.posted()
                headers[key] = original
        self.frappe.local.request.cookies["sid"] = "other"
        with self.assertRaises(PermissionError):
            self.posted()
        self.assertEqual(self.frappe.doc_calls, [])

    def test_requires_native_appointment_list_membership_and_document_acl(self):
        self.frappe.appointments = []
        self.assertEqual(self.posted(), {"state": "unavailable"})
        self.assertNotIn(("Patient Appointment", "APT-1"), self.frappe.doc_calls)
        self.frappe.appointments = [{"name": "APT-1"}]
        self.frappe.denied.add(("Patient Appointment", "APT-1"))
        self.assertEqual(self.posted(), {"state": "unavailable"})

    def test_duplicate_or_cross_visit_direct_anchors_do_not_reauthorize_any_appointment(self):
        for appointment in ("APT-1", "APT-2"):
            with self.subTest(appointment=appointment):
                self.invoice.items = [self.consult, item("ROW-2", ref=appointment)]
                self.assertEqual(self.posted(), {"state": "unavailable"})
        self.assertEqual(self.frappe.list_calls, [])

    def test_optional_header_cannot_replace_a_missing_direct_anchor(self):
        self.invoice.appointment = "APT-1"
        self.frappe.metas["Sales Invoice"].fields.append(SimpleNamespace(
            fieldname="appointment", fieldtype="Link", options="Patient Appointment", permlevel=0,
        ))
        self.invoice.items = [self.lab]
        self.assertEqual(self.posted(), {"state": "unavailable"})
        self.assertEqual(self.frappe.list_calls, [])

    def test_unreadable_invoice_row_prohibits_using_a_visible_anchor(self):
        self.invoice.items.append(self.lab)
        self.frappe.denied.add(("Sales Invoice Item", "ROW-2"))
        self.assertEqual(self.posted(), {"state": "unavailable"})
        self.assertEqual(self.frappe.list_calls, [])

    def test_equal_rate_labs_remain_distinguishable_by_stored_item_code(self):
        other_child = prescription("LAB-ROW-2", "SR-2")
        other_child.lab_test_code = "TPL-2"
        self.encounter.lab_test_prescription.append(other_child)
        self.frappe.docs[("Service Request", "SR-2")] = document(
            "Service Request", "SR-2", docstatus=1, patient="PAT-PRIVATE", company="CO-1",
            source_doc="Patient Encounter", order_group="ENC-1",
            template_dt="Lab Test Template", template_dn="TPL-2",
        )
        self.frappe.docs[("Lab Test Template", "TPL-2")] = document(
            "Lab Test Template", "TPL-2", item="ITEM-LAB-2",
        )
        self.invoice.items.extend((self.lab, item("ROW-3", "Service Request", "SR-2", "ITEM-LAB-2")))
        result = self.posted()
        self.assertEqual(result["state"], "ready")
        self.assertEqual(
            [(line["kind"], line.get("item_code"), line["rate"]) for line in result["lines"]],
            [("consultation", "ITEM-C", 137.05), ("lab", "ITEM-LAB", 137.05),
             ("lab", "ITEM-LAB-2", 137.05)],
        )
        for private in ("SR-1", "SR-2", "ENC-1", "LAB-ROW-1", "LAB-ROW-2", "TPL-2"):
            self.assertNotIn(private, repr(result))
        self.frappe.metas["Sales Invoice Item"].masked.add("item_code")
        self.assertEqual(self.posted(), {"state": "unavailable"})

    def test_consult_anchor_does_not_hide_mixed_or_other_visit_lines(self):
        self.invoice.items.append(item("ROW-2", "Clinical Procedure", "PROC-1"))
        self.assertEqual(self.posted(), {"state": "unavailable"})
        self.invoice.items[1] = self.lab
        self.encounter.appointment = "APT-2"
        self.assertEqual(self.posted(), {"state": "unavailable"})
