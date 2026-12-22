from datetime import datetime

import pytest

from clinic_ui.core.cashier_billing_handoff import BillingHandoffRow
from clinic_ui.runtime import cashier_medication_sources as sources


ENCOUNTER = {"name": "ENC-1", "patient": "PAT-1", "company": "Clinic", "practitioner": "DR-1"}
STAMP = datetime(2026, 12, 22, 9, 30)
ROWS = {
    name: BillingHandoffRow(name, "ITEM-1", "medication", "Example drug", 2, "Pending", "snapshot", "Box")
    for name in ("MR-2", "MR-1")
}
CHILDREN = [
    (f"RX-{name[-1]}", "ENC-1", "Patient Encounter", "drug_prescription", 1, name, "MED-1", "ITEM-1")
    for name in ROWS
]
ORDERS = {
    name: (
        name, "ENC-1", 1, "PAT-1", "Clinic", "DR-1", "active-Medication Request Status",
        "Pending", "MED-1", "ITEM-1", 2, 0, 0, 2, STAMP,
    )
    for name in ROWS
}
MEDICATION = ("MED-1", STAMP)
ITEM = ("ITEM-1", "ITEM-1", " Example drug ", "Box", 0, 1, 1)
LINK = ("MED-1", "Medication", "linked_items", "ITEM-1", 1, "Box")


class Cursor:
    def __init__(self, overrides=None):
        self.overrides = overrides or {}
        self.calls = []

    def execute(self, statement, params):
        sql = " ".join(statement.replace("`", "").split())
        columns, rest = sql.removeprefix("SELECT ").split(" FROM tab", 1)
        table, clause = rest.split(" FORCE INDEX ", 1)
        self.calls.append((table, params))
        expected = {
            "Drug Prescription": (
                "name, parent, parenttype, parentfield, docstatus, medication_request, medication, drug_code",
                "(parent) WHERE parent = %s AND parenttype = %s AND parentfield = %s LIMIT %s",
                ("ENC-1", "Patient Encounter", "drug_prescription", 3), CHILDREN,
            ),
            "Medication Request": (
                "name, order_group, docstatus, patient, company, practitioner, status, billing_status, "
                "medication, medication_item, quantity, qty_invoiced, number_of_repeats_allowed, "
                "total_dispensable_quantity, modified",
                "(PRIMARY) WHERE name = %s", params, ORDERS.get(params[0]),
            ),
            "Medication": (
                "name AS medication, modified", "(PRIMARY) WHERE name = %s", ("MED-1",), MEDICATION,
            ),
            "Item": (
                "name AS item_name_key, item_code, item_name, stock_uom AS item_stock_uom, disabled, "
                "is_stock_item, is_sales_item", "(PRIMARY) WHERE name = %s", ("ITEM-1",), ITEM,
            ),
            "Medication Linked Item": (
                "parent, parenttype, parentfield, item, is_billable, stock_uom",
                "(parent) WHERE parent = %s AND parenttype = %s AND parentfield = %s AND item = %s LIMIT 2",
                ("MED-1", "Medication", "linked_items", "ITEM-1"), [LINK],
            ),
        }
        expected_columns, where, expected_params, result = expected[table]
        assert columns == expected_columns
        assert clause == where + " FOR UPDATE NOWAIT"
        assert params == expected_params
        self.result = self.overrides.get(table, result)
        if isinstance(self.result, Exception):
            raise self.result

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.result


def test_locks_reviewed_requests_in_key_order_and_rebuilds_doctor_rows():
    cursor = Cursor()

    assert sources.locked_medication_sources(cursor, ENCOUNTER, ROWS) == (
        [
            {
                "source_ref": name, "medication": "MED-1", "item_ref": "ITEM-1", "quantity": 2,
                "stock_uom": "Box", "request_version": "2026-12-22 09:30:00",
                "medication_version": "2026-12-22 09:30:00", "state": "present",
            }
            for name in ("MR-1", "MR-2")
        ],
        [{"item_ref": "ITEM-1", "service_display": "Example drug", "source": sources.CATALOGUE_SOURCE}],
    )
    assert [call for call in cursor.calls if call[0] == "Medication Request"] == [
        ("Medication Request", ("MR-1",)),
        ("Medication Request", ("MR-2",)),
    ]
    assert [table for table, _ in cursor.calls[:3]] == [
        "Drug Prescription", "Medication Request", "Medication Request",
    ]


@pytest.mark.parametrize(("table", "value"), [
    ("Drug Prescription", [*CHILDREN, ("RX-extra", *CHILDREN[0][1:])]),
    ("Drug Prescription", [CHILDREN[0], CHILDREN[1][:-1]]),
    ("Medication Request", None),
    ("Medication Request", ("mr-1", *ORDERS["MR-1"][1:])),
    ("Medication Request", ORDERS["MR-1"][:-1]),
    ("Medication Request", (*ORDERS["MR-1"][:-1], "invalid timestamp")),
    ("Medication Request", (*ORDERS["MR-1"][:7], "Invoiced", *ORDERS["MR-1"][8:])),
    ("Medication", ("med-1", STAMP)),
    ("Item", ITEM[:-1]),
    ("Item", ("item-1", *ITEM[1:])),
    ("Medication Linked Item", [LINK, LINK]),
    ("Medication Linked Item", [LINK[:-1]]),
    ("Medication Linked Item", [("med-1", *LINK[1:])]),
    ("Medication Linked Item", [(*LINK[:4], 0, LINK[-1])]),
])
def test_locked_evidence_mismatch_returns_none(table, value):
    assert sources.locked_medication_sources(Cursor({table: value}), ENCOUNTER, ROWS) is None


def test_cursor_error_propagates():
    error = RuntimeError("lock unavailable")

    with pytest.raises(RuntimeError) as raised:
        sources.locked_medication_sources(Cursor({"Item": error}), ENCOUNTER, ROWS)

    assert raised.value is error
