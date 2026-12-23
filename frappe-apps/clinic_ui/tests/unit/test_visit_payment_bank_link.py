from types import SimpleNamespace

import pytest

from clinic_ui.runtime.frappe_gateway import Gateway


@pytest.mark.parametrize("mode", ["Cash", "Credit Card", "Wire Transfer"])
def test_native_receipt_writes_bank_link_only_for_selected_wire_destination(mode):
    saved = []

    def get_doc(fields):
        return SimpleNamespace(
            name="PE-1", insert=lambda: saved.append(fields), submit=lambda: saved.append("submitted"),
        )

    destination = "Clinic receiving account"
    prepared = {
        "company": "Clinic", "party": "Customer", "paid_from": "Receivable",
        "paid_to": "Selected bank" if mode == "Wire Transfer" else mode,
        "paid_amount": 1500, "received_amount": 1500, "posting_date": "2026-12-23",
        "reference_date": "2026-12-22", "reference_no": "REF-1" if mode != "Cash" else "",
        "mode_of_payment": mode,
        "references": [{"reference_doctype": "Sales Invoice", "reference_name": "INV-1",
                        "allocated_amount": 1500}],
    }
    if mode == "Wire Transfer":
        prepared["bank_account"] = destination
    assert Gateway(SimpleNamespace(get_doc=get_doc)).create_native_payment_entry(prepared) == "PE-1"
    fields, submitted = saved
    assert submitted == "submitted"
    assert fields["payment_type"] == "Receive" and fields["party_type"] == "Customer"
    assert fields["paid_to"] == prepared["paid_to"]
    assert fields["reference_date"] == "2026-12-22"
    if mode == "Wire Transfer":
        assert fields["bank_account"] == destination
    else:
        assert "bank_account" not in fields
