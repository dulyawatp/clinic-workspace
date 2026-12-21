"""Check both role-specific projections against the same prescription."""

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.doctor_medication_billing import reviewed_medications

from .test_dispensing_history import history
from .test_dispensing_orders import VERSION, orders
from .test_dispensing_pick import picking
from .test_dispensing_preparation import preparation
from .test_doctor_medication_billing import add_request, visit


def test_only_matching_submitted_pick_can_complete_the_doctors_row(visit, picking):
    from clinic_ui.runtime.dispensing_pick import prepared_medication
    from clinic_ui.runtime.medication_billing_rows import medication_billing_rows

    shared = picking.docs["Medication Request", "MR-B"]
    for document in (visit.appointment, visit.encounter):
        document.patient = shared.patient
        document.practitioner = shared.practitioner
    visit.encounter.name = visit.child.parent = shared.order_group
    request = add_request(
        visit, patient=shared.patient, practitioner=shared.practitioner,
        order_group=shared.order_group, medication_item=shared.medication_item,
        modified=shared.modified, quantity=shared.quantity,
    )
    visit.child.medication_request = request.name
    visit.child.medication = request.medication
    visit.list_rows = [{"name": request.name}]
    visit.requests = {request.name: request}
    visit.evidence_overrides[request.name] = {
        "request": request.name, "medication": request.medication, "item_code": "ITEM-A",
        "billable": True, "stock_uom": "Box", "medication_version": "2026-12-19 09:00:00",
    }
    doctor = reviewed_medications(visit.gateway, visit.appointment, visit.encounter)
    pick, location = picking.existing(status=1)
    pharmacy = prepared_medication(picking.gateway, request.name, VERSION)
    company = visit.appointment.company
    assert medication_billing_rows(company, doctor, (pharmacy,)) == ({
        "source_ref": request.name, "item_ref": "ITEM-A", "quantity": 4, "stock_uom": "Box",
        "request_version": VERSION, "medication_version": "2026-12-19 09:00:00",
        "state": "present", "pick": pick.name, "pick_version": pick.modified,
        "pick_item": location.name, "warehouse": "W-A",
    },)
    with pytest.raises(LinkedEncounterError):
        medication_billing_rows(company, doctor, (dict(pharmacy, request="MR-A"),))
    picking.bin.actual_qty = 3
    with pytest.raises(LinkedEncounterError, match="^prepared medication unavailable$"):
        prepared_medication(picking.gateway, request.name, VERSION)
    assert picking.writes == []
