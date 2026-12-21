import pytest

from clinic_ui.core.cashier_billing_handoff import MAX_ROWS
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.medication_billing_rows import medication_billing_rows


COMPANY = "Clinic"
REQUEST_VERSION = "2026-12-21 09:00:00"
MEDICATION_VERSION = "2026-12-20 10:00:00.000001"


def _reviewed(index=1, **changes):
    return {
        "request": f"MR-{index}", "medication": "MED-1", "item_code": "SKU-1",
        "billable": True, "stock_uom": "Each", "medication_version": MEDICATION_VERSION,
        "request_version": REQUEST_VERSION, "quantity": 2, **changes,
    }


def test_empty_medication_set():
    assert medication_billing_rows(COMPANY, ()) == ()


def test_distinct_requests_for_same_sku_keep_exact_medication_and_charge_flag():
    assert medication_billing_rows(
        COMPANY, (_reviewed(), _reviewed(2, medication="MED-2", billable=False)),
    ) == (
        {
            "source_ref": "MR-1", "item_ref": "SKU-1", "quantity": 2, "stock_uom": "Each",
            "request_version": REQUEST_VERSION, "medication_version": MEDICATION_VERSION,
            "medication": "MED-1", "state": "present",
        },
        {
            "source_ref": "MR-2", "item_ref": "SKU-1", "quantity": 2, "stock_uom": "Each",
            "request_version": REQUEST_VERSION, "medication_version": MEDICATION_VERSION,
            "medication": "MED-2", "state": "no_charge",
        },
    )


def test_rejects_duplicate_request_even_for_a_different_medication():
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(COMPANY, (_reviewed(), _reviewed(medication="MED-2")))


@pytest.mark.parametrize("changes", [
    {"billable": 0}, {"billable": "false"}, {"billable": None},
    {"request_version": 1}, {"medication_version": "2026-12-20T10:00:00.000001"},
    {"medication_version": None}, {"quantity": True}, {"quantity": 0}, {"quantity": -1},
    {"quantity": 2.0}, {"quantity": 9_007_199_254_740_992},
    {"medication": ""}, {"request": ""}, {"item_code": " SKU-1"}, {"stock_uom": ""},
    {"clinical_note": "not evidence"},
    {"pick": "PICK-1"}, {"bin": "BIN-1"}, {"actual_qty": 0},
])
def test_rejects_invalid_review_fields(changes):
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(COMPANY, (_reviewed(**changes),))


def test_rejects_noncanonical_request_version():
    version = "2026-12-21T09:00:00"
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(COMPANY, (_reviewed(request_version=version),))


def test_rejects_missing_billable_flag():
    reviewed = _reviewed()
    del reviewed["billable"]
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(COMPANY, (reviewed,))


@pytest.mark.parametrize("reviewed", [[_reviewed()], (None,)])
def test_rejects_wrong_container_shapes(reviewed):
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(COMPANY, reviewed)


def test_rejects_invalid_company_even_when_empty():
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows("", ())


def test_rejects_conflicting_stock_units_for_same_item():
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(
            COMPANY, (_reviewed(), _reviewed(2, medication="MED-2", stock_uom="Box")),
        )


def test_rejects_conflicting_medication_versions_across_items():
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(
            COMPANY, (_reviewed(), _reviewed(2, item_code="SKU-2", medication_version=REQUEST_VERSION)),
        )


def test_rejects_conflicting_billable_flags_for_same_medication_and_item():
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(
            COMPANY, (_reviewed(), _reviewed(2, billable=False)),
        )


def test_allows_different_billable_flags_for_distinct_items_of_same_medication():
    rows = medication_billing_rows(
        COMPANY, (_reviewed(), _reviewed(2, item_code="SKU-2", billable=False)),
    )
    assert tuple(row["state"] for row in rows) == ("present", "no_charge")


@pytest.mark.parametrize("count", [MAX_ROWS, MAX_ROWS + 1])
def test_bounded_by_core_max_rows(count):
    reviewed = tuple(_reviewed(i) for i in range(count))
    if count == MAX_ROWS:
        assert len(medication_billing_rows(COMPANY, reviewed)) == MAX_ROWS
    else:
        with pytest.raises(LinkedEncounterError):
            medication_billing_rows(COMPANY, reviewed)
