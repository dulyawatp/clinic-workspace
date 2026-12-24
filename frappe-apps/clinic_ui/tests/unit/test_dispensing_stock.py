from decimal import Decimal

import pytest

from clinic_ui.runtime import dispensing_stock


ORDER = {"item_code": "DRUG", "warehouse": "PHARMACY", "stock_uom": "Unit", "company": "CLINIC"}


def pick(name, **changes):
    return {
        "name": name, "parent": "PICK-1", "parenttype": "Pick List", "parentfield": "locations",
        "item_code": "DRUG", "warehouse": "PHARMACY", "stock_uom": "Unit", "docstatus": 0,
        "stock_qty": 2, "picked_qty": 0, "delivered_qty": 0, "batch_no": "LOT-A",
        "serial_no": None, "serial_and_batch_bundle": None, "stock_reserved_qty": 0,
        "sales_order": None, "sales_order_item": None, **changes,
    }


class StockDB:
    def __init__(self, *picks):
        self.rows = {
            "Pick List Item": list(picks),
            "Pick List": [
                {"name": f"PICK-{i}", "docstatus": status, "company": "CLINIC"}
                for i, status in enumerate((0, 1, 2), 1)
            ],
            "Batch": [{"name": name, "item": "DRUG"} for name in ("LOT-A", "LOT-B")],
            "Serial and Batch Bundle": [],
            "Serial and Batch Entry": [],
            "Stock Reservation Entry": [],
        }
        self.calls = []

    def get_values(self, doctype, filters, fields, *, as_dict, cache, order_by, limit=None):
        assert as_dict and not cache
        self.calls.append((doctype, filters, fields))

        def matches(row):
            for field, expected in filters.items():
                if isinstance(expected, list):
                    op, value = expected
                    if op == "in" and row[field] not in value:
                        return False
                    if op == ">" and row[field] <= value:
                        return False
                    assert op in ("in", ">")
                elif row.get(field) != expected:
                    return False
            return True

        rows = [row for row in self.rows[doctype] if matches(row)]
        if order_by:
            assert order_by == "name asc"
            rows.sort(key=lambda row: row["name"])
        return [{field: row[field] for field in fields} for row in rows[:limit]]

    def get_value(self, doctype, filters, fields, *, as_dict, cache):
        if isinstance(filters, str):
            filters = {"name": filters}
        rows = self.get_values(doctype, filters, fields, as_dict=as_dict, cache=cache, order_by=None, limit=1)
        return rows[0] if rows else None

    def bundle(self, **changes):
        details = {
            "voucher_type": "Pick List", "voucher_no": "PICK-2", "voucher_detail_no": "ROW-A",
            "item_code": "DRUG", "warehouse": "PHARMACY", "type_of_transaction": "Outward",
        }
        self.rows["Serial and Batch Bundle"].append({
            "name": "BUNDLE", "docstatus": 1, "company": "CLINIC", "is_cancelled": 0,
            "has_serial_no": 0, "has_batch_no": 1, "total_qty": -4, **details, **changes,
        })
        self.rows["Serial and Batch Entry"].append({
            "name": "ENTRY", "parent": "BUNDLE", "parenttype": "Serial and Batch Bundle",
            "parentfield": "entries", "docstatus": 1, "batch_no": "LOT-A", "serial_no": None,
            "qty": -4, "is_cancelled": 0, **details,
        })


def test_lot_demand():
    # No permission-filtered reads: a hidden competing Pick List still counts.
    db = StockDB(pick("ROW-A"), pick("ROW-B"), pick("ROW-C", batch_no="LOT-B"))
    bin_demand, lots = dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True)
    assert bin_demand == Decimal(6)
    assert isinstance(bin_demand, Decimal)
    assert lots == {"LOT-A": Decimal(4), "LOT-B": Decimal(2)}
    assert all(isinstance(qty, Decimal) for qty in lots.values())


def test_partial_delivery_counts_direct_and_matching_bundle_once():
    db = StockDB(pick(
        "ROW-A", parent="PICK-2", docstatus=1, stock_qty=4, picked_qty=3, delivered_qty=1,
        serial_and_batch_bundle="BUNDLE",
    ))
    db.bundle()
    assert dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True) == (3, {"LOT-A": 2})
    db.rows["Pick List Item"][0]["batch_no"] = None
    assert dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True) == (3, {"LOT-A": 2})


def test_pagination_and_exact_child_exclusion():
    db = StockDB(*(pick(f"ROW-{i:02}") for i in range(21)))
    db.rows["Pick List Item"][19]["batch_no"] = None
    assert dispensing_stock.outstanding_quantities(db, ORDER, {"ROW-19"}, tracked=True) == (40, {"LOT-A": 40})
    scans = [filters for doctype, filters, _ in db.calls if doctype == "Pick List Item"]
    assert len(scans) == 2 and scans[1]["name"] == [">", "ROW-19"]


def test_no_lot_probe_for_cancelled_or_fully_delivered_rows():
    db = StockDB(
        pick("ROW-DONE", parent="PICK-2", docstatus=1, picked_qty=1, delivered_qty=1,
             batch_no="UNKNOWN", serial_and_batch_bundle="FOREIGN", serial_no="SERIAL", stock_reserved_qty=1),
        pick("ROW-CANCELLED", parent="PICK-3", docstatus=2, batch_no=None),
    )
    # Bin keeps the existing stock_qty - delivered_qty even when picked remainder is zero.
    assert dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True) == (1, {})
    assert {doctype for doctype, _, _ in db.calls} == {"Pick List Item", "Pick List"}


def test_untracked_uses_original_fields_and_legacy_return():
    db = StockDB(pick("ROW-A", batch_no=None, serial_no="SERIAL", stock_reserved_qty=2))
    assert dispensing_stock.outstanding_quantities(db, ORDER, set()) == (2, {})
    assert dispensing_stock.outstanding_quantity(db, ORDER, set()) == 2
    assert dispensing_stock.outstanding_quantities(db, ORDER, {"ROW-A"}) == (Decimal(0), {})
    assert type(dispensing_stock.outstanding_quantity(db, ORDER, {"ROW-A"})) is int
    for doctype, _, fields in db.calls:
        if doctype == "Pick List Item":
            assert "batch_no" not in fields
        else:
            assert doctype == "Pick List"


@pytest.mark.parametrize("changes", [
    {"batch_no": None},
    {"batch_no": "UNKNOWN"},
    {"serial_no": "SERIAL"},
    {"stock_reserved_qty": 1},
    {"stock_reserved_qty": None},
    {"sales_order": "SO-1"},
])
def test_unresolved_outstanding_row(changes):
    db = StockDB(pick("ROW-A", **changes))
    with pytest.raises(ValueError, match="^$"):
        dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True)


@pytest.mark.parametrize(("doctype", "changes"), [
    ("Batch", {"item": "FOREIGN"}),
    ("Serial and Batch Bundle", {"voucher_detail_no": "ROW-OTHER"}),
    ("Serial and Batch Bundle", {"voucher_no": "PICK-OTHER"}),
    ("Serial and Batch Bundle", {"warehouse": "OTHER"}),
    ("Serial and Batch Bundle", {"company": "OTHER"}),
    ("Serial and Batch Bundle", {"is_cancelled": 1}),
    ("Serial and Batch Bundle", {"has_serial_no": 1}),
    ("Serial and Batch Bundle", {"total_qty": -1}),
    ("Serial and Batch Entry", {"qty": -1}),
    ("Serial and Batch Entry", {"batch_no": "LOT-B"}),
    ("Serial and Batch Entry", {"serial_no": "SERIAL"}),
])
def test_rejects_conflicting_bundle_evidence_even_with_direct_batch(doctype, changes):
    db = StockDB(pick(
        "ROW-A", parent="PICK-2", docstatus=1, stock_qty=4, picked_qty=4,
        serial_and_batch_bundle="BUNDLE",
    ))
    db.bundle()
    db.rows[doctype][0].update(changes)
    with pytest.raises(ValueError, match="^$"):
        dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True)


@pytest.mark.parametrize("reservation_link", [
    {"from_voucher_type": "Pick List", "from_voucher_no": "PICK-1", "from_voucher_detail_no": "ROW-A"},
    {"voucher_type": "Sales Order", "voucher_no": "SO-1", "voucher_detail_no": "SO-ROW"},
])
def test_unknown_native_reservation_overlap_unavailable(reservation_link):
    db = StockDB(pick("ROW-A", sales_order="SO-1", sales_order_item="SO-ROW"))
    db.rows["Stock Reservation Entry"].append({
        "name": "SRE-1", "docstatus": 1, "reservation_based_on": "Serial and Batch",
        "item_code": "DRUG", "warehouse": "PHARMACY", "reserved_qty": 2, "delivered_qty": 0,
        **reservation_link,
    })
    with pytest.raises(ValueError, match="^$"):
        dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True)
    db.rows["Stock Reservation Entry"][0]["delivered_qty"] = 2
    assert dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True) == (2, {"LOT-A": 2})


def reserved_pick(*amounts):
    db = StockDB(pick(
        "ROW-A", parent="PICK-2", docstatus=1, stock_qty=4, picked_qty=4, delivered_qty=2,
        stock_reserved_qty=2, sales_order="SO-1", sales_order_item="SO-ROW",
    ))
    db.rows["Stock Reservation Entry"].extend({
        "name": f"SRE-{i}", "docstatus": 1, "reservation_based_on": "Serial and Batch",
        "item_code": "DRUG", "warehouse": "PHARMACY", "reserved_qty": qty, "delivered_qty": qty,
        "from_voucher_type": "Pick List", "from_voucher_no": "PICK-2", "from_voucher_detail_no": "ROW-A",
        "voucher_type": "Sales Order", "voucher_no": "SO-1", "voucher_detail_no": "SO-ROW",
    } for i, qty in enumerate(amounts))
    return db


@pytest.mark.parametrize("amounts", [(2,), (1, 1), (0.75, 1.25)])
def test_fully_delivered_linked_reservations_reconcile_gross_counter(amounts):
    db = reserved_pick(*amounts)
    assert dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True) == (2, {"LOT-A": 2})


def test_reconciles_all_native_reservation_types():
    db = reserved_pick(1, 1)
    db.rows["Stock Reservation Entry"][0]["reservation_based_on"] = "Qty"
    assert dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True) == (2, {"LOT-A": 2})


@pytest.mark.parametrize("changes", [
    {"delivered_qty": 0},
    {"delivered_qty": 3},
    {"reserved_qty": None},
    {"reserved_qty": 1, "delivered_qty": 1},
    {"from_voucher_detail_no": "ROW-OTHER"},
    {"warehouse": "FOREIGN"},
    {"docstatus": 2},
])
def test_nonzero_counter_without_matching_closed_evidence_is_unavailable(changes):
    db = reserved_pick(2)
    db.rows["Stock Reservation Entry"][0].update(changes)
    with pytest.raises(ValueError, match="^$"):
        dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True)


def test_reconciled_counter_does_not_hide_active_sales_order_reservation():
    db = reserved_pick(2)
    linked = db.rows["Stock Reservation Entry"][0]
    db.rows["Stock Reservation Entry"].append({
        **linked, "name": "SRE-OTHER", "from_voucher_detail_no": "ROW-OTHER", "delivered_qty": 0,
    })
    with pytest.raises(ValueError, match="^$"):
        dispensing_stock.outstanding_quantities(db, ORDER, set(), tracked=True)
