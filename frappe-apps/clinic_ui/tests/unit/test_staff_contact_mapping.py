from datetime import datetime
from types import SimpleNamespace

import pytest

from clinic_ui.core.staff_contact_membership import _Evidence, _Keys
from clinic_ui.core.staff_contact_sync import _Binding
from clinic_ui.endpoints import staff_profile_edit as edit
from clinic_ui.runtime.frappe_gateway import Gateway

from .test_staff_contact_store import _KEY, _KEY_VERSION, _SCOPE, _raw_row, _signed
from .test_staff_profile_edit import _BEFORE, _Denied, _USER, _body, transaction


_CONTACT = "contact-1"
_CREATED = datetime(2020, 1, 1, 1, 2, 3, 456789)
_CHILD_CREATED = datetime(2020, 1, 1, 1, 2, 4, 123456)
_REV = datetime(2026, 12, 13, 12, 30, 31, 999999)
_EMAIL = ("email-1", _CHILD_CREATED, _REV, _CONTACT, "Contact", "email_ids", 1, _USER, 1)
_SECONDARY_EMAIL = (
    "email-2", _CHILD_CREATED, _REV, _CONTACT, "Contact", "email_ids", 2, "alternate@example.test", 0,
)
_PHONE = ("phone-1", _CHILD_CREATED, _REV, _CONTACT, "Contact", "phone_nos", 1, "012345678", 1, 0)
_INDEX_COLUMNS = (
    "Table", "Non_unique", "Key_name", "Seq_in_index", "Column_name", "Sub_part", "Index_type", "Ignored",
)


@pytest.fixture
def mapped(transaction, monkeypatch):
    state = transaction
    gateway = state.gateway
    db = gateway.frappe.db
    cursor = SimpleNamespace()
    db._cursor = cursor
    state.mapping_fault = None
    state.contact_docstatus = 0
    state.child_statuses = {}
    state.token_inputs = []

    def tokens(writer, sql_cursor, identity):
        assert writer is db._conn and sql_cursor is db._cursor is cursor
        state.token_inputs.append(identity)
        return _Keys(b"u" * 32, b"e" * 32, b"c" * 32)

    monkeypatch.setattr(gateway, "_staff_profile_edit_deployment_ready", lambda _: True)
    monkeypatch.setattr(
        gateway, "_staff_profile_contact_trust",
        lambda **_: (_SCOPE, True, _KEY_VERSION, _KEY, tokens), raising=False,
    )

    def execute(sql, params=()):
        sql = " ".join(sql.split())
        fault = state.mapping_fault
        if sql == "SELECT @@SESSION.tx_isolation, @@SESSION.autocommit, @@SESSION.in_transaction":
            cursor.rows = [("REPEATABLE-READ", 0, int(state.active and fault != "inactive"))]
            return
        if "information_schema.tables" in sql:
            assert len(params) == 1
            cursor.rows = [("InnoDB",)]
            return
        table = sql.split("`")[1]
        if sql.startswith("SHOW INDEX"):
            cursor.description = [(name,) for name in _INDEX_COLUMNS]
            indexes = [("PRIMARY", "name", 0)]
            if table != "tabContact":
                indexes.append(("ix_parent", "parent", 1))
            if table in {"tabContact", "tabContact Email"}:
                indexes.append(("ix_email", "email_id", 1))
            if table == "tabContact" and fault in {"indexed owner", "indexed owner duplicate"}:
                indexes.append(("ix_user", "user", 1))
            cursor.rows = [
                (table, non_unique, index, 1, field,
                 10 if index == "ix_email" and table == "tabContact Email" and fault == "missing index" else None,
                 "BTREE", "NO")
                for index, field, non_unique in indexes
            ]
            return
        locked = sql.endswith(" FOR UPDATE")
        query = sql.removesuffix(" FOR UPDATE")
        fields, tail = query.split(f" FROM `{table}` ")

        def child_status(row):
            status = state.child_statuses.get(row[0], 0)
            if (row[0] == "email-2" and fault == "final child docstatus" and state.saved
                    or row[0] == "phone-1" and fault == "child docstatus snapshot" and locked):
                status = 2
            return (*row, status)

        assert query.endswith("ORDER BY name LIMIT %s")
        assert params[-1] > 1
        index, _, where = tail.partition(" ORDER BY name LIMIT %s")
        assert not where
        if table == "tabContact" and index.endswith("WHERE name = %s"):
            assert index == "FORCE INDEX (`PRIMARY`) WHERE name = %s" and params[:-1] == (_CONTACT,)
            assert fields == (
                "SELECT name, creation, modified, email_id, user, is_primary_contact, "
                "pulled_from_google_contacts, sync_with_google_contacts, google_contacts, google_contacts_id, docstatus"
            )
            revision = _BEFORE if fault == "final Contact revision" and state.saved else _REV
            created = _BEFORE if fault == "Contact incarnation" and state.locks else _CREATED
            docstatus = 2 if fault == "final Contact docstatus" and state.saved else state.contact_docstatus
            cursor.rows = [(_CONTACT, created, revision, _USER, _USER, int(fault == "primary party"),
                            0, int(fault == "Google sync"), None, None, docstatus)]
            event = "contact parent"
        elif table == "tabContact":
            if "WHERE email_id" in index:
                assert index == "FORCE INDEX (`ix_email`) WHERE email_id = %s"
                assert fields == "SELECT name, email_id" and params[:-1] == (_USER,)
                cursor.rows = [(_CONTACT, _USER)]
                if fault == "duplicate parent email":
                    cursor.rows.append(("contact-2", _USER.upper()))
                event = "parent email range"
            elif "WHERE user" in index:
                assert index == "FORCE INDEX (`ix_user`) WHERE user = %s"
                assert fields == "SELECT name, user" and params[:-1] == (_USER,)
                cursor.rows = [(_CONTACT, _USER)]
                if fault == "indexed owner duplicate":
                    cursor.rows.append(("contact-2", _USER.upper()))
                event = "indexed owner range"
            else:
                assert index == "FORCE INDEX (`PRIMARY`)"
                assert fields == "SELECT name = %s, user = %s" and params[:-1] == (_CONTACT, _USER)
                cursor.rows = [(0, None), (1, 1), (0, int(fault == "duplicate owner"))]
                if fault == "cap":
                    cursor.rows = [(0, None)] * (params[-1] - 1) + [(1, 1)]
                event = "owner scan"
        else:
            if table == "tabContact Email":
                assert fields == (
                    "SELECT name, creation, modified, parent, parenttype, parentfield, idx, email_id, is_primary, docstatus"
                )
                email = list(_EMAIL)
                if fault == "invalid parentfield":
                    email[5] = "other"
                if fault == "child incarnation" and state.locks:
                    email[1] = _BEFORE
                if fault == "final child revision" and state.saved:
                    email[2] = _BEFORE
                cursor.rows = [child_status(tuple(email))]
                if "WHERE email_id" in index:
                    assert index == "FORCE INDEX (`ix_email`) WHERE email_id = %s"
                    assert params[:-1] == (_USER,)
                    if fault == "duplicate email":
                        cursor.rows.append(child_status((
                            "orphan-email", *_EMAIL[1:3], "orphan", "Other", "emails", 1, _USER.upper(), 1,
                        )))
                    event = "child email range"
                else:
                    cursor.rows.append(child_status(_SECONDARY_EMAIL))
                    event = "email children"
            elif table == "tabContact Phone":
                assert fields == (
                    "SELECT name, creation, modified, parent, parenttype, parentfield, idx, "
                    "phone, is_primary_phone, is_primary_mobile_no, docstatus"
                )
                cursor.rows = [child_status(_PHONE)] if fault != "snapshot" or locked else []
                event = "phone children"
            else:
                assert table == "tabDynamic Link"
                assert fields == (
                    "SELECT name, creation, modified, parent, parenttype, parentfield, idx, link_doctype, link_name, docstatus"
                )
                cursor.rows = []
                if fault == "link":
                    cursor.rows.append(child_status((
                        "link-1", _CREATED, _REV, _CONTACT, "Contact", "links", 1, "Customer", "customer",
                    )))
                event = "dynamic links"
            if event != "child email range":
                assert index == "FORCE INDEX (`ix_parent`) WHERE parent = %s"
                assert params[:-1] == (_CONTACT,)
        state.events.append((event, locked))
        if fault == "replace connection" and event == "contact parent" and locked:
            db._conn = object()

    cursor.execute = execute
    cursor.fetchall = lambda: cursor.rows
    cursor.fetchone = lambda: cursor.rows[0]
    return state


def test_real_mapping_default_trust_denies_after_preview_before_any_contact_query(mapped, monkeypatch):
    gateway = mapped.gateway
    db = gateway.frappe.db
    trust = Gateway._staff_profile_contact_trust.__get__(gateway, Gateway)
    assert trust(connection=db._conn, cursor=db._cursor) is None
    monkeypatch.setattr(gateway, "_staff_profile_contact_trust", trust)
    statements = []
    execute = db._cursor.execute

    def observe(sql, params=()):
        statements.append(sql)
        execute(sql, params)

    monkeypatch.setattr(db._cursor, "execute", observe)
    with pytest.raises(_Denied):
        edit._update_profile(gateway, _body(firstName="Jo"), "csrf")
    assert mapped.events == ["savepoint", "user preview", "preview authorization"]
    assert statements == [] and mapped.locks == []
    assert mapped.saved == mapped.commits == 0 and mapped.rolled_back == 1
    assert mapped.rows == [] and mapped.witness == _signed([])


@pytest.mark.parametrize("ownership", [None, "indexed owner"])
def test_real_mapping_enrolls_once_then_reuses_binding_and_noop_is_read_only(mapped, ownership):
    mapped.mapping_fault = ownership
    result = edit._update_profile(mapped.gateway, _body(firstName="Jo"), "csrf")
    assert result["firstName"] == "Jo"
    assert mapped.token_inputs == [(_USER, _USER, _CONTACT)] * 3
    row = _raw_row(
        _Keys(b"u" * 32, b"e" * 32, b"c" * 32),
        _Evidence(_Binding(_USER, str(_BEFORE), _CONTACT, str(_CREATED)),
                  _USER, _USER, "email-1", str(_CHILD_CREATED)),
    )
    assert mapped.committed_rows == [row]
    expected_order = [
        ("child email range", False), ("contact parent", True), ("email children", True),
        ("phone children", True), ("dynamic links", True), ("child email range", True),
        ("parent email range", True),
        ("indexed owner range" if ownership else "owner scan", True),
        "witness lock", "user lock",
    ]
    indexes = [mapped.events.index(event) for event in expected_order]
    assert indexes == sorted(set(indexes))
    result = edit._update_profile(mapped.gateway, _body(firstName="Jane", version=result["version"]), "csrf")
    assert result["firstName"] == "Jane"
    assert edit._update_profile(mapped.gateway, _body(version=result["version"]), "csrf") == result
    assert mapped.committed_rows == [row]
    assert mapped.events.count("insert") == mapped.events.count("update") == 1
    assert mapped.saved == mapped.commits == 2 and mapped.rolled_back == 1


def test_real_mapping_stale_never_enrolls(mapped):
    assert edit._update_profile(mapped.gateway, _body(version="stale", firstName="Jo"), "csrf") == {
        "code": "STALE_VERSION",
    }
    assert ("contact parent", True) in mapped.events and "user lock" in mapped.events
    assert mapped.saved == mapped.commits == 0 and mapped.rolled_back == 1 and mapped.rows == []


@pytest.mark.parametrize(("fault", "last_read"), [
    ("creation drift", "user lock"),
    ("Contact incarnation", ("owner scan", True)),
    ("child incarnation", ("owner scan", True)),
    ("duplicate owner", ("owner scan", True)),
    ("indexed owner duplicate", ("indexed owner range", False)),
    ("duplicate email", ("child email range", False)),
    ("duplicate parent email", ("parent email range", False)),
    ("invalid parentfield", ("owner scan", True)),
    ("missing index", "preview authorization"),
    ("cap", ("owner scan", False)),
    ("snapshot", ("phone children", True)),
    ("child docstatus snapshot", ("phone children", True)),
    ("inactive", "preview authorization"),
    ("primary party", ("contact parent", True)),
    ("Google sync", ("contact parent", True)),
    ("link", ("owner scan", True)),
])
def test_real_mapping_vetoes_before_mutation(mapped, fault, last_read):
    if fault == "creation drift":
        mapped.fault = fault
    else:
        mapped.mapping_fault = fault
    with pytest.raises(_Denied):
        edit._update_profile(mapped.gateway, _body(firstName="Jo"), "csrf")
    assert mapped.events[-1] == last_read
    assert mapped.saved == mapped.commits == 0 and mapped.rolled_back == 1 and mapped.rows == []
    assert "insert" not in mapped.events and mapped.persisted["first_name"] == "Jane"


def test_real_mapping_writer_replacement_has_no_registry_or_user_access(mapped):
    mapped.mapping_fault = "replace connection"
    with pytest.raises(edit._ProfileWriteUncertain):
        edit._update_profile(mapped.gateway, _body(firstName="Jo"), "csrf")
    assert ("contact parent", True) in mapped.events
    assert "registry lock" not in mapped.events and "user lock" not in mapped.events
    assert mapped.saved == mapped.commits == mapped.rolled_back == 0


@pytest.mark.parametrize("docstatus", [1, 2, False, 0.0, "0", None])
def test_real_mapping_rejects_non_draft_contact_before_dml(mapped, docstatus):
    mapped.contact_docstatus = docstatus
    with pytest.raises(_Denied):
        edit._update_profile(mapped.gateway, _body(firstName="Jo"), "csrf")
    assert mapped.events[-1] == ("contact parent", True)
    assert "witness lock" not in mapped.events and "user lock" not in mapped.events
    assert mapped.saved == mapped.commits == 0 and mapped.rolled_back == 1 and mapped.rows == []


@pytest.mark.parametrize("child", ["email-1", "email-2", "phone-1"])
@pytest.mark.parametrize("status", [1, 2, False, 0.0, "0", None])
def test_real_mapping_rejects_non_draft_children_of_draft_contact_before_dml(mapped, child, status):
    mapped.child_statuses[child] = status
    with pytest.raises(_Denied):
        edit._update_profile(mapped.gateway, _body(firstName="Jo"), "csrf")
    assert ("contact parent", True) in mapped.events
    assert ("email children", True) in mapped.events and ("phone children", True) in mapped.events
    assert "witness lock" not in mapped.events and "user lock" not in mapped.events
    assert mapped.saved == mapped.commits == 0 and mapped.rolled_back == 1
    assert mapped.rows == [] and mapped.witness == _signed([])


@pytest.mark.parametrize("fault", [
    "final Contact revision", "final child revision", "final Contact docstatus", "final child docstatus",
])
def test_real_mapping_post_save_drift_rolls_back_registry_and_user(mapped, fault):
    mapped.mapping_fault = fault
    assert edit._update_profile(mapped.gateway, _body(firstName="Jo"), "csrf") == {"code": "WRITE_UNCERTAIN"}
    assert mapped.saved == mapped.rolled_back == 1 and mapped.commits == 0
    assert mapped.pending == mapped.persisted and mapped.persisted["first_name"] == "Jane"
    assert mapped.rows == mapped.committed_rows == [] and mapped.witness == _signed([])
