from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest

_USER = "staff@example.test"
_ACTOR = "editor@example.test"
_BEFORE = datetime(2026, 12, 14, 10, 0)
_AFTER = datetime(2026, 12, 14, 10, 1)
_PREFERENCES = ("thread_notify", "send_me_a_copy", "allowed_in_mentions")


def _check_projection(value):
    """Pinned Check projection: 1 if cint(value) else 0."""
    try:
        return int(int(value) != 0)
    except (TypeError, ValueError, OverflowError):
        try:
            return int(int(float(value)) != 0)
        except (TypeError, ValueError, OverflowError):
            return 0


@pytest.fixture
def activation():
    from clinic_ui.endpoints import staff_activation

    return staff_activation


class _User:
    def __init__(self, *, enabled=1, preferences=(1, 0, 1)):
        self.data = {
            "doctype": "User", "name": _USER, "email": _USER,
            "first_name": "Jane", "middle_name": "Anne", "last_name": "Smith",
            "full_name": "Jane Anne Smith", "enabled": enabled, "user_type": "System User",
            "owner": "creator@example.test", "creation": _BEFORE, "docstatus": 0,
            "modified": _BEFORE, "modified_by": _USER,
            "role_profile_name": None, "role_profiles": [],
            "roles": [self.child("Has Role", "roles", "a8b7c6", 1, role="Clinic Staff"),
                      self.child("Has Role", "roles", "s5e4f3", 2, role="Clinic Billing")],
            "defaults": [self.child("DefaultValue", "defaults", "d2a3b4", 1,
                                    defkey="Company", defvalue="Clinic")],
            **dict(zip(_PREFERENCES, preferences)),
        }
        self.fields = {
            name: SimpleNamespace(
                fieldname=name, fieldtype="Check", options=None, read_only=int(name == "enabled"), mask=0,
            )
            for name in ("enabled", *_PREFERENCES)
        }
        self.meta = SimpleNamespace(name="User", get_field=self.fields.get)
        self.missing = set()

    @staticmethod
    def child(doctype, field, name, idx, **values):
        return {
            "doctype": doctype, "name": name, "parent": _USER,
            "parenttype": "User", "parentfield": field, "idx": idx,
            "owner": _USER, "creation": _BEFORE, "modified": _BEFORE, "modified_by": _USER,
            **values,
        }

    def __getattr__(self, name):
        if name in self.data and name not in self.missing:
            return self.data[name]
        raise AttributeError(name)

    def as_dict(self, *, no_private_properties, ignore_computed_child_tables):
        assert no_private_properties and ignore_computed_child_tables
        # Stock Check projection normalizes malformed and missing raw values.
        return {
            **self.data,
            **{name: _check_projection(self.data.get(name)) for name in ("enabled", *_PREFERENCES)},
        }


def _body(**fields):
    return {"userId": _USER, "version": str(_BEFORE), "enabled": False, **fields}


def _native_readback(before, *, enabled=0, reset_tables=()):
    after = _User()
    after.data = deepcopy(before.data)
    after.data.update(enabled=enabled, modified=_AFTER, modified_by=_ACTOR)
    if not enabled:
        after.data.update(thread_notify=0, send_me_a_copy=0, allowed_in_mentions=0)
    for table in ("roles", "defaults"):
        if table not in reset_tables:
            for row in after.data[table]:
                row.update(modified=_AFTER, modified_by=_ACTOR)
    return after


def test_private_disable_proposes_only_enabled_and_accepts_native_zeroing():
    from clinic_ui.endpoints import staff_activation

    doc = _User(preferences=(1, 1, 1))
    before = deepcopy(doc.data)
    body = _body()
    proposal = staff_activation._propose(doc, body, actor=_ACTOR)
    assert proposal.changes == (("enabled", 0),)
    assert type(proposal.changes[0][1]) is int
    assert doc.data == before
    assert body == _body()
    assert _USER not in repr(proposal) and _ACTOR not in repr(proposal)
    after = _native_readback(doc)
    staff_activation._require_readback(proposal, after)
    after.data["send_me_a_copy"] = 1
    with pytest.raises(staff_activation._UnexpectedActivationReadback):
        staff_activation._require_readback(proposal, after)


@pytest.mark.parametrize("preferences", [(0, 0, 0), (0, 1, 0)])
def test_reenable_preserves_preferences_without_restoring_defaults(activation, preferences):
    doc = _User(enabled=0, preferences=preferences)
    proposal = activation._propose(doc, _body(enabled=True), actor=_ACTOR)
    assert proposal.changes == (("enabled", 1),)
    after = _native_readback(doc, enabled=1)
    activation._require_readback(proposal, after)
    after.data.update(thread_notify=1, allowed_in_mentions=1)
    with pytest.raises(activation._UnexpectedActivationReadback):
        activation._require_readback(proposal, after)


@pytest.mark.parametrize("body", [
    None, [], {}, {"userId": _USER, "version": str(_BEFORE)},
    _body(roles=["System Manager"]), _body(doctype="User"), _body(reset_tables=["roles"]),
    _body(owner=_ACTOR), _body(version=_BEFORE), _body(version=""), _body(version="a" * 65),
    _body(version="stale\u202e"), _body(userId=" staff@example.test"),
    _body(userId="staff@example.test\u200b"), _body(userId="a" * 141), _body(userId=1),
    _body(enabled=0), _body(enabled=1), _body(enabled=None), _body(enabled="false"),
])
def test_activation_rejects_inexact_or_malicious_body(activation, body):
    with pytest.raises(activation._InvalidActivation):
        activation._propose(_User(), body, actor=_ACTOR)


@pytest.mark.parametrize("target,actor", [
    (_ACTOR, _ACTOR), ("Administrator", _ACTOR), ("Guest", _ACTOR),
    (_USER, ""), (_USER, "editor@example.test\u200b"),
])
def test_activation_denies_self_standard_accounts_and_invalid_actor(activation, target, actor):
    doc = _User()
    doc.data.update(name=target, email=target)
    for table in ("roles", "defaults"):
        for row in doc.data[table]:
            row["parent"] = target
    with pytest.raises(activation._InvalidActivation):
        activation._propose(doc, _body(userId=target), actor=actor)


@pytest.mark.parametrize("field,value", [
    ("name", "STAFF@example.test"), ("email", "other@example.test"), ("doctype", "Contact"),
    ("owner", ""), ("modified", None),
])
def test_activation_requires_exact_baseline_identity_and_version(activation, field, value):
    doc = _User()
    doc.data[field] = value
    with pytest.raises(activation._InvalidActivation):
        activation._propose(doc, _body(), actor=_ACTOR)


@pytest.mark.parametrize("stored, projected", [
    (True, 1), (False, 0), ("1", 1), ("0", 0), ("1.0", 1), ("bad", 0),
    (1.0, 1), (0.0, 0), (2, 1), (-1, 1), (None, 0),
])
def test_activation_checks_raw_native_state_before_check_serialization(activation, stored, projected):
    doc = _User(enabled=stored)
    assert doc.as_dict(no_private_properties=True, ignore_computed_child_tables=True)["enabled"] == projected
    with pytest.raises(activation._InvalidActivation):
        activation._propose(doc, _body(enabled=not projected), actor=_ACTOR)


@pytest.mark.parametrize("name", ("enabled", *_PREFERENCES))
@pytest.mark.parametrize("fault", ["missing raw", "missing projection", "wrong projection",
                                  "missing metadata", "wrong type", "wrong options",
                                  "wrong read only", "virtual", "masked"])
def test_both_sides_require_stock_check_evidence(activation, name, fault):
    def corrupt(doc):
        if fault == "missing raw":
            doc.missing.add(name)
        elif fault == "missing projection":
            original = doc.as_dict
            doc.as_dict = lambda **options: {k: v for k, v in original(**options).items() if k != name}
        elif fault == "wrong projection":
            original = doc.as_dict
            doc.as_dict = lambda **options: {**original(**options), name: not getattr(doc, name)}
        elif fault == "missing metadata":
            del doc.fields[name]
        elif fault == "wrong type":
            doc.fields[name].fieldtype = "Int"
        elif fault == "wrong options":
            doc.fields[name].options = "custom"
        elif fault == "wrong read only":
            doc.fields[name].read_only = 0 if name == "enabled" else 1
        elif fault == "virtual":
            doc.fields[name].is_virtual = 1
        else:
            doc.fields[name].mask_readonly = 1

    doc = _User()
    proposal = activation._propose(doc, _body(), actor=_ACTOR)
    after = _native_readback(doc)
    corrupt(doc)
    corrupt(after)
    with pytest.raises(activation._InvalidActivation):
        activation._propose(doc, _body(), actor=_ACTOR)
    with pytest.raises(activation._UnexpectedActivationReadback):
        activation._require_readback(proposal, after)


@pytest.mark.parametrize("name", _PREFERENCES)
@pytest.mark.parametrize("mask", [1, True, None, "", "0", 0.0, 2, ...])
@pytest.mark.parametrize("stage", ["baseline", "readback"])
def test_activation_requires_raw_unmasked_preference_evidence(activation, name, mask, stage):
    before = _User()
    proposal = activation._propose(before, _body(), actor=_ACTOR)
    doc = before if stage == "baseline" else _native_readback(before)
    field = doc.fields[name]
    assert not hasattr(field, "mask_readonly")
    if mask is ...:
        del field.mask
    else:
        field.mask = mask

    if stage == "baseline":
        with pytest.raises(activation._InvalidActivation):
            activation._propose(doc, _body(), actor=_ACTOR)
    else:
        with pytest.raises(activation._UnexpectedActivationReadback):
            activation._require_readback(proposal, doc)


@pytest.mark.parametrize("name", _PREFERENCES)
@pytest.mark.parametrize("stored", [True, "1", "0", 1.0, 2, None])
def test_activation_rejects_invalid_raw_preferences_for_both_transitions(activation, name, stored):
    for enabled in (0, 1):
        doc = _User(enabled=enabled)
        doc.data[name] = stored
        with pytest.raises(activation._InvalidActivation):
            activation._propose(doc, _body(enabled=not enabled), actor=_ACTOR)


@pytest.mark.parametrize("enabled", [0, 1])
def test_activation_distinguishes_stale_from_current_noop(activation, enabled):
    doc = _User(enabled=enabled)
    original = deepcopy(doc.data)
    with pytest.raises(activation._StaleActivation):
        activation._propose(doc, _body(version="old", enabled=bool(enabled)), actor=_ACTOR)
    with pytest.raises(activation._StaleActivation):
        activation._propose(doc, _body(version="old", enabled=not enabled), actor=_ACTOR)
    with pytest.raises(activation._InvalidActivation):
        activation._propose(doc, _body(enabled=bool(enabled)), actor=_ACTOR)
    assert doc.data == original


@pytest.mark.parametrize("name", ("role_profile_name", "role_profiles"))
def test_activation_requires_profile_evidence(activation, name):
    doc = _User()
    del doc.data[name]
    with pytest.raises(activation._InvalidActivation):
        activation._propose(doc, _body(), actor=_ACTOR)


@pytest.mark.parametrize("reset_tables", [frozenset({"enabled"}), frozenset({"missing"}), "roles"])
def test_activation_rejects_reset_policy_not_bound_to_projected_tables(activation, reset_tables):
    with pytest.raises(activation._InvalidActivation):
        activation._propose(_User(), _body(), actor=_ACTOR, reset_tables=reset_tables)


@pytest.mark.parametrize("fields", [
    {"enabled": 1}, {"enabled": False}, {"enabled": "0"},
    {"thread_notify": 1}, {"thread_notify": "0"}, {"send_me_a_copy": False}, {"allowed_in_mentions": None},
    {"first_name": "Jo", "full_name": "Jo Anne Smith"}, {"middle_name": None},
    {"last_name": "Jones"}, {"email": "changed@example.test"}, {"name": "changed@example.test"},
    {"owner": "changed@example.test"}, {"user_type": "Website User"},
    {"role_profile_name": "Other Role Profile"}, {"role_profiles": None},
    {"locale": "th"}, {"docstatus": False},
    {"modified": str(_BEFORE)}, {"modified": ""}, {"modified_by": "Administrator"},
])
def test_activation_readback_rejects_parent_deltas(activation, fields):
    doc = _User()
    proposal = activation._propose(doc, _body(), actor=_ACTOR)
    after = _native_readback(doc)
    after.data.update(fields)
    with pytest.raises(activation._UnexpectedActivationReadback):
        activation._require_readback(proposal, after)


@pytest.mark.parametrize("fault", [
    "role", "role id", "role order", "role removal", "parentfield", "nested value",
    "child modified", "child actor", "reset modified", "reset actor", "reset value",
])
def test_activation_requires_exact_child_values_and_audits_including_reset_rows(activation, fault):
    doc = _User()
    proposal = activation._propose(doc, _body(), actor=_ACTOR, reset_tables=frozenset({"roles"}))
    after = _native_readback(doc, reset_tables={"roles"})
    activation._require_readback(proposal, after)
    role = after.data["roles"][0]
    default = after.data["defaults"][0]
    if fault == "role":
        role["role"] = "Other Role"
    elif fault == "role id":
        role["name"] = "replacement"
    elif fault == "role order":
        after.data["roles"].reverse()
    elif fault == "role removal":
        after.data["roles"].pop()
    elif fault == "parentfield":
        default["parentfield"] = "roles"
    elif fault == "nested value":
        default["defvalue"] = "Another Company"
    elif fault == "child modified":
        default["modified"] = _BEFORE
    elif fault == "child actor":
        default["modified_by"] = _USER
    elif fault == "reset modified":
        role["modified"] = _AFTER
    elif fault == "reset actor":
        role["modified_by"] = _ACTOR
    else:
        role["idx"] = True
    with pytest.raises(activation._UnexpectedActivationReadback):
        activation._require_readback(proposal, after)


def test_activation_snapshot_is_detached_from_later_nested_document_mutation(activation):
    doc = _User()
    proposal = activation._propose(doc, _body(), actor=_ACTOR)
    after = _native_readback(doc)
    doc.data["roles"][0]["role"] = "Changed In Memory"
    activation._require_readback(proposal, after)
    after.data["roles"][0]["role"] = "Changed In Memory"
    with pytest.raises(activation._UnexpectedActivationReadback):
        activation._require_readback(proposal, after)


def test_activation_sanitizes_projection_errors(activation):
    def broken(**kwargs):
        raise TypeError("private native diagnostics")

    doc = _User()
    proposal = activation._propose(doc, _body(), actor=_ACTOR)
    doc.as_dict = broken
    with pytest.raises(activation._InvalidActivation) as baseline:
        activation._propose(doc, _body(), actor=_ACTOR)
    with pytest.raises(activation._UnexpectedActivationReadback) as readback:
        activation._require_readback(proposal, doc)
    for caught in (baseline, readback):
        assert "private native diagnostics" not in str(caught.value)
        assert caught.value.__suppress_context__
