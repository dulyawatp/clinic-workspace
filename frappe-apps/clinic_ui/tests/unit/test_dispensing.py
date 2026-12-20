from types import SimpleNamespace

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing, production_linked
from clinic_ui.endpoints import production_read


@pytest.fixture
def visit(monkeypatch):
    actor = "doc@example.test"
    context = {"appointment": "APT-A", "patient": "PAT-A", "practitioner": "DOC-A", "status": "Closed"}
    appointment = SimpleNamespace(
        doctype="Patient Appointment", name="APT-A", patient="PAT-A", practitioner="DOC-A",
        status="Closed", company="A",
    )
    encounter = SimpleNamespace(
        doctype="Patient Encounter", name="ENC-A", appointment="APT-A", patient="PAT-A",
        practitioner="DOC-A", company="A", docstatus=1, drug_prescription=[],
    )
    docs = {(doc.doctype, doc.name): doc for doc in (appointment, encounter)}
    for name in ("MR-A", "MR-B"):
        medication = "MED-" + name[-1]
        request = SimpleNamespace(
            doctype="Medication Request", name=name, patient="PAT-A", company="A",
            order_group="ENC-A", modified="2026-12-20 12:00:00", docstatus=1,
            status="active-Medication Request Status", medication=medication,
            medication_item="ITEM-A", phone="private phone", comment="private comment",
        )
        docs[request.doctype, name] = request
        encounter.drug_prescription.append(SimpleNamespace(
            doctype="Drug Prescription", parent="ENC-A", parenttype="Patient Encounter",
            parentfield="drug_prescription", docstatus=1, medication_request=name,
            medication=medication, drug_code="ITEM-A",
        ))

    state = SimpleNamespace(
        docs=docs, appointment=appointment, encounter=encounter, context=context,
        request=docs["Medication Request", "MR-B"], encounters=["ENC-A"],
        selected="DOC", denied=set(), inaccessible_fields=set(), roster_available=True,
        child_masked_without_parent=set(),
    )

    def approve(gateway, allowed_codes, *, strict_selection):
        assert strict_selection is True and allowed_codes == {"DOC"}
        if state.selected is None:
            return None
        if state.selected not in allowed_codes:
            raise PermissionError("private actor")
        return None, SimpleNamespace(user=actor), state.selected

    def read_context(gateway, number, user):
        assert number == "APT-A" and user == actor
        return context, "opaque-private-patient-reference"

    def get_list(doctype, *, filters, fields, limit_page_length):
        assert doctype == "Patient Encounter"
        assert filters == {"appointment": "APT-A", "docstatus": 1}
        assert fields == ["name"] and limit_page_length == 2
        return [{"name": name} for name in state.encounters]

    def has_permission(doctype, *, ptype, doc, user, print_logs):
        assert user == actor and print_logs is False
        return doc is docs[doctype, doc.name] and (doctype, ptype) not in state.denied

    def linked_fields(doctype, fields, *, parent_meta=None):
        if doctype == "Drug Prescription":
            assert parent_meta == "Patient Encounter"
            if state.child_masked_without_parent.intersection(fields):
                raise PermissionError("child masked without parent context")
        if any((doctype, field) in state.inaccessible_fields for field in fields):
            raise PermissionError("private field")
        return doctype

    def fields_readable(meta, fields, *, parenttype):
        assert meta == "Drug Prescription" and parenttype == "Patient Encounter"
        return not any((meta, field) in state.inaccessible_fields for field in fields)

    def recipients(gateway, company):
        assert company == "A"
        if not state.roster_available:
            raise LinkedEncounterError("private roster")
        return ("pha-a@example.test", "pha-b@example.test")

    state.gateway = SimpleNamespace(
        frappe=SimpleNamespace(
            session=SimpleNamespace(user=actor),
            get_doc=lambda doctype, name: docs[doctype, name],
            get_list=get_list,
            get_meta=lambda doctype: doctype,
            permissions=SimpleNamespace(has_permission=has_permission),
        ),
        _linked_fields=linked_fields,
        _fields_readable=fields_readable,
    )
    monkeypatch.setattr(production_read, "authorize_if_selected", approve)
    monkeypatch.setattr(production_linked, "read_context", read_context)
    monkeypatch.setattr(dispensing, "pharmacy_recipients", recipients)
    return state


def test_exact_request(visit):
    assert dispensing.review_release(visit.gateway, "APT-A", "MR-B") == {
        "appointment_number": "APT-A",
        "request": "MR-B",
        "version": "2026-12-20 12:00:00",
        "medication": "MED-B",
        "item_code": "ITEM-A",
        "recipients": ("pha-a@example.test", "pha-b@example.test"),
    }


def test_review_uses_current_request_version(visit):
    first = dispensing.review_release(visit.gateway, "APT-A", "MR-B")
    visit.request.modified = "2026-12-20 12:05:00"
    current = dispensing.review_release(visit.gateway, "APT-A", "MR-B")
    assert first["version"] != current["version"] == "2026-12-20 12:05:00"


@pytest.mark.parametrize("field,value", [
    ("modified", None),
    ("docstatus", 0),
    ("status", "on-hold-Medication Request Status"),
    ("status", "unknown-Medication Request Status"),
    ("status", "Active"),
    ("patient", "PAT-B"),
    ("company", "B"),
    ("order_group", "ENC-B"),
    ("medication", "MED-A"),
    ("medication_item", "ITEM-B"),
])
def test_unavailable_request(visit, field, value):
    setattr(visit.request, field, value)
    assert_unavailable(visit)


def assert_unavailable(visit):
    with pytest.raises(LinkedEncounterError) as failure:
        dispensing.review_release(visit.gateway, "APT-A", "MR-B")
    assert str(failure.value) == "dispensing release review unavailable"
    assert failure.value.__suppress_context__


def test_stale_closed_context_does_not_override_current_appointment(visit):
    visit.appointment.status = "Checked In"
    assert_unavailable(visit)


@pytest.mark.parametrize("field,value", [
    ("docstatus", 0), ("appointment", "APT-B"), ("patient", "PAT-B"),
    ("practitioner", "DOC-B"), ("company", "B"),
])
def test_encounter_must_still_match_submitted_visit(visit, field, value):
    setattr(visit.encounter, field, value)
    assert_unavailable(visit)


@pytest.mark.parametrize("names", [[], ["ENC-A", "ENC-B"]])
def test_requires_one_visible_submitted_encounter(visit, names):
    visit.encounters = names
    assert_unavailable(visit)


def test_same_item_without_exact_request_link_is_unavailable(visit):
    visit.encounter.drug_prescription.pop()
    assert_unavailable(visit)


def test_duplicate_exact_request_link_is_unavailable(visit):
    visit.encounter.drug_prescription[0].medication_request = "MR-B"
    assert_unavailable(visit)


def test_linked_child_must_belong_to_exact_encounter(visit):
    visit.encounter.drug_prescription[1].parent = "ENC-B"
    assert_unavailable(visit)


@pytest.mark.parametrize("docstatus", [0, 2, None], ids=["draft", "cancelled", "missing"])
def test_linked_child_must_be_submitted(visit, docstatus):
    row = visit.encounter.drug_prescription[1]
    if docstatus is None:
        del row.docstatus
    else:
        row.docstatus = docstatus
    assert_unavailable(visit)


def test_child_field_unmasked_under_patient_encounter_is_readable(visit):
    visit.child_masked_without_parent.add("medication_request")
    assert dispensing.review_release(visit.gateway, "APT-A", "MR-B")["request"] == "MR-B"


@pytest.mark.parametrize("doctype,ptype", [
    ("Patient Appointment", "read"),
    ("Patient Encounter", "read"),
    ("Medication Request", "read"),
    ("Medication Request", "share"),
])
def test_native_document_permission_is_required(visit, doctype, ptype):
    visit.denied.add((doctype, ptype))
    assert_unavailable(visit)


@pytest.mark.parametrize("doctype,field", [
    ("Patient Appointment", "company"),
    ("Patient Encounter", "drug_prescription"),
    ("Drug Prescription", "medication_request"),
    ("Medication Request", "medication_item"),
])
def test_native_field_permission_is_required(visit, doctype, field):
    visit.inaccessible_fields.add((doctype, field))
    assert_unavailable(visit)


@pytest.mark.parametrize("selected", [None, "PHA"])
def test_requires_strict_production_doctor(visit, selected):
    visit.selected = selected
    assert_unavailable(visit)


def test_no_review_without_current_roster(visit):
    visit.roster_available = False
    assert_unavailable(visit)
