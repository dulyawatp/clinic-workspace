import pytest

from clinic_ui.core.cashier_billing_handoff import MAX_ROWS
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.medication_billing_rows import medication_billing_rows


COMPANY = "Clinic"
REQUEST_VERSION = "2026-12-21 09:00:00"
MEDICATION_VERSION = "2026-12-20 10:00:00.000001"
PICK_VERSION = "2026-12-21 09:15:00"


def _reviewed(index=1, **changes):
    return {
        "request": f"MR-{index}", "medication": "MED-1", "item_code": "SKU-1",
        "billable": True, "stock_uom": "Each", "medication_version": MEDICATION_VERSION,
        "request_version": REQUEST_VERSION, "quantity": 2, **changes,
    }


def _prepared(index=1, **changes):
    return {
        "request": f"MR-{index}", "version": REQUEST_VERSION, "company": COMPANY,
        "item_code": "SKU-1", "quantity": 2, "stock_uom": "Each", "warehouse": "Pharmacy",
        "pick": f"PICK-{index}", "pick_version": PICK_VERSION, "pick_item": f"LINE-{index}",
        "bin": "BIN-1", "actual_qty": 4, **changes,
    }


def test_empty_medication_set():
    assert medication_billing_rows(COMPANY, (), ()) == ()


def test_joins_reversed_same_sku_by_request_and_projects_only_billing_fields():
    assert medication_billing_rows(
        COMPANY, (_reviewed(), _reviewed(2, medication="MED-2", billable=False)),
        (_prepared(2), _prepared()),
    ) == (
        {
            "source_ref": "MR-1", "item_ref": "SKU-1", "quantity": 2, "stock_uom": "Each",
            "request_version": REQUEST_VERSION, "medication_version": MEDICATION_VERSION,
            "state": "present", "pick": "PICK-1", "pick_version": PICK_VERSION,
            "pick_item": "LINE-1", "warehouse": "Pharmacy",
        },
        {
            "source_ref": "MR-2", "item_ref": "SKU-1", "quantity": 2, "stock_uom": "Each",
            "request_version": REQUEST_VERSION, "medication_version": MEDICATION_VERSION,
            "state": "no_charge", "pick": "PICK-2", "pick_version": PICK_VERSION,
            "pick_item": "LINE-2", "warehouse": "Pharmacy",
        },
    )


@pytest.mark.parametrize("reviewed,prepared", [
    ((_reviewed(), _reviewed()), (_prepared(), _prepared(2))),
    ((_reviewed(), _reviewed(2)), (_prepared(), _prepared(2, request="MR-1"))),
    ((_reviewed(), _reviewed(2)), (_prepared(), _prepared(2, pick="PICK-1"))),
    ((_reviewed(), _reviewed(2)), (_prepared(), _prepared(2, pick_item="LINE-1"))),
    ((_reviewed(),), ()),
    ((), (_prepared(),)),
    ((_reviewed(),), (_prepared(2),)),
])
def test_rejects_non_bijective_evidence(reviewed, prepared):
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(COMPANY, reviewed, prepared)


@pytest.mark.parametrize("changes", [
    {"version": "2026-12-21 08:00:00"},
    {"version": "2026-12-21T09:00:00"},
    {"company": "Other Clinic"},
    {"quantity": 3},
    {"quantity": 2.0},
    {"stock_uom": "Box"},
    {"item_code": "SKU-2"},
    {"pick_version": "2026-12-21 09:15:00+00:00"},
    {"pick_version": "2026-12-21"},
    {"pick": ""},
    {"bin": "BIN-1 "},
    {"actual_qty": float("inf")},
    {"actual_qty": float("nan")},
    {"actual_qty": True},
    {"actual_qty": "4"},
    {"actual_qty": 1.5},
    {"unexpected": None},
])
def test_rejects_invalid_or_drifted_preparation(changes):
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(COMPANY, (_reviewed(),), (_prepared(**changes),))


@pytest.mark.parametrize("changes", [
    {"billable": 0}, {"billable": "false"}, {"billable": None},
    {"request_version": 1}, {"medication_version": "2026-12-20T10:00:00.000001"},
    {"medication_version": None}, {"quantity": True}, {"quantity": 0}, {"quantity": -1},
    {"medication": ""}, {"clinical_note": "not evidence"},
])
def test_rejects_invalid_review_fields(changes):
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(COMPANY, (_reviewed(**changes),), (_prepared(),))


def test_rejects_matching_noncanonical_request_versions():
    version = "2026-12-21T09:00:00"
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(
            COMPANY, (_reviewed(request_version=version),), (_prepared(version=version),),
        )


def test_rejects_missing_billable_flag():
    reviewed = _reviewed()
    del reviewed["billable"]
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(COMPANY, (reviewed,), (_prepared(),))


@pytest.mark.parametrize("reviewed,prepared", [
    ([_reviewed()], (_prepared(),)),
    ((_reviewed(),), [_prepared()]),
    ((None,), (_prepared(),)),
    ((_reviewed(),), (None,)),
])
def test_rejects_wrong_container_shapes(reviewed, prepared):
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(COMPANY, reviewed, prepared)


def test_rejects_invalid_company_even_when_empty():
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows("", (), ())


@pytest.mark.parametrize("review_change,prepared_change", [
    ({}, {"warehouse": "Other Warehouse"}),
    ({"item_code": "SKU-2"}, {"item_code": "SKU-2"}),
    ({}, {"bin": "BIN-2"}),
    ({"stock_uom": "Box"}, {"stock_uom": "Box"}),
    ({}, {"actual_qty": 5}),
])
def test_rejects_conflicting_bin_evidence(review_change, prepared_change):
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(
            COMPANY, (_reviewed(), _reviewed(2, **review_change)),
            (_prepared(), _prepared(2, **prepared_change)),
        )


def test_rejects_combined_bin_overdraw_including_no_charge():
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(
            COMPANY, (_reviewed(), _reviewed(2, medication="MED-2", billable=False)),
            (_prepared(actual_qty=3), _prepared(2, actual_qty=3)),
        )


def test_rejects_conflicting_stock_units_for_same_item_across_warehouses():
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(
            COMPANY, (_reviewed(), _reviewed(2, medication="MED-2", stock_uom="Box")),
            (_prepared(), _prepared(2, warehouse="Other Warehouse", bin="BIN-2", stock_uom="Box")),
        )


def test_rejects_conflicting_medication_versions_across_items():
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(
            COMPANY, (_reviewed(), _reviewed(2, item_code="SKU-2", medication_version=REQUEST_VERSION)),
            (_prepared(), _prepared(2, item_code="SKU-2", bin="BIN-2")),
        )


def test_rejects_conflicting_billable_flags_for_same_medication_and_item():
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(
            COMPANY, (_reviewed(), _reviewed(2, billable=False)), (_prepared(), _prepared(2)),
        )


def test_allows_different_billable_flags_for_distinct_items_of_same_medication():
    rows = medication_billing_rows(
        COMPANY, (_reviewed(), _reviewed(2, item_code="SKU-2", billable=False)),
        (_prepared(), _prepared(2, item_code="SKU-2", bin="BIN-2")),
    )
    assert tuple(row["state"] for row in rows) == ("present", "no_charge")


def test_tracks_each_warehouse_bin_separately():
    rows = medication_billing_rows(
        COMPANY, (_reviewed(), _reviewed(2)),
        (_prepared(actual_qty=2), _prepared(2, warehouse="Other Warehouse", bin="BIN-2", actual_qty=2.5)),
    )
    assert tuple(row["warehouse"] for row in rows) == ("Pharmacy", "Other Warehouse")


@pytest.mark.parametrize("count", [MAX_ROWS, MAX_ROWS + 1])
def test_bounded_by_core_max_rows(count):
    reviewed = tuple(_reviewed(i) for i in range(count))
    prepared = tuple(_prepared(i, actual_qty=2 * count) for i in range(count))
    if count == MAX_ROWS:
        assert len(medication_billing_rows(COMPANY, reviewed, prepared)) == MAX_ROWS
    else:
        with pytest.raises(LinkedEncounterError):
            medication_billing_rows(COMPANY, reviewed, prepared)
