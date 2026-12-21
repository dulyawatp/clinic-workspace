"""Focused tests for private read-only Medication billing evidence."""

import datetime
from types import SimpleNamespace

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.frappe_gateway import Gateway as NativeGateway
from clinic_ui.runtime.medication_billing_evidence import medication_billing_evidence


ACTOR = "doctor@example.test"
REQUEST_FIELDS = ("medication", "medication_item")
MEDICATION_FIELDS = ("linked_items",)
CHILD_FIELDS = ("item", "is_billable", "stock_uom")
ERROR = "medication billing evidence unavailable"
_UNSET = object()
DEFINITIONS = {
    "Medication Request": REQUEST_FIELDS,
    "Medication": MEDICATION_FIELDS,
    "Medication Linked Item": CHILD_FIELDS,
}


class RequestDoc:
    def __init__(
        self, name="MR-1", medication="MED-1", medication_item="ITEM-1",
        doctype="Medication Request",
    ):
        self.doctype = doctype
        self.name = name
        self.medication = medication
        self.medication_item = medication_item
        self.check_permission_calls = []
        self.denied = False

    def check_permission(self, ptype):
        self.check_permission_calls.append(ptype)
        if self.denied:
            raise PermissionError("private request denial")

    def __getattr__(self, name):
        raise AssertionError(f"unexpected request read: {name}")


class MedicationDoc:
    def __init__(self, name="MED-1", linked_items=None, modified="2026-12-21 10:00:00"):
        self.doctype = "Medication"
        self.name = name
        self.linked_items = linked_items
        self.modified = modified
        self.check_permission_calls = []
        self.denied = False

    @property
    def is_billable(self):
        raise AssertionError("cached Medication.is_billable was read")

    def check_permission(self, ptype):
        self.check_permission_calls.append(ptype)
        if self.denied:
            raise PermissionError("private medication denial")

    def __getattr__(self, name):
        raise AssertionError(f"unexpected medication read: {name}")


def child(**overrides):
    values = {
        "doctype": "Medication Linked Item",
        "parent": "MED-1",
        "parenttype": "Medication",
        "parentfield": "linked_items",
        "item": "ITEM-1",
        "is_billable": 1,
        "stock_uom": "Nos",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class Meta:
    def __init__(self, doctype):
        self.doctype = doctype
        self.definitions = DEFINITIONS[doctype]
        self.permlevels = [0]
        self.masked = []
        self.masked_override = _UNSET
        self.masked_responses = None
        self.mask_error = False
        self.mask_calls = 0
        self.mask_parenttypes = []

    def get_field(self, name):
        if name in self.definitions:
            return SimpleNamespace(fieldname=name, permlevel=0)
        return None

    def get_permlevel_access(self, ptype, parenttype=None, *, user):
        assert ptype == "read"
        assert user == ACTOR
        expected_parent = (
            "Medication" if self.doctype == "Medication Linked Item" else None
        )
        assert parenttype == expected_parent
        return list(self.permlevels)

    def get_masked_fields(self, parenttype=None):
        self.mask_calls += 1
        self.mask_parenttypes.append(parenttype)
        if self.mask_error:
            raise RuntimeError("private mask metadata failure")
        if self.masked_responses is not None:
            index = min(self.mask_calls - 1, len(self.masked_responses) - 1)
            return self.masked_responses[index]
        if self.masked_override is not _UNSET:
            return self.masked_override
        return [SimpleNamespace(fieldname=name) for name in self.masked]


class Frappe:
    def __init__(self, medication):
        self.medication = medication
        self.session = SimpleNamespace(user=ACTOR)
        self.get_doc_calls = []
        self.meta_calls = []
        self.metas = {doctype: Meta(doctype) for doctype in DEFINITIONS}

    def get_doc(self, doctype, name):
        self.get_doc_calls.append((doctype, name))
        if doctype != "Medication" or name != self.medication.name:
            raise RuntimeError("unexpected native document read")
        return self.medication

    def get_meta(self, doctype):
        self.meta_calls.append(doctype)
        return self.metas[doctype]

    def __getattr__(self, name):
        raise AssertionError(f"unexpected frappe access: {name}")


class Gateway:
    def __init__(self, frappe):
        self.frappe = frappe
        self.readable_calls = []
        self.field_error = None

    def _fields_readable(self, meta, fields, parenttype=None, *, masked_fieldnames=None):
        self.readable_calls.append((
            meta.doctype, tuple(fields), parenttype,
            None if masked_fieldnames is None else frozenset(masked_fieldnames),
        ))
        if self.field_error is not None:
            raise self.field_error
        return NativeGateway._fields_readable(
            self, meta, fields, parenttype=parenttype,
            masked_fieldnames=masked_fieldnames,
        )


@pytest.fixture
def evidence():
    medication = MedicationDoc(linked_items=[child()])
    request = RequestDoc()
    frappe = Frappe(medication)
    gateway = Gateway(frappe)
    return gateway, request, medication, frappe


def assert_rejected(gateway, request):
    with pytest.raises(LinkedEncounterError) as raised:
        medication_billing_evidence(gateway, request)
    assert str(raised.value) == ERROR
    assert raised.value.__cause__ is None
    assert "private" not in str(raised.value)


@pytest.mark.parametrize(("flag", "expected"), [(0, False), (1, True)])
def test_exact_unique_child_returns_exact_projection(evidence, flag, expected):
    gateway, request, medication, frappe = evidence
    medication.linked_items[0].is_billable = flag
    medication.modified = datetime.datetime(2026, 12, 21, 10, 0, 0)

    result = medication_billing_evidence(gateway, request)

    assert result == {
        "request": "MR-1",
        "medication": "MED-1",
        "item_code": "ITEM-1",
        "billable": expected,
        "stock_uom": "Nos",
        "medication_version": "2026-12-21 10:00:00",
    }
    assert list(result) == [
        "request", "medication", "item_code", "billable", "stock_uom",
        "medication_version",
    ]
    assert request.check_permission_calls == ["read"]
    assert medication.check_permission_calls == ["read"]
    assert frappe.get_doc_calls == [("Medication", "MED-1")]
    assert gateway.readable_calls == [
        ("Medication Request", REQUEST_FIELDS, None, frozenset()),
        ("Medication", MEDICATION_FIELDS, None, frozenset()),
        ("Medication Linked Item", CHILD_FIELDS, "Medication", frozenset()),
    ]
    assert {
        doctype: frappe.metas[doctype].mask_calls for doctype in DEFINITIONS
    } == {doctype: 1 for doctype in DEFINITIONS}


def test_child_business_fields_exclude_absent_native_parent_columns(evidence):
    gateway, request, medication, frappe = evidence
    child_meta = frappe.metas["Medication Linked Item"]
    assert child_meta.get_field("item") is not None
    assert child_meta.get_field("is_billable") is not None
    assert child_meta.get_field("stock_uom") is not None
    assert child_meta.get_field("parent") is None
    assert child_meta.get_field("parenttype") is None
    assert child_meta.get_field("parentfield") is None

    result = medication_billing_evidence(gateway, request)

    assert result["billable"] is True
    assert gateway.readable_calls[-1] == (
        "Medication Linked Item", CHILD_FIELDS, "Medication", frozenset(),
    )


def test_reading_evidence_never_touches_patient_cached_flag_or_writes(evidence):
    gateway, request, medication, frappe = evidence
    request.medication_item = "ITEM-1"

    result = medication_billing_evidence(gateway, request)

    assert set(result) == {
        "request", "medication", "item_code", "billable", "stock_uom",
        "medication_version",
    }
    assert not any("patient" in key for key in result)
    # RequestDoc patient access, MedicationDoc.is_billable access and any
    # unexpected frappe attribute access would raise AssertionError.
    assert result["request"] == "MR-1"
    assert result["medication"] == "MED-1"


@pytest.mark.parametrize("doctype", [None, "", "Medication", "medication request"])
def test_inexact_request_doctype_is_rejected(evidence, doctype):
    gateway, request, _, _ = evidence
    request.doctype = doctype
    assert_rejected(gateway, request)


def test_missing_request_doctype_is_rejected(evidence):
    gateway, request, _, frappe = evidence
    del request.doctype
    assert_rejected(gateway, request)
    assert frappe.get_doc_calls == []


@pytest.mark.parametrize("flag", [
    None, "", "0", "1", 0.0, 1.0, True, False, -1, 2, [], {},
])
def test_missing_or_malformed_billable_flag_is_rejected(evidence, flag):
    gateway, request, medication, _ = evidence
    medication.linked_items[0].is_billable = flag
    assert_rejected(gateway, request)


def test_missing_billable_attribute_is_rejected(evidence):
    gateway, request, medication, _ = evidence
    del medication.linked_items[0].is_billable
    assert_rejected(gateway, request)


@pytest.mark.parametrize("uom", [
    None, "", "   ", " Nos", "Nos ", "Nos\n", 1, ["Nos"], "N" * 141,
])
def test_missing_or_malformed_stock_uom_is_rejected(evidence, uom):
    gateway, request, medication, _ = evidence
    medication.linked_items[0].stock_uom = uom
    assert_rejected(gateway, request)


def test_missing_stock_uom_attribute_is_rejected(evidence):
    gateway, request, medication, _ = evidence
    del medication.linked_items[0].stock_uom
    assert_rejected(gateway, request)


@pytest.mark.parametrize("rows", [
    None, "not-a-list", [], [child(item="ITEM-2")],
])
def test_missing_malformed_or_unmatched_linked_items_are_rejected(evidence, rows):
    gateway, request, medication, _ = evidence
    medication.linked_items = rows
    assert_rejected(gateway, request)


@pytest.mark.parametrize("rows", [
    [child(), child()],
    [child(), child(parent="MED-OTHER")],
    [child(), child(doctype="Other")],
])
def test_ambiguous_duplicate_item_children_are_rejected(evidence, rows):
    gateway, request, medication, _ = evidence
    medication.linked_items = rows
    assert_rejected(gateway, request)


@pytest.mark.parametrize(("field", "value"), [
    ("parent", "MED-2"),
    ("parent", None),
    ("parenttype", "Item"),
    ("parenttype", None),
    ("parentfield", "other_links"),
    ("parentfield", None),
    ("doctype", "Other"),
])
def test_child_parent_identity_and_doctype_must_match(evidence, field, value):
    gateway, request, medication, _ = evidence
    setattr(medication.linked_items[0], field, value)
    assert_rejected(gateway, request)


def test_unrelated_child_does_not_hide_the_unique_exact_item(evidence):
    gateway, request, medication, _ = evidence
    other = child(item="ITEM-2", is_billable="malformed", stock_uom="")
    medication.linked_items = [other, child(is_billable=0)]

    result = medication_billing_evidence(gateway, request)

    assert result["item_code"] == "ITEM-1"
    assert result["billable"] is False


def test_same_item_on_distinct_requests_keeps_request_identity_and_revision(evidence):
    gateway, request, medication, _ = evidence
    other_request = RequestDoc(name="MR-2")

    first = medication_billing_evidence(gateway, request)
    second = medication_billing_evidence(gateway, other_request)

    assert first["request"] == "MR-1"
    assert second["request"] == "MR-2"
    assert {key: value for key, value in first.items() if key != "request"} == {
        key: value for key, value in second.items() if key != "request"
    }
    assert first is not second

    medication.modified = "2026-12-21 10:05:00"
    revised = medication_billing_evidence(gateway, request)
    assert revised["request"] == "MR-1"
    assert revised["medication_version"] == "2026-12-21 10:05:00"


@pytest.mark.parametrize(("modified", "expected"), [
    (datetime.datetime(2026, 12, 21, 10, 0, 0), "2026-12-21 10:00:00"),
    (
        datetime.datetime(2026, 12, 21, 10, 0, 0, 123456),
        "2026-12-21 10:00:00.123456",
    ),
    ("2026-12-21 10:00:00", "2026-12-21 10:00:00"),
    ("2026-12-21T10:00:00", "2026-12-21 10:00:00"),
    ("2026-12-21T10:00:00.123456", "2026-12-21 10:00:00.123456"),
])
def test_revision_uses_canonical_native_datetime_forms(
    evidence, modified, expected,
):
    gateway, request, medication, _ = evidence
    medication.modified = modified
    result = medication_billing_evidence(gateway, request)
    assert result["medication_version"] == expected


@pytest.mark.parametrize("modified", [
    None,
    "",
    "   ",
    "not-a-time",
    "2026-12-21",
    " 2026-12-21 10:00:00",
    "2026-12-21 10:00:00 ",
    "2026-12-21 10:00:00\n",
    "2026/12/21 10:00:00",
    "2026-02-30 10:00:00",
    "2026-12-21T10:00:00+07:00",
    "2026-12-21 10:00:00+00:00",
    "2026-12-21T10:00:00Z",
    datetime.datetime(2026, 12, 21, 10, 0, tzinfo=datetime.timezone.utc),
    datetime.datetime(
        2026, 12, 21, 10, 0,
        tzinfo=datetime.timezone(datetime.timedelta(hours=7)),
    ),
    datetime.date(2026, 12, 21),
    datetime.time(10, 0, 0),
    True,
    False,
    0,
    123,
    1.5,
    object(),
])
def test_malformed_or_ambiguous_revisions_are_rejected(evidence, modified):
    gateway, request, medication, _ = evidence
    medication.modified = modified
    assert_rejected(gateway, request)


def test_missing_medication_revision_attribute_is_rejected(evidence):
    gateway, request, medication, _ = evidence
    del medication.modified
    assert_rejected(gateway, request)


@pytest.mark.parametrize(("field", "value"), [
    ("name", "MED-2"),
    ("doctype", "Item"),
])
def test_inexact_or_malformed_medication_identity_is_rejected(evidence, field, value):
    gateway, request, medication, _ = evidence
    setattr(medication, field, value)
    assert_rejected(gateway, request)


MALFORMED_MASKS = [
    pytest.param(None, id="none"),
    pytest.param("bad", id="string"),
    pytest.param({"fieldname": "item"}, id="mapping"),
    pytest.param(7, id="number"),
    pytest.param((None,), id="tuple-none"),
    pytest.param((SimpleNamespace(),), id="missing-fieldname"),
    pytest.param((SimpleNamespace(fieldname=None),), id="null-fieldname"),
    pytest.param((SimpleNamespace(fieldname="  "),), id="blank-fieldname"),
    pytest.param((SimpleNamespace(fieldname=1),), id="nonstring-fieldname"),
    pytest.param(({"fieldname": "item"},), id="mapping-field"),
    pytest.param(object(), id="object"),
]


@pytest.mark.parametrize("doctype", list(DEFINITIONS))
@pytest.mark.parametrize("masks", MALFORMED_MASKS)
def test_malformed_native_mask_lists_fail_closed(evidence, doctype, masks):
    gateway, request, medication, frappe = evidence
    frappe.metas[doctype].masked_override = masks
    assert_rejected(gateway, request)


@pytest.mark.parametrize("doctype", list(DEFINITIONS))
def test_native_mask_metadata_errors_fail_closed(evidence, doctype):
    gateway, request, medication, frappe = evidence
    frappe.metas[doctype].mask_error = True
    assert_rejected(gateway, request)


def test_valid_native_mask_lists_are_accepted(evidence):
    gateway, request, medication, frappe = evidence
    frappe.metas["Medication Request"].masked = ["unrelated"]
    frappe.metas["Medication"].masked = []
    frappe.metas["Medication Linked Item"].masked_override = (
        SimpleNamespace(fieldname="unrelated"),
    )
    assert medication_billing_evidence(gateway, request)["billable"] is True


@pytest.mark.parametrize(("doctype", "field"), [
    ("Medication Request", "medication"),
    ("Medication", "linked_items"),
    ("Medication Linked Item", "item"),
])
def test_single_validated_mask_fetch_blocks_changed_second_read(
    evidence, doctype, field,
):
    gateway, request, medication, frappe = evidence
    meta = frappe.metas[doctype]
    meta.masked_responses = [[SimpleNamespace(fieldname=field)], []]

    assert_rejected(gateway, request)

    assert meta.mask_calls == 1
    expected_fields = {
        "Medication Request": REQUEST_FIELDS,
        "Medication": MEDICATION_FIELDS,
        "Medication Linked Item": CHILD_FIELDS,
    }[doctype]
    parenttype = "Medication" if doctype == "Medication Linked Item" else None
    assert gateway.readable_calls[-1] == (
        doctype, expected_fields, parenttype, frozenset({field}),
    )


@pytest.mark.parametrize("defect", [
    "request-denied", "medication-denied",
    "request-medication-masked", "request-item-masked",
    "medication-table-masked", "medication-table-unreadable",
    "child-unreadable", "child-item-masked", "child-flag-masked",
    "child-uom-masked", "metadata-error",
])
def test_masking_denials_and_field_errors_fail_closed(evidence, defect):
    gateway, request, medication, frappe = evidence
    if defect == "request-denied":
        request.denied = True
    elif defect == "medication-denied":
        medication.denied = True
    elif defect == "request-medication-masked":
        frappe.metas["Medication Request"].masked = ["medication"]
    elif defect == "request-item-masked":
        frappe.metas["Medication Request"].masked = ["medication_item"]
    elif defect == "medication-table-masked":
        frappe.metas["Medication"].masked = ["linked_items"]
    elif defect == "medication-table-unreadable":
        frappe.metas["Medication"].permlevels = []
    elif defect == "child-unreadable":
        frappe.metas["Medication Linked Item"].permlevels = []
    elif defect == "child-item-masked":
        frappe.metas["Medication Linked Item"].masked = ["item"]
    elif defect == "child-flag-masked":
        frappe.metas["Medication Linked Item"].masked = ["is_billable"]
    elif defect == "child-uom-masked":
        frappe.metas["Medication Linked Item"].masked = ["stock_uom"]
    else:
        gateway.field_error = RuntimeError("private metadata failure")

    assert_rejected(gateway, request)
    if defect in {"request-denied", "request-medication-masked", "request-item-masked"}:
        assert frappe.get_doc_calls == []
