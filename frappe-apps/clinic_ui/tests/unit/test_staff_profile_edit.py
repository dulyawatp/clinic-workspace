import json
from collections import deque
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest

from clinic_ui.core.staff_contact_membership import _Evidence, _Keys
from clinic_ui.core.staff_contact_sync import _Binding
from clinic_ui.endpoints import production_read
from clinic_ui.endpoints import staff_profile_edit as edit
from clinic_ui.runtime import staff_access, staff_contact_store, staff_creation_freshness
from clinic_ui.runtime.frappe_gateway import Gateway

from .test_staff_contact_store import _KEY, _KEY_VERSION, _SCOPE, _raw_row, _signed


_USER = "staff@example.test"
_ACTOR = "editor@example.test"
_BEFORE = datetime(2026, 12, 14, 10, 0)
_AFTER = datetime(2026, 12, 14, 10, 1)
_CONTACT_KEYS = _Keys(b"u" * 32, b"e" * 32, b"c" * 32)
_CONTACT_EVIDENCE = _Evidence(
    _Binding(_USER, str(_BEFORE), "contact-1", "contact-created"),
    _USER, _USER, "child-1", "child-created",
)
_CONTACT_ROW = _raw_row(_CONTACT_KEYS, _CONTACT_EVIDENCE)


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


class _Denied(Exception):
    pass


@pytest.fixture
def transaction(monkeypatch):
    state = SimpleNamespace(
        fault=None, pending=_User().data, persisted=_User().data, saved=0, commits=0,
        rolled_back=0, locks=[], corroborated=[], point=None, refreshed=False,
        active=False, inactive_checks=0, mappings=[],
        events=[], previews=[], rows=[], witness=_signed([]), committed_rows=[],
        committed_witness=_signed([]),
        contact={"name": "contact-1", "creation": "contact-created", "child": "child-1",
                 "child_creation": "child-created", "child_email": _USER},
    )
    session = SimpleNamespace(user=_ACTOR, sid="sid")
    conf = {"db_name": "offline", "db_type": "mariadb"}
    local = SimpleNamespace(session=session, site="clinic.test", response={}, message_log=[])
    settings = SimpleNamespace(as_role_map=lambda: {"REC": ["Clinic Staff"]})

    def cursor():
        cur = SimpleNamespace(close=lambda: None)

        def execute(sql, params=()):
            sql = " ".join(sql.split())
            if sql == "SELECT DATABASE()":
                cur.rows = [("offline",)]
            elif sql == "SELECT @@session.in_transaction, @@session.autocommit":
                if not state.active:
                    state.inactive_checks += 1
                cur.rows = [(int(state.active), 0)]
            elif sql.startswith("SELECT"):
                assert sql.endswith(" FOR UPDATE")
                if "staff_contact_witness" in sql:
                    assert params == (_SCOPE,)
                    state.events.append("witness lock")
                    cur.rows = [state.witness]
                else:
                    assert "staff_contact_binding" in sql and params == (_SCOPE, 1025)
                    state.events.append("registry lock")
                    cur.rows = list(state.rows)
                    if state.fault == "registry readback" and "update" in state.events:
                        cur.rows.clear()
            elif sql.startswith("INSERT"):
                state.events.append("insert")
                state.rows.append(params)
                if state.fault == "insert":
                    raise RuntimeError("private insert diagnostics")
                if state.fault == "writer during insert":
                    db._cursor = object()
                if state.fault == "session during insert":
                    local.session = SimpleNamespace(user=_ACTOR, sid="sid")
                if state.fault == "auto commit during insert":
                    db.auto_commit_on_many_writes = 1
                cur.rowcount = 1
            else:
                assert sql.startswith("UPDATE") and params[3:] == state.witness
                state.events.append("update")
                cur.rowcount = int(state.fault != "update")
                if cur.rowcount:
                    state.witness = (*state.witness[:3], *params[:3])
                if state.fault in {"lost during update", "savepoint lost during update"}:
                    state.point = None
                if state.fault == "lost during update":
                    state.active = False

        cur.execute = execute
        cur.fetchall = lambda: cur.rows
        return cur

    def savepoint(name):
        state.events.append("savepoint")
        state.active = True
        state.point = name

    def sql(statement):
        if state.point is None:
            assert statement == "RELEASE SAVEPOINT clinic_staff_profile_edit" and state.active
            state.events.append("release missing")
            raise RuntimeError("synthetic missing savepoint")
        assert statement == f"RELEASE SAVEPOINT {state.point}"
        state.events.append("release")
        state.point = None

    def rollback():
        state.rolled_back += 1
        if state.fault == "silent rollback":
            return
        if state.fault == "rollback":
            raise RuntimeError("private rollback diagnostics")
        db.before_commit._functions.clear()
        db.after_commit._functions.clear()
        state.point = None
        state.active = False
        state.pending = deepcopy(state.persisted)
        state.rows = list(state.committed_rows)
        state.witness = state.committed_witness
        db.transaction_writes = 0
        run_callbacks(db.after_rollback)

    def commit():
        state.events.append("commit")
        state.commits += 1
        if state.fault == "silent commit":
            return
        state.active = False
        state.persisted = deepcopy(state.pending)
        state.committed_rows = list(state.rows)
        state.committed_witness = state.witness
        if state.fault == "commit":
            raise RuntimeError("private native diagnostics")
        db.transaction_writes = 0
        run_callbacks(db.after_commit)

    def run_callbacks(manager):
        while manager._functions:
            manager._functions.popleft()()

    connection = SimpleNamespace(rollback=rollback, cursor=cursor)
    db = local.db = SimpleNamespace(
        _conn=connection, savepoint=savepoint, sql=sql, rollback=rollback, commit=commit,
        _cursor=object(), _disable_transaction_control=0, transaction_writes=0,
        auto_commit_on_many_writes=0,
    )
    for name in ("before_commit", "after_commit", "before_rollback", "after_rollback"):
        pending = deque()
        setattr(db, name, SimpleNamespace(_functions=pending, add=pending.append))
    frappe = SimpleNamespace(local=local, session=session, db=db, conf=conf, flags={})
    gateway = Gateway(frappe)
    gateway._site_config = conf.copy()
    state.gateway = gateway
    tables = [
        SimpleNamespace(fieldname=field, fieldtype="Table", permlevel=level, options=child)
        for field, level, child in (("roles", 1, "Has Role"), ("defaults", 0, "DefaultValue"))
    ]
    meta = SimpleNamespace(
        name="User", get_table_fields=lambda: tables, get_high_permlevel_fields=lambda: tables[:1],
        get_permlevel_access=lambda *_args, **_kwargs: [0, 1],
    )
    monkeypatch.setattr(gateway, "_staff_user_meta_snapshot", lambda: deepcopy(meta))

    class User(_User):
        def get_permlevel_access(self, permission):
            assert permission == "write"
            return [0, 1]

        def __getattr__(self, name):
            if name == "flags":
                return {"ignore_permissions": state.fault == "bypass"}
            if name == "meta":
                return meta
            if name == "roles":
                return [SimpleNamespace(**row) for row in self.data["roles"]]
            if name in self.data:
                return self.data[name]
            raise AttributeError(name)

        def __setattr__(self, name, value):
            if name == "data":
                super().__setattr__(name, value)
            else:
                self.data[name] = value

        def save(self):
            assert state.point is not None
            assert frappe.session.user == _ACTOR and db._conn is connection
            state.saved += 1
            state.events.append("save")
            db.transaction_writes += 1
            modified = _AFTER if self.modified == _BEFORE else datetime(2026, 12, 14, 10, 2)
            _apply_native_effect(self, modified=modified, full_name=" ".join(
                part for part in (self.first_name, self.middle_name, self.last_name) if part
            ))
            state.pending = deepcopy(self.data)
            local.message_log.append("private native diagnostics")
            if state.fault == "readback":
                state.pending["defaults"][0]["defvalue"] = "Another Company"
            if state.fault in {"rollback", "silent rollback"}:
                raise RuntimeError("private save diagnostics")
            if state.fault == "role drift":
                state.pending["roles"][0]["role"] = "Another Role"
            if state.fault == "lost after save":
                state.point = None
            if state.fault == "session after save":
                local.session = SimpleNamespace(user=_ACTOR, sid="sid")
            if state.fault == "connection after save":
                db._conn = object()
            if state.fault == "cursor after save":
                db._cursor = object()
            if state.fault == "disabled after save":
                db._disable_transaction_control = 1
            if state.fault == "final registry drift":
                state.rows.clear()
                state.witness = _signed([], generation=9)

    def get_doc(doctype, user, *, for_update=False):
        assert doctype == "User" and user == _USER
        assert state.point is not None
        doc = User()
        doc.data = deepcopy(state.pending)
        if for_update:
            state.events.append("user lock")
            state.locks.append(doc)
            if state.fault == "creation drift":
                doc.creation = _AFTER
        else:
            state.events.append("user preview")
            state.previews.append(doc)
        return doc

    def selected(value, codes, *, strict_selection):
        assert value is gateway and strict_selection is True and codes
        if state.fault == "unselected":
            return None
        shifted = (state.fault == "workspace" and state.refreshed) or state.fault == "late workspace"
        workspace = "other" if shifted else "reception"
        observed_settings = settings
        if state.fault == "late config":
            observed_settings = SimpleNamespace(as_role_map=lambda: gateway.setting("role_map"))
        return observed_settings, SimpleNamespace(user=_ACTOR, sid="sid"), workspace

    def staff_allowed(value, action, *, target, fields, target_doc):
        assert value is gateway and action == "edit"
        assert target == _USER and fields == ("first_name", "last_name")
        assert any(target_doc is doc for doc in state.locks + state.previews)
        if any(target_doc is doc for doc in state.previews):
            state.events.append("preview authorization")
        if state.fault == "protected":
            return False
        if state.fault == "revoked" and state.refreshed:
            return False
        if state.fault == "proposed" and target_doc.first_name == "Jo":
            return False
        if state.fault == "readback authority" and state.saved:
            return False
        if state.fault == "workspace after readback" and len(state.corroborated) == 2:
            state.fault = "late workspace"
        if state.fault == "late config" and len(state.corroborated) == 2:
            state.change_config()
        return True

    def corroborate(value, writer, actor, doc, before, company):
        assert value is gateway and writer is connection and actor == _ACTOR and company == "Clinic"
        assert isinstance(before, frozenset) and before == {"Clinic Staff"}
        assert any(doc is locked for locked in state.locks)
        state.corroborated.append(doc)
        if state.fault == "connection":
            db._conn = object()
        if state.fault == "local db":
            local.db = SimpleNamespace(_conn=connection)
        if state.fault == "disabled before save":
            db._disable_transaction_control = 1
        if state.fault == "cursor before save":
            db._cursor = object()
        if state.fault == "lost before save":
            state.point = None
        return state.fault != "corroboration"

    def refresh():
        state.refreshed = bool(state.corroborated)
        if state.fault == "sid" and state.refreshed:
            session.sid = "another"

    def deny():
        raise _Denied("denied")

    frappe.get_doc = get_doc
    monkeypatch.setattr(gateway, "deny", deny)
    monkeypatch.setattr(gateway, "refresh_site_config", refresh)
    monkeypatch.setattr(gateway, "csrf_token_valid", lambda token: token == "csrf")
    monkeypatch.setattr(production_read, "authorize_if_selected", selected)
    monkeypatch.setattr(staff_access, "role_actor_company", lambda *_: "Clinic")
    monkeypatch.setattr(staff_access, "staff_allowed", staff_allowed)
    monkeypatch.setattr(staff_access, "profile_fields_read_allowed", lambda *_: True)
    monkeypatch.setattr(staff_creation_freshness, "staff_profile_edit_current", corroborate)
    return state


@pytest.fixture
def qualified(transaction, monkeypatch):
    # No role-edit/list/grant enrollment is installed on this gateway.
    monkeypatch.setattr(transaction.gateway, "_staff_profile_edit_deployment_ready", lambda _: True,
                        raising=False)

    def provider(identity, *, connection, cursor, scope):
        db = transaction.gateway.frappe.db
        assert connection is db._conn and cursor is db._cursor and scope[2] == "Clinic"
        assert identity == (_USER, str(_BEFORE), _USER)
        transaction.events.extend(("contact parent lock", "contact children lock", "policy range lock"))
        if transaction.fault == "recreated before Contact lock":
            transaction.pending["creation"] = _AFTER
        writer = object() if transaction.fault == "wrong store writer" else connection
        store = staff_contact_store._ContactStore(
            writer, scope=_SCOPE, key_version=_KEY_VERSION, key=_KEY, continuity=True,
        )

        def mapping(locked_identity):
            transaction.events.append("mapping")
            if transaction.fault == "mapping unavailable":
                return None
            user = transaction.pending
            contact = transaction.contact.copy()
            if (transaction.fault == "mapping drift" and transaction.locks
                    or transaction.fault == "final mapping drift" and transaction.saved):
                contact["child_creation"] = "different child incarnation"
            if transaction.fault == "registry before User":
                transaction.gateway.frappe.local.session = object()
            creation = str(_AFTER if transaction.fault == "wrong evidenced creation" else user["creation"])
            email, child_email = user["email"], contact["child_email"]
            if transaction.fault == "wrong evidenced email":
                email = child_email = "other@example.test"
            mapping = _CONTACT_KEYS, _Evidence(
                _Binding(user["name"], creation, contact["name"], contact["creation"]),
                email, child_email, contact["child"], contact["child_creation"],
            )
            transaction.mappings.append(mapping)
            return mapping

        return store, mapping(identity), mapping

    monkeypatch.setattr(transaction.gateway, "_staff_profile_contact_provider", provider, raising=False)
    return transaction


def test_transaction_production_default_denied_even_if_role_writer_ready(transaction, monkeypatch):
    monkeypatch.setattr(transaction.gateway, "staff_role_edit_runtime_ready", lambda _: True)
    with pytest.raises(_Denied, match="^denied$"):
        edit._update_profile(transaction.gateway, _body(firstName="Jo"), "csrf")
    assert transaction.locks == [] and transaction.saved == transaction.commits == 0


def test_readiness_override_alone_cannot_qualify_contact(transaction, monkeypatch):
    monkeypatch.setattr(transaction.gateway, "_staff_profile_edit_deployment_ready", lambda _: True)
    with pytest.raises(_Denied):
        edit._update_profile(transaction.gateway, _body(firstName="Jo"), "csrf")
    assert transaction.previews and not transaction.locks
    assert transaction.saved == transaction.commits == 0 and transaction.rolled_back == 1


@pytest.mark.parametrize(("flag", "allowed"), [
    (0, True), (False, True), (0.0, False), (None, False), (True, False), (1, False), ("missing", False),
])
def test_writer_requires_exact_disabled_auto_commit_flag_before_database_probe(qualified, flag, allowed):
    db = qualified.gateway.frappe.db
    if flag == "missing":
        del db.auto_commit_on_many_writes
    else:
        db.auto_commit_on_many_writes = flag
    cursor = db._conn.cursor
    probes = []

    def observe_cursor():
        result = cursor()
        execute = result.execute

        def observe_execute(sql, params=()):
            if sql == "SELECT DATABASE()":
                probes.append(sql)
            return execute(sql, params)

        result.execute = observe_execute
        return result

    db._conn.cursor = observe_cursor
    if allowed:
        assert edit._update_profile(qualified.gateway, _body(), "csrf")["version"] == str(_BEFORE)
        assert probes
    else:
        with pytest.raises(_Denied):
            edit._update_profile(qualified.gateway, _body(), "csrf")
        assert probes == qualified.events == []


def test_writer_rechecks_auto_commit_flag_after_database_probe(qualified, monkeypatch):
    db = qualified.gateway.frappe.db
    cursor = db._conn.cursor
    refresh = qualified.gateway.refresh_site_config
    refresh_calls = []

    def observe_refresh():
        refresh_calls.append("refresh")
        return refresh()

    def drift_cursor():
        result = cursor()
        fetchall = result.fetchall

        def fetch_with_drift():
            rows = fetchall()
            db.auto_commit_on_many_writes = 0.0
            return rows

        result.fetchall = fetch_with_drift
        return result

    monkeypatch.setattr(qualified.gateway, "refresh_site_config", observe_refresh)
    db._conn.cursor = drift_cursor
    with pytest.raises(_Denied):
        edit._update_profile(qualified.gateway, _body(), "csrf")
    assert db.auto_commit_on_many_writes == 0.0 and type(db.auto_commit_on_many_writes) is float
    assert qualified.events == []
    assert refresh_calls == []


def test_first_enrollment_and_repeat_use_contact_first_and_one_commit_per_edit(qualified):
    gateway = qualified.gateway
    result = edit._update_profile(gateway, _body(firstName="Jo"), "csrf")
    assert result["firstName"] == "Jo"
    assert qualified.committed_rows == [_CONTACT_ROW]
    assert qualified.committed_witness == _signed([_CONTACT_ROW], generation=5)
    events = qualified.events
    assert events[:9] == [
        "savepoint", "user preview", "preview authorization", "contact parent lock",
        "contact children lock", "policy range lock", "mapping", "witness lock", "registry lock",
    ]
    assert events[:events.index("insert")].count("user lock") == 2
    assert events[events.index("insert") - 2:events.index("insert") + 2] == [
        "release", "savepoint", "insert", "update",
    ]
    assert events[events.index("save") - 2:events.index("save")] == ["release", "savepoint"]
    assert events[-4:] == ["witness lock", "registry lock", "release", "commit"]
    assert qualified.commits == 1 and qualified.rolled_back == 0
    events.clear()
    result = edit._update_profile(gateway, _body(version=result["version"], firstName="Jane"), "csrf")
    assert result["firstName"] == "Jane"
    assert qualified.commits == qualified.saved == 2 and qualified.rolled_back == 0
    assert qualified.committed_rows == [_CONTACT_ROW]
    assert qualified.committed_witness == _signed([_CONTACT_ROW], generation=5)
    assert "insert" not in events and "update" not in events
    assert events.index("registry lock") < events.index("user lock")


@pytest.mark.parametrize("fault", [
    "protected", "creation drift", "mapping drift", "mapping unavailable", "partial hit",
    "registry before User", "dirty writer", "auto commit", "recreated before Contact lock",
    "wrong store writer",
])
def test_contact_pre_mutation_veto_has_no_writes(qualified, fault):
    qualified.fault = fault
    db = qualified.gateway.frappe.db
    if fault == "dirty writer":
        db.transaction_writes = 1
    elif fault == "auto commit":
        db.auto_commit_on_many_writes = True
    elif fault == "partial hit":
        qualified.rows = [_raw_row(_Keys(_CONTACT_KEYS.user, b"x" * 32, b"y" * 32), _CONTACT_EVIDENCE)]
        qualified.witness = _signed(qualified.rows)
    with pytest.raises(_Denied):
        edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf")
    assert qualified.saved == qualified.commits == 0
    assert {"insert", "update"}.isdisjoint(qualified.events)
    if fault in {"protected", "dirty writer", "auto commit"}:
        assert "contact parent lock" not in qualified.events
    if fault in {"dirty writer", "auto commit"}:
        assert qualified.rolled_back == 0
    else:
        assert qualified.rolled_back == 1


@pytest.mark.parametrize(("fault", "creation", "email"), [
    ("wrong evidenced creation", str(_AFTER), _USER),
    ("wrong evidenced email", str(_BEFORE), "other@example.test"),
])
def test_stable_contact_evidence_must_match_locked_user_incarnation(qualified, fault, creation, email):
    qualified.fault = fault
    with pytest.raises(_Denied):
        edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf")
    assert len(qualified.locks) == 2
    assert all((doc.name, doc.creation, doc.email) == (_USER, _BEFORE, _USER) for doc in qualified.locks)
    assert len(qualified.mappings) == 2 and qualified.mappings[0] == qualified.mappings[1]
    keys, evidence = qualified.mappings[0]
    assert keys == _CONTACT_KEYS
    assert (evidence.binding.user_name, evidence.binding.user_creation, evidence.email, evidence.child_email) == (
        _USER, creation, email, email,
    )
    assert qualified.events.count("registry lock") == 1  # Prelock only; never classify the wrong identity.
    assert {"insert", "update"}.isdisjoint(qualified.events)
    assert qualified.saved == qualified.commits == 0 and qualified.rolled_back == 1


@pytest.mark.parametrize("fault", [
    "insert", "update", "registry readback", "lost during update", "session during insert",
    "final registry drift", "final mapping drift", "auto commit during insert",
])
def test_contact_possible_mutation_failure_rolls_back_both_surfaces(qualified, fault):
    qualified.fault = fault
    assert edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf") == {
        "code": "WRITE_UNCERTAIN",
    }
    assert qualified.events.count("insert") == qualified.rolled_back == 1
    assert qualified.saved == int(fault.startswith("final "))
    assert qualified.commits == 0 and qualified.rows == qualified.committed_rows == []
    assert qualified.witness == qualified.committed_witness == _signed([])
    assert qualified.persisted["first_name"] == qualified.pending["first_name"] == "Jane"
    if fault in {"insert", "session during insert", "auto commit during insert"}:
        assert "update" not in qualified.events
    if fault == "lost during update":
        assert qualified.inactive_checks == 1 and "release missing" not in qualified.events


def test_contact_missing_savepoint_in_active_transaction_blocks_native_save(qualified):
    qualified.fault = "savepoint lost during update"
    assert edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf") == {
        "code": "WRITE_UNCERTAIN",
    }
    assert qualified.events.count("insert") == qualified.events.count("update") == 1
    assert qualified.events[-4:] == ["update", "witness lock", "registry lock", "release missing"]
    assert qualified.inactive_checks == 0 and not qualified.active
    assert qualified.saved == qualified.commits == 0 and qualified.rolled_back == 1
    assert qualified.rows == qualified.committed_rows == []
    assert qualified.witness == qualified.committed_witness == _signed([])
    assert qualified.persisted["first_name"] == qualified.pending["first_name"] == "Jane"


def test_contact_writer_replacement_during_insert_aborts_without_further_writes(qualified):
    qualified.fault = "writer during insert"
    with pytest.raises(edit._ProfileWriteUncertain):
        edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf")
    assert qualified.events.count("insert") == 1 and "update" not in qualified.events
    assert qualified.saved == qualified.commits == qualified.rolled_back == 0


def test_transaction_saves_once_without_role_write_and_corroborates_fresh_readback(qualified, monkeypatch):
    gateway = qualified.gateway
    native_save = gateway._staff_profile_save
    dispatched = []

    def observe(doc, user, **binding):
        assert doc is qualified.locks[-1] and doc is not qualified.locks[0]
        assert doc.first_name == "Jo" and doc.last_name == "Smith"
        dispatched.append(doc)
        return native_save(doc, user, **binding)

    monkeypatch.setattr(gateway, "_staff_profile_save", observe)
    result = edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf")
    assert result == {"userId": _USER, "firstName": "Jo", "lastName": "Smith", "version": str(_AFTER)}
    assert qualified.saved == qualified.commits == 1 and qualified.rolled_back == 0
    assert len(dispatched) == 1 and dispatched[0] is not qualified.locks[-1]
    assert qualified.persisted["full_name"] == "Jo Anne Smith"
    assert qualified.persisted["roles"][0]["role"] == "Clinic Staff"
    assert qualified.corroborated[0] is qualified.locks[0]
    assert qualified.corroborated[-1] is qualified.locks[-1]
    assert qualified.corroborated[0] is not qualified.corroborated[-1]
    assert qualified.gateway.frappe.local.message_log == []


@pytest.mark.parametrize("fault", [
    "doctype", "email", "user", "session", "connection", "cursor", "readiness", "doc bypass", "native bypass",
])
def test_transaction_native_adapter_denies_wrong_binding(qualified, monkeypatch, fault):
    gateway = qualified.gateway
    db = gateway.frappe.db
    db.savepoint("test")
    doc = gateway.frappe.get_doc("User", _USER, for_update=True)
    user, sid, connection, cursor = _USER, "sid", db._conn, db._cursor
    if fault == "doctype":
        doc.doctype = "Contact"
    elif fault == "email":
        doc.email = "different@example.test"
    elif fault == "user":
        user = "different@example.test"
    elif fault == "session":
        sid = "different"
    elif fault == "connection":
        connection = object()
    elif fault == "cursor":
        cursor = object()
    elif fault == "doc bypass":
        qualified.fault = "bypass"
    elif fault == "native bypass":
        gateway.frappe.flags["ignore_permissions"] = True
    else:
        monkeypatch.setattr(gateway, "_staff_profile_edit_deployment_ready",
                            Gateway._staff_profile_edit_deployment_ready.__get__(gateway))
    with pytest.raises(_Denied, match="^denied$"):
        gateway._staff_profile_save(doc, user, actor=_ACTOR, sid=sid, connection=connection, cursor=cursor)
    assert qualified.saved == qualified.commits == 0


@pytest.mark.parametrize("body,status,expected", [
    (_body(extra=True), 422, {"code": "VALIDATION"}),
    (_body(firstName=" Jo"), 422, {"code": "VALIDATION"}),
    (_body(version="old", firstName="Jo"), 409, {"code": "STALE_VERSION"}),
    (_body(), None, {"userId": _USER, "firstName": "Jane", "lastName": "Smith", "version": str(_BEFORE)}),
])
def test_transaction_invalid_stale_and_noop_never_save(qualified, body, status, expected):
    assert edit._update_profile(qualified.gateway, body, "csrf") == expected
    assert qualified.gateway.frappe.local.response.get("http_status_code") == status
    assert qualified.saved == qualified.commits == 0
    assert bool(qualified.locks) == (status != 422)
    assert qualified.rolled_back == (0 if status == 422 else 1)
    assert {"insert", "update"}.isdisjoint(qualified.events)
    if status is None:
        assert qualified.events.index("registry lock") < qualified.events.index("user lock")


@pytest.mark.parametrize("fault", [
    "unselected", "protected", "corroboration", "revoked", "proposed", "sid", "workspace",
    "lost before save", "csrf", "bypass",
])
def test_transaction_pre_save_veto_never_dispatches(qualified, fault):
    qualified.fault = fault
    with pytest.raises(_Denied, match="^denied$"):
        edit._update_profile(qualified.gateway, _body(firstName="Jo"), "bad" if fault == "csrf" else "csrf")
    assert qualified.saved == qualified.commits == 0
    if fault in {"unselected", "csrf"}:
        assert qualified.locks == []
    else:
        assert qualified.rolled_back == 1


@pytest.mark.parametrize("target", [_ACTOR, "Administrator", "Guest"])
def test_transaction_denies_reserved_or_self_target_before_lock(qualified, target):
    with pytest.raises(_Denied, match="^denied$"):
        edit._update_profile(qualified.gateway, _body(userId=target), "csrf")
    assert qualified.locks == [] and qualified.saved == qualified.commits == 0


def test_transaction_does_not_return_validation_without_csrf(qualified):
    with pytest.raises(_Denied, match="^denied$"):
        edit._update_profile(qualified.gateway, {}, "bad")
    assert qualified.locks == [] and qualified.saved == qualified.commits == 0


def test_transaction_denies_malformed_locked_identity_without_disclosure(qualified):
    qualified.pending["first_name"] = None
    with pytest.raises(_Denied, match="^denied$"):
        edit._update_profile(qualified.gateway, _body(), "csrf")
    assert qualified.saved == qualified.commits == 0 and qualified.rolled_back == 1


def test_transaction_denies_duplicate_roles_before_set_corroboration(qualified):
    qualified.pending["roles"].append(deepcopy(qualified.pending["roles"][0]))
    with pytest.raises(_Denied, match="^denied$"):
        edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf")
    assert qualified.corroborated == []
    assert qualified.saved == qualified.commits == 0 and qualified.rolled_back == 1


@pytest.mark.parametrize("fault", [
    "readback", "role drift", "lost after save", "session after save", "readback authority", "commit",
    "workspace after readback",
])
def test_transaction_post_save_uncertainty_never_retries(qualified, fault):
    qualified.fault = fault
    assert edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf") == {
        "code": "WRITE_UNCERTAIN",
    }
    assert qualified.saved == qualified.rolled_back == 1
    assert qualified.commits == (1 if fault == "commit" else 0)
    assert qualified.persisted["first_name"] == ("Jo" if fault == "commit" else "Jane")
    assert qualified.gateway.frappe.local.message_log == []


@pytest.mark.parametrize("fault", [
    "rollback", "silent rollback", "connection after save", "cursor after save", "disabled after save",
    "connection", "local db", "cursor before save", "disabled before save",
])
def test_transaction_failed_cleanup_must_abort_request_instead_of_returning(qualified, fault):
    qualified.fault = fault
    with pytest.raises(Exception) as error:
        edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf")
    assert error.value.http_status_code == 409 and error.value.safe_code == "WRITE_UNCERTAIN"
    assert not str(error.value)
    assert qualified.saved == (fault in {
        "rollback", "silent rollback", "connection after save", "cursor after save", "disabled after save",
    })
    assert qualified.rolled_back == (fault in {"rollback", "silent rollback"})
    assert qualified.commits == 0
    assert qualified.gateway.frappe.local.message_log == []


def test_transaction_silent_commit_is_uncertain_even_with_normal_return(qualified):
    qualified.fault = "silent commit"
    assert edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf") == {
        "code": "WRITE_UNCERTAIN",
    }
    assert qualified.saved == qualified.commits == qualified.rolled_back == 1
    assert qualified.persisted["first_name"] == "Jane"


def test_transaction_uses_marker_after_native_commit_callback(qualified):
    callbacks = []
    qualified.gateway.frappe.db.after_commit.add(lambda: callbacks.append("ran"))
    result = edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf")
    assert result["version"] == str(_AFTER) and callbacks == ["ran"]
    assert qualified.commits == 1 and qualified.rolled_back == 0


def test_transaction_commit_callback_failure_is_uncertain_and_does_not_retry(qualified):
    def fail():
        raise RuntimeError("private native callback diagnostics")

    qualified.gateway.frappe.db.after_commit.add(fail)
    assert edit._update_profile(qualified.gateway, _body(firstName="Jo"), "csrf") == {
        "code": "WRITE_UNCERTAIN",
    }
    assert qualified.saved == qualified.commits == qualified.rolled_back == 1
    assert qualified.persisted["first_name"] == "Jo"


def test_transaction_rollback_callback_writes_force_abort(qualified):
    db = qualified.gateway.frappe.db

    def write():
        db.transaction_writes += 1

    db.after_rollback.add(write)
    with pytest.raises(Exception) as error:
        edit._update_profile(qualified.gateway, _body(), "csrf")
    assert error.value.http_status_code == 409 and error.value.safe_code == "WRITE_UNCERTAIN"
    assert qualified.saved == qualified.commits == 0 and qualified.rolled_back == 1


def test_transaction_reloads_file_backed_scope_at_final_gate(qualified, monkeypatch, tmp_path):
    gateway = qualified.gateway
    path = tmp_path / "synthetic-site-config.json"
    path.write_text(json.dumps({"role_map": {"REC": ["Clinic Staff"]}}), encoding="utf-8")
    qualified.fault = "late config"

    def get_site_path(filename):
        assert filename == "site_config.json"
        return str(path)

    def late_change():
        assert gateway.setting("role_map") == {"REC": ["Clinic Staff"]}
        path.write_text(json.dumps({"role_map": {"REC": ["Other Staff"]}}), encoding="utf-8")

    qualified.change_config = late_change
    gateway.frappe.get_site_path = get_site_path
    gateway._site_config = None
    monkeypatch.setattr(gateway, "refresh_site_config", Gateway.refresh_site_config.__get__(gateway))
    assert edit._update_profile(gateway, _body(firstName="Jo"), "csrf") == {"code": "WRITE_UNCERTAIN"}
    assert qualified.saved == qualified.rolled_back == 1 and qualified.commits == 0
    assert qualified.persisted["first_name"] == "Jane"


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
