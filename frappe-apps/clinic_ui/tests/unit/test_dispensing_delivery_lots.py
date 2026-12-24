from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


class Ledger:
    def __init__(self, entry):
        self.entries = [entry]
        self.filters = []

    def get_values(self, doctype, filters, fields, *, as_dict, cache, order_by, limit):
        assert doctype == "Stock Ledger Entry"
        assert as_dict and not cache and limit in (1, 2)
        self.filters.append(filters)
        return [
            {field: entry[field] for field in fields if field in entry}
            for entry in self.entries
            if all(entry.get(field) == value for field, value in filters.items())
        ][:limit]


@pytest.fixture
def evidence():
    stock = dict(item_code="DRUG", warehouse="PHARMACY", stock_uom="Unit", uom="Unit", stock_qty=2)
    row = SimpleNamespace(
        name="DN-ROW", doctype="Delivery Note Item", parent="DN", parenttype="Delivery Note",
        parentfield="items", docstatus=1, against_pick_list="PICK", pick_list_item="PICK-ROW",
        serial_and_batch_bundle="DN-BUNDLE", batch_no=None, serial_no=None, **stock,
    )
    location = SimpleNamespace(
        name="PICK-ROW", doctype="Pick List Item", parent="PICK", parenttype="Pick List",
        parentfield="locations", docstatus=1, picked_qty=2,
        serial_and_batch_bundle="PICK-BUNDLE", batch_no="LOT", serial_no=None, **stock,
    )
    note = SimpleNamespace(doctype="Delivery Note", name="DN", docstatus=1, company="CLINIC", items=[row])
    pick = SimpleNamespace(doctype="Pick List", name="PICK", docstatus=1, company="CLINIC", locations=[location])
    entry = dict(
        name="SLE", docstatus=1, is_cancelled=0, voucher_type="Delivery Note", voucher_no="DN",
        voucher_detail_no="DN-ROW", company="CLINIC", item_code="DRUG", warehouse="PHARMACY",
        stock_uom="Unit", actual_qty=-2, serial_and_batch_bundle="DN-BUNDLE", serial_no=None, batch_no=None,
    )
    db = Ledger(entry)
    gateway = SimpleNamespace(frappe=SimpleNamespace(db=db))
    return SimpleNamespace(note=note, row=row, pick=pick, location=location, entry=entry, db=db, gateway=gateway)


@pytest.fixture
def verify(monkeypatch, evidence):
    from clinic_ui.runtime import dispensing_delivery_lots

    outward = Mock(return_value=None)
    monkeypatch.setattr(dispensing_delivery_lots, "verify_outward_bundle", outward)
    e = evidence
    quantity = Decimal("2")
    return SimpleNamespace(
        outward=outward,
        run=lambda: dispensing_delivery_lots.verify_delivery_lot(
            e.gateway, e.note, e.row, e.pick, e.location, "LOT", quantity,
        ),
    )


@pytest.mark.parametrize("blank_batch", [None, ""])
def test_exact_historical_posting_ignores_cancelled_ledger_and_current_eligibility(evidence, verify, blank_batch):
    e = evidence
    e.entry["batch_no"] = blank_batch
    e.db.entries.append({**e.entry, "name": "REVERSED", "is_cancelled": 1, "actual_qty": 2})
    e.db.entries.append({
        **e.entry, "name": "CANCELLED-PICK-USE", "is_cancelled": 1,
        "serial_and_batch_bundle": "PICK-BUNDLE",
    })
    e.location.expiry_date = "2000-01-01"
    assert verify.run() is None
    verify.outward.assert_called_once_with(e.gateway, e.note, e.row, "LOT", Decimal("2"))
    assert e.db.filters == [
        {"voucher_type": "Delivery Note", "voucher_detail_no": "DN-ROW", "is_cancelled": 0},
        {"serial_and_batch_bundle": "DN-BUNDLE", "is_cancelled": 0},
        {"serial_and_batch_bundle": "PICK-BUNDLE", "is_cancelled": 0},
    ]


@pytest.mark.parametrize(("target", "field", "bad"), [
    ("note", "docstatus", 2),
    ("pick", "docstatus", 2),
    ("row", "docstatus", 0),
    ("location", "docstatus", 2),
    ("row", "parent", "STALE-DN"),
    ("row", "against_pick_list", "OTHER-PICK"),
    ("row", "pick_list_item", "STALE-PICK-ROW"),
    ("location", "parent", "OTHER-PICK"),
    ("pick", "locations", []),
    ("note", "items", []),
    ("pick", "company", "OTHER"),
    ("location", "item_code", "OTHER"),
    ("location", "warehouse", "OTHER"),
    ("location", "stock_uom", "Bottle"),
    ("row", "uom", "Bottle"),
    ("row", "serial_and_batch_bundle", "PICK-BUNDLE"),
    ("location", "serial_and_batch_bundle", None),
    ("row", "batch_no", "SUBSTITUTED"),
    ("location", "batch_no", "SUBSTITUTED"),
    ("row", "serial_no", "SERIAL"),
    ("location", "serial_no", "SERIAL"),
    ("row", "stock_qty", float("inf")),
    ("location", "picked_qty", 1),
])
def test_rejects_stale_shared_or_malformed_pick_and_delivery(evidence, target, field, bad, verify):
    setattr(getattr(evidence, target), field, bad)
    with pytest.raises(ValueError):
        verify.run()


@pytest.mark.parametrize(("field", "bad"), [
    ("name", None),
    ("docstatus", 0),
    ("is_cancelled", 1),
    ("voucher_type", "Sales Invoice"),
    ("voucher_no", "OTHER-DN"),
    ("voucher_detail_no", "STALE-DN-ROW"),
    ("company", "OTHER"),
    ("item_code", "OTHER"),
    ("warehouse", "OTHER"),
    ("stock_uom", "Bottle"),
    ("actual_qty", 2),
    ("actual_qty", -1),
    ("actual_qty", float("nan")),
    ("actual_qty", "-2"),
    ("serial_and_batch_bundle", "OTHER"),
    ("batch_no", "SUBSTITUTED"),
    ("batch_no", "LOT"),
    ("serial_no", "SERIAL"),
])
def test_rejects_wrong_cancelled_or_malformed_posting(evidence, field, bad, verify):
    evidence.entry[field] = bad
    with pytest.raises(ValueError):
        verify.run()


def test_rejects_bundle_reuse_even_for_other_voucher_type(evidence, verify):
    evidence.db.entries.append({
        **evidence.entry, "name": "OTHER-SLE", "voucher_type": "Stock Entry",
        "voucher_no": "SE", "voucher_detail_no": "SE-ROW",
    })
    with pytest.raises(ValueError):
        verify.run()


def test_rejects_active_pick_bundle_use_even_for_other_voucher_type(evidence, verify):
    evidence.db.entries.append({
        **evidence.entry, "name": "OTHER-SLE", "voucher_type": "Stock Entry",
        "voucher_no": "SE", "voucher_detail_no": "SE-ROW", "serial_and_batch_bundle": "PICK-BUNDLE",
    })
    with pytest.raises(ValueError):
        verify.run()


def test_rejects_additional_active_posting_for_same_child_even_with_other_bundle(evidence, verify):
    evidence.db.entries.append({
        **evidence.entry, "name": "OTHER-SLE", "voucher_no": "OTHER-DN", "serial_and_batch_bundle": "OTHER",
    })
    with pytest.raises(ValueError):
        verify.run()


def test_rejects_dn_bundle_when_independent_verification_fails(verify):
    verify.outward.side_effect = ValueError()
    with pytest.raises(ValueError):
        verify.run()
