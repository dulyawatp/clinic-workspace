import importlib.util
import sys
from types import SimpleNamespace

import pytest

from .test_external_lab_schema import DOCTYPE


DOCTOR = "Clinic External Lab Doctor"
RECEPTION = "Clinic External Lab Reception"
ACTOR = "doctor@example.test"
ORDER = ("Service Request", "REQ-1")
PRACTITIONER = ("Healthcare Practitioner", "HP-1")
ENCOUNTER = ("Patient Encounter", "ENC-1")


class ValidationError(Exception):
    pass


@pytest.fixture
def lab(monkeypatch):
    reads, checks, denied = [], [], set()
    roles = [DOCTOR]

    def linked(key, **fields):
        def check_permission(permission):
            assert permission == "read"
            checks.append(key)
            if key in denied:
                raise PermissionError(key)

        return SimpleNamespace(name=key[1], check_permission=check_permission, **fields)

    row = SimpleNamespace(service_request=ORDER[1], lab_test_code="LAB-1")
    order = linked(
        ORDER, docstatus=1, status="active-Request Status",
        template_dt="Lab Test Template", template_dn="LAB-1",
        source_doc="Patient Encounter", order_group_doctype="Patient Encounter",
        order_group=ENCOUNTER[1],
        patient="PAT-1", company="Clinic", practitioner=PRACTITIONER[1],
    )
    practitioner = linked(PRACTITIONER, status="Active", user_id=ACTOR)
    encounter = linked(
        ENCOUNTER, docstatus=1, appointment="APT-1", patient=order.patient,
        company=order.company, practitioner=order.practitioner,
        lab_test_prescription=[row],
    )
    documents = {ORDER: order, PRACTITIONER: practitioner, ENCOUNTER: encounter}

    def get_doc(doctype, name):
        key = (doctype, name)
        reads.append(key)
        return documents[key]

    def get_roles(user):
        assert user == ACTOR
        return roles

    def throw(message, exc=ValidationError):
        raise exc(message)

    class Document:
        before = None

        def get_doc_before_save(self):
            return self.before

    monkeypatch.setitem(sys.modules, "frappe", SimpleNamespace(
        get_doc=get_doc, get_roles=get_roles, session=SimpleNamespace(user=ACTOR),
        throw=throw, PermissionError=PermissionError,
    ))
    monkeypatch.setitem(sys.modules, "frappe.model.document", SimpleNamespace(Document=Document))
    spec = importlib.util.spec_from_file_location(
        "external_lab_validation_controller", DOCTYPE / "clinic_external_lab_request.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    doc = module.ClinicExternalLabRequest()
    doc.service_request = ORDER[1]
    doc.practitioner = PRACTITIONER[1]
    doc.workflow_state = "Draft"
    return SimpleNamespace(
        doc=doc, row=row, order=order, practitioner=practitioner, encounter=encounter,
        roles=roles, reads=reads, checks=checks, denied=denied,
    )


def _previous(lab, state):
    lab.doc.before = SimpleNamespace(
        service_request=lab.doc.service_request, workflow_state=state,
    )


@pytest.mark.parametrize("review", [False, True])
def test_doctor_can_create_or_enter_reviewed(lab, review):
    if review:
        _previous(lab, "Received")
        lab.doc.workflow_state = "Reviewed"
    # Other orders on the same encounter do not interfere with an exact match.
    lab.encounter.lab_test_prescription.append(
        SimpleNamespace(service_request="REQ-2", lab_test_code="LAB-1")
    )
    lab.doc.validate()
    assert sorted(lab.checks) == sorted(lab.reads) == sorted([ORDER, PRACTITIONER, ENCOUNTER])


@pytest.mark.parametrize("key", [ORDER, PRACTITIONER, ENCOUNTER])
def test_denied_link_read_aborts(lab, key):
    lab.denied.add(key)
    with pytest.raises(PermissionError):
        lab.doc.validate()
    assert lab.checks[-1] == key


@pytest.mark.parametrize(("linked_doc", "field", "value"), [
    ("order", "name", "req-1"),
    ("order", "docstatus", 0),
    ("order", "docstatus", 2),
    ("order", "status", "Active"),
    ("order", "template_dt", "Clinical Procedure Template"),
    ("order", "template_dn", ""),
    ("order", "source_doc", "Patient Appointment"),
    ("order", "order_group_doctype", "Patient Appointment"),
    ("order", "order_group_doctype", ""),
    ("order", "order_group", ""),
    ("order", "practitioner", "HP-2"),
    ("practitioner", "name", "hp-1"),
    ("practitioner", "status", "Inactive"),
    ("practitioner", "user_id", "other-doctor@example.test"),
    ("encounter", "name", "enc-1"),
    ("encounter", "docstatus", 0),
    ("encounter", "appointment", ""),
    ("encounter", "patient", "PAT-2"),
    ("encounter", "company", "Other clinic"),
    ("encounter", "practitioner", "HP-2"),
    ("encounter", "lab_test_prescription", []),
    ("row", "service_request", "REQ-2"),
    ("row", "lab_test_code", "LAB-2"),
])
def test_invalid_order_or_prescriber_binding(lab, linked_doc, field, value):
    setattr(getattr(lab, linked_doc), field, value)
    with pytest.raises(ValidationError):
        lab.doc.validate()


@pytest.mark.parametrize("lab_code", ["LAB-1", "LAB-2"])
def test_duplicate_order_lab_rows_fail(lab, lab_code):
    lab.encounter.lab_test_prescription.append(
        SimpleNamespace(service_request=ORDER[1], lab_test_code=lab_code)
    )
    with pytest.raises(ValidationError):
        lab.doc.validate()


@pytest.mark.parametrize("field", ["patient", "company"])
def test_matching_empty_patient_or_company_fails(lab, field):
    setattr(lab.order, field, "")
    setattr(lab.encounter, field, "")
    with pytest.raises(ValidationError):
        lab.doc.validate()


def test_changed_order_is_rejected_before_lookup(lab):
    _previous(lab, "Draft")
    lab.doc.service_request = "REQ-2"
    with pytest.raises(ValidationError):
        lab.doc.validate()
    assert lab.reads == []


@pytest.mark.parametrize("review", [False, True])
def test_reception_cannot_create_or_enter_reviewed(lab, review):
    if review:
        _previous(lab, "Received")
        lab.doc.workflow_state = "Reviewed"
    lab.roles[:] = [RECEPTION]
    lab.denied.update([PRACTITIONER, ENCOUNTER])
    with pytest.raises(PermissionError):
        lab.doc.validate()
    assert PRACTITIONER not in lab.reads and ENCOUNTER not in lab.reads


@pytest.mark.parametrize(("old_state", "new_state"), [
    ("Draft", "Draft"), ("Draft", "Sent"), ("Reviewed", "Reviewed"),
])
def test_reception_save_only_checks_order(lab, old_state, new_state):
    _previous(lab, old_state)
    lab.doc.workflow_state = new_state
    lab.roles[:] = [RECEPTION]
    lab.denied.update([PRACTITIONER, ENCOUNTER])
    lab.doc.validate()
    assert lab.reads == lab.checks == [ORDER]


def test_reception_save_checks_fetched_practitioner(lab):
    _previous(lab, "Draft")
    lab.roles[:] = [RECEPTION]
    lab.doc.practitioner = "HP-2"
    with pytest.raises(ValidationError):
        lab.doc.validate()
    assert lab.reads == lab.checks == [ORDER]
