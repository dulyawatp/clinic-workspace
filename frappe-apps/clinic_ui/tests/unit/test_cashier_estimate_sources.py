import sqlite3
import unittest
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace

from clinic_ui.core.cashier_billing_handoff import BillingHandoff, BillingHandoffRow
from clinic_ui.runtime.cashier_estimate_sources import resolve_sources


STAMP = "2026-04-02 10:30:00"
APPOINTMENT = ("Patient Appointment", "Visit One")
ENCOUNTER = ("Patient Encounter", "Encounter One")
PRACTITIONER = ("Healthcare Practitioner", "Practitioner One")
PATIENT = ("Patient", "Internal Patient")
CUSTOMER = ("Customer", "Customer One")


class SourceDB:
    """Only billing fields exist; reads run against fixture tables."""

    def __init__(self, connection, lab_count):
        self.connection = connection
        self.tables = {}
        self.settings = {
            "enable_free_follow_ups": 0,
            "apply_free_follow_ups_on_encounters": 0,
        }
        insurance = dict(insurance_policy=None, insurance_payor=None, insurance_coverage=None)
        self.add(*APPOINTMENT, patient=PATIENT[1], practitioner=PRACTITIONER[1],
                 company="Clinic One", docstatus=0, status="Closed", invoiced=0,
                 paid_amount=0, ref_sales_invoice=None, modified=STAMP, **insurance)
        self.add(*ENCOUNTER, appointment=APPOINTMENT[1], patient=PATIENT[1],
                 practitioner=PRACTITIONER[1], company="Clinic One", docstatus=1,
                 invoiced=0, modified=STAMP, **insurance)
        self.add(*PRACTITIONER, status="Active", user_id="doctor", op_consulting_charge_item="Consult",
                 op_consulting_charge=Decimal("250.75"), enable_free_follow_ups=0, modified=STAMP)
        self.add(*PATIENT, status="Active", customer=CUSTOMER[1])
        self.add(*CUSTOMER, disabled=0, customer_type="Individual")
        for doctype in ("Fee Validity", "Fee Validity Reference", "Sales Invoice Item"):
            self.table(doctype, ("reference_dt", "reference_dn"))
        self.table("Service Request", (
            "docstatus", "patient", "company", "source_doc", "order_group", "practitioner",
            "template_dt", "template_dn", "quantity", "qty_invoiced", "billing_status",
            "status", "item_code", "insurance_coverage", "modified",
        ))
        self.table("Lab Prescription", (
            "parent", "parenttype", "parentfield", "service_request", "lab_test_code",
            "observation_template", "invoiced",
        ))
        for doctype in ("Procedure Prescription", "Therapy Plan Detail"):
            self.table(doctype, ("parent", "parenttype", "parentfield"))
        self.table("Drug Prescription", (
            "parent", "parenttype", "parentfield", "medication_request",
            "medication", "drug_code",
        ))
        self.table("Medication Request", (
            "order_group", "patient", "company", "status", "docstatus",
        ))
        for index in range(lab_count):
            self.add_lab(index)
        self.patient_reads = []
        self.value_reads = []

    def table(self, doctype, fields):
        self.tables[doctype] = ("name", *fields)
        self.connection.execute(
            f"CREATE TABLE `tab{doctype}` ({', '.join(self.tables[doctype])})"
        )

    def add(self, doctype, name, **fields):
        if doctype not in self.tables:
            self.table(doctype, tuple(fields))
        self.connection.execute(
            f"INSERT INTO `tab{doctype}` ({', '.join(('name', *fields))}) "
            f"VALUES ({', '.join('?' for _ in range(len(fields) + 1))})",
            (name, *(str(value) if isinstance(value, Decimal) else value for value in fields.values())),
        )

    def add_lab(self, index):
        ref, template, item = f"Request {index}", f"Template {index}", f"Lab {index}"
        self.add("Service Request", ref, docstatus=1, patient=PATIENT[1], company="Clinic One",
                 source_doc=ENCOUNTER[0], order_group=ENCOUNTER[1], practitioner=PRACTITIONER[1],
                 template_dt="Lab Test Template", template_dn=template, quantity=1, qty_invoiced=0,
                 billing_status="Pending", status="active-Request Status", item_code=item,
                 insurance_coverage=None, modified=STAMP)
        self.add("Lab Prescription", f"Child {index}", parent=ENCOUNTER[1], parenttype=ENCOUNTER[0],
                 parentfield="lab_test_prescription", service_request=ref, lab_test_code=template,
                 observation_template=None, invoiced=0)
        self.add("Lab Test Template", template, disabled=0, is_billable=1, item=item, modified=STAMP)

    def update(self, source, field, value):
        doctype, name = source
        self.connection.execute(f"UPDATE `tab{doctype}` SET `{field}` = ? WHERE name = ?", (value, name))

    def delete(self, doctype, name):
        self.connection.execute(f"DELETE FROM `tab{doctype}` WHERE name = ?", (name,))

    def get_value(self, doctype, name, fields, *, as_dict, cache):
        if cache or not as_dict:
            raise RuntimeError("expected uncached projected read")
        if doctype == PATIENT[0]:
            self.patient_reads.append((name, set(fields)))
        self.value_reads.append((doctype, name, set(fields)))
        rows = self.sql(
            f"SELECT {', '.join(fields)} FROM `tab{doctype}` WHERE name = %s",
            (name,), as_dict=True,
        )
        if rows and "op_consulting_charge" in rows[0]:
            rows[0]["op_consulting_charge"] = Decimal(rows[0]["op_consulting_charge"])
        return rows[0] if rows else None

    def get_single_value(self, doctype, field, *, cache):
        if doctype != "Healthcare Settings" or cache:
            raise RuntimeError("expected uncached settings read")
        return self.settings[field]

    def sql(self, statement, args, *, as_dict=False):
        cursor = self.connection.execute(statement.replace("%s", "?"), args)
        if as_dict:
            return [dict(zip((column[0] for column in cursor.description), row)) for row in cursor]
        return cursor.fetchall()


class CashierEstimateSourceTests(unittest.TestCase):
    def fixture(self, lab_count=1):
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        db = SourceDB(connection, lab_count)
        rows = [BillingHandoffRow(APPOINTMENT[1], "Consult", "consultation", None, 1, None, "unknown")]
        parts = [APPOINTMENT, ENCOUNTER, PRACTITIONER]
        for index in range(lab_count):
            ref = f"Request {index}"
            rows.append(BillingHandoffRow(ref, f"Lab {index}", "lab", None, 1, "Pending", "snapshot"))
            parts.extend((("Service Request", ref), ("Lab Test Template", f"Template {index}")))
        revision = sha256("\0".join(f"{doctype}\0{name}\0{STAMP}" for doctype, name in sorted(parts)).encode()).hexdigest()
        event = sha256(f"{APPOINTMENT[1]}\0{ENCOUNTER[1]}\0{revision}".encode()).hexdigest()
        handoff = BillingHandoff(
            "example.test", "Clinic One", APPOINTMENT[1], revision, "reprojection-" + event,
            "authorized_reprojection", "doctor", "Clinic One", "CAS_SHARED", "", "", tuple(rows),
        )
        return SimpleNamespace(frappe=SimpleNamespace(db=db)), handoff

    def test_consultation_and_exact_labs_return_internal_invoice_links_and_raw_charge(self):
        for count in (0, 1, 4):
            with self.subTest(count=count):
                gateway, handoff = self.fixture(count)
                self.assertEqual(
                    resolve_sources(gateway, handoff),
                    (PATIENT[1], CUSTOMER[1], Decimal("250.75"), PRACTITIONER[1]),
                )
                self.assertEqual(gateway.frappe.db.patient_reads, [(PATIENT[1], {"customer", "status"})])

    def test_unsupported_children_match_only_exact_encounter_child_scope(self):
        for doctype, parentfield in (
            ("Procedure Prescription", "procedure_prescription"),
            ("Therapy Plan Detail", "therapies"),
        ):
            with self.subTest(doctype=doctype):
                gateway, handoff = self.fixture()
                db = gateway.frappe.db
                db.add(doctype, "Different Parent", parent="Other Encounter",
                       parenttype=ENCOUNTER[0], parentfield=parentfield)
                db.add(doctype, "Different Type", parent=ENCOUNTER[1],
                       parenttype="Other Type", parentfield=parentfield)
                db.add(doctype, "Different Field", parent=ENCOUNTER[1],
                       parenttype=ENCOUNTER[0], parentfield="other_field")
                self.assertIsNotNone(resolve_sources(gateway, handoff))
                db.add(doctype, "Exact Child", parent=ENCOUNTER[1],
                       parenttype=ENCOUNTER[0], parentfield=parentfield)
                self.assertIsNone(resolve_sources(gateway, handoff))

    def test_missing_extra_or_duplicate_source_never_falls_back_to_consultation(self):
        for doctype in ("Service Request", "Lab Prescription"):
            with self.subTest(doctype=doctype):
                gateway, handoff = self.fixture()
                db = gateway.frappe.db
                db.delete(doctype, "Request 0" if doctype == "Service Request" else "Child 0")
                self.assertIsNone(resolve_sources(gateway, handoff))
        gateway, handoff = self.fixture()
        self.assertIsNone(resolve_sources(gateway, replace(handoff, rows=handoff.rows + handoff.rows[1:])))
        self.assertIsNone(resolve_sources(gateway, replace(handoff, rows=handoff.rows[:1])))
        gateway.frappe.db.add_lab(1)
        self.assertIsNone(resolve_sources(gateway, handoff))
        gateway, handoff = self.fixture(2)
        gateway.frappe.db.update(("Lab Prescription", "Child 1"), "service_request", "Request 0")
        self.assertIsNone(resolve_sources(gateway, handoff))

    def test_each_lab_prescription_must_be_explicitly_uninvoiced(self):
        for value in (1, None, "0", 0.0):
            with self.subTest(value=value):
                gateway, handoff = self.fixture(2)
                gateway.frappe.db.update(("Lab Prescription", "Child 1"), "invoiced", value)
                self.assertIsNone(resolve_sources(gateway, handoff))

    def test_rejects_ineligible_or_changed_source_without_disclosing_details(self):
        for source, field, value in (
            (APPOINTMENT, "company", "Other Clinic"),
            (APPOINTMENT, "status", "Open"),
            (APPOINTMENT, "paid_amount", 1),
            (APPOINTMENT, "ref_sales_invoice", "Other Invoice"),
            (ENCOUNTER, "invoiced", 1),
            (ENCOUNTER, "docstatus", 0),
            (ENCOUNTER, "patient", "Other Patient"),
            (ENCOUNTER, "insurance_policy", "Policy"),
            (PATIENT, "status", "Disabled"),
            (PATIENT, "customer", "Missing Customer"),
            (CUSTOMER, "disabled", 1),
            (CUSTOMER, "customer_type", "Company"),
            (PRACTITIONER, "status", "Disabled"),
            (PRACTITIONER, "user_id", "Other Doctor"),
            (PRACTITIONER, "enable_free_follow_ups", 1),
            (("Service Request", "Request 0"), "docstatus", 0),
            (("Service Request", "Request 0"), "source_doc", "Other Source"),
            (("Service Request", "Request 0"), "company", "Other Clinic"),
            (("Service Request", "Request 0"), "qty_invoiced", 1),
            (("Service Request", "Request 0"), "billing_status", "Invoiced"),
            (("Service Request", "Request 0"), "status", "Other Status"),
            (("Service Request", "Request 0"), "quantity", 2),
            (("Service Request", "Request 0"), "practitioner", "Other Practitioner"),
            (("Service Request", "Request 0"), "insurance_coverage", "Coverage"),
            (("Service Request", "Request 0"), "item_code", "Other Item"),
            (("Lab Prescription", "Child 0"), "lab_test_code", "Other Template"),
            (("Lab Prescription", "Child 0"), "observation_template", "Unsupported"),
            (("Lab Test Template", "Template 0"), "disabled", 1),
            (("Lab Test Template", "Template 0"), "modified", "2026-04-02 10:30:01"),
            (PRACTITIONER, "modified", "invalid"),
        ):
            with self.subTest(source=source, field=field):
                gateway, handoff = self.fixture()
                gateway.frappe.db.update(source, field, value)
                self.assertIsNone(resolve_sources(gateway, handoff))

    def test_rejects_wrong_event(self):
        gateway, handoff = self.fixture()
        self.assertIsNone(resolve_sources(gateway, replace(handoff, event_id="reprojection-stale")))

    def test_competing_invoice_matches_exact_doctype_and_source(self):
        for doctype, name in (APPOINTMENT, ENCOUNTER, ("Service Request", "Request 0")):
            with self.subTest(doctype=doctype):
                gateway, handoff = self.fixture()
                db = gateway.frappe.db
                db.add("Sales Invoice Item", "Unrelated", reference_dt="Other Type", reference_dn=name)
                db.add("Sales Invoice Item", "Other Visit", reference_dt=doctype, reference_dn=name + "b")
                self.assertIsNotNone(resolve_sources(gateway, handoff))
                db.add("Sales Invoice Item", "Exact", reference_dt=doctype, reference_dn=name)
                self.assertIsNone(resolve_sources(gateway, handoff))

    def test_rejects_linked_fee_validity_and_enabled_follow_ups(self):
        for field in ("enable_free_follow_ups", "apply_free_follow_ups_on_encounters"):
            with self.subTest(field=field):
                gateway, handoff = self.fixture()
                gateway.frappe.db.settings[field] = 1
                self.assertIsNone(resolve_sources(gateway, handoff))
        for table, (doctype, name) in (("Fee Validity", APPOINTMENT), ("Fee Validity Reference", ENCOUNTER)):
            with self.subTest(table=table):
                gateway, handoff = self.fixture()
                gateway.frappe.db.add(table, "Link", reference_dt=doctype, reference_dn=name)
                self.assertIsNone(resolve_sources(gateway, handoff))

    def test_medication_scope_matches_only_exact_encounter_child_and_order_group(self):
        gateway, handoff = self.fixture()
        db = gateway.frappe.db
        for name, parent, parenttype, parentfield in (
            ("Other Parent", "Other Encounter", ENCOUNTER[0], "drug_prescription"),
            ("Other Type", ENCOUNTER[1], "Other Type", "drug_prescription"),
            ("Other Field", ENCOUNTER[1], ENCOUNTER[0], "other_field"),
        ):
            db.add(
                "Drug Prescription", name, parent=parent, parenttype=parenttype,
                parentfield=parentfield, medication_request="MR-" + name,
                medication="MED-" + name, drug_code="Item " + name,
            )
        db.add(
            "Medication Request", "Other Group", order_group="Other Encounter",
            patient=PATIENT[1], company="Clinic One",
            status="active-Medication Request Status", docstatus=1,
        )
        self.assertIsNotNone(resolve_sources(gateway, handoff))
        db.add(
            "Drug Prescription", "Exact Child", parent=ENCOUNTER[1],
            parenttype=ENCOUNTER[0], parentfield="drug_prescription",
            medication_request="MR-1", medication="MED-1", drug_code="Item 1",
        )
        self.assertIsNone(resolve_sources(gateway, handoff))

        gateway, handoff = self.fixture()
        gateway.frappe.db.add(
            "Medication Request", "MR-1", order_group=ENCOUNTER[1],
            patient=PATIENT[1], company="Clinic One",
            status="active-Medication Request Status", docstatus=1,
        )
        self.assertIsNone(resolve_sources(gateway, handoff))

    def test_legacy_snapshot_missing_medication_child_or_orphan_order_never_falls_back(self):
        gateway, handoff = self.fixture()
        db = gateway.frappe.db
        self.assertIsNotNone(resolve_sources(gateway, handoff))
        db.add(
            "Drug Prescription", "Drug Child 0", parent=ENCOUNTER[1],
            parenttype=ENCOUNTER[0], parentfield="drug_prescription",
            medication_request="MR-0", medication="MED-0", drug_code="Item 0",
        )
        self.assertIsNone(resolve_sources(gateway, handoff))
        self.assertFalse(any(
            doctype in ("Medication Request", "Drug Prescription")
            for doctype, _name, _fields in db.value_reads
        ))

        gateway, handoff = self.fixture()
        db = gateway.frappe.db
        db.add(
            "Medication Request", "Orphan MR", order_group=ENCOUNTER[1],
            patient=PATIENT[1], company="Clinic One",
            status="active-Medication Request Status", docstatus=1,
        )
        self.assertIsNone(resolve_sources(gateway, handoff))
        self.assertFalse(any(
            doctype in ("Medication Request", "Drug Prescription")
            for doctype, _name, _fields in db.value_reads
        ))

        gateway, handoff = self.fixture()
        gateway.frappe.db.connection.execute("DROP TABLE `tabDrug Prescription`")
        self.assertIsNone(resolve_sources(gateway, handoff))
        self.assertFalse(any(
            doctype in ("Medication Request", "Drug Prescription")
            for doctype, _name, _fields in gateway.frappe.db.value_reads
        ))

    def test_no_medication_legacy_fingerprint_path_is_unchanged(self):
        gateway, handoff = self.fixture(2)
        self.assertEqual(
            resolve_sources(gateway, handoff),
            (PATIENT[1], CUSTOMER[1], Decimal("250.75"), PRACTITIONER[1]),
        )
        self.assertFalse(any(
            doctype in ("Medication Request", "Drug Prescription")
            for doctype, _name, _fields in gateway.frappe.db.value_reads
        ))
        self.assertIsNone(resolve_sources(
            gateway, replace(handoff, source_revision="0" * 64)
        ))
