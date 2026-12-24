"""Compose the preparation review, competing picks and public lot projection."""

import sys
from types import SimpleNamespace

import pytest

from clinic_ui.endpoints.dispensing import _preparation_projection
from clinic_ui.runtime.dispensing_lot_demand import check_lot_demand
from .test_dispensing_history import history
from .test_dispensing_orders import VERSION, orders
from .test_dispensing_preparation import preparation, review
from .test_dispensing_stock import StockDB, pick


@pytest.fixture
def competing_drafts(preparation, monkeypatch):
    state = preparation
    state.item.has_batch_no = 1
    state.bin_row("BIN-A", "W-A", 5)
    frappe = state.gateway.frappe
    batch = state.docs["Batch", "LOT-A"] = SimpleNamespace(
        doctype="Batch", name="LOT-A", item="ITEM-A", disabled=0, expiry_date="2027-01-01",
    )
    stock = StockDB(*(
        pick(f"PRIVATE-{i}", parent=f"PICK-{i}", item_code="ITEM-A", warehouse="W-A",
             stock_uom="Box", picked_qty=2) for i in (1, 2)
    ))
    for parent in stock.rows["Pick List"]:
        parent.update(company="A", docstatus=0)
    stock.rows["Batch"] = [{"name": batch.name, "item": batch.item}]
    original_values = frappe.db.get_values
    original_list = frappe.get_list
    original_permission = frappe.permissions.has_permission

    def values(doctype, filters, *args, **kwargs):
        if "custom_medication_request" in filters or doctype not in stock.rows:
            return original_values(doctype, filters, *args, **kwargs)
        return stock.get_values(doctype, filters, *args, **kwargs)

    def get_list(doctype, **kwargs):
        if doctype == "Batch":
            return [{"name": batch.name}]
        return original_list(doctype, **kwargs)

    def permission(doctype, **kwargs):
        if doctype == "Batch":
            return kwargs["ptype"] == "read" and kwargs["doc"] is batch
        return original_permission(doctype, **kwargs)

    def get_batch_qty(*, item_code, warehouse, batch_no=None):
        assert item_code == batch.item and warehouse == "W-A"
        if batch_no is not None:
            assert batch_no == batch.name
            return 2
        return [{"batch_no": batch.name, "warehouse": warehouse, "expiry_date": batch.expiry_date, "qty": 2}]

    frappe.db.get_values = values
    frappe.db.get_value = stock.get_value
    frappe.get_list = get_list
    frappe.permissions.has_permission = permission
    monkeypatch.setitem(sys.modules, "frappe.utils", SimpleNamespace(today=lambda: "2026-12-24"))
    monkeypatch.setitem(sys.modules, "erpnext.stock.doctype.batch.batch", SimpleNamespace(get_batch_qty=get_batch_qty))
    return state, stock


def test_two_competing_drafts_exhaust_lot_without_exposing_pick_identities(competing_drafts):
    state, _ = competing_drafts

    evidence = review(state)
    assert evidence["state"] == "unpicked"
    assert evidence["balances"] == [{
        "warehouse": "W-A", "actual_qty": 5,
        "lots": [{
            "batch_no": "LOT-A", "expiry_date": "2027-01-01", "available_qty": 2,
            "outstanding_qty": 4, "pickable_qty": 0,
        }],
    }]
    result = _preparation_projection(evidence, {"request": "MR-B", "version": VERSION})
    assert result["balances"] == evidence["balances"]


def test_excluding_own_draft_does_not_hide_another_draft_on_the_same_lot(competing_drafts):
    state, stock = competing_drafts
    order = {
        "request": "MR-A", "company": "A", "item_code": "ITEM-A", "warehouse": "W-A",
        "stock_uom": "Box", "quantity": 2, "batch_no": "LOT-A",
    }
    selection = [(order, 5, "PRIVATE-1")]
    with pytest.raises(ValueError):
        check_lot_demand(state.gateway, selection)

    # With just the selected draft remaining, the full lot is an exact fit.
    stock.rows["Pick List Item"].pop()
    assert check_lot_demand(state.gateway, selection) is None
