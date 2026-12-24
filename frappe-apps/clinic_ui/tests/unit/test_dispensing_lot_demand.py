from decimal import Decimal
from types import SimpleNamespace

import pytest

from clinic_ui.runtime import dispensing_lot_demand, dispensing_lots, dispensing_stock


def selection(request="MR-1", *, qty=2, actual=4, batch="LOT-A", warehouse="Stores", child=None):
    return (
        dict(request=request, company="Clinic", item_code="MED", warehouse=warehouse, stock_uom="Nos",
             batch_no=batch, quantity=qty),
        actual,
        child,
    )


@pytest.fixture
def evidence(monkeypatch):
    state = SimpleNamespace(
        gateway=SimpleNamespace(frappe=SimpleNamespace(db=object())),
        scan_calls=[], lot_calls=[], availability={}, competing={},
    )

    def outstanding(db, order, excluded, *, tracked):
        assert db is state.gateway.frappe.db and tracked is True
        warehouse = order["warehouse"]
        state.scan_calls.append((warehouse, set(excluded)))
        other, by_lot = Decimal(0), {}
        for child, batch, qty in state.competing.get(warehouse, []):
            if child not in excluded:
                other += qty
                by_lot[batch] = by_lot.get(batch, Decimal(0)) + qty
        return other, by_lot

    def available(gateway, order, batch_no):
        assert gateway is state.gateway and order["batch_no"] == batch_no
        scope = (order["warehouse"], batch_no)
        state.lot_calls.append(scope)
        return state.availability[scope]

    monkeypatch.setattr(dispensing_stock, "outstanding_quantities", outstanding)
    monkeypatch.setattr(dispensing_lots, "batch_available", available)
    return state


def check(evidence, *selections):
    return dispensing_lot_demand.check_lot_demand(evidence.gateway, selections)


def test_grouped_exact_fit_uses_decimal_and_one_check_per_bin_and_lot(evidence):
    evidence.competing["Stores"] = [("HIDDEN", "LOT-A", Decimal("0.7"))]
    evidence.availability["Stores", "LOT-A"] = Decimal("1.0")
    assert check(evidence, selection(qty=0.1, actual=1), selection("MR-2", qty=0.2, actual=1)) is None
    assert evidence.scan_calls == [("Stores", set())]
    assert evidence.lot_calls == [("Stores", "LOT-A")]


def test_excluding_two_selected_drafts_does_not_make_four_fit_in_two(evidence):
    evidence.competing["Stores"] = [("ROW-1", "LOT-A", 2), ("ROW-2", "LOT-A", 2)]
    evidence.availability["Stores", "LOT-A"] = 2
    with pytest.raises(ValueError):
        check(evidence, selection(actual=2, child="ROW-1"), selection("MR-2", actual=2, child="ROW-2"))
    assert evidence.scan_calls == [("Stores", {"ROW-1", "ROW-2"})]


def test_exact_fit_excludes_own_draft_but_counts_hidden_competitor(evidence):
    evidence.competing["Stores"] = [("ROW-1", "LOT-A", 2), ("HIDDEN", "LOT-A", 2)]
    evidence.availability["Stores", "LOT-A"] = 4
    assert check(evidence, selection(child="ROW-1")) is None
    evidence.availability["Stores", "LOT-A"] = 2
    with pytest.raises(ValueError):
        check(evidence, selection(child="ROW-1"))
    assert evidence.scan_calls == [("Stores", {"ROW-1"}), ("Stores", {"ROW-1"})]
    assert evidence.lot_calls == [("Stores", "LOT-A"), ("Stores", "LOT-A")]


def test_same_lot_overflow_with_enough_bin(evidence):
    evidence.availability["Stores", "LOT-A"] = 2
    with pytest.raises(ValueError):
        check(evidence, selection(), selection("MR-2"))
    assert evidence.scan_calls == [("Stores", set())]
    assert evidence.lot_calls == [("Stores", "LOT-A")]


def test_mixed_lots_have_separate_capacity_but_share_the_bin(evidence):
    evidence.competing["Stores"] = [("HIDDEN", "LOT-C", 1)]
    evidence.availability.update({("Stores", "LOT-A"): 2, ("Stores", "LOT-B"): 2})
    assert check(evidence, selection(actual=5), selection("MR-2", batch="LOT-B", actual=5)) is None
    assert evidence.lot_calls == [("Stores", "LOT-A"), ("Stores", "LOT-B")]
    with pytest.raises(ValueError):
        check(evidence, selection(), selection("MR-2", batch="LOT-B"))
    assert evidence.scan_calls == [("Stores", set()), ("Stores", set())]


def test_same_lot_in_different_warehouses_has_separate_exclusions_and_capacity(evidence):
    evidence.competing["Stores"] = [("ROW-1", "LOT-A", 2)]
    evidence.competing["Ward"] = [("ROW-2", "LOT-A", 2)]
    evidence.availability.update({("Stores", "LOT-A"): 2, ("Ward", "LOT-A"): 2})
    assert check(evidence, selection(actual=2, child="ROW-1"),
                 selection("MR-2", actual=2, warehouse="Ward", child="ROW-2")) is None
    assert evidence.scan_calls == [("Stores", {"ROW-1"}), ("Ward", {"ROW-2"})]
    assert evidence.lot_calls == [("Stores", "LOT-A"), ("Ward", "LOT-A")]


@pytest.mark.parametrize("bad", [None, True, "4", Decimal("NaN")])
def test_unavailable_lot_quantity_refuses(evidence, bad):
    evidence.availability["Stores", "LOT-A"] = bad
    with pytest.raises(ValueError):
        check(evidence, selection())


def test_missing_native_availability_or_ambiguous_competing_evidence_refuses(evidence, monkeypatch):
    with pytest.raises(ValueError):
        check(evidence, selection())
    assert evidence.lot_calls == [("Stores", "LOT-A")]

    def ambiguous(*args, **kwargs):
        raise ValueError("private competing Pick List")

    evidence.lot_calls.clear()
    monkeypatch.setattr(dispensing_stock, "outstanding_quantities", ambiguous)
    with pytest.raises(ValueError, match="^$"):
        check(evidence, selection())
    assert evidence.lot_calls == []


@pytest.mark.parametrize("defect", ["request", "exclusion", "mixed-mode", "bin-qty", "company", "stock-uom"])
def test_invalid_group_never_reads_native_availability(evidence, defect):
    first = selection(child="ROW-1")
    other = selection(
        "MR-1" if defect == "request" else "MR-2",
        actual=5 if defect == "bin-qty" else 4,
        child=None if defect == "mixed-mode" else "ROW-1" if defect == "exclusion" else "ROW-2",
    )
    if defect == "company":
        other[0]["company"] = "Other"
    if defect == "stock-uom":
        other[0]["stock_uom"] = "Box"
    with pytest.raises(ValueError):
        check(evidence, first, other)
    assert not evidence.scan_calls and not evidence.lot_calls


def test_empty_group_and_plain_stock_are_not_lot_demand_callers(evidence):
    ordinary = selection()
    del ordinary[0]["batch_no"]
    with pytest.raises(ValueError):
        check(evidence, ordinary)
    with pytest.raises(ValueError):
        check(evidence)
    assert not evidence.scan_calls and not evidence.lot_calls
