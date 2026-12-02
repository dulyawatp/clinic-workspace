import base64
import json
from dataclasses import replace
from unittest.mock import patch

import pytest

from clinic_photos.publication import contracts, journal

IMAGE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGM4wcUFAAJ6AN1n"
    "J0J9AAAAAElFTkSuQmCC"
)
LEGACY = ('{"appointment":"A","appointment_creation":"ac","body_area":"Arm",'
          '"encounter":null,"encounter_creation":null,"grant_audit":"grant",'
          '"patient":"P","patient_creation":"pc","slot":"Before","viewpoint":"Front"}')


def binding(**changes):
    values = dict(appointment="A", patient="P", slot="Before", encounter=None,
                  body_area="Arm", viewpoint="Front", appointment_creation="ac",
                  patient_creation="pc", encounter_creation=None, grant_audit="grant")
    return contracts.VisitBinding(**(values | changes))


def request(value):
    return contracts.SaveRequest(kind=contracts.VISIT_ORIGINAL_CREATE,
                                 request_key="request-key-0001", visit_binding=value,
                                 image_bytes=IMAGE)


def decode(encoded):
    with patch.object(journal, "_staged_from_row"), \
         patch.object(journal, "_staged_payload", return_value=IMAGE):
        return journal._request_from_row({"visit_binding_json": encoded},
                                         contracts.VISIT_ORIGINAL_CREATE,
                                         "request-key-0001")


def test_legacy_bytes_digest_and_roundtrip_unchanged():
    original = binding()
    assert journal._visit_json(original) == LEGACY
    assert journal.payload_digest(request(original)) == "d370a566b3f0f8f564418522816148e46ed29e744a45dca091dd737b246a324a"
    assert decode(LEGACY).visit_binding == original


def test_appointment_after_roundtrip_preserves_legacy_encounter_bytes_and_target():
    old = binding(slot="After", encounter="E", encounter_creation="ec")
    expected = LEGACY.replace('"slot":"Before"', '"slot":"After"').replace(
        '"encounter":null,"encounter_creation":null', '"encounter":"E","encounter_creation":"ec"')
    assert journal._visit_json(old) == expected
    assert decode(expected).visit_binding == old
    new = binding(slot="After", doctor_practitioner="DR")
    assert decode(journal._visit_json(new)).visit_binding == new
    assert contracts.visit_target_identity(old) == contracts.visit_target_identity(new)
    assert journal.payload_digest(request(old)) != journal.payload_digest(request(new))
    assert journal.payload_digest(request(new)) != journal.payload_digest(
        request(replace(new, doctor_practitioner="OTHER")))


@pytest.mark.parametrize("changes", [
    {"slot": "After"},
    {"slot": "After", "encounter": "E", "doctor_practitioner": "DR"},
    {"slot": "After", "encounter_creation": "ec", "doctor_practitioner": "DR"},
    {"slot": "After", "encounter": "E", "encounter_creation": "ec", "doctor_practitioner": "DR"},
    {"slot": "After", "doctor_practitioner": None},
    {"slot": "After", "doctor_practitioner": ""},
    {"doctor_practitioner": "DR"},
])
def test_malformed_or_ambiguous_doctor_binding_fails_decode(changes):
    row = json.loads(LEGACY)
    row.update(changes)
    with pytest.raises(journal.JournalIntegrityError):
        decode(json.dumps(row, sort_keys=True, separators=(",", ":")))

@pytest.mark.parametrize("kind,day,company", [
    ("REC", "2026-11-25", "Clinic"),
    ("non_REC", None, None),
])
def test_versioned_scope_roundtrip_and_target_identity(kind, day, company):
    scope = contracts.BeforeScope(version=1, kind=kind, clinic_date=day, company=company)
    scoped = replace(binding(), before_scope=scope)
    assert decode(journal._visit_json(scoped)).visit_binding == scoped
    assert contracts.visit_target_identity(scoped) == contracts.visit_target_identity(binding())
    assert journal.payload_digest(request(scoped)) != journal.payload_digest(request(binding()))


@pytest.mark.parametrize("scope", [
    {"version": True, "kind": "REC", "clinic_date": "2026-11-25", "company": "Clinic"},
    {"version": 2, "kind": "REC", "clinic_date": "2026-11-25", "company": "Clinic"},
    {"version": 1, "kind": "REC", "clinic_date": "2026-2-01", "company": "Clinic"},
    {"version": 1, "kind": "REC", "clinic_date": "2026-02-30", "company": "Clinic"},
    {"version": 1, "kind": "REC", "clinic_date": "2026-11-25", "company": " Clinic"},
    {"version": 1, "kind": "REC", "clinic_date": "2026-11-25", "company": "Clinic\nOther"},
    {"version": 1, "kind": "REC", "clinic_date": "2026-11-25", "company": "Clinic", "extra": 1},
    {"version": 1, "kind": "non_REC"},
    {"version": 1, "kind": "non_REC", "clinic_date": "2026-11-25", "company": None},
    {"version": 1, "kind": "other", "clinic_date": None, "company": None},
])
def test_bad_scope_rejected_on_decode(scope):
    row = json.loads(LEGACY)
    row["before_scope"] = scope
    with pytest.raises(journal.JournalIntegrityError):
        decode(json.dumps(row, sort_keys=True, separators=(",", ":")))


def test_noncanonical_scope_and_scope_on_after_rejected():
    row = json.loads(LEGACY)
    row["before_scope"] = {"version": 1, "kind": "REC", "clinic_date": "2026-11-25", "company": "Clinic"}
    with pytest.raises(journal.JournalIntegrityError):
        decode(json.dumps(row))
    row.update(slot="After", encounter="E", encounter_creation="ec")
    with pytest.raises(journal.JournalIntegrityError):
        decode(json.dumps(row, sort_keys=True, separators=(",", ":")))
    scope = contracts.BeforeScope(version=1, kind="REC", clinic_date="2026-11-25", company="Clinic")
    with pytest.raises(contracts.PublicationValidationError):
        binding(slot="After", encounter="E", encounter_creation="ec", before_scope=scope)
    row = json.loads(LEGACY)
    row["before_scope"] = None
    with pytest.raises(journal.JournalIntegrityError):
        decode(json.dumps(row, sort_keys=True, separators=(",", ":")))
