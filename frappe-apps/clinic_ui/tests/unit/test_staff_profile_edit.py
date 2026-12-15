from copy import deepcopy
from datetime import datetime

import pytest

from clinic_ui.endpoints import staff_profile_edit as edit


_USER = "staff@example.test"
_ACTOR = "editor@example.test"
_BEFORE = datetime(2026, 12, 14, 10, 0)
_AFTER = datetime(2026, 12, 14, 10, 1)


class _User:
    def __init__(self, **names):
        self.data = {
            "doctype": "User", "name": _USER, "email": _USER,
            "first_name": "Jane", "middle_name": "Anne", "last_name": "Smith",
            "full_name": "Jane Anne Smith", "enabled": 1, "user_type": "System User",
            "owner": "creator@example.test", "creation": _BEFORE, "docstatus": 0,
            "modified": _BEFORE, "modified_by": _USER,
            "roles": [self.child("Has Role", "roles", role="Clinic Staff")],
            "defaults": [self.child("DefaultValue", "defaults", defkey="Company", defvalue="Clinic")],
            **names,
        }

    @staticmethod
    def child(doctype, field, **values):
        return {
            "doctype": doctype, "name": field + "-1", "parent": _USER,
            "parenttype": "User", "parentfield": field, "idx": 1,
            "owner": _USER, "creation": _BEFORE, "modified": _BEFORE, "modified_by": _USER,
            **values,
        }

    def as_dict(self, *, no_private_properties, ignore_computed_child_tables):
        assert no_private_properties and ignore_computed_child_tables
        return self.data.copy()  # Shared nested rows: before snapshot must detach them.


def _body(**fields):
    return {
        "userId": _USER, "version": str(_BEFORE), "firstName": "Jane", "lastName": "Smith",
        **fields,
    }


def _apply_native_effect(doc, *, modified=_AFTER, **names):
    doc.data.update(modified=modified, modified_by=_ACTOR, **names)
    for field in ("roles", "defaults"):
        for row in doc.data[field]:
            row.update(modified=modified, modified_by=_ACTOR)


@pytest.mark.parametrize(
    "first, last, middle, expected",
    [("สมใจ", "ใจดี", "Anne", "สมใจ Anne ใจดี"), ("Jo", "", "Anne", "Jo Anne"),
     ("Jo", "Smith", None, "Jo Smith")],
)
def test_exact_name_proposal_preserves_middle_and_matches_native_full_name(first, last, middle, expected):
    doc = _User(middle_name=middle)
    before = deepcopy(doc.data)
    proposal = edit._propose(doc, _body(firstName=first, lastName=last), actor=_ACTOR)
    assert doc.data == before
    assert dict(proposal.changes) == {
        **({"first_name": first} if first != "Jane" else {}),
        **({"last_name": last} if last != "Smith" else {}),
    }
    readback = _User(middle_name=middle)
    _apply_native_effect(readback, first_name=first, last_name=last, full_name=expected)
    edit._require_readback(proposal, readback)


def test_accepts_derived_full_name_of_140_characters_including_middle_and_spaces():
    first, last = "ก" * 129, "Smith"
    proposal = edit._propose(_User(), _body(firstName=first, lastName=last), actor=_ACTOR)
    readback = _User()
    _apply_native_effect(readback, first_name=first, full_name=first + " Anne Smith")
    edit._require_readback(proposal, readback)


def test_rejects_derived_full_name_of_141_characters_including_middle_and_spaces():
    with pytest.raises(edit._InvalidProfileEdit):
        edit._propose(_User(), _body(firstName="ก" * 130, lastName="Smith"), actor=_ACTOR)


@pytest.mark.parametrize("stored_surname", [None, ""])
def test_absent_surname_no_op_needs_no_save(stored_surname):
    doc = _User(last_name=stored_surname, full_name="Jane Anne")
    proposal = edit._propose(doc, _body(lastName=""), actor=_ACTOR)
    assert not proposal.changes
    with pytest.raises(edit._UnexpectedProfileReadback):
        edit._require_readback(proposal, doc)


def test_unchanged_absent_surname_is_not_written_when_first_name_changes():
    doc = _User(last_name=None, full_name="Jane Anne")
    proposal = edit._propose(doc, _body(firstName="Jo", lastName=""), actor=_ACTOR)
    assert dict(proposal.changes) == {"first_name": "Jo"}
    _apply_native_effect(doc, first_name="Jo", full_name="Jo Anne")
    edit._require_readback(proposal, doc)


@pytest.mark.parametrize("body", [
    None, {"userId": _USER}, _body(enabled=1),
    _body(userId=_USER.upper()), _body(userId=" " + _USER), _body(userId="a" * 141),
    _body(version=1), _body(version=""), _body(version="v" * 65),
    _body(firstName=""), _body(firstName=None), _body(firstName=" Jane"),
    _body(firstName="Jane\u200b"), _body(firstName="a" * 141),
    _body(lastName=None), _body(lastName=" "), _body(lastName="x\n"),
])
def test_rejects_invalid_payload_without_sensitive_details(body):
    with pytest.raises(edit._InvalidProfileEdit) as error:
        edit._propose(_User(), body, actor=_ACTOR)
    assert not error.value.args


@pytest.mark.parametrize("fields", [
    {"name": "someone@example.test"}, {"email": "alias@example.test"},
    {"doctype": "Contact"}, {"modified": None},
])
def test_rejects_wrong_locked_identity_or_malformed_locked_version(fields):
    with pytest.raises(edit._InvalidProfileEdit):
        edit._propose(_User(**fields), _body(), actor=_ACTOR)


def test_conflict_distinct_from_invalid_even_for_otherwise_unchanged_names():
    with pytest.raises(edit._StaleProfileEdit) as error:
        edit._propose(_User(modified=_AFTER), _body(), actor=_ACTOR)
    assert not error.value.args


@pytest.mark.parametrize("field, value", [
    ("name", "other@example.test"), ("email", "alias@example.test"),
    ("owner", _ACTOR), ("enabled", 0), ("user_type", "Website User"), ("creation", _AFTER),
    ("middle_name", "Beth"), ("last_name", "Jones"), ("first_name", "Jane"),
    ("full_name", "Jo Smith"), ("modified", ""),
    ("modified_by", _USER), ("new_field", "unexpected"), ("roles", []), ("defaults", []),
])
def test_rejects_unexpected_readback(field, value):
    doc = _User()
    proposal = edit._propose(doc, _body(firstName="Jo"), actor=_ACTOR)
    _apply_native_effect(doc, first_name="Jo", full_name="Jo Anne Smith")
    doc.data[field] = value
    with pytest.raises(edit._UnexpectedProfileReadback):
        edit._require_readback(proposal, doc)


def test_rejects_unchanged_version_with_correct_names_and_consistent_audit():
    proposal = edit._propose(_User(), _body(firstName="Jo"), actor=_ACTOR)
    readback = _User()
    _apply_native_effect(readback, modified=_BEFORE, first_name="Jo", full_name="Jo Anne Smith")
    with pytest.raises(edit._UnexpectedProfileReadback):
        edit._require_readback(proposal, readback)


@pytest.mark.parametrize("table, field, value", [
    ("roles", "role", "Other Role"), ("roles", "idx", 2), ("roles", "owner", _ACTOR),
    ("roles", "parent", "other@example.test"), ("defaults", "defvalue", "Other Clinic"),
    ("defaults", "modified", _BEFORE), ("roles", "modified_by", _USER),
])
def test_rejects_child_changes_in_place_except_verified_native_audit(table, field, value):
    doc = _User()
    proposal = edit._propose(doc, _body(firstName="Jo"), actor=_ACTOR)
    _apply_native_effect(doc, first_name="Jo", full_name="Jo Anne Smith")
    doc.data[table][0][field] = value
    with pytest.raises(edit._UnexpectedProfileReadback):
        edit._require_readback(proposal, doc)
