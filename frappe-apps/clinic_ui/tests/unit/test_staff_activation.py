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
            "gender": None, "phone": None, "mobile_no": None,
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


# --- Task 1 activation transition: native logout, freshness and readback ---

from collections import deque  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402

from clinic_ui.core import policy as clinic_policy  # noqa: E402
from clinic_ui.endpoints import owner_staff  # noqa: E402
from clinic_ui.endpoints import production_read  # noqa: E402
from clinic_ui.runtime import staff_access  # noqa: E402
from clinic_ui.runtime.staff_access import staff_allowed  # noqa: E402

_TARGET = _USER
_TARGET_VERSION = str(_BEFORE)
_ON_LOGOUT = (
    "frappe.core.doctype.session_default_settings.session_default_settings."
    "clear_session_defaults"
)
_GRANT = dict(role="Clinic Staff", permlevel=0, if_owner=0, read=1, create=0,
              write=1, mask=0, select=0)


class _CallbackQueue:
    """Pinned Frappe CallbackManager shape used by commit/rollback proof."""

    def __init__(self):
        self._functions = deque()

    def add(self, function):
        self._functions.append(function)

    def run(self):
        while self._functions:
            self._functions.popleft()()

    def reset(self):
        self._functions.clear()


class _FakeDb:
    """Fake Frappe Database: commits, rollbacks and callback queues only."""

    def __init__(self, store):
        self.store = store
        self._conn = object()
        self._cursor = object()
        self._disable_transaction_control = False
        self.auto_commit_on_many_writes = False
        self.transaction_writes = 0
        self.before_commit = _CallbackQueue()
        self.after_commit = _CallbackQueue()
        self.before_rollback = _CallbackQueue()
        self.after_rollback = _CallbackQueue()
        self.value_cache = {}

    def commit(self, *, chain=False):
        self.before_rollback.reset()
        self.after_rollback.reset()
        self.before_commit.run()
        self.store.commits += 1
        self.store.commit_stores()
        self.transaction_writes = 0
        self.after_commit.run()

    def rollback(self, *, save_point=None, chain=False):
        if save_point:
            raise AssertionError("activation must not roll back to a savepoint")
        self.store.rollbacks += 1
        self.before_commit.reset()
        self.after_commit.reset()
        self.before_rollback.run()
        self.store.restore_committed()
        self.transaction_writes = 0
        self.after_rollback.run()

    def savepoint(self, name):
        raise AssertionError("activation must not create savepoints")

    def release_savepoint(self, name):
        raise AssertionError("activation must not release savepoints")

    def exists(self, doctype, filters, *, cache=False):
        if doctype == "DefaultValue" and isinstance(filters, dict):
            return any(
                row.get("parent") == filters.get("parent")
                and row.get("defkey") == filters.get("defkey")
                for row in self.store.actor_defaults
            )
        return False

    def get_values(
        self, doctype, filters=None, fieldname="name", *, as_dict=False,
        order_by=None, cache=False, for_update=False, limit=None, pluck=False, **kw,
    ):
        self.store.value_calls.append({
            "doctype": doctype, "filters": filters, "fields": fieldname,
            "as_dict": as_dict, "order_by": order_by, "cache": cache,
            "for_update": for_update, "limit": limit,
        })
        return self.store.query_values(
            doctype, filters, fieldname, as_dict=as_dict, limit=limit,
        )

    def get_value(self, doctype, filters=None, fieldname="name", *, as_dict=False,
                  cache=False, for_update=False, **kw):
        rows = self.get_values(
            doctype, filters, fieldname, as_dict=as_dict, cache=cache,
            for_update=for_update, limit=2,
        )
        if not rows:
            return None
        return rows[0]

    def get_all(self, doctype, filters=None, pluck=None, **kw):
        fields = pluck or "name"
        rows = self.get_values(doctype, filters, [fields], cache=False)
        if pluck:
            return [row[0] for row in rows]
        return rows


class _DbProxy:
    """Stable module proxy, with request-local database lookup."""

    def __init__(self, local):
        object.__setattr__(self, "_local", local)

    def __getattr__(self, name):
        return getattr(self._local.db, name)

    def __setattr__(self, name, value):
        setattr(self._local.db, name, value)


class _FakeMeta:
    def __init__(self, fields, table_fields, write_levels):
        self.name = "User"
        self._fields = fields
        self._table_fields = table_fields
        self._write_levels = tuple(write_levels)

    def get_field(self, name):
        return self._fields.get(name)

    def get_table_fields(self):
        return tuple(self._table_fields)

    def get_high_permlevel_fields(self):
        return tuple(row for row in self._table_fields if (row.permlevel or 0) > 0)

    def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
        if permission_type == "write":
            return list(self._write_levels)
        return [0]


def _user_meta(write_levels=(0, 1)):
    fields = {
        name: SimpleNamespace(
            fieldname=name, fieldtype="Check", options=None, read_only=int(name == "enabled"),
            mask=0, permlevel=0,
        )
        for name in ("enabled", *_PREFERENCES)
    }
    table_fields = (
        SimpleNamespace(fieldname="roles", fieldtype="Table", options="Has Role",
                        permlevel=1, mask_readonly=None),
        SimpleNamespace(fieldname="defaults", fieldtype="Table", options="DefaultValue",
                        permlevel=0, mask_readonly=None),
        SimpleNamespace(fieldname="role_profiles", fieldtype="Table", options="User Role Profile",
                        permlevel=0, mask_readonly=None),
    )
    return _FakeMeta(fields, table_fields, write_levels)


class _FakeUserDoc:
    """Pinned-shaped User document reading and writing a test store copy."""

    def __init__(self, data, meta):
        object.__setattr__(self, "_data", deepcopy(data))
        object.__setattr__(self, "_meta", meta)
        object.__setattr__(self, "_flags", {})

    @property
    def meta(self):
        return object.__getattribute__(self, "_meta")

    @property
    def flags(self):
        return object.__getattribute__(self, "_flags")

    def __getattr__(self, name):
        data = object.__getattribute__(self, "_data")
        if name in data:
            return data[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        object.__getattribute__(self, "_data")[name] = value

    def get(self, key, default=None):
        return object.__getattribute__(self, "_data").get(key, default)

    def as_dict(self, *, no_private_properties, ignore_computed_child_tables):
        assert no_private_properties and ignore_computed_child_tables
        data = object.__getattribute__(self, "_data")
        return {
            **deepcopy(data),
            **{
                name: _check_projection(data.get(name))
                for name in ("enabled", *_PREFERENCES)
            },
        }

    def get_permlevel_access(self, permission_type="write"):
        meta = object.__getattribute__(self, "_meta")
        return list(meta._write_levels)


class _Store:
    def __init__(self):
        self.fault = None
        self.deployment_ready = True
        self.events = []
        self.value_calls = []
        self.actor_roles = ["Clinic Staff"]
        self.current_acl = [_GRANT]
        self.role_disabled = 0
        self.actor_sessions = [{
            "user": _ACTOR, "sid": "sid-1", "status": "Active",
            "sessiondata": '{"csrf_token":"csrf"}',
        }]
        self.companies = ["Clinic"]
        self.automation = []
        self.contact_email_rows = [{
            "name": "ce1", "email_id": _TARGET, "parenttype": "Contact", "parent": "CONTACT-1",
            "parentfield": "email_ids",
        }]
        self.contacts = {
            "CONTACT-1": {
                "doctype": "Contact", "name": "CONTACT-1", "email_id": _TARGET,
                "user": _TARGET, "first_name": "Jane", "last_name": "Smith",
                "gender": None, "phone_nos": [], "links": [],
            },
        }
        self.employees = []
        self.controller = None
        self.effective_controller = None
        self.validate_calls = 0
        self.save_attempts = 0
        self.db_update_attempts = 0
        self.commits = 0
        self.rollbacks = 0
        self.contact_jobs = 0
        self.target_sessions = 1
        self.removed_target_sids = set()
        self.logout_callbacks = []
        self.queue_logout_callbacks = False
        self.notifications = {_TARGET: 1}
        self.actor_defaults = []
        self.default_insert_during_logout = False
        self.session_default_doctypes = ["Company"]
        self.on_logout_hooks = [_ON_LOGOUT]
        self.write_levels = (0, 1)
        self.target_eligible = True
        self.fields_allowed = True
        self.status_fields_allowed = True
        self.status_read_permission = True
        self.company = "Clinic"
        self.after_logout = None
        self.meta = _user_meta(self.write_levels)
        self.current_meta = _user_meta(self.write_levels)
        initial = _User().data
        initial["modified"] = _BEFORE
        for table in ("roles", "defaults"):
            for row in initial[table]:
                row["modified"] = _BEFORE
        actor = deepcopy(initial)
        actor.update(
            name=_ACTOR, email=_ACTOR, first_name="Editor", last_name="User",
            full_name="Editor User", modified_by=_ACTOR,
        )
        for table in ("roles", "defaults"):
            for row in actor[table]:
                row["parent"] = _ACTOR
        self.users = {_TARGET: deepcopy(initial), _ACTOR: actor}
        self.committed_users = deepcopy(self.users)
        self.committed_notifications = dict(self.notifications)
        self.committed_actor_defaults = list(self.actor_defaults)
        self.db = None
        self.frappe = None

    def commit_stores(self):
        self.committed_users = deepcopy(self.users)
        self.committed_notifications = dict(self.notifications)
        self.committed_actor_defaults = list(self.actor_defaults)

    def restore_committed(self):
        self.users = deepcopy(self.committed_users)
        self.notifications = dict(self.committed_notifications)
        self.actor_defaults = list(self.committed_actor_defaults)

    def concurrent_edit(self, **updates):
        user = self.users[_TARGET]
        user.update(updates)
        user["modified"] = _AFTER
        for table in ("roles", "defaults"):
            for row in user[table]:
                row["modified"] = _AFTER
        self.committed_users = deepcopy(self.users)

    def query_values(self, doctype, filters, fieldname, *, as_dict=False, limit=None):
        filters = filters or {}
        fields = [fieldname] if isinstance(fieldname, str) else list(fieldname)
        rows = []
        if doctype == "DefaultValue":
            rows = [
                {"name": row.get("name", f"dv-{i}"), "parent": row.get("parent"),
                 "defkey": row.get("defkey"), "defvalue": row.get("defvalue")}
                for i, row in enumerate(self.actor_defaults)
            ]
        elif doctype == "Contact Email":
            rows = deepcopy(self.contact_email_rows)
        elif doctype == "Contact":
            rows = list(self.contacts.values())
        elif doctype == "Employee":
            rows = deepcopy(self.employees)
        elif doctype == "Notification Settings":
            rows = [{"name": name, "enabled": value}
                    for name, value in self.notifications.items() if value is not None]
        elif doctype == "Has Role":
            parent = filters.get("parent") if isinstance(filters, dict) else None
            if parent == _ACTOR:
                rows = [{"name": f"hr-{i}", "parent": _ACTOR,
                         "parenttype": "User", "role": role}
                        for i, role in enumerate(self.actor_roles)]
            elif parent == _TARGET:
                rows = [dict(row) for row in self.users[_TARGET]["roles"]]
        elif doctype == "Sessions":
            rows = deepcopy(self.actor_sessions) + [
                {"sid": f"target-{index}", "user": _TARGET}
                for index in range(self.target_sessions)
                if f"target-{index}" not in self.removed_target_sids
            ]
        elif doctype == "Company":
            rows = [{"name": name, "is_group": 0} for name in self.companies]
        elif doctype == "Role":
            rows = [{"name": "Clinic Staff", "disabled": self.role_disabled}]
        elif doctype == "DocPerm":
            rows = [
                {**row, "parent": parent, "parenttype": "DocType", "parentfield": "permissions"}
                for row in self.current_acl for parent in ("User", "Company")
            ]
        elif doctype == "Server Script":
            rows = self.automation
        if isinstance(filters, dict):
            filtered = []
            for row in rows:
                if all(
                    row.get(key) in value[1] if isinstance(value, list) and value[0] == "in"
                    else row.get(key) == value
                    for key, value in filters.items()
                ):
                    filtered.append(row)
            rows = filtered
        if limit is not None:
            rows = rows[:limit]
        if as_dict:
            if fields == ["*"]:
                return deepcopy(rows)
            return [{field: row.get(field) for field in fields} for row in rows]
        return [tuple(row.get(field) for field in fields) for row in rows]

    def logout(self):
        # Native check_enable_disable -> login_manager.logout(user=target) ->
        # sessions.delete_session commits early. on_logout would clear the
        # acting user's personal defaults; the guard must refuse beforehand.
        if self.default_insert_during_logout:
            # Model a competing insert on the exact native next-key range.
            protected = any(
                call["doctype"] == "DefaultValue" and call["for_update"]
                and call["filters"] == {"parent": _ACTOR, "defkey": "company"}
                for call in self.value_calls
            )
            self.events.append("default insert blocked" if protected else "default inserted")
            if not protected:
                self.actor_defaults.append({"parent": _ACTOR, "defkey": "company"})
        if self.fault == "foreign logout commit":
            self.frappe.sessions.delete_session(sid="sid-1", user=_ACTOR)
        for index in range(self.target_sessions):
            if self.actor_defaults:
                self.actor_defaults = []
            self.events.append("logout commit")
            self.frappe.sessions.delete_session(sid=f"target-{index}")
            if self.fault == "notification commit with pending target deletion":
                return
        self.target_sessions = 0
        if self.after_logout is not None:
            self.after_logout(self)

    def toggle_notifications(self, enabled):
        if self.notifications.get(_TARGET, 1) == enabled:
            return
        if self.fault == "notification unchanged":
            return
        if self.fault == "notification failure":
            raise RuntimeError("Notification Settings save failed")
        self.notifications[_TARGET] = enabled
        self.db.transaction_writes += 1


class _Gateway:
    """Gateway adapter surface used by owner_staff activation operations."""

    def __init__(self, frappe_module, store):
        self.frappe = frappe_module
        self.state = store
        self.site = "clinic.test"

    def deny(self):
        raise self.frappe.PermissionError("Not permitted")

    def csrf_token_valid(self, token):
        return token == "csrf"

    def refresh_site_config(self):
        pass

    def respond_write(self, status, payload):
        if status != 200:
            self.frappe.local.response["http_status_code"] = status
        if status == 409 and isinstance(payload, dict) and payload.get("code"):
            self.frappe.local.flags.clinic_ui_write_error_code = payload["code"]
        return payload

    def strip_message_channels(self):
        pass

    def _staff_activation_target(self, user, actor, role_map, *, doc=None, enabled=None):
        return self.state.target_eligible and doc is not None and doc.name == user

    def _staff_user_meta_snapshot(self):
        return self.state.current_meta

    def staff_activation_deployment_ready(self, connection):
        return self.state.deployment_ready and self.frappe.db._conn is connection

    def fresh_user_roles(self, user):
        if user == _ACTOR:
            return tuple(self.state.actor_roles)
        if user == _TARGET:
            return tuple(row["role"] for row in self.state.users[_TARGET]["roles"])
        return None


@pytest.fixture
def activation_write(monkeypatch):
    from clinic_ui.endpoints import staff_activation

    store = _Store()
    frappe = types.ModuleType("frappe")
    session = SimpleNamespace(user=_ACTOR, sid="sid-1")
    frappe.session = session
    frappe.local = SimpleNamespace(
        session=session,
        response={},
        flags=SimpleNamespace(clinic_ui_write_error_code=None),
        request=SimpleNamespace(method=None, path=None),
        message_log=[],
        error_log=[],
        debug_log=[],
        role_permissions={},
    )
    frappe.PermissionError = PermissionError

    class TimestampMismatchError(Exception):
        pass

    frappe.TimestampMismatchError = TimestampMismatchError
    frappe.local.db = store.db = _FakeDb(store)
    frappe.db = store.db
    store.frappe = frappe

    class NativeUser(_FakeUserDoc):
        def __init__(self, doctype, name=None, for_update=False):
            assert doctype == "User" and isinstance(name, str)
            store.controller = type(self)
            current = store.users[name]
            super().__init__(current, store.meta)
            object.__setattr__(self, "_original_modified", current["modified"])

        def set_user_and_timestamp(self):
            object.__setattr__(self, "_original_modified", self.modified)
            self.modified = _AFTER
            self.modified_by = frappe.session.user
            for table in ("roles", "defaults", "role_profiles"):
                for row in self.get(table) or []:
                    row["modified"] = _AFTER
                    row["modified_by"] = frappe.session.user

        def check_if_latest(self):
            if store.users[self.name]["modified"] != self._original_modified:
                raise TimestampMismatchError("stale")

        def validate(self):
            # Native User.validate -> check_enable_disable order: logout (with
            # early commit), toggle target Notification Settings, clear prefs.
            store.validate_calls += 1
            self.check_enable_disable()
            if store.fault == "database unavailable":
                del frappe.local.db
                del frappe.db
                raise RuntimeError("database unavailable")

        def check_enable_disable(self):
            enabled = int(self.enabled)
            if not enabled:
                store.logout()
            store.toggle_notifications(enabled)
            if store.fault == "notification commit with pending target deletion":
                frappe.sessions.delete_session(sid="target-1")
            if store.fault == "validation commit":
                frappe.db.commit(chain=True)
            if not enabled:
                self.thread_notify = 0
                self.send_me_a_copy = 0
                self.allowed_in_mentions = 0

        def db_update(self):
            store.db_update_attempts += 1
            if store.fault == "db update failure":
                raise RuntimeError("native user write failed")
            store.users[self.name] = deepcopy(object.__getattribute__(self, "_data"))
            if store.fault == "readback delta":
                store.users[self.name]["locale"] = "en"
            frappe.db.transaction_writes += 1

        def on_update(self):
            store.events.append("on_update")

            def contact_job():
                if store.fault == "after commit failure":
                    raise RuntimeError("deferred callback failed")
                store.contact_jobs += 1

            frappe.db.after_commit.add(contact_job)
            if store.fault == "unexpected commit":
                frappe.db.commit()
            elif store.fault == "unexpected commit then later write":
                try:
                    frappe.db.commit()
                except RuntimeError:
                    pass
                frappe.db.transaction_writes += 1

        def save(self):
            store.save_attempts += 1
            self.set_user_and_timestamp()
            self.check_if_latest()
            self.validate()
            self.db_update()
            self.on_update()

    def fake_get_doc(doctype, name=None, **kwargs):
        if doctype == "User":
            return _FakeUserDoc(store.users[name], store.meta)
        if doctype == "Contact":
            data = deepcopy(store.contacts[name])
            data["phone_nos"] = [SimpleNamespace(**row) for row in data.get("phone_nos", [])]
            data["links"] = [SimpleNamespace(**row) for row in data.get("links", [])]
            return SimpleNamespace(**data)
        if doctype == "Company":
            return SimpleNamespace(doctype="Company", name=name, is_group=0)
        return SimpleNamespace(
            name=doctype,
            session_defaults=[
                SimpleNamespace(ref_doctype=doctype_name)
                for doctype_name in store.session_default_doctypes
            ],
        )

    frappe.get_doc = fake_get_doc
    frappe.get_single = lambda doctype: SimpleNamespace(
        session_defaults=[
            SimpleNamespace(ref_doctype=name)
            for name in store.session_default_doctypes
        ],
    )
    frappe.get_hooks = lambda hook, default=None: (
        list(store.on_logout_hooks) if hook == "on_logout" else default
    )
    frappe.scrub = lambda value: value.lower().replace(" ", "_")
    frappe.has_permission = lambda *args, **kwargs: store.status_read_permission
    frappe.get_roles = lambda user: ["Clinic Staff", "All", "Guest", "Desk User"]
    frappe.get_meta = lambda doctype: SimpleNamespace(permissions=[_GRANT])
    frappe.permissions = SimpleNamespace(get_user_permissions=lambda _: {})

    user_module = types.ModuleType("frappe.core.doctype.user.user")
    user_module.User = NativeUser
    model_document = types.ModuleType("frappe.model.document")
    model_document.get_controller = lambda _: store.effective_controller or NativeUser
    sessions = types.ModuleType("frappe.sessions")

    def delete_session(sid, user=None):
        if user is None:
            user = _TARGET if sid.startswith("target-") else _ACTOR
        if store.queue_logout_callbacks:
            # Native logout_feed inserts Activity Log before deleting Sessions.
            frappe.db.transaction_writes += 1
            for event in ("cache", "realtime"):
                frappe.db.after_commit.add(
                    lambda event=event: store.logout_callbacks.append((sid, event)),
                )
        if sid == "sid-1":
            store.actor_sessions.clear()
        else:
            store.removed_target_sids.add(sid)
            if store.fault == "target session reassigned":
                store.actor_sessions.append({"sid": sid, "user": _ACTOR})
            elif store.fault == "two target sessions removed together":
                store.removed_target_sids.add("target-1")
        frappe.db.transaction_writes += 1
        frappe.db.commit(chain=True)

    sessions.delete_session = delete_session
    frappe.sessions = sessions
    fake_core = types.ModuleType("frappe.core")
    fake_core.__path__ = []
    fake_doctype = types.ModuleType("frappe.core.doctype")
    fake_doctype.__path__ = []
    fake_user_pkg = types.ModuleType("frappe.core.doctype.user")
    fake_user_pkg.__path__ = []
    fake_core.doctype = fake_doctype
    fake_doctype.user = fake_user_pkg
    fake_user_pkg.user = user_module
    frappe.core = fake_core
    for name, module in (
        ("frappe", frappe),
        ("frappe.core", fake_core),
        ("frappe.core.doctype", fake_doctype),
        ("frappe.core.doctype.user", fake_user_pkg),
        ("frappe.core.doctype.user.user", user_module),
        ("frappe.model.document", model_document),
        ("frappe.sessions", sessions),
    ):
        monkeypatch.setitem(sys.modules, name, module)

    view = SimpleNamespace(user=_ACTOR, sid="sid-1")
    settings = SimpleNamespace(as_role_map=lambda: {"ADM": ["Clinic Staff"]})
    selection = {"value": (settings, view, "ADM")}

    monkeypatch.setattr(
        production_read, "authorize_if_selected",
        lambda *args, **kwargs: selection["value"],
    )
    monkeypatch.setattr(
        staff_access, "role_actor_company",
        lambda *args, **kwargs: store.company,
    )
    monkeypatch.setattr(
        staff_access, "_activation_fields_read_allowed",
        lambda *args, **kwargs: store.fields_allowed,
        raising=False,
    )
    monkeypatch.setattr(
        staff_access, "activation_status_fields_read_allowed",
        lambda *args, **kwargs: store.status_fields_allowed,
        raising=False,
    )
    from clinic_ui import runtime as runtime_package
    from clinic_ui.runtime import owner_assignment_automation

    monkeypatch.setattr(owner_assignment_automation, "_linked_caches_safe", lambda _: True)
    sys.modules.pop("clinic_ui.runtime.staff_activation", None)
    if hasattr(runtime_package, "staff_activation"):
        delattr(runtime_package, "staff_activation")

    gateway = _Gateway(frappe, store)
    context = SimpleNamespace(
        gateway=gateway, frappe=frappe, store=store, staff_activation=staff_activation,
        selection=selection, settings=settings, view=view,
    )
    try:
        yield context
    finally:
        from clinic_ui import runtime as runtime_package

    sys.modules.pop("clinic_ui.runtime.staff_activation", None)
    if hasattr(runtime_package, "staff_activation"):
        delattr(runtime_package, "staff_activation")


def _activation_body(**fields):
    return {
        "userId": _TARGET, "version": _TARGET_VERSION, "enabled": False, **fields,
    }


def _invoke_update(context, body=None, csrf="csrf"):
    context.frappe.local.response.clear()
    context.frappe.local.flags.clinic_ui_write_error_code = None
    return owner_staff.update_activation(
        context.gateway, _activation_body() if body is None else body, csrf,
    )


def _without_audit(rows):
    return [
        {key: value for key, value in row.items() if key not in ("modified", "modified_by")}
        for row in rows
    ]


@pytest.mark.parametrize(("fault", "outcome"), [
    ("unchanged", "saved"),
    ("stale", "uncertain"),
    ("revoked", "uncertain"),
    ("lost company", "uncertain"),
    ("failed save after logout", "uncertain"),
])
def test_activation_after_logout(activation_write, fault, outcome):
    context = activation_write
    store = context.store
    frappe = context.frappe
    initial_roles = deepcopy(store.users[_TARGET]["roles"])
    initial_defaults = deepcopy(store.users[_TARGET]["defaults"])
    store.fault = fault if fault in {"db update failure"} else None
    if fault == "failed save after logout":
        store.fault = "db update failure"
    elif fault == "stale":
        store.after_logout = lambda _: store.concurrent_edit(first_name="Concurrent")
    elif fault == "revoked":
        store.after_logout = lambda _: setattr(store, "target_eligible", False)
    elif fault == "lost company":
        store.after_logout = lambda _: setattr(store, "company", None)

    result = _invoke_update(context)

    # Exactly one save attempt and one native validate call: no retries.
    assert store.save_attempts == 1
    assert store.validate_calls == 1
    # Logout early commit happened once when the target still had sessions.
    assert store.events.count("logout commit") == 1
    assert store.target_sessions == 0
    # No generic role/reset privilege is introduced or used.
    for action in ("roles", "reset", "activation"):
        assert staff_allowed(object(), action, target=_TARGET, fields=("enabled",)) is False
    assert _without_audit(store.users[_TARGET]["roles"]) == _without_audit(initial_roles)
    assert _without_audit(store.users[_TARGET]["defaults"]) == _without_audit(initial_defaults)
    # Guard context never remains on the request after the attempt.
    assert not hasattr(frappe.local, "_clinic_staff_activation")

    if outcome == "saved":
        assert any(
            call["doctype"] == "Sessions"
            and call["filters"] == {"user": _ACTOR, "sid": "sid-1", "status": "Active"}
            and call["fields"] == ["user", "status", "sessiondata"] and call["order_by"] == "sid asc"
            and call["cache"] is False and call["for_update"] is True
            for call in store.value_calls
        )
        assert all(
            call["order_by"] == "name asc" and call["cache"] is False and call["for_update"] is True
            for call in store.value_calls if call["doctype"] == "Has Role"
        )
        assert result == {
            "userId": _TARGET, "version": str(_AFTER), "enabled": False,
        }
        assert store.db_update_attempts == 1
        assert store.users[_TARGET]["enabled"] == 0
        assert store.users[_TARGET]["modified"] == _AFTER
        assert store.commits == 2  # logout early commit + definite final commit
        assert store.rollbacks == 0
        assert store.contact_jobs == 1
        assert "http_status_code" not in frappe.local.response
        # Re-enabling preferences were cleared by the native hook, not restored.
        assert store.users[_TARGET]["thread_notify"] == 0
        assert store.notifications[_TARGET] == 0
    else:
        assert result == {"code": "WRITE_UNCERTAIN"}
        assert frappe.local.response["http_status_code"] == 409
        assert store.users[_TARGET]["enabled"] == 1
        assert store.users[_TARGET]["modified"] == (_AFTER if fault == "stale" else _BEFORE)
        assert store.contact_jobs == 0
        assert store.rollbacks == 1
        if fault == "stale":
            assert store.users[_TARGET]["first_name"] == "Concurrent"
            assert store.users[_TARGET]["modified"] == _AFTER
            assert store.db_update_attempts == 0
        elif fault == "revoked":
            assert store.db_update_attempts == 0
            assert store.users[_TARGET]["first_name"] == "Jane"
        elif fault == "lost company":
            assert store.db_update_attempts == 0
        else:
            assert store.db_update_attempts == 1


def test_activation_after_logout_rejects_unexpected_commit(activation_write):
    context = activation_write
    store = context.store
    frappe = context.frappe
    store.fault = "unexpected commit"

    with pytest.raises(context.staff_activation.ActivationWriteUncertain):
        _invoke_update(context)

    assert store.save_attempts == 1
    assert store.validate_calls == 1
    assert store.commits == 1
    assert store.rollbacks == 0
    assert store.contact_jobs == 0
    assert not hasattr(frappe.local, "_clinic_staff_activation")
    # Model framework rollback after the RPC raises.
    frappe.db.rollback()
    assert store.users[_TARGET]["enabled"] == 1
    assert owner_staff.activation_status(context.gateway, _TARGET) == {
        "userId": _TARGET, "version": str(_BEFORE), "enabled": True,
    }
    assert store.save_attempts == 1
    assert store.commits == 1


def test_activation_after_logout_rejects_unexpected_commit_followed_by_write(activation_write):
    context = activation_write
    store = context.store
    frappe = context.frappe
    store.fault = "unexpected commit then later write"

    with pytest.raises(context.staff_activation.ActivationWriteUncertain):
        _invoke_update(context)

    assert store.save_attempts == 1
    assert store.validate_calls == 1
    assert store.commits == 1
    assert store.rollbacks == 0
    assert store.contact_jobs == 0
    assert store.committed_users[_TARGET]["enabled"] == 1
    assert not hasattr(frappe.local, "_clinic_staff_activation")


@pytest.mark.parametrize("change", [
    "actor disabled", "actor roles revoked", "actor session ended", "company missing",
    "connection changed", "role disabled", "write grant revoked", "rotated csrf",
])
def test_activation_after_logout_requires_fresh_native_state(activation_write, change):
    context = activation_write
    store = context.store
    frappe = context.frappe

    def mutate(_store):
        if change == "actor disabled":
            store.users[_ACTOR]["enabled"] = 0
        elif change == "actor roles revoked":
            store.actor_roles = []
        elif change == "actor session ended":
            store.actor_sessions = []
        elif change == "company missing":
            store.companies = []
        elif change == "role disabled":
            store.role_disabled = 1
        elif change == "write grant revoked":
            store.current_acl = [{**_GRANT, "write": 0}]
        elif change == "rotated csrf":
            store.actor_sessions[0]["sessiondata"] = '{"csrf_token":"rotated"}'
        else:
            frappe.db._conn = object()

    store.after_logout = mutate
    if change == "connection changed":
        with pytest.raises(context.staff_activation.ActivationWriteUncertain):
            _invoke_update(context)
        assert store.rollbacks == 0
    else:
        assert _invoke_update(context) == {"code": "WRITE_UNCERTAIN"}
        assert frappe.local.response["http_status_code"] == 409
    assert store.save_attempts == 1
    assert store.validate_calls == 1
    assert store.db_update_attempts == 0
    assert store.contact_jobs == 0
    assert not hasattr(frappe.local, "_clinic_staff_activation")


@pytest.mark.parametrize("desired", [False, True])
def test_activation_blocks_commit_inside_validation(activation_write, desired):
    context = activation_write
    store = context.store
    store.users[_TARGET]["enabled"] = int(not desired)
    store.notifications[_TARGET] = int(not desired)
    store.commit_stores()
    store.fault = "validation commit"

    with pytest.raises(context.staff_activation.ActivationWriteUncertain):
        _invoke_update(context, _activation_body(enabled=desired))

    assert store.commits == int(not desired)  # Only stock target logout may commit.
    assert store.committed_notifications[_TARGET] == int(not desired)
    assert store.db_update_attempts == 0
    assert not hasattr(context.frappe.local, "_clinic_staff_activation")


def test_activation_allows_each_native_target_logout_commit(activation_write):
    store = activation_write.store
    store.target_sessions = 3
    store.queue_logout_callbacks = True

    assert _invoke_update(activation_write)["enabled"] is False
    assert store.events.count("logout commit") == 3
    assert store.commits == 4
    assert store.contact_jobs == 1
    assert store.logout_callbacks == [
        (f"target-{index}", event) for index in range(3) for event in ("cache", "realtime")
    ]


def test_activation_allows_native_logout_with_request_db_proxy(activation_write):
    context = activation_write
    context.frappe.db = _DbProxy(context.frappe.local)

    assert _invoke_update(context)["enabled"] is False
    assert context.store.commits == 2


@pytest.mark.parametrize(("initially_connected", "auth_effect", "allowed"), [
    (False, "first connection", True),
    (True, "replacement database", False),
    (False, "replacement database", False),
    (True, "replacement connection", False),
    (False, "still disconnected", False),
])
def test_activation_lazy_connection_during_authorization(
    activation_write, monkeypatch, initially_connected, auth_effect, allowed,
):
    from copy import copy

    from clinic_ui.runtime.frappe_gateway import Gateway

    context = activation_write
    frappe, store = context.frappe, context.store
    database = store.db
    connection = database._conn
    if not initially_connected:
        database._conn = None
    frappe.db = _DbProxy(frappe.local)
    auth_reads = []
    get_value = database.get_value

    def read_value(doctype, filters, fieldname="name", **kwargs):
        if (doctype, filters) != ("User", _ACTOR):
            return get_value(doctype, filters, fieldname, **kwargs)
        if fieldname == "full_name":
            auth_reads.append((frappe.local.db, database._conn))
            if len(auth_reads) == 1:
                if auth_effect == "first connection":
                    database._conn = connection
                elif auth_effect == "replacement database":
                    replacement = copy(database)
                    replacement._conn = connection
                    frappe.local.db = replacement
                elif auth_effect == "replacement connection":
                    database._conn = object()
        return store.users[_ACTOR][fieldname]

    monkeypatch.setattr(database, "get_value", read_value)
    monkeypatch.setattr(_Gateway, "current_session", Gateway.current_session, raising=False)

    def authorize(gateway, *args, **kwargs):
        view = gateway.current_session
        assert view.user == _ACTOR and view.enabled
        settings, _, workspace = context.selection["value"]
        return settings, view, workspace

    monkeypatch.setattr(production_read, "authorize_if_selected", authorize)

    if allowed:
        assert _invoke_update(context)["enabled"] is False
        assert store.save_attempts == 1 and store.commits == 2
        assert frappe.local.db is database and database._conn is connection
    else:
        with pytest.raises(PermissionError):
            _invoke_update(context)
        assert store.save_attempts == store.commits == store.rollbacks == 0
    assert auth_reads[:1] == [(database, connection if initially_connected else None)]


def test_activation_rejects_database_replacement_on_same_connection(activation_write):
    from copy import copy

    context = activation_write
    replacement = copy(context.store.db)

    def replace_database(_):
        context.frappe.local.db = context.frappe.db = replacement

    context.store.after_logout = replace_database

    with pytest.raises(context.staff_activation.ActivationWriteUncertain):
        _invoke_update(context)
    assert context.store.commits == 1
    assert context.store.db_update_attempts == context.store.rollbacks == 0
    assert not context.store.db.before_commit._functions
    assert not hasattr(context.frappe.local, "_clinic_staff_activation")


def test_activation_blocks_notification_commit_even_with_target_deletion(activation_write):
    context = activation_write
    context.store.target_sessions = 2
    context.store.fault = "notification commit with pending target deletion"

    with pytest.raises(context.staff_activation.ActivationWriteUncertain):
        _invoke_update(context)
    assert context.store.commits == 1
    assert context.store.committed_notifications[_TARGET] == 1
    assert context.store.db_update_attempts == 0


def test_activation_blocks_native_logout_commit_for_other_user(activation_write):
    context = activation_write
    context.store.fault = "foreign logout commit"

    with pytest.raises(context.staff_activation.ActivationWriteUncertain):
        _invoke_update(context)

    assert context.store.commits == context.store.db_update_attempts == 0
    assert not hasattr(context.frappe.local, "_clinic_staff_activation")


@pytest.mark.parametrize("fault", [
    "target session reassigned", "two target sessions removed together",
])
def test_activation_requires_exactly_one_deleted_target_session(activation_write, fault):
    context = activation_write
    context.store.target_sessions = 2
    context.store.fault = fault

    with pytest.raises(context.staff_activation.ActivationWriteUncertain):
        _invoke_update(context)
    assert context.store.commits == context.store.db_update_attempts == 0


@pytest.mark.parametrize("sessiondata", [
    None, "not JSON", '{}', '{"csrf_token":""}', '{"csrf_token":"csrf","csrf_token":"csrf"}',
])
def test_activation_denies_unproven_persisted_csrf(activation_write, sessiondata):
    store = activation_write.store
    store.actor_sessions[0]["sessiondata"] = sessiondata

    with pytest.raises(PermissionError):
        _invoke_update(activation_write)

    assert store.save_attempts == store.commits == 0


def test_activation_cleanup_handles_unavailable_database(activation_write):
    context = activation_write
    context.store.fault = "database unavailable"

    with pytest.raises(context.staff_activation.ActivationWriteUncertain):
        _invoke_update(context)

    assert not hasattr(context.frappe.local, "_clinic_staff_activation")
    assert not context.store.db.before_commit._functions
    assert not context.store.db.after_commit._functions


def test_isolated_controller_is_module_level_and_deserializes(activation_write):
    import importlib
    import pickle

    runtime = importlib.import_module("clinic_ui.runtime.staff_activation")
    controller = runtime.IsolatedActivationUser
    assert controller.__module__ == "clinic_ui.runtime.staff_activation"
    assert controller.__qualname__ == "IsolatedActivationUser"
    assert controller.__bases__ == (activation_write.frappe.core.doctype.user.user.User,)
    result = _invoke_update(activation_write)
    assert result["userId"] == _TARGET
    assert activation_write.store.controller is controller
    encoded = pickle.dumps({"user": controller("User", _TARGET)})
    sys.modules.pop(runtime.__name__)
    restored = pickle.loads(encoded)["user"]
    assert type(restored) is sys.modules[runtime.__name__].IsolatedActivationUser
    assert restored.name == _TARGET and restored.enabled == 0


def test_activation_guard_runs_once_on_same_connection(activation_write):
    import importlib

    context = activation_write
    runtime = importlib.import_module("clinic_ui.runtime.staff_activation")
    document = runtime.IsolatedActivationUser("User", _TARGET)
    calls = []

    class Guard:
        connection = context.frappe.db._conn
        runs = 0

        @property
        def database_current(self):
            return context.frappe.local.db is context.store.db and context.store.db._conn is self.connection

        def open_logout_window(self, doc):
            pass

        def close_logout_window(self):
            pass

        def verify_after_validation(self, doc):
            calls.append(doc)
            self.runs += 1

    context.frappe.local._clinic_staff_activation = Guard()
    document.validate()
    assert calls == [document]

    context.frappe.db._conn = object()
    with pytest.raises(Exception):
        document.validate()
    assert calls == [document]


def test_activation_writer_runs_guard_once_on_same_connection(activation_write, monkeypatch):
    context = activation_write
    guard_cls = context.staff_activation._ActivationGuard
    original = guard_cls.verify_after_validation
    seen = []

    def wrapped(self, doc):
        seen.append(self._connection)
        return original(self, doc)

    monkeypatch.setattr(guard_cls, "verify_after_validation", wrapped)
    result = _invoke_update(context)
    assert result["userId"] == _TARGET
    assert seen == [context.store.db._conn]


def test_activation_guards_empty_default_range_before_logout(activation_write):
    store = activation_write.store
    store.default_insert_during_logout = True

    assert _invoke_update(activation_write)["enabled"] is False
    assert store.events[:2] == ["default insert blocked", "logout commit"]
    assert store.committed_actor_defaults == []


def test_activation_rejects_overridden_effective_controller(activation_write):
    store = activation_write.store
    store.effective_controller = _FakeUserDoc
    with pytest.raises(PermissionError):
        _invoke_update(activation_write)
    assert store.save_attempts == store.commits == 0


def test_reenable_uses_same_guard_without_logout(activation_write):
    store = activation_write.store
    store.users[_TARGET]["enabled"] = 0
    store.users[_TARGET].update(dict.fromkeys(_PREFERENCES, 0))
    store.notifications[_TARGET] = 0

    assert _invoke_update(activation_write, _activation_body(enabled=True)) == {
        "userId": _TARGET, "version": str(_AFTER), "enabled": True,
    }
    assert store.commits == store.save_attempts == store.validate_calls == 1
    assert "logout commit" not in store.events
    assert store.notifications[_TARGET] == 1
    assert all(store.users[_TARGET][field] == 0 for field in _PREFERENCES)


@pytest.mark.parametrize("change", ["actor default", "custom hook", "missing hook"])
def test_activation_refuses_logout_default_risk_before_any_write(activation_write, change):
    context = activation_write
    store = context.store
    frappe = context.frappe
    if change == "actor default":
        store.actor_defaults = [{"parent": _ACTOR, "defkey": "company", "defvalue": "Clinic"}]
    elif change == "custom hook":
        store.on_logout_hooks = [_ON_LOGOUT, "clinic.custom.on_logout"]
    else:
        store.on_logout_hooks = []

    assert staff_access.activation_logout_defaults_safe(context.gateway, _ACTOR) is False
    with pytest.raises(PermissionError):
        _invoke_update(context)

    assert store.save_attempts == 0
    assert store.validate_calls == 0
    assert store.commits == 0
    assert store.rollbacks == 0
    assert store.events == []
    assert store.actor_defaults == (
        [{"parent": _ACTOR, "defkey": "company", "defvalue": "Clinic"}]
        if change == "actor default" else []
    )
    assert store.users[_TARGET]["enabled"] == 1
    assert store.users[_TARGET]["modified"] == _BEFORE
    assert not hasattr(frappe.local, "_clinic_staff_activation")


@pytest.mark.parametrize("fault", ["notification failure", "notification unchanged"])
def test_activation_rolls_back_after_notification_failure(activation_write, fault):
    context = activation_write
    store = context.store
    frappe = context.frappe
    store.fault = fault

    result = _invoke_update(context)

    assert result == {"code": "WRITE_UNCERTAIN"}
    assert frappe.local.response["http_status_code"] == 409
    assert store.save_attempts == 1
    assert store.validate_calls == 1
    assert store.db_update_attempts == int(fault == "notification unchanged")
    assert store.commits == 1
    assert store.rollbacks == 1
    assert store.contact_jobs == 0
    assert store.users[_TARGET]["enabled"] == 1
    assert store.users[_TARGET]["modified"] == _BEFORE
    assert store.notifications[_TARGET] == 1
    assert not hasattr(frappe.local, "_clinic_staff_activation")


def test_activation_commit_callback_failure_stays_uncertain_without_rollback(activation_write):
    context = activation_write
    store = context.store
    frappe = context.frappe
    store.fault = "after commit failure"

    with pytest.raises(context.staff_activation.ActivationWriteUncertain):
        _invoke_update(context)

    assert store.save_attempts == 1
    assert store.validate_calls == 1
    assert store.commits == 2
    assert store.rollbacks == 0
    assert store.contact_jobs == 0
    assert not hasattr(frappe.local, "_clinic_staff_activation")
    assert owner_staff.activation_status(context.gateway, _TARGET) == {
        "userId": _TARGET, "version": str(_AFTER), "enabled": False,
    }


def test_activation_write_readiness_qualifies_exact_target_state(activation_write):
    context = activation_write
    assert staff_access.activation_write_ready(
        context.gateway, context.frappe.db._conn, target=_TARGET, desired=False,
    ) is True


@pytest.mark.parametrize("fault", [
    "deployment", "connection", "automation", "duplicate contact email", "missing contact email",
    "wrong parenttype", "wrong parentfield", "missing contact", "wrong contact email", "wrong contact user",
    "first name", "last name", "gender", "missing phone", "missing mobile",
    "portal link", "unrelated link", "duplicate contact", "employee", "missing notification settings",
])
def test_activation_write_readiness_rejects_unsafe_target_state(activation_write, fault):
    context = activation_write
    store = context.store
    connection = context.frappe.db._conn
    if fault == "deployment":
        store.deployment_ready = False
    elif fault == "connection":
        connection = object()
    elif fault == "automation":
        store.automation = [{
            "name": "Contact save", "disabled": 0, "reference_doctype": "Contact",
            "script_type": "DocType Event",
        }]
    elif fault == "duplicate contact email":
        store.contact_email_rows.append({**store.contact_email_rows[0], "name": "ce2"})
    elif fault == "missing contact email":
        store.contact_email_rows = []
    elif fault == "wrong parenttype":
        store.contact_email_rows[0]["parenttype"] = "Lead"
    elif fault == "wrong parentfield":
        store.contact_email_rows[0]["parentfield"] = "custom_email"
    elif fault == "missing contact":
        store.contacts.clear()
    elif fault == "wrong contact email":
        store.contacts["CONTACT-1"]["email_id"] = "other@example.test"
    elif fault == "wrong contact user":
        store.contacts["CONTACT-1"]["user"] = "other@example.test"
    elif fault == "first name":
        store.contacts["CONTACT-1"]["first_name"] = "Janet"
    elif fault == "last name":
        store.contacts["CONTACT-1"]["last_name"] = "Jones"
    elif fault == "gender":
        store.contacts["CONTACT-1"]["gender"] = "Male"
    elif fault == "missing phone":
        store.users[_TARGET]["phone"] = "555-0100"
    elif fault == "missing mobile":
        store.users[_TARGET]["mobile_no"] = "555-0101"
    elif fault == "portal link":
        store.contacts["CONTACT-1"]["links"] = [
            {"link_doctype": "Customer", "link_name": "CUST-1"},
        ]
    elif fault == "unrelated link":
        store.contacts["CONTACT-1"]["links"] = [
            {"link_doctype": "User", "link_name": "other@example.test"},
        ]
    elif fault == "duplicate contact":
        store.contacts["CONTACT-2"] = {**store.contacts["CONTACT-1"], "name": "CONTACT-2"}
    elif fault == "employee":
        store.employees = [{"name": "EMP-1", "user_id": _TARGET}]
    else:
        store.notifications.pop(_TARGET, None)

    assert staff_access.activation_write_ready(
        context.gateway, connection, target=_TARGET, desired=False,
    ) is False


def test_activation_write_readiness_uses_native_orm_queries(activation_write):
    context = activation_write
    assert staff_access.activation_write_ready(
        context.gateway, context.frappe.db._conn, target=_TARGET, desired=False,
    ) is True
    calls = context.store.value_calls
    assert any(
        call["doctype"] == "Contact Email" and call["for_update"] is True
        and call["order_by"] == "name asc" and call["cache"] is False
        for call in calls
    )
    assert any(
        call["doctype"] == "Employee" and call["for_update"] is True
        and call["order_by"] == "name asc" and call["cache"] is False
        for call in calls
    )
    assert any(
        call["doctype"] == "Notification Settings" and call["for_update"] is True
        and call["order_by"] == "name asc" and call["cache"] is False
        for call in calls
    )


def test_activation_logout_defaults_lock_all_rows_without_cap(activation_write):
    context = activation_write
    store = context.store
    store.session_default_doctypes = [f"Default Doc {i}" for i in range(129)]

    assert staff_access.activation_logout_defaults_safe(
        context.gateway, _ACTOR, connection=context.frappe.db._conn,
    ) is True
    calls = [call for call in store.value_calls if call["doctype"] == "DefaultValue"]
    assert len(calls) == 129
    assert all(
        call["order_by"] == "name asc" and call["for_update"] is True
        and call["cache"] is False
        for call in calls
    )


def test_live_activation_is_held_without_any_write(activation_write):
    context = activation_write
    store = context.store
    frappe = context.frappe
    store.deployment_ready = False

    with pytest.raises(PermissionError):
        _invoke_update(context)

    assert store.save_attempts == 0
    assert store.validate_calls == 0
    assert store.commits == 0
    assert store.rollbacks == 0
    assert store.events == []
    assert store.users[_TARGET]["enabled"] == 1
    assert store.users[_TARGET]["modified"] == _BEFORE
    assert not hasattr(frappe.local, "_clinic_staff_activation")


@pytest.mark.parametrize("stored", [0, 1])
def test_activation_status_reports_state_independent_of_inverse_eligibility(
    activation_write, stored,
):
    context = activation_write
    store = context.store
    frappe = context.frappe
    store.users[_TARGET]["enabled"] = stored
    store.target_eligible = False
    store.fields_allowed = False
    store.deployment_ready = False

    result = owner_staff.activation_status(context.gateway, _TARGET)

    assert result == {
        "userId": _TARGET, "version": str(_BEFORE), "enabled": bool(stored),
    }
    assert store.users[_TARGET]["enabled"] == stored
    assert store.save_attempts == 0
    assert store.validate_calls == 0
    assert store.commits == 0
    assert store.rollbacks == 0
    assert store.contact_jobs == 0
    assert not hasattr(frappe.local, "_clinic_staff_activation")


@pytest.mark.parametrize("issue", [
    "status fields", "read permission", "self", "company", "session",
])
def test_activation_status_denies_unsafe_or_unfresh_requests(activation_write, issue):
    context = activation_write
    store = context.store
    frappe = context.frappe
    user_id = _TARGET
    if issue == "status fields":
        store.status_fields_allowed = False
    elif issue == "read permission":
        store.status_read_permission = False
    elif issue == "self":
        user_id = _ACTOR
    elif issue == "company":
        store.company = None
    else:
        frappe.session.user = "other@example.test"

    with pytest.raises(PermissionError):
        owner_staff.activation_status(context.gateway, user_id)

    assert store.save_attempts == 0
    assert store.validate_calls == 0
    assert store.commits == 0
    assert store.rollbacks == 0
    assert store.users[_TARGET]["enabled"] == 1
    assert store.users[_TARGET]["modified"] == _BEFORE


def test_activation_rpc_endpoints_parse_query_and_csrf(monkeypatch):
    import importlib
    import types

    class FrameworkValidationError(Exception):
        pass

    frappe = types.ModuleType("frappe")
    frappe.ValidationError = FrameworkValidationError
    frappe.local = SimpleNamespace(
        response={},
        flags=SimpleNamespace(clinic_ui_write_error_code=None),
        request=SimpleNamespace(method=None, path=None),
        form_dict=SimpleNamespace(cmd=None),
    )
    registered = {}

    def whitelist(**options):
        def decorate(function):
            registered[function.__name__] = options
            return function
        return decorate

    frappe.whitelist = whitelist
    patients = types.ModuleType("clinic_ui.api.patients")
    patients._body = lambda form: {
        key: value for key, value in form.items() if key not in {"csrf_token", "cmd"}
    }
    patients._csrf_token = lambda form: form.get("csrf_token")
    gateway_module = types.ModuleType("clinic_ui.runtime.frappe_gateway")
    gateway_token = object()
    gateway_module.Gateway = lambda: gateway_token
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    monkeypatch.setitem(sys.modules, "clinic_ui.api.patients", patients)
    monkeypatch.setitem(sys.modules, "clinic_ui.runtime.frappe_gateway", gateway_module)
    monkeypatch.delitem(sys.modules, "clinic_ui.api.owner_staff", raising=False)
    rpc = importlib.import_module("clinic_ui.api.owner_staff")
    calls = []

    def fake_options(gateway, user_id, enabled):
        calls.append(("options", gateway, user_id, enabled))
        return {"ok": "options"}

    def fake_status(gateway, user_id):
        calls.append(("status", gateway, user_id))
        return {"ok": "status"}

    def fake_update(gateway, body, csrf):
        calls.append(("update", gateway, body, csrf))
        return {"ok": "update"}

    monkeypatch.setattr(rpc.owner_staff, "activation_options", fake_options)
    monkeypatch.setattr(rpc.owner_staff, "activation_status", fake_status)
    monkeypatch.setattr(rpc.owner_staff, "update_activation", fake_update)

    def set_request(method, command):
        frappe.local.response.clear()
        frappe.local.flags.clinic_ui_write_error_code = None
        frappe.local.request.method = method
        frappe.local.request.path = f"/api/method/{command}"
        frappe.local.form_dict.cmd = command

    set_request("GET", "clinic_ui.api.owner_staff.activation_options")
    assert rpc.activation_options(user_id=_TARGET, enabled="false") == {"ok": "options"}
    assert calls[-1] == ("options", gateway_token, _TARGET, False)
    assert rpc.activation_options(user_id=_TARGET, enabled="true") == {"ok": "options"}
    assert calls[-1] == ("options", gateway_token, _TARGET, True)
    for invalid in ("False", "TRUE", "1", "", None, True):
        frappe.local.response.clear()
        with pytest.raises(FrameworkValidationError) as raised:
            rpc.activation_options(user_id=_TARGET, enabled=invalid)
        assert raised.value.http_status_code == 422
        assert frappe.local.response["http_status_code"] == 422

    set_request("GET", "clinic_ui.api.owner_staff.activation_status")
    assert rpc.activation_status(user_id=_TARGET) == {"ok": "status"}
    assert calls[-1] == ("status", gateway_token, _TARGET)
    assert registered["activation_status"] == {"methods": ["GET"]}

    set_request("POST", "clinic_ui.api.owner_staff.update_activation")
    form = {
        "userId": _TARGET, "version": "v1", "enabled": False,
        "csrf_token": "csrf", "cmd": "ignored",
    }
    assert rpc.update_activation(**form) == {"ok": "update"}
    assert calls[-1] == (
        "update", gateway_token,
        {"userId": _TARGET, "version": "v1", "enabled": False}, "csrf",
    )
    assert registered["update_activation"] == {"methods": ["POST"]}
    assert registered["activation_options"] == {"methods": ["GET"]}

    set_request("GET", "clinic_ui.api.owner_staff.activation_status")
    with pytest.raises(FrameworkValidationError) as denied:
        rpc.update_activation(**form)
    assert denied.value.http_status_code == 403

    set_request("POST", "clinic_ui.api.owner_staff.update_activation")

    def uncertain(gateway, body, csrf):
        raise rpc.owner_staff.ActivationWriteUncertain()

    monkeypatch.setattr(rpc.owner_staff, "update_activation", uncertain)
    with pytest.raises(FrameworkValidationError) as raised:
        rpc.update_activation(**form)
    assert raised.value.http_status_code == 409
    assert frappe.local.flags.clinic_ui_write_error_code == "WRITE_UNCERTAIN"
