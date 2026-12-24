import json
import sys
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from clinic_ui.runtime.frappe_gateway import Gateway


ACTOR = "pharmacist@example.com"


@pytest.fixture
def lots(monkeypatch):
    order = {"warehouse": "W-A", "company": "A", "item_code": "ITEM-A", "stock_uom": "Box"}
    docs = {
        "Warehouse": SimpleNamespace(doctype="Warehouse", name="W-A", company="A", is_group=0, disabled=0),
        "Item": SimpleNamespace(
            doctype="Item", name="ITEM-A", stock_uom="Box", is_stock_item=1,
            has_batch_no=1, has_serial_no=0, disabled=0,
        ),
        "Batch": SimpleNamespace(
            doctype="Batch", name="LOT-A", item="ITEM-A", disabled=0, expiry_date="2026-12-25", batch_qty=99,
        ),
    }
    denied, masked, restricted, missing = set(), set(), set(), set()

    def get_doc(doctype, name):
        assert name == {"Warehouse": "W-A", "Item": "ITEM-A", "Batch": "LOT-A"}[doctype]
        return docs[doctype]

    def permission(doctype, *, ptype, doc, user, print_logs):
        assert user == ACTOR and ptype == "read" and print_logs is False
        assert doc is docs[doctype]
        return doctype not in denied

    def levels(ptype, *, user):
        assert ptype == "read" and user == ACTOR
        return [0]

    def meta(doctype):
        return SimpleNamespace(
            get_permlevel_access=levels,
            get_masked_fields=lambda: [SimpleNamespace(fieldname=f) for dt, f in masked if dt == doctype],
            get_field=lambda f: None if (doctype, f) in missing else SimpleNamespace(
                permlevel=2 if (doctype, f) in restricted else 0,
            ),
        )

    frappe = SimpleNamespace(
        session=SimpleNamespace(user=ACTOR), get_meta=meta, get_doc=get_doc,
        permissions=SimpleNamespace(has_permission=Mock(side_effect=permission)),
    )
    get_batch_qty = Mock(return_value=2.125)
    monkeypatch.setitem(sys.modules, "erpnext.stock.doctype.batch.batch", SimpleNamespace(get_batch_qty=get_batch_qty))
    monkeypatch.setitem(sys.modules, "frappe.utils", SimpleNamespace(today=lambda: "2026-12-24"))
    return SimpleNamespace(
        gateway=Gateway(frappe), order=order, docs=docs, denied=denied, masked=masked,
        restricted=restricted, missing=missing, quantity=get_batch_qty,
    )


def available(lots, batch_no="LOT-A"):
    from clinic_ui.runtime.dispensing_lots import batch_available

    return batch_available(lots.gateway, lots.order, batch_no)


@pytest.mark.parametrize(("expiry", "native_qty", "expected"), [
    ("2026-12-25", 2.125, "2.125"),
    ("2026-12-24", 0.0, "0.0"),
    (date(2026, 12, 24), Decimal("0.100000000000001"), "0.100000000000001"),
    (None, 1, "1"),
    ("", 1, "1"),
])
def test_batch_available_uses_native_scoped_quantity(lots, expiry, native_qty, expected):
    lots.docs["Batch"].expiry_date = expiry
    lots.quantity.return_value = native_qty

    qty = available(lots)

    assert isinstance(qty, Decimal) and qty == Decimal(expected)
    lots.quantity.assert_called_once_with(batch_no="LOT-A", warehouse="W-A", item_code="ITEM-A")
    assert {call.args[0] for call in lots.gateway.frappe.permissions.has_permission.call_args_list} == {
        "Warehouse", "Item", "Batch",
    }


@pytest.mark.parametrize("doctype", ["Warehouse", "Item", "Batch"])
def test_denied_document_never_queries_quantity(lots, doctype):
    lots.denied.add(doctype)

    with pytest.raises(ValueError):
        available(lots)
    lots.quantity.assert_not_called()


@pytest.mark.parametrize(("state", "doctype", "field"), [
    ("masked", "Warehouse", "company"),
    ("restricted", "Item", "has_serial_no"),
    ("masked", "Batch", "expiry_date"),
    ("missing", "Batch", "item"),
])
def test_unreadable_field_never_queries_quantity(lots, state, doctype, field):
    getattr(lots, state).add((doctype, field))

    with pytest.raises(ValueError):
        available(lots)
    lots.quantity.assert_not_called()


@pytest.mark.parametrize(("doctype", "field", "invalid"), [
    ("Warehouse", "company", "B"),
    ("Warehouse", "is_group", 1),
    ("Warehouse", "disabled", 1),
    ("Warehouse", "name", "W-B"),
    ("Item", "stock_uom", "Tablet"),
    ("Item", "is_stock_item", 0),
    ("Item", "has_batch_no", 0),
    ("Item", "has_serial_no", 1),
    ("Item", "disabled", 1),
    ("Batch", "name", "lot-a"),
    ("Batch", "item", "ITEM-B"),
    ("Batch", "disabled", 1),
    ("Batch", "expiry_date", "2026-12-23"),
    ("Batch", "expiry_date", "invalid"),
])
def test_ineligible_record_never_queries_quantity(lots, doctype, field, invalid):
    setattr(lots.docs[doctype], field, invalid)

    with pytest.raises(ValueError):
        available(lots)
    lots.quantity.assert_not_called()


@pytest.mark.parametrize("field", ["warehouse", "item_code", "company", "stock_uom", "batch_no", "user"])
def test_blank_identity_never_queries_quantity(lots, field):
    if field == "user":
        lots.gateway.frappe.session.user = ""
    elif field != "batch_no":
        lots.order[field] = ""

    with pytest.raises(ValueError):
        available(lots, "" if field == "batch_no" else "LOT-A")
    lots.quantity.assert_not_called()


@pytest.mark.parametrize("qty", [None, True, "2", [], {}, float("inf"), float("nan"), Decimal("-Infinity")])
def test_invalid_quantity_is_not_zero(lots, qty):
    lots.quantity.return_value = qty

    with pytest.raises(ValueError):
        available(lots)


@pytest.fixture
def lot_listing(lots, monkeypatch):
    frappe = lots.gateway.frappe
    batch_docs = {"LOT-A": lots.docs["Batch"]}
    hidden, denied = set(), set()
    get_doc = frappe.get_doc
    permission = frappe.permissions.has_permission.side_effect

    def read(doctype, name):
        return batch_docs[name] if doctype == "Batch" else get_doc(doctype, name)

    def can_read(doctype, *, doc, **kwargs):
        if doctype == "Batch":
            assert kwargs == {"ptype": "read", "user": ACTOR, "print_logs": False}
            return doc.name not in denied
        return permission(doctype, doc=doc, **kwargs)

    def get_list(doctype, *, filters, fields, order_by, limit_page_length):
        assert doctype == "Batch" and filters["item"] == "ITEM-A" and fields == ["name"]
        names = sorted(set(batch_docs) - hidden)
        return [{"name": name} for name in names[:limit_page_length or None]]

    def add(name, **changes):
        batch_docs[name] = SimpleNamespace(**{
            "doctype": "Batch", "name": name, "item": "ITEM-A", "disabled": 0, "expiry_date": None, **changes,
        })

    frappe.db = object()
    frappe.get_doc = Mock(side_effect=read)
    frappe.get_list = Mock(side_effect=get_list)
    frappe.permissions.has_permission.side_effect = can_read
    lots.quantity.return_value = []
    demand = Mock(return_value=(Decimal(0), {}))
    monkeypatch.setattr("clinic_ui.runtime.dispensing_stock.outstanding_quantities", demand)
    return SimpleNamespace(**vars(lots), add=add, hidden=hidden, denied_batches=denied, demand=demand)


def native_lot(name, qty=2, warehouse="W-A"):
    return {"batch_no": name, "warehouse": warehouse, "qty": qty}


def listings(lots, actual_qty=10):
    from clinic_ui.runtime.dispensing_lots import available_lots

    return available_lots(lots.gateway, lots.order, actual_qty)


def test_list_more_than_twenty_with_one_native_quantity_and_demand_call(lot_listing):
    lots = lot_listing
    names = [f"LOT-{i:02}" for i in range(25)]
    for name in names:
        lots.add(name)
    lots.quantity.return_value = [native_lot(name) for name in names]

    result = listings(lots)

    assert sorted(row["batch_no"] for row in result) == names
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    lots.quantity.assert_called_once_with(warehouse="W-A", item_code="ITEM-A")
    lots.demand.assert_called_once_with(lots.gateway.frappe.db, lots.order, set(), tracked=True)


def test_shortage_and_bin_limit_use_separate_demand(lot_listing):
    lots = lot_listing
    lots.add("LOT-B")
    lots.quantity.return_value = [native_lot("LOT-A"), native_lot("LOT-B", 9)]
    lots.demand.return_value = (Decimal(4), {"LOT-A": Decimal(4)})
    rows = {row["batch_no"]: row for row in listings(lots, Decimal("5.125"))}
    assert rows["LOT-A"] == {
        "batch_no": "LOT-A", "expiry_date": "2026-12-25", "available_qty": 2,
        "outstanding_qty": 4, "pickable_qty": 0,
    }
    assert rows["LOT-B"]["pickable_qty"] == 1.125


def test_hidden_candidates_do_not_hide_independent_authorized_lots(lot_listing):
    lots = lot_listing
    for name in ("LOT-HIDDEN", "LOT-DENIED", "LOT-ZERO"):
        lots.add(name)
    lots.hidden.add("LOT-HIDDEN")
    lots.denied_batches.add("LOT-DENIED")
    lots.quantity.return_value = [native_lot(name) for name in ("LOT-HIDDEN", "LOT-DENIED", "LOT-A")]
    lots.demand.return_value = (
        Decimal(3), {"LOT-HIDDEN": Decimal(1), "LOT-ZERO": Decimal(1), "LOT-OUTSIDE": Decimal(1)},
    )

    rows = {row["batch_no"]: row for row in listings(lots)}

    assert set(rows) == {"LOT-A", "LOT-ZERO"}
    assert rows["LOT-ZERO"] == {
        "batch_no": "LOT-ZERO", "expiry_date": None, "available_qty": 0, "outstanding_qty": 1, "pickable_qty": 0,
    }
    assert not any(
        call.args[1] in ("LOT-HIDDEN", "LOT-OUTSIDE") for call in lots.gateway.frappe.get_doc.call_args_list
    )


def test_expiry_day_is_inclusive_and_disabled_lots_omitted(lot_listing):
    lots = lot_listing
    lots.add("LOT-TODAY", expiry_date=date(2026, 12, 24))
    lots.add("LOT-EXPIRED", expiry_date="2026-12-23")
    lots.add("LOT-DISABLED", disabled=1)
    lots.quantity.return_value = [native_lot(name) for name in ("LOT-TODAY", "LOT-EXPIRED", "LOT-DISABLED")]
    lots.demand.return_value = (Decimal(1), {"LOT-EXPIRED": Decimal(1)})

    assert listings(lots) == [{
        "batch_no": "LOT-TODAY", "expiry_date": "2026-12-24", "available_qty": 2,
        "outstanding_qty": 0, "pickable_qty": 2,
    }]


@pytest.mark.parametrize("native", [
    None, {}, [None], [{"warehouse": "W-A", "qty": 2}],
    [native_lot("LOT-A", warehouse="W-B")], [native_lot(" LOT-A")], [native_lot("LOT-A", True)],
    [native_lot("LOT-A", "2")], [native_lot("LOT-A", float("nan"))], [native_lot("LOT-A", Decimal("1e999"))],
    [native_lot("LOT-A", 0)], [native_lot("LOT-A", -1)], [native_lot("LOT-A"), native_lot("LOT-A")],
])
def test_unknown_native_enumeration_is_not_zero(lot_listing, native):
    lot_listing.quantity.return_value = native
    lot_listing.demand.return_value = (Decimal(1), {"LOT-A": Decimal(1)})
    with pytest.raises(ValueError):
        listings(lot_listing)


@pytest.mark.parametrize(("field", "value"), [
    ("name", "lot-a"), ("item", "ITEM-B"), ("disabled", None), ("expiry_date", "bad"),
])
def test_invalid_authorized_batch_evidence_is_unavailable(lot_listing, field, value):
    setattr(lot_listing.docs["Batch"], field, value)
    lot_listing.quantity.return_value = [native_lot("LOT-A")]
    with pytest.raises(ValueError):
        listings(lot_listing)


@pytest.mark.parametrize(("doctype", "field"), [
    ("Warehouse", "company"), ("Item", "stock_uom"), ("Batch", "expiry_date"),
])
def test_listing_requires_authorized_fields_before_query(lot_listing, doctype, field):
    lot_listing.masked.add((doctype, field))
    with pytest.raises(ValueError):
        listings(lot_listing)
    lot_listing.quantity.assert_not_called()
    lot_listing.demand.assert_not_called()
