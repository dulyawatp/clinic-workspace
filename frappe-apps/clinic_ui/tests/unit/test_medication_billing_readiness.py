"""Check both role-specific projections against the same prescription."""

from copy import deepcopy
from hashlib import sha256

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.doctor_medication_billing import reviewed_medications
from clinic_ui.runtime import medication_billing_rows as billing_rows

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


@pytest.fixture
def mixed_evidence():
    consultation = {
        "item_ref": "CONSULT", "service_display": "Consultation",
        "source": "authorized_billing_catalogue",
    }
    source = {
        "site": "clinic.test", "company": "Clinic", "appointment_number": "APPT-1",
        "source_revision": "prior-revision", "event_id": "reprojection-prior-event",
        "event": "authorized_reprojection", "native_submit_succeeded": False,
        "reprojection_authorized": True,
        "sources": [{
            "source_ref": "APPT-1", "appointment_number": "APPT-1", "kind": "consultation",
            "item_ref": "CONSULT", "quantity": 1, "billing_status": None, "state": "unknown",
        }],
        "catalogue": {
            "site": "clinic.test", "company": "Clinic", "authorized": True,
            "entries": [consultation],
        },
    }
    reviewed = (
        {
            "request": "MR-1", "medication": "MED-1", "item_code": "ITEM-1", "billable": True,
            "stock_uom": "Box", "medication_version": VERSION, "request_version": VERSION,
            "quantity": 2,
        },
        {
            "request": "MR-2", "medication": "MED-2", "item_code": "ITEM-1", "billable": False,
            "stock_uom": "Box", "medication_version": VERSION, "request_version": VERSION,
            "quantity": 3,
        },
    )
    prepared = tuple({
        "request": row["request"], "version": VERSION, "company": "Clinic",
        "item_code": "ITEM-1", "quantity": row["quantity"], "stock_uom": "Box",
        "warehouse": "Warehouse-1", "pick": f"PICK-{index}", "pick_version": VERSION,
        "pick_item": f"CHILD-{index}", "bin": "BIN-1", "actual_qty": 5,
    } for index, row in enumerate(reviewed, 1))
    catalogue = ({
        "item_ref": "ITEM-1", "service_display": "Medication One",
        "source": "authorized_billing_catalogue",
    },)
    return source, reviewed, prepared, catalogue


def test_mixed_source_carries_only_billing_rows_without_mutating_inputs(mixed_evidence):
    source, reviewed, prepared, catalogue = mixed_evidence
    original = deepcopy(mixed_evidence)
    mixed = billing_rows.with_medication_sources(*mixed_evidence)

    assert mixed["source_revision"] != source["source_revision"]
    event = f"APPT-1\0reprojection-prior-event\0{mixed['source_revision']}"
    assert mixed["event_id"] == "reprojection-" + sha256(event.encode()).hexdigest()
    assert mixed == {
        **source, "source_revision": mixed["source_revision"], "event_id": mixed["event_id"],
        "sources": [
            source["sources"][0],
            {
                "source_ref": "MR-1", "appointment_number": "APPT-1", "kind": "medication",
                "item_ref": "ITEM-1", "quantity": 2, "billing_status": "Pending",
                "state": "present", "stock_uom": "Box",
            },
            {
                "source_ref": "MR-2", "appointment_number": "APPT-1", "kind": "medication",
                "item_ref": "ITEM-1", "quantity": 3, "billing_status": "Pending",
                "state": "no_charge", "stock_uom": "Box",
            },
        ],
        "catalogue": {**source["catalogue"], "entries": [*source["catalogue"]["entries"], *catalogue]},
    }
    assert billing_rows.with_medication_sources(source, reviewed[::-1], prepared[::-1], catalogue) == mixed
    mixed["sources"][0]["state"] = "present"
    mixed["catalogue"]["entries"][0]["service_display"] = "Other Consultation"
    mixed["catalogue"]["entries"][1]["service_display"] = "Other Medication"
    assert mixed_evidence == original


def test_mixed_source_revision_binds_private_evidence(mixed_evidence):
    source, reviewed, prepared, catalogue = mixed_evidence
    mixed = billing_rows.with_medication_sources(*mixed_evidence)
    changed_version = "2026-12-20 09:00:00"
    changes = [
        (dict(source, source_revision="new-prior-revision"), reviewed, prepared, catalogue),
        (source, (dict(reviewed[0], medication_version=changed_version), reviewed[1]), prepared, catalogue),
        (
            source, (dict(reviewed[0], request_version=changed_version), reviewed[1]),
            (dict(prepared[0], version=changed_version), prepared[1]), catalogue,
        ),
        (source, reviewed, (dict(prepared[0], pick_version=changed_version), prepared[1]), catalogue),
        (source, reviewed, (dict(prepared[0], pick_item="CHILD-3"), prepared[1]), catalogue),
        (source, reviewed, (dict(prepared[0], warehouse="Warehouse-2", bin="BIN-2"), prepared[1]), catalogue),
        (source, reviewed, prepared, (dict(catalogue[0], service_display="New Medication Label"),)),
    ]
    for evidence in changes:
        changed = billing_rows.with_medication_sources(*evidence)
        assert changed["source_revision"] != mixed["source_revision"]
        assert changed["event_id"] != mixed["event_id"]


def test_mixed_source_rejects_inexact_catalogue(mixed_evidence):
    source, reviewed, prepared, catalogue = mixed_evidence
    entry, = catalogue
    for entries in (
        (), (entry, entry), (*catalogue, dict(entry, item_ref="EXTRA")),
        (dict(entry, item_ref="WRONG"),), (dict(entry, source="browser"),),
        (dict(entry, service_display="Malformed\nlabel"),), (dict(entry, version=VERSION),),
        (dict(entry, item_ref=[]),), ([entry],), {"ITEM-1": entry},
    ):
        with pytest.raises(LinkedEncounterError, match="^medication billing rows unavailable$"):
            billing_rows.with_medication_sources(source, reviewed, prepared, entries)


def test_empty_medication_source_is_unchanged(mixed_evidence):
    source, _, _, catalogue = mixed_evidence
    assert billing_rows.with_medication_sources(source, (), (), ()) is source
    with pytest.raises(LinkedEncounterError, match="^medication billing rows unavailable$"):
        billing_rows.with_medication_sources(source, (), (), catalogue)


def test_mixed_source_rejects_non_reprojection_and_unsafe_billing_rows(mixed_evidence):
    source, reviewed, prepared, catalogue = mixed_evidence
    with pytest.raises(LinkedEncounterError, match="^medication billing rows unavailable$"):
        billing_rows.with_medication_sources(
            dict(source, reprojection_authorized=False), reviewed, prepared, catalogue,
        )
    for fields in ({"stock_uom": "Unsafe\nBox"}, {"quantity": 9007199254740992}):
        with pytest.raises(LinkedEncounterError, match="^medication billing rows unavailable$"):
            billing_rows.with_medication_sources(
                source, (dict(reviewed[0], **fields),),
                (dict(prepared[0], actual_qty=9007199254740992, **fields),), catalogue,
            )
