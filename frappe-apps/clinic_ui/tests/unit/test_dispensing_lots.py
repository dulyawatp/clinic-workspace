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
