"""Offline tests of native preflight calls; no Frappe site or database."""

from importlib import import_module
from types import SimpleNamespace as Doc
from unittest.mock import Mock

import pytest


PRACTITIONER = "Healthcare Practitioner"
DEPARTMENT = "Medical Department"
GRANT = "User Permission"
ACTOR = "delegate@example.test"
EMAIL = "new@example.test"
NAME = "HP-001"
VERSION = "2026-12-14 14:30:01.123456"


@pytest.fixture
def lane():
    row = Doc(schedule="existing-schedule", service_unit="existing-unit")
    doc = Doc(doctype=PRACTITIONER, name=NAME, modified=VERSION, first_name="Ada",
              last_name="Narin", practitioner_name="Ada Narin", status="Active", user_id=None,
              department="Dept-1", practitioner_schedules=[row], docstatus=0, flags={},
              is_new=lambda: None, save=Mock(), db_set=Mock())
    department = Doc(doctype=DEPARTMENT, name="Dept-1")
    shapes = {
        PRACTITIONER: {
            "first_name": ("Data", None), "last_name": ("Data", None),
            "practitioner_name": ("Data", None), "status": ("Select", None),
            "department": ("Link", DEPARTMENT), "user_id": ("Link", "User"),
        },
        GRANT: {
            "user": ("Link", "User"), "allow": ("Link", "DocType"),
            "for_value": ("Dynamic Link", "allow"), "applicable_for": ("Link", "DocType"),
            "is_default": ("Check", None), "apply_to_all_doctypes": ("Check", None),
            "hide_descendants": ("Check", None),
        },
    }
    fields = {
        dt: {key: Doc(fieldtype=kind, options=options, permlevel=0)
             for key, (kind, options) in shape.items()}
        for dt, shape in shapes.items()
    }
    levels = {(PRACTITIONER, "read"): [0], (PRACTITIONER, "write"): [0], (GRANT, "write"): []}
    masks = {dt: [] for dt in shapes}

    def meta(dt):
        return Doc(get_field=fields[dt].get, get_masked_fields=lambda: masks[dt],
                   get_permlevel_access=lambda access, *, user: levels[dt, access] if user == ACTOR else [])

    frappe = Doc(session=Doc(user=ACTOR, sid="session"), flags={}, PermissionError=PermissionError,
                 DoesNotExistError=LookupError, get_meta=Mock(side_effect=meta), db=Mock(),
                 get_list=Mock(), utils=Doc(validate_email_address=lambda value: EMAIL if value == EMAIL else ""))
    state = Doc(frappe=frappe, doc=doc, department=department, row=row, fields=fields, levels=levels,
                masks=masks, denied=set(), calls=[], grant=None, grant_flags={}, defaults={},
                permission_side_effect=lambda *_: None, missing=False, unknown=set())

    def get_doc(dt, name=None, *, for_update=False):
        if isinstance(dt, dict):
            probe = Doc(name=None, flags=state.grant_flags, docstatus=0, is_new=lambda: True,
                        _set_defaults=lambda: vars(probe).update(state.defaults),
                        set_user_and_timestamp=lambda: None, set_docstatus=lambda: None,
                        insert=Mock(), **dt)
            state.grant = probe
            return probe
        if (dt, name) == (PRACTITIONER, NAME) and not state.missing:
            return doc
        if (dt, name) == (DEPARTMENT, "Dept-1"):
            return department
        raise LookupError

    def has_permission(dt, access, *, doc, user):
        target = (dt, access, getattr(doc, "user_id", None))
        state.calls.append((target, doc, user))
        state.permission_side_effect(target, doc)
        if target in state.unknown:
            return 1
        return target not in state.denied

    frappe.get_doc = Mock(side_effect=get_doc)
    frappe.has_permission = Mock(side_effect=has_permission)
    yield state
    doc.save.assert_not_called()
    doc.db_set.assert_not_called()
    if state.grant:
        state.grant.insert.assert_not_called()
    assert not frappe.db.mock_calls
    frappe.get_list.assert_not_called()


def invoke(lane, **overrides):
    # Intentional lazy import: RED reports the missing feature per test.
    link = import_module("clinic_ui.endpoints.staff_practitioner_link")
    args = dict(practitioner_name=NAME, expected_modified=VERSION, email=EMAIL, actor=ACTOR, sid="session")
    return link.preflight_practitioner_link(lane.frappe, **(args | overrides))


def test_proposes_only_user_id_on_the_exact_locked_instance(lane):
    before = vars(lane.doc).copy()
    assert invoke(lane) is lane.doc
    assert vars(lane.doc) == (before | {"user_id": EMAIL})
    assert lane.doc.practitioner_schedules is before["practitioner_schedules"]
    assert lane.doc.practitioner_schedules[0] is lane.row
    assert vars(lane.row) == {"schedule": "existing-schedule", "service_unit": "existing-unit"}
    assert lane.frappe.get_doc.call_args_list[:2] == [
        ((PRACTITIONER, NAME), {"for_update": True}),
        ((DEPARTMENT, "Dept-1"), {"for_update": True}),
    ]
    for access in ("read", "write"):
        for email in (None, EMAIL):
            assert any(key == (PRACTITIONER, access, email) and doc is lane.doc and user == ACTOR
                       for key, doc, user in lane.calls)
    assert ((DEPARTMENT, "read", None), lane.department, ACTOR) in lane.calls
    assert ((GRANT, "create", None), lane.grant, ACTOR) in lane.calls
    assert {key: getattr(lane.grant, key) for key in (
        "user", "allow", "for_value", "is_default", "applicable_for", "apply_to_all_doctypes",
        "hide_descendants", "owner", "name",
    )} == {
        "user": EMAIL, "allow": PRACTITIONER, "for_value": NAME, "is_default": 0,
        "applicable_for": None, "apply_to_all_doctypes": 1, "hide_descendants": 0,
        "owner": ACTOR, "name": None,
    }


@pytest.mark.parametrize("target", [
    (PRACTITIONER, "read", None), (PRACTITIONER, "write", None),
    (PRACTITIONER, "read", EMAIL), (PRACTITIONER, "write", EMAIL),
    (DEPARTMENT, "read", None), (GRANT, "create", None),
])
def test_native_denial_never_leaves_the_link_proposed(lane, target):
    lane.denied.add(target)
    with pytest.raises(PermissionError):
        invoke(lane)
    assert any(key == target for key, _, _ in lane.calls)
    assert lane.doc.user_id is None


@pytest.mark.parametrize("field,value", [
    ("status", "Disabled"), ("user_id", "existing@example.test"), ("user_id", False),
    ("modified", "stale"), ("modified", None), ("name", "HP-renamed"), ("doctype", "User"),
    ("practitioner_name", "Old Display Name"), ("first_name", ""), ("last_name", 0),
    ("department", " Dept-1"), ("docstatus", 2), ("is_new", lambda: True),
    ("flags", {"ignore_permissions": True}), ("flags", {"ignore_validate": True}),
])
def test_denies_ineligible_or_inconsistent_loaded_doc(lane, field, value):
    setattr(lane.doc, field, value)
    original_link = lane.doc.user_id
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id == original_link
    assert lane.grant is None


@pytest.mark.parametrize("kwargs", [
    {"practitioner_name": ""}, {"practitioner_name": NAME + "\n"},
    {"expected_modified": ""}, {"expected_modified": None}, {"actor": "unknown"},
    {"sid": ""}, {"sid": "other-session"}, {"email": " NEW@example.test "},
    {"email": "not-email"}, {"email": ["new@example.test"]},
])
def test_invalid_preflight_inputs_do_not_load_any_document(lane, kwargs):
    with pytest.raises(PermissionError):
        invoke(lane, **kwargs)
    lane.frappe.get_doc.assert_not_called()


@pytest.mark.parametrize("field,access", [
    ("user_id", "read"), ("user_id", "write"), ("status", "read"),
    ("department", "read"), ("first_name", "read"), ("last_name", "read"),
    ("practitioner_name", "read"),
])
def test_requires_effective_field_authority(lane, field, access):
    lane.fields[PRACTITIONER][field].permlevel = 1
    lane.levels[PRACTITIONER, "write" if access == "read" else "read"] = [0, 1]
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


def test_masked_link_is_not_readable(lane):
    lane.masks[PRACTITIONER] = [Doc(fieldname="user_id")]
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


def test_unknown_native_authority_is_denied(lane):
    lane.unknown.add((PRACTITIONER, "write", EMAIL))
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


def test_missing_exact_target_is_denied(lane):
    lane.missing = True
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None
    assert lane.grant is None


def test_renamed_department_is_denied(lane):
    lane.department.name = "Dept-renamed"
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


@pytest.mark.parametrize("field,value", [("name", "HP-renamed"), ("modified", "changed"),
                                       ("department", "Other"), ("user_id", "wrong@example.test")])
def test_rejects_identity_drift_during_proposed_check(lane, field, value):
    def drift(target, doc):
        if target == (PRACTITIONER, "write", EMAIL):
            setattr(doc, field, value)

    lane.permission_side_effect = drift
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


def test_rejects_session_drift_during_grant_check(lane):
    def drift(target, _):
        if target == (GRANT, "create", None):
            lane.frappe.session.sid = "other"

    lane.permission_side_effect = drift
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


@pytest.mark.parametrize("issue", ["elevated", "target_default", "permission_bypass", "wrong_doctype"])
def test_grant_requires_exact_unprivileged_insert_proposal(lane, issue):
    if issue == "elevated":
        lane.fields[GRANT]["user"].permlevel = 1
    elif issue == "target_default":
        lane.defaults["user"] = "wrong@example.test"
    elif issue == "wrong_doctype":
        lane.defaults["doctype"] = "User"
    else:
        lane.grant_flags["ignore_permissions"] = True
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None
    assert not any(key[0] == GRANT for key, _, _ in lane.calls)
