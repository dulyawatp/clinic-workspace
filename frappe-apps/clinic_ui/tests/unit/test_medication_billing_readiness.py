"""Check that Doctor-reviewed prescriptions can be published without Pharmacy."""

from copy import deepcopy
from hashlib import sha256

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.doctor_medication_billing import reviewed_medications
from clinic_ui.runtime import medication_billing_rows as billing_rows

from .test_doctor_medication_billing import visit


VERSION = "2026-12-21 09:00:00"
CUSTOMER = "Native Customer"


def test_doctor_reader_provides_all_medication_row_evidence(visit):
    doctor = reviewed_medications(visit.gateway, visit.appointment, visit.encounter)
    assert billing_rows.medication_billing_rows(visit.appointment.company, doctor) == ({
        "source_ref": "MR-A", "medication": "MED-A", "item_ref": "ITEM-A",
        "quantity": 2, "stock_uom": "Nos", "request_version": "2026-12-21 10:00:00",
        "medication_version": "2026-12-21 09:00:00", "state": "present",
    },)
    assert visit.get_doc_calls == [("Medication Request", "MR-A")]


def test_extra_request_cannot_leave_a_partial_doctor_medication_set(visit):
    visit.count_value = 2
    with pytest.raises(LinkedEncounterError, match="^reviewed medications unavailable$"):
        reviewed_medications(visit.gateway, visit.appointment, visit.encounter)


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
    catalogue = ({
        "item_ref": "ITEM-1", "service_display": "Medication One",
        "source": "authorized_billing_catalogue",
    },)
    return source, reviewed, catalogue


def test_mixed_source_carries_only_billing_rows_without_mutating_inputs(mixed_evidence):
    source, reviewed, catalogue = mixed_evidence
    original = deepcopy(mixed_evidence)
    mixed = billing_rows.with_medication_sources(*mixed_evidence, customer=CUSTOMER)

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
    assert billing_rows.with_medication_sources(source, reviewed[::-1], catalogue, customer=CUSTOMER) == mixed
    mixed["sources"][0]["state"] = "present"
    mixed["catalogue"]["entries"][0]["service_display"] = "Other Consultation"
    mixed["catalogue"]["entries"][1]["service_display"] = "Other Medication"
    assert mixed_evidence == original


def test_mixed_source_revision_binds_private_evidence(mixed_evidence):
    source, reviewed, catalogue = mixed_evidence
    mixed = billing_rows.with_medication_sources(*mixed_evidence, customer=CUSTOMER)
    changed_version = "2026-12-20 09:00:00"
    changes = [
        (dict(source, source_revision="new-prior-revision"), reviewed, catalogue, CUSTOMER),
        (source, reviewed, (dict(catalogue[0], service_display="New Medication Label"),), CUSTOMER),
        (source, reviewed, catalogue, "Other Customer"),
        (
            source, tuple(dict(row, stock_uom="Each") for row in reviewed), catalogue, CUSTOMER,
        ),
        (
            source, tuple(dict(row, item_code="ITEM-2") for row in reviewed),
            (dict(catalogue[0], item_ref="ITEM-2"),), CUSTOMER,
        ),
        *[
            (source, (dict(reviewed[0], **fields), reviewed[1]), catalogue, CUSTOMER)
            for fields in (
                {"medication_version": changed_version}, {"request_version": changed_version},
                {"medication": "MED-3"}, {"request": "MR-3"}, {"quantity": 4}, {"billable": False},
            )
        ],
    ]
    for changed_source, changed_reviewed, changed_catalogue, customer in changes:
        changed = billing_rows.with_medication_sources(
            changed_source, changed_reviewed, changed_catalogue, customer=customer,
        )
        assert changed["source_revision"] != mixed["source_revision"]
        assert changed["event_id"] != mixed["event_id"]


@pytest.mark.parametrize("customer", [None, False, 1, "", " ", " Customer", "Bad\nCustomer", "C" * 141])
def test_medication_source_rejects_invalid_customer(mixed_evidence, customer):
    with pytest.raises(LinkedEncounterError, match="^medication billing rows unavailable$"):
        billing_rows.with_medication_sources(*mixed_evidence, customer=customer)


def test_mixed_source_rejects_inexact_catalogue(mixed_evidence):
    source, reviewed, catalogue = mixed_evidence
    entry, = catalogue
    for entries in (
        (), (entry, entry), (*catalogue, dict(entry, item_ref="EXTRA")),
        (dict(entry, item_ref="WRONG"),), (dict(entry, source="browser"),),
        (dict(entry, service_display="Malformed\nlabel"),), (dict(entry, version=VERSION),),
        (dict(entry, item_ref=[]),), ([entry],), {"ITEM-1": entry},
    ):
        with pytest.raises(LinkedEncounterError, match="^medication billing rows unavailable$"):
            billing_rows.with_medication_sources(source, reviewed, entries, customer=CUSTOMER)


def test_empty_medication_source_is_unchanged(mixed_evidence):
    source, _, catalogue = mixed_evidence
    assert billing_rows.with_medication_sources(source, (), (), customer=None) is source
    with pytest.raises(LinkedEncounterError, match="^medication billing rows unavailable$"):
        billing_rows.with_medication_sources(source, (), catalogue, customer=CUSTOMER)


def test_mixed_source_rejects_non_reprojection_and_unsafe_billing_rows(mixed_evidence):
    source, reviewed, catalogue = mixed_evidence
    with pytest.raises(LinkedEncounterError, match="^medication billing rows unavailable$"):
        billing_rows.with_medication_sources(
            dict(source, reprojection_authorized=False), reviewed, catalogue, customer=CUSTOMER,
        )
    for fields in ({"stock_uom": "Unsafe\nBox"}, {"quantity": 9007199254740992}):
        with pytest.raises(LinkedEncounterError, match="^medication billing rows unavailable$"):
            billing_rows.with_medication_sources(
                source, (dict(reviewed[0], **fields),), catalogue, customer=CUSTOMER,
            )
