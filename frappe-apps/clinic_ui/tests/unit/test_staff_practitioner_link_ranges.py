"""Offline tests of inverse link evidence on the active writer."""
import pickle
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from clinic_ui.runtime import staff_creation_freshness as runtime


ACTOR = "delegate@example.test"
EMAIL = "new@example.test"
SID = "session"
PRACTITIONER = "Healthcare Practitioner"
NAME = "HP-001"
PERMISSION = "permission-id"
KEY = b"test|user_permissions"
LINK = dict(name=NAME, user_id=EMAIL, status="Active", docstatus=0)
GRANT = dict(name=PERMISSION, user=EMAIL, allow=PRACTITIONER, for_value=NAME, docstatus=0,
             is_default=0, hide_descendants=0, apply_to_all_doctypes=1, applicable_for=None)
CACHE = {PRACTITIONER: [dict(doc=NAME, applicable_for=None, is_default=0, hide_descendants=0)]}
INDEX = dict(Key_name="range_index", Seq_in_index=1, Sub_part=None, Index_type="BTREE", Ignored="NO")


@pytest.fixture
def evidence():
    cursor, writer = Mock(), Mock()
    cursor.description = []
    writer.cursor.return_value = cursor
    tx = [("REPEATABLE-READ", 0, 1)]
    ranges = {table: [[], []] for table in ("tabHealthcare Practitioner", "tabUser Permission")}
    indexes = {
        table: INDEX | {"Column_name": column}
        for table, column in (("tabHealthcare Practitioner", "user_id"), ("tabUser Permission", "user"))
    }
    engines = dict.fromkeys(ranges, "InnoDB")

    def execute(query, params=None):
        if query.startswith("SELECT @@SESSION."):
            cursor.fetchone.return_value = tx[0]
        elif "information_schema.tables" in query:
            cursor.fetchone.return_value = (engines[params[0]],)
        elif query.startswith("SHOW INDEX FROM "):
            cursor.fetchall.return_value = [indexes[query.split("`")[1]]]
        else:
            table = query.split(" FROM `", 1)[1].split("`", 1)[0]
            cursor.fetchall.return_value = ranges[table][int(query.endswith(" LOCK IN SHARE MODE"))]

    cursor.execute.side_effect = execute
    cache = Mock()
    cache.make_key.return_value = KEY
    cache.execute_command.return_value = None
    frappe = SimpleNamespace(
        db=SimpleNamespace(_conn=writer), session=SimpleNamespace(user=ACTOR, sid=SID),
        cache=cache, local=SimpleNamespace(cache={}), permissions=Mock(),
        utils=SimpleNamespace(validate_email_address=lambda email: email if "." in email else ""),
    )

    def empty(email=EMAIL, actor=ACTOR):
        return runtime.practitioner_link_empty_current(frappe, writer, actor, SID, email=email)

    def saved(practitioner=NAME):
        return runtime.practitioner_link_saved_permission_current(
            frappe, writer, ACTOR, SID, email=EMAIL, practitioner=practitioner,
        )

    def linked():
        ranges["tabHealthcare Practitioner"][:] = [[LINK.copy()], [LINK.copy()]]
        ranges["tabUser Permission"][:] = [[GRANT.copy()], [GRANT.copy()]]

    yield SimpleNamespace(frappe=frappe, writer=writer, cursor=cursor, ranges=ranges, tx=tx,
                          indexes=indexes, engines=engines, empty=empty, saved=saved, linked=linked)
    writer.commit.assert_not_called()
    writer.rollback.assert_not_called()
    assert all(call.args[0].startswith(("SELECT ", "SHOW INDEX FROM "))
               for call in cursor.execute.call_args_list)
    assert all(call[0] in ("make_key", "execute_command") for call in cache.mock_calls)
    frappe.permissions.get_user_permissions.assert_not_called()


@pytest.mark.parametrize("after_save, limit", [(False, 1), (True, 2)])
def test_reads_only_exact_ranges_in_fixed_order(evidence, after_save, limit):
    if after_save:
        evidence.linked()
        assert evidence.saved() == PERMISSION
    else:
        assert evidence.empty() is True
    queries = [call.args for call in evidence.cursor.execute.call_args_list if " FORCE INDEX " in call.args[0]]
    assert len(queries) == 4
    for (query, params), (table, column, locking) in zip(queries, [
        ("tabHealthcare Practitioner", "user_id", False),
        ("tabHealthcare Practitioner", "user_id", True),
        ("tabUser Permission", "user", False),
        ("tabUser Permission", "user", True),
    ], strict=True):
        assert query[query.index(" FROM "):] == (
            f" FROM `{table}` FORCE INDEX (`range_index`) WHERE `{column}` = %s LIMIT {limit}"
            + (" LOCK IN SHARE MODE" if locking else "")
        )
        assert params == (EMAIL,)
    evidence.frappe.cache.make_key.assert_called_once_with("user_permissions")
    evidence.frappe.cache.execute_command.assert_called_once_with("HGET", KEY, EMAIL)
    assert evidence.frappe.local.cache == {}


@pytest.mark.parametrize("table, row", [
    ("tabHealthcare Practitioner", LINK | {"status": "Disabled"}),
    ("tabUser Permission", GRANT | {"allow": "Company"}),
])
def test_second_empty_check_rejects_unexpected_user_hook_effect(evidence, table, row):
    assert evidence.empty() is True
    evidence.ranges[table][1] = [row]
    assert evidence.empty() is False


@pytest.mark.parametrize("table", ["tabHealthcare Practitioner", "tabUser Permission"])
@pytest.mark.parametrize("change", ["mismatch", "extra", "missing"])
def test_saved_denies_drift_extras_and_missing_rows(evidence, table, change):
    evidence.linked()
    snapshot, current = evidence.ranges[table]
    if change == "mismatch":
        current[0]["name"] = "another"
    elif change == "extra":
        snapshot.append({"name": "hidden"})
        current.append({"name": "hidden"})
    else:
        snapshot.clear()
        current.clear()
    assert evidence.saved() is None


@pytest.mark.parametrize("table, field, value", [
    ("tabHealthcare Practitioner", "user_id", EMAIL.upper()),
    ("tabHealthcare Practitioner", "name", NAME.lower()),
    ("tabHealthcare Practitioner", "status", "Disabled"),
    ("tabHealthcare Practitioner", "docstatus", 2),
    ("tabUser Permission", "user", EMAIL.upper()),
    ("tabUser Permission", "allow", PRACTITIONER.lower()),
    ("tabUser Permission", "for_value", NAME.lower()),
    ("tabUser Permission", "name", ""),
    ("tabUser Permission", "docstatus", 1),
    ("tabUser Permission", "is_default", 1),
    ("tabUser Permission", "hide_descendants", 1),
    ("tabUser Permission", "apply_to_all_doctypes", 0),
    ("tabUser Permission", "applicable_for", "Company"),
    ("tabUser Permission", "is_default", False),
])
def test_saved_requires_exact_rows(evidence, table, field, value):
    evidence.linked()
    for rows in evidence.ranges[table]:
        rows[0][field] = value
    assert evidence.saved() is None


@pytest.mark.parametrize("email", [ACTOR, " guest", "Administrator", "Guest", EMAIL.upper(),
                                  "new@invalid", "new@example.test,foo@example.test", ""])
def test_invalid_or_protected_targets_denied_before_sql(evidence, email):
    assert evidence.empty(email) is False
    evidence.cursor.execute.assert_not_called()


def test_actor_case_alias_and_missing_practitioner_deny(evidence):
    evidence.frappe.session.user = ACTOR.upper()
    assert evidence.empty(ACTOR, actor=ACTOR.upper()) is False
    assert evidence.saved(None) is None
    evidence.cursor.execute.assert_not_called()


@pytest.mark.parametrize("table", ["tabHealthcare Practitioner", "tabUser Permission"])
@pytest.mark.parametrize("bad_index", [
    {"Sub_part": 10}, {"Seq_in_index": 2}, {"Ignored": "YES"}, {"Index_type": "HASH"},
    {"Column_name": "name"}, {"Key_name": "bad`index"}, {"engine": "MyISAM"},
])
def test_unusable_range_index_denies(evidence, table, bad_index):
    if "engine" in bad_index:
        evidence.engines[table] = bad_index["engine"]
    else:
        evidence.indexes[table].update(bad_index)
    assert evidence.empty() is False
    assert not any(f"FROM `{table}` FORCE INDEX" in call.args[0]
                   for call in evidence.cursor.execute.call_args_list)


@pytest.mark.parametrize("where", ["local", "redis"])
@pytest.mark.parametrize("cache, pre, post", [
    ({}, True, None),
    (CACHE, False, PERMISSION),
    ({PRACTITIONER: []}, False, None),
    (CACHE | {"Other": []}, False, None),
    ({PRACTITIONER: [dict(CACHE[PRACTITIONER][0], doc=NAME.lower())]}, False, None),
    ({PRACTITIONER: [dict(CACHE[PRACTITIONER][0], is_default=1)]}, False, None),
    ({PRACTITIONER: CACHE[PRACTITIONER] * 2}, False, None),
    (None, False, None),
    ([], False, None),
])
def test_observed_cache_is_veto_only_and_never_populated(evidence, where, cache, pre, post):
    frappe = evidence.frappe
    if where == "local":
        frappe.local.cache[KEY] = {EMAIL: cache}
    else:
        frappe.cache.execute_command.return_value = pickle.dumps(cache)
    assert evidence.empty() is pre
    evidence.linked()
    assert evidence.saved() == post
    assert frappe.local.cache == ({KEY: {EMAIL: cache}} if where == "local" else {})


def test_local_cache_does_not_hide_contradictory_redis_value(evidence):
    evidence.linked()
    evidence.frappe.local.cache[KEY] = {EMAIL: CACHE}
    evidence.frappe.cache.execute_command.return_value = pickle.dumps({})
    assert evidence.saved() is None


def test_malformed_local_cache_bucket_denies(evidence):
    evidence.frappe.local.cache[KEY] = []
    assert evidence.empty() is False
    assert evidence.frappe.local.cache == {KEY: []}


@pytest.mark.parametrize("wire", [b"bad serialization", ConnectionError()])
def test_unreadable_redis_evidence_denies(evidence, wire):
    if isinstance(wire, Exception):
        evidence.frappe.cache.execute_command.side_effect = wire
    else:
        evidence.frappe.cache.execute_command.return_value = wire
    assert evidence.empty() is False


@pytest.mark.parametrize("when", ["before", "during"])
@pytest.mark.parametrize("drift", ["actor", "sid", "writer", "transaction"])
def test_writer_session_and_transaction_drift_deny(evidence, when, drift):
    def change():
        if drift == "actor":
            evidence.frappe.session.user = "other"
        elif drift == "sid":
            evidence.frappe.session.sid = "other"
        elif drift == "writer":
            evidence.frappe.db._conn = Mock()
        else:
            evidence.tx[0] = ("REPEATABLE-READ", 0, 0)
    if when == "before":
        change()
    else:
        def read(*_):
            change()
            return None
        evidence.frappe.cache.execute_command.side_effect = read
    assert evidence.empty() is False
