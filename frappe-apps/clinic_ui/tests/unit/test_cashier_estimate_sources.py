import sqlite3
import unittest
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import patch

from clinic_ui.core.cashier_billing_handoff import (
    CATALOGUE_SOURCE, MAX_ROWS, BillingHandoff, BillingHandoffRow, produce_handoff,
)
from clinic_ui.runtime.cashier_estimate_sources import resolve_estimate_sources, resolve_sources
from clinic_ui.runtime.cashier_medication_sources import medication_sources
from clinic_ui.runtime.medication_billing_rows import _mixed_source_ids, with_medication_sources
from .test_cashier_billing_handoff import NATIVE_PROCEDURE_NAMES


STAMP = "2026-04-02 10:30:00"
APPOINTMENT = ("Patient Appointment", "Visit One")
ENCOUNTER = ("Patient Encounter", "Encounter One")
PRACTITIONER = ("Healthcare Practitioner", "Practitioner One")
PATIENT = ("Patient", "Internal Patient")
CUSTOMER = ("Customer", "Customer One")
PROCEDURE = "Clinical Procedure Template"
PROCEDURE_NAMES = ("ทำแผลที่แขน", "Wound check")


class SourceDB:
    """Only billing fields exist; reads run against fixture tables."""

    def __init__(self, connection, lab_count, *, collation="BINARY"):
        self.connection = connection
        self.collation = collation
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
        self.table("Therapy Plan Detail", ("parent", "parenttype", "parentfield"))
        self.table("Procedure Prescription", (
            "parent", "parenttype", "parentfield", "service_request", "procedure", "no_of_sessions",
        ))
        self.table("Drug Prescription", (
            "parent", "parenttype", "parentfield", "docstatus", "medication_request",
            "medication", "drug_code",
        ))
        self.table("Medication Request", (
            "order_group", "patient", "company", "status", "docstatus", "practitioner",
            "billing_status", "medication", "medication_item", "quantity", "qty_invoiced",
            "number_of_repeats_allowed", "total_dispensable_quantity", "modified",
        ))
        for index in range(lab_count):
            self.add_lab(index)
        self.patient_reads = []
        self.value_reads = []
        self.projections = []

    def table(self, doctype, fields):
        self.tables[doctype] = ("name", *fields)
        columns = ", ".join(f"{field} COLLATE {self.collation}" for field in self.tables[doctype])
        self.connection.execute(
            f"CREATE TABLE `tab{doctype}` ({columns})"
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

    def add_procedure(self, index, template, *, child=True):
        ref = f"Procedure Request {index}"
        self.add("Service Request", ref, docstatus=1, patient=PATIENT[1], company="Clinic One",
                 source_doc=ENCOUNTER[0], order_group=ENCOUNTER[1], practitioner=PRACTITIONER[1],
                 template_dt=PROCEDURE, template_dn=template, quantity=1.0, qty_invoiced=0.0,
                 billing_status="Pending", status="active-Request Status", item_code="Lab 0",
                 insurance_coverage=None, modified=STAMP.replace(" ", "T"))
        if child:
            self.add("Procedure Prescription", f"Procedure Child {index}", parent=ENCOUNTER[1],
                     parenttype=ENCOUNTER[0], parentfield="procedure_prescription",
                     service_request=ref, procedure=template, no_of_sessions=1)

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
        rows = self._select(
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

    def get_values(self, doctype, filters, fields, *, as_dict, cache, limit, order_by):
        assert as_dict and not cache and order_by is None and 0 < limit <= MAX_ROWS + 1
        assert filters and fields and set(fields) <= set(self.tables[doctype])
        self.projections.append((doctype, filters, fields, limit))
        clauses, params = [], []
        if isinstance(filters, list):
            assert filters[1::2] == ["or"] * (len(filters) // 2)
            for left, op, right in filters[::2]:
                assert left[:2] == ["reference_dt", "="] and op == "and"
                assert right[:2] == ["reference_dn", "in"] and right[2]
                marks = ", ".join("?" for _ in right[2])
                clauses.append(f"(reference_dt = ? AND reference_dn IN ({marks}))")
                params.extend([left[2], *right[2]])
            predicate = " OR ".join(clauses)
        else:
            assert set(filters) <= set(self.tables[doctype])
            predicate = " AND ".join(f"`{field}` = ?" for field in filters)
            params.extend(filters.values())
        return self._select(
            f"SELECT {', '.join(fields)} FROM `tab{doctype}` WHERE {predicate} LIMIT ?",
            (*params, limit), as_dict=True,
        )

    def sql(self, statement, args, *, as_dict=False):
        return self._select(statement, args, as_dict=as_dict)

    def _select(self, statement, args, *, as_dict=False):
        cursor = self.connection.execute(statement.replace("%s", "?"), args)
        if as_dict:
            return [dict(zip((column[0] for column in cursor.description), row)) for row in cursor]
        return cursor.fetchall()


class CashierEstimateSourceTests(unittest.TestCase):
    def fixture(self, lab_count=1, *, collation="BINARY"):
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        db = SourceDB(connection, lab_count, collation=collation)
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

    def mixed_fixture(self, *, billable=True, collation="BINARY"):
        """Return (validated mixed handoff, SourceDB), with two MRs sharing Drug SKU."""
        gateway, service = self.fixture(collation=collation)
        db = gateway.frappe.db
        db.update(("Service Request", "Request 0"), "quantity", 1.5)
        db.add("Item", "Drug SKU", item_code="Drug SKU", item_name="Medicine", stock_uom="Each",
               disabled=0, is_stock_item=1, is_sales_item=1)
        reviewed = []
        for index in (1, 2):
            med, request = f"MED-{index}", f"MR-{index}"
            db.add("Drug Prescription", f"Drug Child {index}", parent=ENCOUNTER[1],
                   parenttype=ENCOUNTER[0], parentfield="drug_prescription", docstatus=1,
                   medication_request=request, medication=med, drug_code="Drug SKU")
            db.add("Medication Request", request, order_group=ENCOUNTER[1], patient=PATIENT[1],
                   company=service.company, status="active-Medication Request Status", docstatus=1,
                   practitioner=PRACTITIONER[1], billing_status="Pending", medication=med,
                   medication_item="Drug SKU", quantity=index + 1, qty_invoiced=0,
                   number_of_repeats_allowed=0, total_dispensable_quantity=index + 1, modified=STAMP)
            # Doctor normalizes Medication.modified even when returned with a T separator.
            db.add("Medication", med, modified=STAMP.replace(" ", "T"))
            db.add("Medication Linked Item", f"Link {index}", parent=med, parenttype="Medication",
                   parentfield="linked_items", item="Drug SKU", is_billable=int(billable),
                   stock_uom="Each")
            reviewed.append(dict(
                request=request, medication=med, item_code="Drug SKU", billable=billable,
                stock_uom="Each", medication_version=STAMP, request_version=STAMP, quantity=index + 1,
            ))

        def entry(item, display):
            return dict(item_ref=item, service_display=display, source=CATALOGUE_SOURCE)

        scope = dict(site=service.site, company=service.company, authorized=True)
        source = with_medication_sources(
            dict(
                site=service.site, company=service.company, appointment_number=service.appointment_number,
                source_revision=service.source_revision, event_id=service.event_id,
                event=service.source_event, native_submit_succeeded=False, reprojection_authorized=True,
                catalogue=dict(**scope, entries=[entry("Consult", "Consultation"), entry("Lab 0", "Lab")]),
                sources=[
                    dict(source_ref=APPOINTMENT[1], appointment_number=APPOINTMENT[1],
                         kind="consultation", item_ref="Consult", quantity=1, billing_status=None,
                         state="unknown"),
                    dict(source_ref="Request 0", appointment_number=APPOINTMENT[1],
                         kind="lab", item_ref="Lab 0", quantity=1.5, billing_status="Pending",
                         state="present"),
                ],
            ),
            tuple(reversed(reviewed)), [entry("Drug SKU", "Medicine")], customer=CUSTOMER[1],
        )
        handoff = produce_handoff(
            source,
            dict(**scope, user="doctor", role_code="DOC", assigned_appointment_number=APPOINTMENT[1]),
            dict(**scope, user=service.company, role_code="CAS_SHARED"),
            current_source_revision=source["source_revision"],
        )
        return handoff, db

    def procedure_fixture(self, *, medication=False, collation="BINARY", names=PROCEDURE_NAMES):
        if medication:
            handoff, db = self.mixed_fixture(collation=collation)
            gateway = SimpleNamespace(frappe=SimpleNamespace(db=db))
        else:
            gateway, handoff = self.fixture(collation=collation)
            db = gateway.frappe.db
        # All three procedures share the lab Item; two also share a template.
        db.add("Item", "Lab 0", disabled=0, is_sales_item=1, is_stock_item=0)
        for template in names:
            db.add(PROCEDURE, template, disabled=0, is_billable=1, consume_stock=0,
                   item="Lab 0", modified=STAMP.replace(" ", "T") + ".012345")
        rows = []
        parts = [
            (*source, STAMP)
            for source in (APPOINTMENT, ENCOUNTER, PRACTITIONER,
                           ("Service Request", "Request 0"), ("Lab Test Template", "Template 0"))
        ]
        for index, template in enumerate((*names, names[0])):
            db.add_procedure(index, template)
            ref = f"Procedure Request {index}"
            rows.append(BillingHandoffRow(ref, "Lab 0", "procedure", template, 1, "Pending", "snapshot"))
            parts.extend((("Service Request", ref, STAMP), (PROCEDURE, template, STAMP + ".012345")))
        revision = sha256("\0".join("\0".join(part) for part in sorted(parts)).encode()).hexdigest()
        event = "reprojection-" + sha256(f"{APPOINTMENT[1]}\0{ENCOUNTER[1]}\0{revision}".encode()).hexdigest()
        if medication:
            meds = {row.source_ref: row for row in handoff.rows if row.kind == "medication"}
            evidence = medication_sources(db, {"name": ENCOUNTER[1], "patient": PATIENT[1],
                                                "practitioner": PRACTITIONER[1], "company": handoff.company}, meds)
            revision, event = _mixed_source_ids(APPOINTMENT[1], revision, event, CUSTOMER[1], *evidence)
        return gateway, replace(handoff, rows=handoff.rows + tuple(rows), source_revision=revision, event_id=event)

    def test_same_item_distinct_requests_keep_two_references(self):
        gateway, handoff = self.procedure_fixture()
        expected = (PATIENT[1], CUSTOMER[1], Decimal("250.75"), PRACTITIONER[1])
        db = gateway.frappe.db
        with patch.object(db, "sql", side_effect=AssertionError("direct SQL")):
            self.assertEqual(resolve_sources(gateway, handoff), expected)
            self.assertEqual(resolve_estimate_sources(gateway, handoff), expected)
        posted_checks = [filters for dt, filters, *_ in db.projections if dt == "Sales Invoice Item"]
        for filters in posted_checks:
            self.assertIn(
                [["reference_dt", "=", "Service Request"], "and",
                 ["reference_dn", "in", ["Procedure Request 0", "Procedure Request 1", "Procedure Request 2",
                                         "Request 0"]]],
                filters,
            )
        self.assertEqual(len(posted_checks), 2)

    def test_native_procedure_names_are_looked_up_exactly_for_estimate_and_issue(self):
        for name in NATIVE_PROCEDURE_NAMES:
            with self.subTest(name=name):
                gateway, handoff = self.procedure_fixture(names=(name, PROCEDURE_NAMES[1]))
                db = gateway.frappe.db
                expected = (PATIENT[1], CUSTOMER[1], Decimal("250.75"), PRACTITIONER[1])
                self.assertEqual(resolve_estimate_sources(gateway, handoff), expected)
                self.assertEqual(resolve_sources(gateway, handoff), expected)
                self.assertEqual(
                    [key for doctype, key, _ in db.value_reads if doctype == PROCEDURE],
                    [name, PROCEDURE_NAMES[1], name] * 2,
                )

    def test_procedure_and_medication_wrap_complete_revision_for_estimate_only(self):
        gateway, handoff = self.procedure_fixture(medication=True)
        self.assertEqual(
            resolve_estimate_sources(gateway, handoff),
            (PATIENT[1], CUSTOMER[1], Decimal("250.75"), PRACTITIONER[1]),
        )
        self.assertIsNone(resolve_sources(gateway, handoff))

    def test_fresh_procedure_resolution_rejects_invalid_links_state_and_eligibility(self):
        request = ("Service Request", "Procedure Request 0")
        child = ("Procedure Prescription", "Procedure Child 0")
        template = (PROCEDURE, PROCEDURE_NAMES[0])
        item = ("Item", "Lab 0")
        for source, field, value in (
            (request, "docstatus", 2), (request, "status", "Other"),
            (request, "billing_status", "Partly Invoiced"), (request, "qty_invoiced", 0.5),
            (request, "qty_invoiced", None), (request, "quantity", 1.5), (request, "quantity", "1"),
            (request, "patient", "Wrong Patient"), (request, "company", "Wrong Company"),
            (request, "practitioner", "Wrong Doctor"), (request, "source_doc", "Wrong Source"),
            (request, "order_group", "encounter one"), (request, "template_dt", "Lab Test Template"),
            (request, "item_code", "Wrong Item"), (request, "insurance_coverage", "Coverage"),
            (request, "modified", STAMP + ".1"),
            (child, "parent", "encounter one"), (child, "parenttype", "patient encounter"),
            (child, "parentfield", "Procedure_Prescription"), (child, "service_request", "Procedure Request 1"),
            (child, "procedure", PROCEDURE_NAMES[1]), (child, "no_of_sessions", 2),
            (template, "disabled", 1), (template, "is_billable", 0), (template, "consume_stock", 1),
            (template, "item", "Wrong Item"), (template, "modified", STAMP + ".1"),
            (template, "modified", STAMP + "+00:00"),
            (item, "name", "lab 0"), (item, "disabled", 1), (item, "is_sales_item", 0),
            (item, "is_stock_item", 1),
        ):
            with self.subTest(source=source, field=field, value=value):
                gateway, handoff = self.procedure_fixture(collation="NOCASE")
                self.assertIsNotNone(resolve_sources(gateway, handoff))
                gateway.frappe.db.update(source, field, value)
                self.assertIsNone(resolve_sources(gateway, handoff))

    def test_unknown_procedure_and_mismatched_snapshot_block_whole_visit(self):
        gateway, handoff = self.procedure_fixture()
        self.assertIsNotNone(resolve_sources(gateway, handoff))
        for changes in (
            dict(state="unknown", billing_status_at_snapshot=None),
            dict(state="unknown", billing_status_at_snapshot=None, quantity=None),
            dict(service_display=PROCEDURE_NAMES[0]),
            dict(quantity=2),
            dict(source_ref="Request 0"),
        ):
            with self.subTest(changes=changes):
                rows = list(handoff.rows)
                rows[3] = replace(rows[3], **changes)
                altered = replace(handoff, rows=tuple(rows))
                self.assertIsNone(resolve_sources(gateway, altered))
                self.assertIsNone(resolve_estimate_sources(gateway, altered))

    def test_orphan_procedure_rejects_whole_order_group_without_procedure_snapshot_or_child(self):
        for gateway, handoff in (self.fixture(), self.procedure_fixture()):
            with self.subTest(kinds=tuple(row.kind for row in handoff.rows)):
                self.assertIsNotNone(resolve_sources(gateway, handoff))
                gateway.frappe.db.add_procedure(9, PROCEDURE_NAMES[0], child=False)
                self.assertIsNone(resolve_sources(gateway, handoff))
                self.assertIsNone(resolve_estimate_sources(gateway, handoff))

    def test_competing_procedure_reference_blocks_whole_visit(self):
        gateway, handoff = self.procedure_fixture()
        self.assertIsNotNone(resolve_sources(gateway, handoff))
        gateway.frappe.db.add("Sales Invoice Item", "Competing", reference_dt="Service Request",
                              reference_dn="Procedure Request 1")
        self.assertIsNone(resolve_sources(gateway, handoff))
        self.assertIsNone(resolve_estimate_sources(gateway, handoff))

    def test_visit_sources_use_bounded_frappe_projections_without_raw_sql(self):
        gateway, handoff = self.fixture(2)
        db = gateway.frappe.db
        with patch.object(db, "sql", side_effect=AssertionError("direct SQL")):
            self.assertIsNotNone(resolve_sources(gateway, handoff))
        self.assertEqual(sum(dt == "Sales Invoice Item" for dt, *_ in db.projections), 1)
        self.assertEqual(
            {dt: limit for dt, _, _, limit in db.projections if limit > 1},
            {"Patient Encounter": 2, "Service Request": 3, "Lab Prescription": 3},
        )
        for dt, _, fields, limit in db.projections:
            if limit == 1:
                self.assertEqual(fields, ["name"], dt)

    def test_mixed_projection_keeps_reference_pairs_and_checks_hidden_conflicts(self):
        handoff, db = self.mixed_fixture()
        gateway = SimpleNamespace(frappe=SimpleNamespace(db=db))
        db.add("Sales Invoice Item", "Other", reference_dt="Service Request", reference_dn="MR-2")
        with patch.object(db, "sql", side_effect=AssertionError("direct SQL")):
            self.assertIsNotNone(resolve_estimate_sources(gateway, handoff))
            db.add("Sales Invoice Item", "Conflict", reference_dt="Medication Request", reference_dn="MR-2")
            self.assertIsNone(resolve_estimate_sources(gateway, handoff))

    def test_mixed_sources_resolve_without_admitting_legacy_resolution(self):
        handoff, db = self.mixed_fixture()
        # Unrelated references cannot block a visit merely because it also has medication.
        db.add("Sales Invoice Item", "Unrelated Medication", reference_dt="Medication Request",
               reference_dn="MR-Outside")
        db.add("Sales Invoice Item", "Not a Medication Reference", reference_dt="Item",
               reference_dn="Drug SKU")
        gateway = SimpleNamespace(frappe=SimpleNamespace(db=db))
        self.assertEqual(
            resolve_estimate_sources(gateway, handoff),
            (PATIENT[1], CUSTOMER[1], Decimal("250.75"), PRACTITIONER[1]),
        )
        self.assertIsNone(resolve_sources(gateway, handoff))

    def test_doctor_mixed_fingerprint_is_unchanged(self):
        handoff, _ = self.mixed_fixture()
        self.assertEqual(handoff.source_revision, "80895e62fe26be102944459f505d49e905a927f77912db76de2661fe03240c0f")
        self.assertEqual(handoff.event_id, "reprojection-48b089c3b37a327d8b66cddf8eae55f586a76241c633ffc410045a6015d6d051")
        self.assertEqual(handoff.payload_fingerprint, "597694a6ad119064e4f4154b54304915ae87a35ddae3d98291f4dfe192cad81a")

    def test_mixed_sources_reject_collation_only_links_and_lookup_keys(self):
        accepted_aliases = []
        for collation, alias in (("NOCASE", str.upper), ("RTRIM", lambda value: value + " ")):
            for doctype, name, field, value in (
                (*ENCOUNTER, "appointment", APPOINTMENT[1]),
                ("Service Request", "Request 0", "order_group", ENCOUNTER[1]),
                ("Lab Prescription", "Child 0", "parent", ENCOUNTER[1]),
                ("Lab Prescription", "Child 0", "parenttype", ENCOUNTER[0]),
                ("Lab Prescription", "Child 0", "parentfield", "lab_test_prescription"),
                *((doctype, name, "name", name) for doctype, name in (
                    APPOINTMENT, PRACTITIONER, ("Lab Test Template", "Template 0"), PATIENT, CUSTOMER,
                )),
            ):
                handoff, db = self.mixed_fixture(collation=collation)
                gateway = SimpleNamespace(frappe=SimpleNamespace(db=db))
                self.assertIsNotNone(resolve_estimate_sources(gateway, handoff))
                db.update((doctype, name), field, alias(value))
                if resolve_estimate_sources(gateway, handoff) is not None:
                    accepted_aliases.append((collation, doctype, field))
        self.assertEqual(accepted_aliases, [])

    def test_mixed_sources_reject_stale_or_foreign_evidence(self):
        for doctype, name, field, value in (
            (*PATIENT, "customer", "Other Customer"),
            ("Medication Request", "MR-1", "modified", "2026-04-02 10:31:00"),
            ("Medication", "MED-1", "modified", "2026-04-02T10:31:00"),
            ("Medication Linked Item", "Link 1", "is_billable", 0),
            ("Medication Linked Item", "Link 1", "stock_uom", "Box"),
            ("Item", "Drug SKU", "item_name", "Changed Medicine"),
            ("Item", "Drug SKU", "stock_uom", "Box"),
            ("Item", "Drug SKU", "disabled", 1),
            ("Item", "Drug SKU", "is_sales_item", 0),
            ("Item", "Drug SKU", "is_stock_item", 0),
            ("Medication Request", "MR-2", "company", "Other Company"),
            ("Medication Request", "MR-2", "patient", "Other Patient"),
            ("Medication Request", "MR-2", "practitioner", "Other Practitioner"),
            ("Medication Request", "MR-2", "order_group", "Other Encounter"),
            ("Medication Request", "MR-2", "billing_status", "Invoiced"),
            ("Medication Request", "MR-2", "docstatus", 0),
            ("Medication Request", "MR-2", "status", "stopped-Medication Request Status"),
            ("Medication Request", "MR-2", "qty_invoiced", 1),
            ("Medication Request", "MR-2", "number_of_repeats_allowed", 1),
            ("Medication Request", "MR-2", "total_dispensable_quantity", 4),
            ("Drug Prescription", "Drug Child 2", "medication", "MED-1"),
            ("Drug Prescription", "Drug Child 2", "parent", "Other Encounter"),
            ("Service Request", "Request 0", "quantity", 1.25),
        ):
            with self.subTest(doctype=doctype, field=field):
                handoff, db = self.mixed_fixture()
                db.add("Customer", "Other Customer", disabled=0, customer_type="Individual")
                db.update((doctype, name), field, value)
                self.assertIsNone(resolve_estimate_sources(
                    SimpleNamespace(frappe=SimpleNamespace(db=db)), handoff,
                ))

    def test_mixed_sources_reject_extra_child_order_link_or_competing_invoice(self):
        for doctype, fields in (
            ("Drug Prescription", dict(parent=ENCOUNTER[1], parenttype=ENCOUNTER[0],
                                       parentfield="drug_prescription", medication_request="MR-1")),
            ("Medication Request", dict(order_group=ENCOUNTER[1], company="Other Company")),
            ("Medication Linked Item", dict(parent="MED-1", parenttype="Medication",
                                           parentfield="linked_items", item="Drug SKU")),
            ("Sales Invoice Item", dict(reference_dt="Medication Request", reference_dn="MR-2")),
        ):
            with self.subTest(doctype=doctype):
                handoff, db = self.mixed_fixture()
                db.add(doctype, "Extra", **fields)
                self.assertIsNone(resolve_estimate_sources(
                    SimpleNamespace(frappe=SimpleNamespace(db=db)), handoff,
                ))

    def test_fresh_no_charge_medications_resolve_for_estimate_only(self):
        handoff, db = self.mixed_fixture(billable=False)
        gateway = SimpleNamespace(frappe=SimpleNamespace(db=db))
        self.assertEqual(
            resolve_estimate_sources(gateway, handoff),
            (PATIENT[1], CUSTOMER[1], Decimal("250.75"), PRACTITIONER[1]),
        )
        self.assertIsNone(resolve_sources(gateway, handoff))

    def test_no_charge_medications_reject_stale_or_forged_handoff(self):
        handoff, db = self.mixed_fixture(billable=False)
        gateway = SimpleNamespace(frappe=SimpleNamespace(db=db))
        forged_rows = tuple(
            replace(row, state="snapshot") if row.source_ref == "MR-1" else row
            for row in handoff.rows
        )
        self.assertIsNone(resolve_estimate_sources(gateway, replace(handoff, rows=forged_rows)))
        self.assertIsNone(resolve_estimate_sources(gateway, replace(handoff, event_id="reprojection-forged")))
        db.update(("Medication Request", "MR-1"), "modified", "2026-04-02 10:31:00")
        self.assertIsNone(resolve_estimate_sources(gateway, handoff))

    def test_estimate_resolver_keeps_service_only_restrictions(self):
        gateway, handoff = self.fixture()
        self.assertEqual(resolve_estimate_sources(gateway, handoff),
                         resolve_sources(gateway, handoff))
        gateway.frappe.db.update(("Service Request", "Request 0"), "quantity", 1.5)
        fractional = replace(handoff, rows=(handoff.rows[0], replace(handoff.rows[1], quantity=1.5)))
        self.assertIsNone(resolve_estimate_sources(gateway, fractional))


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
