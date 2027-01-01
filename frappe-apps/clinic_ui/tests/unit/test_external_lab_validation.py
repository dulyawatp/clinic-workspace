import importlib.util
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

from .test_external_lab_schema import DOCTYPE


DOCTOR = "Clinic External Lab Doctor"
RECEPTION = "Clinic External Lab Reception"
ACTOR = "doctor@example.test"
RECEPTION_ACTOR = "reception@example.test"
ORDER = ("Service Request", "REQ-1")
PRACTITIONER = ("Healthcare Practitioner", "HP-1")
ENCOUNTER = ("Patient Encounter", "ENC-1")
FILE = ("File", "FILE-1")
TRACKING = "Clinic External Lab Request"
TIMESTAMP = datetime(2026, 12, 31, 9, 30)
EVIDENCE = (
    "provider", "provider_reference", "sent_at", "sent_by", "report_category",
    "report_file", "received_at", "received_by", "interpretation", "reviewed_at",
    "reviewed_by",
)


class ValidationError(Exception):
    pass


class ParserError(ValueError):
    """Match dateutil ParserError's error hierarchy without importing Frappe."""


@pytest.fixture
def lab(monkeypatch):
    reads, checks, denied = [], [], set()
    roles = [DOCTOR]
    session = SimpleNamespace(user=ACTOR)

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
    file = linked(
        FILE, is_private=1, is_folder=0, file_type="PDF",
        file_url="/private/files/report.pdf", attached_to_doctype=TRACKING,
        attached_to_name="EXT-LAB-1",
    )
    documents = {ORDER: order, PRACTITIONER: practitioner, ENCOUNTER: encounter, FILE: file}
    workflow = SimpleNamespace(
        name="External Lab Workflow", workflow_state_field="workflow_state",
        states=[
            SimpleNamespace(state=state, doc_status=status)
            for state, status in (("Ordered", "0"), ("Sent", "0"), ("Received", "1"), ("Reviewed", "1"))
        ],
    )
    config = {"provider": "\nExternal Lab A\nExternal Lab B", "report_category": "\nChemistry"}

    def get_workflow_name(doctype):
        assert doctype == TRACKING
        return workflow.name

    def get_meta(doctype):
        assert doctype == TRACKING
        return SimpleNamespace(get_field=lambda field: SimpleNamespace(options=config[field]))

    def get_doc(doctype, name):
        if doctype == "Workflow":
            assert name == workflow.name
            return workflow
        key = (doctype, name)
        reads.append(key)
        return documents[key]

    def get_roles(user):
        assert user == session.user
        return roles

    def get_datetime(value):
        if isinstance(value, (int, float)) or value == "0000-00-00 00:00:00":
            return None
        if isinstance(value, datetime):
            return value
        try:
            return datetime.fromisoformat(value)
        except ValueError as error:
            raise ParserError(str(error)) from error

    def throw(message, exc=ValidationError):
        raise exc(message)

    class Document:
        before = None

        def get_doc_before_save(self):
            return self.before

    monkeypatch.setitem(sys.modules, "frappe", SimpleNamespace(
        get_doc=get_doc, get_roles=get_roles, session=session,
        throw=throw, PermissionError=PermissionError, get_meta=get_meta,
    ))
    monkeypatch.setitem(sys.modules, "frappe.model.document", SimpleNamespace(Document=Document))
    monkeypatch.setitem(sys.modules, "frappe.model.workflow", SimpleNamespace(
        get_workflow_name=get_workflow_name,
    ))
    monkeypatch.setitem(sys.modules, "frappe.utils", SimpleNamespace(
        get_datetime=get_datetime,
        now_datetime=lambda: TIMESTAMP,
    ))
    spec = importlib.util.spec_from_file_location(
        "external_lab_validation_controller", DOCTYPE / "clinic_external_lab_request.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    doc = module.ClinicExternalLabRequest()
    doc.service_request = ORDER[1]
    doc.practitioner = PRACTITIONER[1]
    doc.doctype = TRACKING
    doc.name = "EXT-LAB-1"
    _propose(doc, "Ordered")
    for field in EVIDENCE:
        setattr(doc, field, None)
    return SimpleNamespace(
        doc=doc, row=row, order=order, practitioner=practitioner, encounter=encounter,
        roles=roles, reads=reads, checks=checks, denied=denied, file=file,
        workflow=workflow, config=config, session=session,
    )


def _propose(doc, state):
    doc.workflow_state = state
    doc.docstatus = int(state in ("Received", "Reviewed"))


def _previous(lab):
    doc = lab.doc
    lab.doc.before = SimpleNamespace(
        service_request=doc.service_request, practitioner=doc.practitioner,
        workflow_state=doc.workflow_state, docstatus=doc.docstatus,
        **{field: getattr(doc, field) for field in EVIDENCE},
    )


def _run_hook(doc):
    if doc.before is not None and doc.before.docstatus == doc.docstatus == 1:
        doc.before_update_after_submit()
    else:
        doc.validate()


def test_doctor_can_create_ordered(lab):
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
    _previous(lab)
    lab.doc.service_request = "REQ-2"
    with pytest.raises(ValidationError):
        lab.doc.validate()
    assert lab.reads == []


@pytest.mark.parametrize("review", [False, True])
def test_reception_cannot_create_or_enter_reviewed(lab, review):
    if review:
        _prepared(lab, "Reviewed")
        lab.doc.workflow_state = "Reviewed"
    lab.roles[:] = [RECEPTION]
    lab.denied.update([PRACTITIONER, ENCOUNTER])
    with pytest.raises(PermissionError):
        _run_hook(lab.doc)
    assert PRACTITIONER not in lab.reads and ENCOUNTER not in lab.reads


def test_reception_save_only_checks_order(lab):
    _previous(lab)
    lab.roles[:] = [RECEPTION]
    lab.denied.update([PRACTITIONER, ENCOUNTER])
    lab.doc.validate()
    assert lab.reads == lab.checks == [ORDER]


def test_reception_save_checks_fetched_practitioner(lab):
    _previous(lab)
    lab.roles[:] = [RECEPTION]
    lab.doc.practitioner = "HP-2"
    with pytest.raises(ValidationError):
        lab.doc.validate()
    assert lab.reads == lab.checks == [ORDER]


def _prepared(lab, target):
    lab.doc.provider = "External Lab A"
    lab.doc.sent_at = TIMESTAMP
    if target == "Sent":
        _propose(lab.doc, "Ordered")
        _previous(lab)
        return
    lab.doc.sent_by = ACTOR
    lab.doc.report_category = "Chemistry"
    lab.doc.report_file = FILE[1]
    if target == "Received":
        _propose(lab.doc, "Sent")
        _previous(lab)
        return
    lab.doc.received_by = ACTOR
    lab.doc.received_at = TIMESTAMP
    lab.doc.interpretation = "Results discussed."
    _propose(lab.doc, "Received")
    _previous(lab)


def test_preparation_then_transition_uses_persisted_inputs_and_stamps_audit(lab):
    doc = lab.doc
    doc.validate()
    _previous(lab)
    lab.roles[:] = [RECEPTION]
    lab.session.user = RECEPTION_ACTOR
    doc.provider = "External Lab A"
    doc.provider_reference = "LAB-REF-1"
    doc.sent_at = TIMESTAMP
    doc.validate()
    assert doc.sent_by is None

    _previous(lab)
    doc.sent_at = str(TIMESTAMP)
    doc.workflow_state = "Sent"
    doc.validate()
    assert doc.sent_by == RECEPTION_ACTOR
    assert doc.sent_at == str(TIMESTAMP)

    _previous(lab)
    doc.report_category = "Chemistry"
    doc.report_file = FILE[1]
    doc.validate()
    assert doc.received_at is None and doc.received_by is None

    _previous(lab)
    _propose(doc, "Received")
    doc.validate()
    assert (doc.docstatus, doc.received_by) == (1, RECEPTION_ACTOR)
    assert doc.received_at == TIMESTAMP
    assert PRACTITIONER not in lab.reads[3:] and ENCOUNTER not in lab.reads[3:]

    _previous(lab)
    doc.received_at = str(TIMESTAMP)
    lab.roles[:] = [DOCTOR]
    lab.session.user = ACTOR
    doc.interpretation = "Results discussed."
    doc.before_update_after_submit()
    assert doc.reviewed_at is None and doc.reviewed_by is None
    assert PRACTITIONER in lab.checks[3:]

    _previous(lab)
    doc.received_at = TIMESTAMP
    doc.workflow_state = "Reviewed"
    doc.before_update_after_submit()
    assert (doc.docstatus, doc.reviewed_by) == (1, ACTOR)
    assert doc.reviewed_at == TIMESTAMP


@pytest.mark.parametrize(("field", "value"), [
    ("name", None), ("workflow_state_field", "status"), ("states", []),
    ("states", [SimpleNamespace(state="Sent")]),
])
@pytest.mark.parametrize("existing", [False, True])
def test_requires_configured_ordered_workflow(lab, field, value, existing):
    setattr(lab.workflow, field, value)
    if existing:
        _previous(lab)
    with pytest.raises(ValidationError):
        lab.doc.validate()


@pytest.mark.parametrize(("field", "status"), [
    ("Ordered", "1"), ("Sent", "1"), ("Received", "0"), ("Reviewed", "0"),
    ("Received", 1), ("Received", "01"), ("Received", None),
])
def test_workflow_rejects_wrong_native_doc_status(lab, field, status):
    row, = [row for row in lab.workflow.states if row.state == field]
    row.doc_status = status
    with pytest.raises(ValidationError, match="Workflow"):
        lab.doc.validate()


@pytest.mark.parametrize("change", ["missing", "duplicate", "extra", "missing_status", "missing_state"])
def test_workflow_rejects_invalid_state_rows(lab, change):
    states = lab.workflow.states
    if change == "missing":
        states.pop()
    elif change == "duplicate":
        states[-1] = states[-2]
    elif change == "extra":
        states.append(SimpleNamespace(state="Other", doc_status="1"))
    elif change == "missing_status":
        del states[-1].doc_status
    else:
        del states[0].state
    _prepared(lab, "Reviewed")
    lab.doc.workflow_state = "Reviewed"
    with pytest.raises(ValidationError, match="Workflow"):
        lab.doc.before_update_after_submit()
    assert (lab.doc.reviewed_by, lab.doc.reviewed_at) == (None, None)


def test_workflow_only_requires_ordered_to_be_first(lab):
    lab.workflow.states[1:] = reversed(lab.workflow.states[1:])
    lab.doc.validate()


def test_misconfigured_receipt_is_rejected_before_stamping(lab):
    _prepared(lab, "Received")
    lab.roles[:] = [RECEPTION]
    lab.session.user = RECEPTION_ACTOR
    doc = lab.doc
    _propose(doc, "Received")
    # Native submit would otherwise rewrite Received to Reviewed.
    lab.workflow.states[2].doc_status = "0"
    with pytest.raises(ValidationError, match="Workflow"):
        doc.validate()
    assert (doc.received_by, doc.received_at, doc.reviewed_by, doc.reviewed_at) == (None, None, None, None)


@pytest.mark.parametrize("state", ["Sent", "Received", "Reviewed", "Draft"])
def test_new_record_must_start_ordered(lab, state):
    lab.doc.workflow_state = state
    with pytest.raises(ValidationError):
        lab.doc.validate()


@pytest.mark.parametrize("state", [None, ""])
def test_new_draft_accepts_blank_workflow_state(lab, state):
    lab.doc.workflow_state = state
    lab.doc.validate()


@pytest.mark.parametrize(("prior", "proposed", "prepared"), [
    (None, ("Ordered", 1), None),
    (("Ordered", 0), ("Ordered", 1), "Sent"),
    (("Ordered", 0), ("Sent", 1), "Sent"),
    (("Sent", 0), ("Sent", 1), "Received"),
    (("Sent", 0), ("Received", 0), "Received"),
    (("Sent", 1), ("Received", 1), "Received"),
    (("Received", 0), ("Reviewed", 1), "Reviewed"),
    (("Received", 1), ("Reviewed", 0), "Reviewed"),
    (("Received", 1), ("Received", 2), "Reviewed"),
    (("Draft", 0), ("Sent", 0), "Sent"),
    (("Ordered", 0), ("Received", 1), "Received"),
    (("Ordered", 0), ("Reviewed", 1), "Reviewed"),
    (("Sent", 0), ("Reviewed", 1), "Reviewed"),
    (("Received", 1), ("Sent", 0), "Sent"),
])
def test_wrong_state_status_pair(lab, prior, proposed, prepared):
    lab.roles[:] = [DOCTOR, RECEPTION]
    if prior is not None:
        _prepared(lab, prepared)
        lab.doc.workflow_state, lab.doc.docstatus = prior
        _previous(lab)
    lab.doc.workflow_state, lab.doc.docstatus = proposed
    with pytest.raises(ValidationError):
        _run_hook(lab.doc)


@pytest.mark.parametrize("review", [False, True])
def test_submitted_review_authority(lab, review):
    _prepared(lab, "Reviewed")
    lab.roles[:] = [DOCTOR, RECEPTION]
    lab.session.user = "other-doctor@example.test"
    if review:
        lab.doc.workflow_state = "Reviewed"
    else:
        lab.doc.interpretation = "Other doctor's notes."
    with pytest.raises(ValidationError, match="Only the assigned active practitioner"):
        lab.doc.before_update_after_submit()


def test_doctor_only_prescriber_cannot_submit_receipt(lab):
    _prepared(lab, "Received")
    lab.roles[:] = [DOCTOR]
    lab.session.user = ACTOR
    doc = lab.doc
    _propose(doc, "Received")
    with pytest.raises(PermissionError, match=rf"^{RECEPTION} is required for this external lab action\.$"):
        doc.validate()
    assert (doc.received_by, doc.received_at) == (None, None)


def test_dual_role_prescriber_can_receive_and_review(lab):
    _prepared(lab, "Received")
    lab.roles[:] = [DOCTOR, RECEPTION]
    doc = lab.doc
    _propose(doc, "Received")
    doc.validate()
    assert (doc.docstatus, doc.received_by) == (1, ACTOR)
    _previous(lab)
    doc.interpretation = "Results discussed."
    doc.before_update_after_submit()
    _previous(lab)
    doc.workflow_state = "Reviewed"
    doc.before_update_after_submit()
    assert (doc.docstatus, doc.reviewed_by) == (1, ACTOR)


@pytest.mark.parametrize(("field", "value"), [
    ("service_request", "REQ-2"),
    ("practitioner", "HP-2"),
    ("provider", "External Lab B"),
    ("report_category", "Changed"),
    ("report_file", "FILE-2"),
    ("received_by", RECEPTION_ACTOR),
    ("received_at", "2026-12-31 10:00:00"),
    ("reviewed_by", ACTOR),
    ("reviewed_at", TIMESTAMP),
])
def test_submitted_evidence_immutable(lab, field, value):
    _prepared(lab, "Reviewed")
    if field == "practitioner":
        # Even a matching change on the order cannot rebind the request.
        lab.order.practitioner = value
    setattr(lab.doc, field, value)
    with pytest.raises(ValidationError):
        lab.doc.before_update_after_submit()


@pytest.mark.parametrize(("previous", "target", "role"), [
    ("Ordered", "Received", RECEPTION), ("Ordered", "Reviewed", DOCTOR),
    ("Sent", "Reviewed", DOCTOR), ("Sent", "Ordered", RECEPTION),
    ("Received", "Sent", RECEPTION), ("Received", "Cancelled", DOCTOR),
])
def test_skipped_or_out_of_phase_state_has_no_valid_evidence(lab, previous, target, role):
    _prepared(lab, {"Ordered": "Sent", "Sent": "Received", "Received": "Reviewed"}[previous])
    _propose(lab.doc, target)
    lab.roles[:] = [role]
    with pytest.raises(ValidationError):
        lab.doc.validate()


@pytest.mark.parametrize(("target", "field", "value", "role"), [
    ("Sent", "provider", "External Lab B", RECEPTION),
    ("Sent", "provider_reference", "NEW", RECEPTION),
    ("Sent", "sent_at", "2026-12-31 10:00:00", RECEPTION),
    ("Received", "report_category", "New category", RECEPTION),
    ("Received", "report_file", "FILE-2", RECEPTION),
    ("Reviewed", "interpretation", "Changed on action.", DOCTOR),
])
def test_transition_rejects_changed_inputs(lab, target, field, value, role):
    _prepared(lab, target)
    _propose(lab.doc, target)
    lab.roles[:] = [role]
    setattr(lab.doc, field, value)
    with pytest.raises(ValidationError):
        _run_hook(lab.doc)


@pytest.mark.parametrize(("field", "value"), [
    ("sent_by", "forged@example.test"),
    ("received_by", "forged@example.test"),
    ("received_at", TIMESTAMP),
    ("reviewed_by", "forged@example.test"),
    ("reviewed_at", TIMESTAMP),
])
def test_same_state_rejects_forged_audit(lab, field, value):
    _previous(lab)
    setattr(lab.doc, field, value)
    with pytest.raises(ValidationError):
        lab.doc.validate()


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("field", ["sent_at", "received_at", "reviewed_at"])
@pytest.mark.parametrize("value", [0, 1, False, True, "0000-00-00 00:00:00", "not-a-date"])
def test_invalid_timestamp_cannot_pass_as_empty_evidence(lab, existing, field, value):
    if existing:
        _previous(lab)
        lab.roles[:] = [RECEPTION]
    setattr(lab.doc, field, value)
    with pytest.raises(ValidationError, match=field):
        lab.doc.validate()


def test_same_state_accepts_matching_datetime_representations(lab):
    _prepared(lab, "Reviewed")
    lab.doc.sent_at = str(TIMESTAMP)
    lab.doc.received_at = str(TIMESTAMP)
    lab.roles[:] = [RECEPTION]
    lab.doc.before_update_after_submit()


@pytest.mark.parametrize(("target", "field", "role"), [
    ("Sent", "sent_by", RECEPTION), ("Received", "received_by", RECEPTION),
    ("Reviewed", "reviewed_by", DOCTOR),
])
def test_transition_rejects_even_correct_client_actor(lab, target, field, role):
    _prepared(lab, target)
    _propose(lab.doc, target)
    lab.roles[:] = [role]
    setattr(lab.doc, field, ACTOR)
    with pytest.raises(ValidationError):
        _run_hook(lab.doc)


@pytest.mark.parametrize(("state", "field", "value", "role", "error"), [
    ("Ordered", "provider", "External Lab A", DOCTOR, PermissionError),
    ("Ordered", "report_category", "Chemistry", RECEPTION, ValidationError),
    ("Ordered", "report_file", FILE[1], RECEPTION, ValidationError),
    ("Sent", "interpretation", "Too early.", DOCTOR, ValidationError),
    ("Sent", "report_file", FILE[1], DOCTOR, PermissionError),
    ("Sent", "provider_reference", "Changed", RECEPTION, ValidationError),
    ("Received", "report_category", "Changed", RECEPTION, ValidationError),
    ("Received", "report_file", "FILE-2", RECEPTION, ValidationError),
    ("Received", "interpretation", "Wrong actor.", RECEPTION, PermissionError),
])
def test_same_state_rejects_wrong_role_premature_or_final_evidence(lab, state, field, value, role, error):
    _propose(lab.doc, state)
    _previous(lab)
    lab.roles[:] = [role]
    setattr(lab.doc, field, value)
    with pytest.raises(error):
        _run_hook(lab.doc)
    assert FILE not in lab.reads


@pytest.mark.parametrize(("provider", "options", "sent_at"), [
    ("External Lab A", "", TIMESTAMP), ("Unknown", "External Lab A", TIMESTAMP),
    ("External Lab", "External Lab A", TIMESTAMP), (None, "External Lab A", TIMESTAMP),
    ("External Lab A", "External Lab A", None),
    ("External Lab A", "External Lab A", "0000-00-00 00:00:00"),
])
def test_dispatch_requires_configured_provider_and_sent_time(lab, provider, options, sent_at):
    _prepared(lab, "Sent")
    lab.doc.provider = provider
    lab.doc.sent_at = sent_at
    _previous(lab)
    lab.doc.workflow_state = "Sent"
    lab.config["provider"] = options
    lab.roles[:] = [RECEPTION]
    with pytest.raises(ValidationError):
        lab.doc.validate()


@pytest.mark.parametrize(("category", "options"), [
    (None, "Chemistry"), ("Chemistry", ""), ("Unknown", "Chemistry"),
])
def test_receipt_requires_configured_category(lab, category, options):
    _prepared(lab, "Received")
    lab.doc.report_category = category
    _previous(lab)
    _propose(lab.doc, "Received")
    lab.config["report_category"] = options
    lab.roles[:] = [RECEPTION]
    with pytest.raises(ValidationError):
        lab.doc.validate()


@pytest.mark.parametrize(("field", "value"), [
    ("is_private", 0), ("name", "file-1"), ("attached_to_name", "EXT-LAB-2"),
    ("attached_to_name", None), ("attached_to_doctype", "Patient Appointment"),
    ("is_folder", 1), ("file_type", "SVG"), ("file_url", "https://example.test/report.pdf"),
])
@pytest.mark.parametrize(("target", "role"), [("Received", RECEPTION), ("Reviewed", DOCTOR)])
def test_receipt_and_review_require_exact_private_report(lab, field, value, target, role):
    _prepared(lab, target)
    _propose(lab.doc, target)
    lab.roles[:] = [role]
    setattr(lab.file, field, value)
    with pytest.raises(ValidationError):
        _run_hook(lab.doc)


@pytest.mark.parametrize("file_type", ["PDF", "JPG", "PNG"])
def test_reception_can_prepare_readable_report(lab, file_type):
    _propose(lab.doc, "Sent")
    _previous(lab)
    lab.roles[:] = [RECEPTION]
    lab.file.file_type = file_type
    lab.doc.report_file = FILE[1]
    lab.doc.validate()
    assert FILE in lab.checks


def test_unreadable_report_rejected(lab):
    _prepared(lab, "Received")
    _propose(lab.doc, "Received")
    lab.roles[:] = [RECEPTION]
    lab.denied.add(FILE)
    with pytest.raises(PermissionError):
        lab.doc.validate()
    assert FILE in lab.checks


def test_receipt_requires_report_link(lab):
    _prepared(lab, "Received")
    lab.doc.report_file = None
    _previous(lab)
    _propose(lab.doc, "Received")
    lab.roles[:] = [RECEPTION]
    with pytest.raises(ValidationError):
        lab.doc.validate()


@pytest.mark.parametrize("interpretation", [None, "", " \n "])
def test_review_requires_nonblank_persisted_interpretation(lab, interpretation):
    _prepared(lab, "Reviewed")
    lab.doc.interpretation = interpretation
    _previous(lab)
    lab.doc.workflow_state = "Reviewed"
    with pytest.raises(ValidationError):
        lab.doc.before_update_after_submit()


@pytest.mark.parametrize("review", [False, True])
@pytest.mark.parametrize(("field", "value"), [
    ("status", "Inactive"), ("user_id", "other-doctor@example.test"),
])
def test_revoked_or_wrong_practitioner_cannot_prepare_or_review(lab, review, field, value):
    _prepared(lab, "Reviewed")
    setattr(lab.practitioner, field, value)
    if review:
        lab.doc.workflow_state = "Reviewed"
    else:
        lab.doc.interpretation = "Notes."
    with pytest.raises(ValidationError):
        lab.doc.before_update_after_submit()
    assert PRACTITIONER in lab.checks


@pytest.mark.parametrize("state", ["Reviewed", "Received", "Sent", "Ordered"])
def test_reviewed_record_cannot_be_saved_or_reopened(lab, state):
    _prepared(lab, "Reviewed")
    lab.doc.reviewed_by = ACTOR
    lab.doc.reviewed_at = TIMESTAMP
    _propose(lab.doc, "Reviewed")
    _previous(lab)
    lab.doc.workflow_state = state
    with pytest.raises(ValidationError):
        lab.doc.before_update_after_submit()
