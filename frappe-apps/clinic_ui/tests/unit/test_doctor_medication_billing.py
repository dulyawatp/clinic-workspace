"""Focused tests for private Doctor reviewed medication billing sources."""

import datetime
from copy import deepcopy
from types import SimpleNamespace

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_authorization
from clinic_ui.runtime import doctor_medication_billing as billing
from clinic_ui.runtime.frappe_gateway import Gateway as NativeGateway


ACTOR = "doc@example.test"
APPOINTMENT_FIELDS = ("patient", "practitioner", "company")
ENCOUNTER_FIELDS = (
    "appointment", "patient", "practitioner", "company", "drug_prescription",
)
CHILD_FIELDS = ("medication_request", "medication", "drug_code")
REQUEST_FIELDS = (
    "patient", "company", "practitioner", "order_group", "status", "billing_status",
    "medication", "medication_item", "quantity", "qty_invoiced",
    "number_of_repeats_allowed", "total_dispensable_quantity",
)
RESULT_KEYS = [
    "request", "medication", "item_code", "billable", "stock_uom",
    "medication_version", "request_version", "quantity",
]
ERROR = "reviewed medications unavailable"


class Meta:
    def __init__(self, state, doctype, fields):
        self.state = state
        self.doctype = doctype
        self.fields = fields
        self.parenttype = "Patient Encounter" if doctype == "Drug Prescription" else None
        self.permlevels = [0]
        self.masked = []
        self.masked_override = None
        self.mask_calls = 0
        self.mask_parenttypes = []

    def get_field(self, name):
        if name in self.fields:
            level = int((self.doctype, name) in self.state.inaccessible_fields)
            return SimpleNamespace(fieldname=name, permlevel=level)
        return None

    def get_permlevel_access(self, ptype, parenttype=None, *, user):
        assert ptype == "read"
        assert user == ACTOR
        assert parenttype == self.parenttype
        return list(self.permlevels)

    def get_masked_fields(self, parenttype=None):
        assert parenttype == self.parenttype
        self.mask_calls += 1
        self.mask_parenttypes.append(parenttype)
        if self.masked_override is not None:
            return self.masked_override
        return [SimpleNamespace(fieldname=name) for name in self.masked]


class Db:
    def __init__(self, state):
        self.state = state

    def count(self, doctype, filters=None):
        self.state.count_calls.append((doctype, filters))
        if self.state.count_error:
            raise RuntimeError("private count failure")
        return self.state.count_value


class Frappe:
    def __init__(self, state):
        self.state = state
        self.session = SimpleNamespace(user=ACTOR)
        self.metas = {
            doctype: Meta(state, doctype, fields)
            for doctype, fields in (
                ("Patient Appointment", APPOINTMENT_FIELDS),
                ("Patient Encounter", ENCOUNTER_FIELDS),
                ("Drug Prescription", CHILD_FIELDS),
                ("Medication Request", REQUEST_FIELDS),
            )
        }
        self.get_meta_calls = []
        self.db = Db(state)

    def get_meta(self, doctype):
        self.get_meta_calls.append(doctype)
        return self.metas[doctype]

    def has_permission(self, doctype, *, ptype, doc, user):
        assert (doctype, ptype, user) == ("Drug Prescription", "read", ACTOR)
        return not doc.denied

    def get_doc(self, doctype, name):
        self.state.get_doc_calls.append((doctype, name))
        if doctype != "Medication Request":
            raise AssertionError(f"unexpected document read: {doctype}")
        return self.state.requests[name]

    def get_list(self, doctype, *, filters, fields, order_by, limit_page_length):
        self.state.get_list_calls.append((
            doctype, filters, tuple(fields), order_by, limit_page_length,
        ))
        if self.state.list_error:
            raise RuntimeError("private list failure")
        return self.state.list_rows

    def __getattr__(self, name):
        raise AssertionError(f"unexpected frappe access: {name}")


class Gateway:
    def __init__(self, frappe):
        self.frappe = frappe
        self.state = frappe.state
        self.readable_calls = []

    def _fields_readable(self, meta, fields, parenttype=None, *, masked_fieldnames=None):
        self.readable_calls.append((meta.doctype, tuple(fields), parenttype))
        return NativeGateway._fields_readable(
            self, meta, fields, parenttype=parenttype,
            masked_fieldnames=masked_fieldnames,
        )

    def __getattr__(self, name):
        raise AssertionError(f"unexpected gateway access: {name}")


def make_doc(**values):
    doc = SimpleNamespace(
        check_permission_calls=[], denied=False, **values,
    )

    def check_permission(ptype):
        doc.check_permission_calls.append(ptype)
        if doc.denied:
            raise PermissionError("private permission")

    doc.check_permission = check_permission
    return doc


@pytest.fixture
def visit(monkeypatch):
    appointment = make_doc(
        doctype="Patient Appointment", name="APT-A", patient="PAT-A",
        practitioner="DOC-A", company="A",
    )
    child = make_doc(
        doctype="Drug Prescription", name="DP-1", parent="ENC-A",
        parenttype="Patient Encounter", parentfield="drug_prescription",
        docstatus=1, medication_request="MR-A", medication="MED-A",
        drug_code="ITEM-A",
    )
    encounter = make_doc(
        doctype="Patient Encounter", name="ENC-A", appointment="APT-A",
        patient="PAT-A", practitioner="DOC-A", company="A", docstatus=1,
        drug_prescription=[child],
    )
    request = make_doc(
        doctype="Medication Request", name="MR-A", docstatus=1,
        status="active-Medication Request Status", billing_status="Pending",
        patient="PAT-A", company="A", order_group="ENC-A", medication="MED-A",
        medication_item="ITEM-A", quantity=2, qty_invoiced=0,
        practitioner="DOC-A", number_of_repeats_allowed=0.0,
        total_dispensable_quantity=2.0,
        modified="2026-12-21 10:00:00",
    )
    state = SimpleNamespace(
        appointment=appointment, encounter=encounter, child=child,
        request=request, requests={"MR-A": request},
        list_rows=[{"name": "MR-A"}], count_value=1,
        list_error=False, count_error=False,
        review_override=None, review_error=False,
        evidence_overrides={}, evidence_error=False,
        inaccessible_fields=set(),
        get_doc_calls=[], get_list_calls=[], count_calls=[],
        review_calls=[], evidence_calls=[],
    )
    frappe = Frappe(state)
    gateway = Gateway(frappe)
    state.frappe = frappe
    state.gateway = gateway

    def fake_review(gateway_arg, appointment_number, request_name):
        assert gateway_arg is gateway
        state.review_calls.append((appointment_number, request_name))
        if state.review_error:
            raise LinkedEncounterError("private review unavailable")
        if state.review_override is not None:
            value = state.review_override
            if callable(value):
                return value(appointment_number, request_name)
            return deepcopy(value)
        mr = state.requests[request_name]
        return {
            "state": "recorded",
            "appointment_number": appointment_number,
            "request": request_name,
            "version": str(mr.modified),
        }

    def fake_evidence(gateway_arg, request_arg):
        assert gateway_arg is gateway
        state.evidence_calls.append(request_arg)
        if state.evidence_error:
            raise LinkedEncounterError("private evidence unavailable")
        if request_arg.name in state.evidence_overrides:
            return deepcopy(state.evidence_overrides[request_arg.name])
        return {
            "request": request_arg.name,
            "medication": request_arg.medication,
            "item_code": request_arg.medication_item,
            "billable": True,
            "stock_uom": "Nos",
            "medication_version": "2026-12-21 09:00:00",
        }

    monkeypatch.setattr(
        dispensing_authorization, "review_authorization", fake_review,
    )
    monkeypatch.setattr(
        billing, "medication_billing_evidence", fake_evidence,
    )
    return state


def add_request(visit, suffix="B", **overrides):
    values = {
        "doctype": "Medication Request",
        "name": f"MR-{suffix}",
        "docstatus": 1,
        "status": "active-Medication Request Status",
        "billing_status": "Pending",
        "patient": "PAT-A",
        "company": "A",
        "practitioner": "DOC-A",
        "order_group": "ENC-A",
        "medication": f"MED-{suffix}",
        "medication_item": f"ITEM-{suffix}",
        "quantity": 1,
        "qty_invoiced": 0,
        "number_of_repeats_allowed": 0.0,
        "total_dispensable_quantity": float(overrides.get("quantity", 1)),
        "modified": "2026-12-21 10:00:00",
    }
    values.update(overrides)
    doc = make_doc(**values)
    visit.requests[doc.name] = doc
    return doc


def add_child(
    visit, name="DP-2", request="MR-B", medication="MED-B", drug_code="ITEM-A",
):
    row = make_doc(
        doctype="Drug Prescription", name=name, parent="ENC-A",
        parenttype="Patient Encounter", parentfield="drug_prescription",
        docstatus=1, medication_request=request, medication=medication,
        drug_code=drug_code,
    )
    visit.encounter.drug_prescription.append(row)
    return row


def run(visit):
    return billing.reviewed_medications(
        visit.gateway, visit.appointment, visit.encounter,
    )


def assert_rejected(visit):
    with pytest.raises(LinkedEncounterError) as raised:
        run(visit)
    assert str(raised.value) == ERROR
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__ is True
    assert "private" not in str(raised.value)


def test_exact_recorded_request_returns_authorized_source_projection(visit):
    result = run(visit)

    assert isinstance(result, tuple)
    assert result == ({
        "request": "MR-A",
        "medication": "MED-A",
        "item_code": "ITEM-A",
        "billable": True,
        "stock_uom": "Nos",
        "medication_version": "2026-12-21 09:00:00",
        "request_version": "2026-12-21 10:00:00",
        "quantity": 2,
    },)
    assert list(result[0]) == RESULT_KEYS
    assert visit.appointment.check_permission_calls == ["read"]
    assert visit.encounter.check_permission_calls == ["read"]
    assert visit.request.check_permission_calls == ["read"]
    assert visit.review_calls == [("APT-A", "MR-A")]
    assert visit.evidence_calls == [visit.request]
    assert visit.get_list_calls == [(
        "Medication Request", {"order_group": "ENC-A"}, ("name",),
        "name asc", 2,
    )]
    assert visit.count_calls == [(
        "Medication Request", {"order_group": "ENC-A"},
    )]
    assert visit.get_doc_calls == [("Medication Request", "MR-A")]
    assert visit.gateway.readable_calls == [
        ("Patient Appointment", APPOINTMENT_FIELDS, None),
        ("Patient Encounter", ENCOUNTER_FIELDS, None),
        ("Drug Prescription", CHILD_FIELDS, "Patient Encounter"),
        ("Medication Request", REQUEST_FIELDS, None),
    ]
    assert all(meta.mask_calls == 1 for meta in visit.frappe.metas.values())


def test_projection_contains_no_clinical_price_user_or_customer_detail(visit):
    visit.request.dosage = "PRIVATE-DOSAGE"
    visit.request.comment = "PRIVATE-COMMENT"
    visit.request.owner = ACTOR
    visit.request.patient_name = "PRIVATE-NAME"

    result = run(visit)

    assert set(result[0]) == set(RESULT_KEYS)
    for value in result[0].values():
        assert "PRIVATE" not in str(value)
        assert "dosage" not in str(value).lower()
        assert "comment" not in str(value).lower()


def test_explicit_nonbillable_is_preserved(visit):
    visit.evidence_overrides["MR-A"] = {
        "request": "MR-A", "medication": "MED-A", "item_code": "ITEM-A",
        "billable": False, "stock_uom": "Nos",
        "medication_version": "2026-12-21 09:00:00",
    }

    result = run(visit)

    assert result[0]["billable"] is False
    assert result[0]["quantity"] == 2
    assert result[0]["stock_uom"] == "Nos"


def test_same_sku_distinct_requests_keep_child_order(visit):
    add_request(
        visit, suffix="B", medication="MED-B", medication_item="ITEM-A",
        quantity=3, modified="2026-12-21 10:01:00",
    )
    add_child(visit, name="DP-2", request="MR-B", medication="MED-B", drug_code="ITEM-A")
    visit.list_rows = [{"name": "MR-A"}, {"name": "MR-B"}]
    visit.count_value = 2

    result = run(visit)

    assert [row["request"] for row in result] == ["MR-A", "MR-B"]
    assert [row["item_code"] for row in result] == ["ITEM-A", "ITEM-A"]
    assert [row["medication"] for row in result] == ["MED-A", "MED-B"]
    assert [row["quantity"] for row in result] == [2, 3]
    assert [row["request_version"] for row in result] == [
        "2026-12-21 10:00:00", "2026-12-21 10:01:00",
    ]
    assert result[0]["medication_version"] == result[1]["medication_version"]
    assert visit.review_calls == [("APT-A", "MR-A"), ("APT-A", "MR-B")]
    assert visit.get_list_calls[0][4] == 3
    assert visit.count_calls == [(
        "Medication Request", {"order_group": "ENC-A"},
    )]


def test_child_order_is_preserved_when_request_set_order_differs(visit):
    add_request(
        visit, suffix="B", medication_item="ITEM-A",
        modified="2026-12-21 10:01:00",
    )
    add_child(visit, name="DP-2", request="MR-B", medication="MED-B", drug_code="ITEM-A")
    visit.list_rows = [{"name": "MR-B"}, {"name": "MR-A"}]
    visit.count_value = 2

    result = run(visit)

    assert [row["request"] for row in result] == ["MR-A", "MR-B"]
    assert visit.review_calls == [("APT-A", "MR-A"), ("APT-A", "MR-B")]


def test_proven_empty_child_list_and_request_set_returns_empty_tuple(visit):
    visit.encounter.drug_prescription = []
    visit.list_rows = []
    visit.count_value = 0

    assert run(visit) == ()
    assert visit.review_calls == []
    assert visit.evidence_calls == []
    assert visit.get_doc_calls == []
    assert visit.get_list_calls == [(
        "Medication Request", {"order_group": "ENC-A"}, ("name",),
        "name asc", 1,
    )]
    assert visit.count_calls == [(
        "Medication Request", {"order_group": "ENC-A"},
    )]
    assert visit.appointment.check_permission_calls == ["read"]
    assert visit.encounter.check_permission_calls == ["read"]
    assert visit.request.check_permission_calls == []


def test_zero_invoiced_float_is_accepted(visit):
    visit.request.qty_invoiced = 0.0

    assert run(visit)[0]["quantity"] == 2


def test_native_datetime_revision_is_projected_as_text(visit):
    visit.request.modified = datetime.datetime(2026, 12, 21, 10, 0, 0)
    visit.review_override = None

    result = run(visit)

    assert result[0]["request_version"] == "2026-12-21 10:00:00"


def test_native_iso_revision_is_not_normalized(visit):
    visit.request.modified = "2026-12-21T10:00:00"

    assert run(visit)[0]["request_version"] == visit.request.modified


def test_submitted_status_accepts_native_integer_subclass(visit):
    class DocStatus(int):
        pass

    for doc in (visit.encounter, visit.child, visit.request):
        doc.docstatus = DocStatus(1)

    assert run(visit)[0]["request"] == "MR-A"


def test_denied_native_read_of_child_is_rejected(visit):
    visit.child.denied = True

    assert_rejected(visit)
    assert visit.review_calls == []


@pytest.mark.parametrize("masked", [["medication_request"], [object()]])
def test_masked_or_malformed_child_metadata_is_rejected(visit, masked):
    meta = visit.frappe.metas["Drug Prescription"]
    if isinstance(masked[0], str):
        meta.masked = masked
    else:
        meta.masked_override = masked
    assert_rejected(visit)
    assert visit.review_calls == []


@pytest.mark.parametrize(("doctype", "empty"), [
    ("Patient Appointment", False),
    ("Patient Appointment", True),
    ("Patient Encounter", False),
    ("Patient Encounter", True),
    ("Medication Request", False),
])
@pytest.mark.parametrize("malformed", [object(), SimpleNamespace(fieldname=" ")])
def test_malformed_native_mask_list_denies_even_empty_visit(visit, doctype, empty, malformed):
    if empty:
        visit.encounter.drug_prescription = []
        visit.list_rows = []
        visit.count_value = 0
    meta = visit.frappe.metas[doctype]
    meta.masked_override = [malformed]

    assert_rejected(visit)
    assert meta.mask_calls == 1
    assert visit.evidence_calls == []
    if doctype != "Medication Request":
        assert visit.get_list_calls == []


@pytest.mark.parametrize("version", [
    "v", "2026-12-21T09:00:00", datetime.datetime(2026, 12, 21, 9),
])
def test_medication_version_must_be_canonical_timestamp_text(visit, version):
    visit.evidence_overrides["MR-A"] = {
        "request": "MR-A", "medication": "MED-A", "item_code": "ITEM-A",
        "billable": True, "stock_uom": "Nos", "medication_version": version,
    }

    assert_rejected(visit)
    assert visit.evidence_calls == [visit.request]


@pytest.mark.parametrize(("field", "value"), [
    ("practitioner", "DOC-B"),
    ("number_of_repeats_allowed", 1.0),
    ("number_of_repeats_allowed", True),
    ("number_of_repeats_allowed", "0"),
    ("total_dispensable_quantity", 0.0),
    ("total_dispensable_quantity", 1.0),
    ("total_dispensable_quantity", 3.0),
    ("total_dispensable_quantity", False),
    ("total_dispensable_quantity", "2"),
])
def test_nonexact_prescriber_repeat_or_ambiguous_total_is_rejected(visit, field, value):
    setattr(visit.request, field, value)

    assert_rejected(visit)
    assert visit.evidence_calls == []


def test_explicit_total_equal_to_prescribed_quantity_is_accepted(visit):
    visit.request.total_dispensable_quantity = 2

    assert run(visit)[0]["quantity"] == 2


@pytest.mark.parametrize("field,value", [
    ("doctype", "Patient Encounter"),
    ("doctype", None),
    ("name", None),
    ("name", ""),
    ("name", " APT-A"),
    ("name", "APT-A "),
    ("name", "APT-A\n"),
    ("patient", None),
    ("patient", " "),
    ("practitioner", None),
    ("practitioner", " "),
    ("company", None),
    ("company", ""),
])
def test_inexact_appointment_identity_is_rejected(visit, field, value):
    setattr(visit.appointment, field, value)

    assert_rejected(visit)
    assert visit.get_list_calls == []
    assert visit.review_calls == []


@pytest.mark.parametrize("field,value", [
    ("doctype", "Patient Appointment"),
    ("doctype", None),
    ("name", None),
    ("name", " "),
    ("name", "ENC-B"),
    ("docstatus", 0),
    ("docstatus", 2),
    ("docstatus", None),
    ("docstatus", True),
    ("appointment", "APT-B"),
    ("appointment", None),
    ("patient", "PAT-B"),
    ("practitioner", "DOC-B"),
    ("company", "B"),
])
def test_inexact_or_unsubmitted_encounter_is_rejected(visit, field, value):
    setattr(visit.encounter, field, value)

    assert_rejected(visit)
    assert visit.get_list_calls == []
    assert visit.review_calls == []


@pytest.mark.parametrize("target", ["appointment", "encounter"])
def test_denied_native_read_of_visit_pair_is_rejected(visit, target):
    getattr(visit, target).denied = True

    assert_rejected(visit)
    assert visit.get_list_calls == []
    assert visit.review_calls == []


@pytest.mark.parametrize(("doctype", "field"), [
    ("Patient Appointment", "patient"),
    ("Patient Appointment", "practitioner"),
    ("Patient Appointment", "company"),
    ("Patient Encounter", "appointment"),
    ("Patient Encounter", "patient"),
    ("Patient Encounter", "practitioner"),
    ("Patient Encounter", "company"),
    ("Patient Encounter", "drug_prescription"),
    ("Drug Prescription", "medication_request"),
    ("Drug Prescription", "medication"),
    ("Drug Prescription", "drug_code"),
])
def test_unreadable_visit_or_child_field_is_rejected(visit, doctype, field):
    visit.inaccessible_fields.add((doctype, field))

    assert_rejected(visit)
    assert visit.get_list_calls == []
    assert visit.review_calls == []


@pytest.mark.parametrize("rows", [None, "not-a-list", {}, 1])
def test_non_list_drug_prescriptions_are_rejected(visit, rows):
    visit.encounter.drug_prescription = rows

    assert_rejected(visit)
    assert visit.get_list_calls == []


@pytest.mark.parametrize("field,value", [
    ("doctype", "Other"),
    ("doctype", None),
    ("docstatus", 0),
    ("docstatus", 2),
    ("docstatus", None),
    ("docstatus", True),
    ("name", None),
    ("name", " "),
    ("parent", "ENC-B"),
    ("parent", None),
    ("parenttype", "Other"),
    ("parenttype", None),
    ("parentfield", "other_prescription"),
    ("parentfield", None),
    ("medication_request", None),
    ("medication_request", " "),
    ("medication", None),
    ("medication", " "),
    ("drug_code", None),
    ("drug_code", " "),
])
def test_malformed_or_incomplete_child_is_rejected(visit, field, value):
    setattr(visit.child, field, value)

    assert_rejected(visit)
    assert visit.get_list_calls == []
    assert visit.review_calls == []


def test_duplicate_child_ids_are_rejected(visit):
    add_request(visit, suffix="B")
    add_child(visit, name="DP-1", request="MR-B", medication="MED-B")
    visit.list_rows = [{"name": "MR-A"}, {"name": "MR-B"}]
    visit.count_value = 2

    assert_rejected(visit)
    assert visit.get_list_calls == []
    assert visit.review_calls == []


def test_duplicate_request_ids_across_children_are_rejected(visit):
    add_child(visit, name="DP-2", request="MR-A", medication="MED-A")
    visit.list_rows = [{"name": "MR-A"}]
    visit.count_value = 1

    assert_rejected(visit)
    assert visit.get_list_calls == []
    assert visit.review_calls == []


@pytest.mark.parametrize("rows,count,children", [
    ([{"name": "MR-A"}], 2, 1),
    ([{"name": "MR-A"}], 0, 1),
    ([], 0, 1),
    ([], 1, 1),
    ([{"name": "MR-A"}, {"name": "MR-B"}], 2, 1),
    ([{"name": "MR-A"}], 1, 0),
    ([], 1, 0),
    ([{"name": "MR-B"}], 1, 1),
    (
        [{"name": "MR-A"}, {"name": "MR-A"}],
        2,
        2,
    ),
])
def test_request_set_mismatch_with_children_is_rejected(visit, rows, count, children):
    if children == 2:
        add_request(visit, suffix="B")
        add_child(visit, name="DP-2", request="MR-B", medication="MED-B")
    if children == 0:
        visit.encounter.drug_prescription = []
    visit.list_rows = rows
    visit.count_value = count

    assert_rejected(visit)
    assert visit.review_calls == []
    assert visit.evidence_calls == []


@pytest.mark.parametrize("count", [
    True, False, 1.0, "1", None, -1, 0, 2, [1], {},
])
def test_malformed_or_unequal_scoped_count_is_rejected(visit, count):
    visit.count_value = count

    assert_rejected(visit)
    assert visit.review_calls == []


@pytest.mark.parametrize("rows", [
    None, "MR-A", [None], ["MR-A"], [{"name": "MR-A", "docstatus": 1}],
    [{"name": None}], [{"name": " "}], [{"name": "MR-A "}], {},
])
def test_malformed_request_set_rows_are_rejected(visit, rows):
    visit.list_rows = rows

    assert_rejected(visit)
    assert visit.review_calls == []


def test_get_list_failure_is_generic(visit):
    visit.list_error = True

    assert_rejected(visit)
    assert visit.review_calls == []


def test_scoped_count_failure_is_generic(visit):
    visit.count_error = True

    assert_rejected(visit)
    assert visit.review_calls == []


@pytest.mark.parametrize("override", [
    "recorded",
    {},
    {"state": "ready", "appointment_number": "APT-A", "request": "MR-A",
     "version": "2026-12-21 10:00:00"},
    {"state": "recorded", "appointment_number": "APT-B", "request": "MR-A",
     "version": "2026-12-21 10:00:00"},
    {"state": "recorded", "appointment_number": "APT-A", "request": "MR-B",
     "version": "2026-12-21 10:00:00"},
    {"state": "recorded", "appointment_number": "APT-A", "request": "MR-A",
     "version": None},
    {"state": "recorded", "appointment_number": "APT-A", "request": "MR-A",
     "version": " 2026-12-21 10:00:00"},
    {"state": "recorded"},
])
def test_review_must_be_recorded_for_exact_appointment_request_and_version(
    visit, override,
):
    visit.review_override = override

    assert_rejected(visit)
    assert visit.get_doc_calls == []
    assert visit.evidence_calls == []


def test_review_authorization_failure_is_generic(visit):
    visit.review_error = True

    assert_rejected(visit)
    assert visit.get_doc_calls == []
    assert visit.evidence_calls == []


def test_request_changed_after_review_is_rejected(visit):
    visit.review_override = {
        "state": "recorded", "appointment_number": "APT-A",
        "request": "MR-A", "version": "2026-12-21 10:00:00",
    }
    visit.request.modified = "2026-12-21 10:05:00"

    assert_rejected(visit)
    assert visit.get_doc_calls == [("Medication Request", "MR-A")]
    assert visit.evidence_calls == []


@pytest.mark.parametrize("field,value", [
    ("doctype", "Medication"),
    ("doctype", None),
    ("name", "MR-B"),
    ("name", None),
    ("docstatus", 0),
    ("docstatus", 2),
    ("docstatus", None),
    ("docstatus", True),
    ("status", "on-hold-Medication Request Status"),
    ("status", "Active"),
    ("status", None),
    ("billing_status", "Invoiced"),
    ("billing_status", "Partly Invoiced"),
    ("billing_status", None),
    ("billing_status", "Pending "),
    ("patient", "PAT-B"),
    ("patient", None),
    ("company", "B"),
    ("company", None),
    ("order_group", "ENC-B"),
    ("order_group", None),
    ("medication", "MED-B"),
    ("medication", None),
    ("medication_item", "ITEM-B"),
    ("medication_item", None),
    ("qty_invoiced", 1),
    ("qty_invoiced", 0.5),
    ("qty_invoiced", -1),
    ("qty_invoiced", True),
    ("qty_invoiced", False),
    ("qty_invoiced", "0"),
    ("qty_invoiced", None),
    ("quantity", 0),
    ("quantity", -1),
    ("quantity", 1.5),
    ("quantity", 1.0),
    ("quantity", True),
    ("quantity", False),
    ("quantity", "2"),
    ("quantity", None),
    ("modified", None),
    ("modified", 0),
    ("modified", True),
    ("modified", "2026-12-21 10:00:00+00:00"),
])
def test_incomplete_changed_or_malformed_request_is_rejected(visit, field, value):
    setattr(visit.request, field, value)
    if field == "modified":
        visit.review_override = {
            "state": "recorded", "appointment_number": "APT-A",
            "request": "MR-A", "version": "2026-12-21 10:00:00",
        }

    assert_rejected(visit)
    assert visit.evidence_calls == []


def test_denied_request_read_is_rejected(visit):
    visit.request.denied = True

    assert_rejected(visit)
    assert visit.evidence_calls == []


@pytest.mark.parametrize("field", REQUEST_FIELDS)
def test_unreadable_request_field_is_rejected(visit, field):
    visit.inaccessible_fields.add(("Medication Request", field))

    assert_rejected(visit)
    assert visit.evidence_calls == []


def test_request_readability_is_checked_without_extra_fields(visit):
    run(visit)

    request_reads = [
        (doctype, fields) for doctype, fields, _ in visit.gateway.readable_calls
        if doctype == "Medication Request"
    ]
    assert request_reads == [("Medication Request", REQUEST_FIELDS)]
    assert not any(
        field in ("dosage", "comment", "patient_name", "owner")
        for field in REQUEST_FIELDS
    )


@pytest.mark.parametrize("override", [
    None,
    "evidence",
    {},
    {"request": "MR-B", "medication": "MED-A", "item_code": "ITEM-A",
     "billable": True, "stock_uom": "Nos", "medication_version": "v"},
    {"request": "MR-A", "medication": "MED-B", "item_code": "ITEM-A",
     "billable": True, "stock_uom": "Nos", "medication_version": "v"},
    {"request": "MR-A", "medication": "MED-A", "item_code": "ITEM-B",
     "billable": True, "stock_uom": "Nos", "medication_version": "v"},
    {"request": "MR-A", "medication": "MED-A", "item_code": "ITEM-A",
     "billable": True, "stock_uom": "Nos"},
    {"request": "MR-A", "medication": "MED-A", "item_code": "ITEM-A",
     "billable": True, "stock_uom": "Nos", "medication_version": None},
])
def test_malformed_or_mismatched_billing_evidence_is_rejected(visit, override):
    if override is None:
        visit.evidence_error = True
    else:
        visit.evidence_overrides["MR-A"] = override

    assert_rejected(visit)
    assert visit.evidence_calls == [visit.request]


def test_evidence_quantity_or_extra_clinical_keys_are_not_projected(visit):
    visit.evidence_overrides["MR-A"] = {
        "request": "MR-A", "medication": "MED-A", "item_code": "ITEM-A",
        "billable": True, "stock_uom": "Nos",
        "medication_version": "2026-12-21 09:00:00",
        "quantity": 99, "price": "PRIVATE", "patient": "PRIVATE",
    }

    result = run(visit)

    assert result[0]["quantity"] == 2
    assert set(result[0]) == set(RESULT_KEYS)
    assert "PRIVATE" not in str(result)
