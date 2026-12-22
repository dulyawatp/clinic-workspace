import unittest
from collections import Counter
from types import SimpleNamespace

from clinic_ui.core.cashier_billing_handoff import CATALOGUE_SOURCE
from clinic_ui.runtime.cashier_medication_sources import medication_sources


ENCOUNTER = {
    "name": "Encounter One", "patient": "Patient One", "company": "Clinic One",
    "practitioner": "Doctor One",
}
STAMP = "2026-04-02 10:30:00"
CHILD = "Drug Prescription"
ORDER = "Medication Request"
LINK = "Medication Linked Item"
MEDICATION = "Medication"
ITEM = "Item"
SKU = "Drug SKU"


class ProjectionDB:
    def __init__(self, *, alias=lambda value: value):
        self.alias = alias
        self.reads = []
        self.records = {
            CHILD: [],
            ORDER: [],
            LINK: [],
            MEDICATION: [],
            ITEM: [dict(name=SKU, item_code=SKU, item_name=" Medicine ", stock_uom="Each",
                        disabled=0, is_stock_item=1, is_sales_item=1)],
        }
        self.rows = {}
        for index in (2, 1):
            request, medication = f"MR-{index}", f"MED-{index}"
            quantity = index + 1
            self.rows[request] = SimpleNamespace(
                state="snapshot", billing_status_at_snapshot="Pending", item_ref=SKU,
                quantity=quantity, stock_uom="Each", service_display="Medicine",
            )
            self.records[CHILD].append(dict(
                name=f"Child {index}", parent=ENCOUNTER["name"], parenttype="Patient Encounter",
                parentfield="drug_prescription", docstatus=1, medication_request=request,
                medication=medication, drug_code=SKU,
            ))
            self.records[ORDER].append(dict(
                name=request, order_group=ENCOUNTER["name"], docstatus=1, patient=ENCOUNTER["patient"],
                company=ENCOUNTER["company"], practitioner=ENCOUNTER["practitioner"],
                status="active-Medication Request Status", billing_status="Pending",
                medication=medication, medication_item=SKU, quantity=quantity, qty_invoiced=0,
                number_of_repeats_allowed=0, total_dispensable_quantity=quantity, modified=STAMP,
            ))
            self.records[LINK].append(dict(
                parent=medication, parenttype=MEDICATION, parentfield="linked_items",
                item=SKU, is_billable=1, stock_uom="Each",
            ))
            self.records[MEDICATION].append(dict(name=medication, modified=STAMP.replace(" ", "T")))

    def sql(self, *args, **kwargs):
        raise AssertionError("medication source used direct SQL")

    def get_values(self, doctype, filters, fields, *, as_dict, cache, limit, order_by):
        assert isinstance(filters, dict) and filters
        assert isinstance(fields, list) and fields
        assert as_dict is True and cache is False and order_by is None
        assert type(limit) is int and limit > 0
        self.reads.append((doctype, filters, fields, limit))
        return [
            {field: record[field] for field in fields}
            for record in self.records[doctype]
            if all(self.alias(record[field]) == self.alias(value) for field, value in filters.items())
        ][:limit]


class CashierMedicationProjectionTests(unittest.TestCase):
    def test_same_sku_orders_keep_billing_rows_with_one_item_read(self):
        db = ProjectionDB()
        self.assertEqual(
            medication_sources(db, ENCOUNTER, db.rows),
            ([
                dict(source_ref="MR-1", medication="MED-1", item_ref=SKU, quantity=2,
                     stock_uom="Each", request_version=STAMP, medication_version=STAMP, state="present"),
                dict(source_ref="MR-2", medication="MED-2", item_ref=SKU, quantity=3,
                     stock_uom="Each", request_version=STAMP, medication_version=STAMP, state="present"),
            ], [dict(item_ref=SKU, service_display="Medicine", source=CATALOGUE_SOURCE)]),
        )
        self.assertEqual(
            Counter((doctype, frozenset(filters.items()), frozenset(fields), limit)
                    for doctype, filters, fields, limit in db.reads),
            Counter(
                (doctype, frozenset(filters.items()), frozenset(db.records[doctype][0]), limit)
                for doctype, filters, limit in (
                    (CHILD, dict(parent=ENCOUNTER["name"], parenttype="Patient Encounter",
                                 parentfield="drug_prescription"), 3),
                    (ORDER, dict(order_group=ENCOUNTER["name"]), 3),
                    (LINK, dict(parent="MED-1", parenttype=MEDICATION, parentfield="linked_items", item=SKU), 2),
                    (LINK, dict(parent="MED-2", parenttype=MEDICATION, parentfield="linked_items", item=SKU), 2),
                    (MEDICATION, dict(name="MED-1"), 1),
                    (MEDICATION, dict(name="MED-2"), 1),
                    (ITEM, dict(name=SKU), 1),
                )
            ),
        )
        db.records[ITEM][0]["disabled"] = 1
        self.assertIsNone(medication_sources(db, ENCOUNTER, db.rows))

    def test_link_flags_project_billable_and_no_charge_doctor_rows(self):
        db = ProjectionDB()
        db.rows["MR-2"].state = "no_charge"
        db.records[LINK][0]["is_billable"] = 0
        self.assertEqual(
            medication_sources(db, ENCOUNTER, db.rows),
            ([
                dict(source_ref="MR-1", medication="MED-1", item_ref=SKU, quantity=2,
                     stock_uom="Each", request_version=STAMP, medication_version=STAMP, state="present"),
                dict(source_ref="MR-2", medication="MED-2", item_ref=SKU, quantity=3,
                     stock_uom="Each", request_version=STAMP, medication_version=STAMP, state="no_charge"),
            ], [dict(item_ref=SKU, service_display="Medicine", source=CATALOGUE_SOURCE)]),
        )

    def test_rejects_mismatched_or_non_native_medication_billability(self):
        for state, flags in (
            ("snapshot", (0, True, 1.0, "1", 2, -1, None)),
            ("no_charge", (1, False, 0.0, "0", 2, -1, None)),
            ("unknown", (0, 1)),
        ):
            for flag in flags:
                with self.subTest(state=state, flag=flag):
                    db = ProjectionDB()
                    db.rows["MR-2"].state = state
                    db.records[LINK][0]["is_billable"] = flag
                    self.assertIsNone(medication_sources(db, ENCOUNTER, db.rows))

    def test_rejects_collation_only_link_and_lookup_identities(self):
        for normalize, alias in ((str.casefold, str.swapcase), (str.rstrip, lambda value: value + " ")):
            for doctype, field in (
                (CHILD, "parent"), (CHILD, "parenttype"), (CHILD, "parentfield"), (ORDER, "order_group"),
                (LINK, "parent"), (LINK, "parenttype"), (LINK, "parentfield"), (LINK, "item"),
                (MEDICATION, "name"), (ITEM, "name"), (ITEM, "item_code"),
            ):
                with self.subTest(normalize=normalize.__name__, doctype=doctype, field=field):
                    db = ProjectionDB(alias=normalize)
                    record = db.records[doctype][0]
                    record[field] = alias(record[field])
                    self.assertIsNone(medication_sources(db, ENCOUNTER, db.rows))

    def test_rejects_missing_evidence_and_duplicate_links_including_aliases(self):
        for doctype in (CHILD, ORDER, LINK, MEDICATION, ITEM):
            with self.subTest(missing=doctype):
                db = ProjectionDB()
                db.records[doctype].pop()
                self.assertIsNone(medication_sources(db, ENCOUNTER, db.rows))
        for item in (SKU, SKU.upper()):
            with self.subTest(duplicate=item):
                db = ProjectionDB(alias=str.casefold)
                db.records[LINK].append(dict(db.records[LINK][0], item=item))
                self.assertIsNone(medication_sources(db, ENCOUNTER, db.rows))

    def test_rejects_hidden_extra_order_before_reading_catalogue(self):
        db = ProjectionDB()
        db.records[ORDER].append(dict(db.records[ORDER][0], name="MR-extra", docstatus=2))
        self.assertIsNone(medication_sources(db, ENCOUNTER, db.rows))
        self.assertEqual({doctype for doctype, *_ in db.reads}, {CHILD, ORDER})

    def test_keeps_native_flags_and_quantity_strict(self):
        for doctype, field, value in (
            (ITEM, "disabled", False),
            (ITEM, "is_stock_item", "1"), (ITEM, "is_sales_item", 0),
            (ORDER, "quantity", 3.0), (ORDER, "total_dispensable_quantity", 4),
        ):
            with self.subTest(doctype=doctype, field=field, value=value):
                db = ProjectionDB()
                db.records[doctype][0][field] = value
                self.assertIsNone(medication_sources(db, ENCOUNTER, db.rows))
