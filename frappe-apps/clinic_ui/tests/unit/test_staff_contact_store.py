import hmac
import struct
from dataclasses import replace
from importlib.util import find_spec

import pytest

from clinic_ui.core.staff_contact_membership import _Evidence, _Keys
from clinic_ui.core.staff_contact_sync import (
    _Binding,
    _Lookup,
    _Protection,
    _Scope,
    _classify_scope,
)

_SCOPE = b"s" * 32
_KEY = b"k" * 32
_KEY_VERSION = 7
_DOMAIN = b"clinic_ui.staff_contact_membership.v2/"
_KEYS = _Keys(b"a" * 32, b"b" * 32, b"c" * 32)
_NEW_KEYS = _Keys(b"m" * 32, b"n" * 32, b"o" * 32)
_EVIDENCE = _Evidence(_Binding("u", "created-u", "c", "created-c"), "a@invalid", "a@invalid", "child", "then")
_NEW_EVIDENCE = _Evidence(
    _Binding("new-u", "created-new-u", "new-c", "created-new-c"),
    "new@invalid", "new@invalid", "new-child", "later",
)
_SECRET = "synthetic driver detail must not escape"

_STATUS = "SELECT @@session.in_transaction, @@session.autocommit"
_WITNESS = (
    "SELECT scope, schema_version, key_version, generation, binding_count, mac "
    "FROM `clinic_ui_staff_contact_witness` WHERE scope = %s LIMIT 2"
)
_ROWS = (
    "SELECT scope, user_token, email_token, contact_token, state, user_exact, contact_exact, "
    "child_exact, email_exact FROM `clinic_ui_staff_contact_binding` FORCE INDEX (PRIMARY) "
    "WHERE scope = %s ORDER BY user_token LIMIT %s"
)
_INSERT = (
    "INSERT INTO `clinic_ui_staff_contact_binding` "
    "(scope, user_token, email_token, contact_token, state, user_exact, contact_exact, child_exact, email_exact) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
_UPDATE = (
    "UPDATE `clinic_ui_staff_contact_witness` SET generation = %s, binding_count = %s, mac = %s "
    "WHERE scope = %s AND schema_version = %s AND key_version = %s AND generation = %s "
    "AND binding_count = %s AND mac = %s"
)


def _raw_row(keys, evidence):
    binding = evidence.binding
    exact = []
    for domain, parts in (
        (b"user", [binding.user_name, binding.user_creation]),
        (b"contact", [binding.contact_name, binding.contact_creation]),
        (b"email-child", [evidence.child_name, evidence.child_creation]),
        (b"email-spelling", [evidence.child_email]),
    ):
        wire = b"".join(len(p.encode()).to_bytes(8, "big") + p.encode() for p in parts)
        exact.append(hmac.digest(_KEY, _DOMAIN + domain + b"\x00" + _SCOPE + struct.pack(">Q", 7) + wire, "sha256"))
    return (_SCOPE, keys.user, keys.email, keys.contact, b"\x01", *exact)


_ROW = _raw_row(_KEYS, _EVIDENCE)
_NEW_ROW = _raw_row(_NEW_KEYS, _NEW_EVIDENCE)


def _signed(rows, generation=4):
    wire = _DOMAIN + b"witness\x00" + _SCOPE + struct.pack(">BQQQ", 2, 7, generation, len(rows))
    wire += b"".join(b"".join(row[1:]) for row in rows)
    return (_SCOPE, 2, 7, generation, len(rows), hmac.digest(_KEY, wire, "sha256"))


class _Cursor:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, params):
        self.connection.calls.append((" ".join(sql.split()), params))
        result = next(self.connection.responses, AssertionError("unexpected query"))
        if isinstance(result, Exception):
            raise result
        if type(result) is not list:
            self.rowcount = result
            self.connection.pending.append(self.connection.calls[-1])
        else:
            self.rows = result

    def fetchall(self):
        return self.rows

    def close(self):
        self.connection.closed += 1


class _Connection:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []
        self.pending = []
        self.closed = 0
        self.rollbacks = 0

    def cursor(self):
        return _Cursor(self)

    def rollback(self):
        self.rollbacks += 1
        self.pending.clear()


def _module():
    assert find_spec("clinic_ui.runtime.staff_contact_store") is not None, "private Contact store missing"
    from clinic_ui.runtime import staff_contact_store

    return staff_contact_store


def _store(db, *, continuity=True):
    return _module()._ContactStore(db, scope=_SCOPE, key_version=_KEY_VERSION, key=_KEY, continuity=continuity)


def _c1(hits, binding, email, *, is_insert=False):
    name_hit, email_hit, reverse_hit = hits
    return _classify_scope(
        method="frappe.core.doctype.user.user.create_contact", native_job=True, protection=_Protection.PROTECTED,
        serialized_membership=True, queued_name=binding.user_name, queued_email=email,
        candidate_name=binding.contact_name, candidate_creation=binding.contact_creation,
        is_insert=is_insert, name_hit=name_hit, email_hit=email_hit, reverse_hit=reverse_hit,
    ).scope


def _status(result=(1, 0)):
    return [result]


def _reads(witness, rows, *, final_status=(1, 0)):
    return [_status(), witness, rows, _status(final_status)]


def _read_calls(lock):
    return [(_STATUS, ()), (_WITNESS + lock, (_SCOPE,)), (_ROWS + lock, (_SCOPE, 1025)), (_STATUS, ())]


def test_worker_locks_witness_then_full_primary_scope_on_supplied_connection():
    db = _Connection(_reads([_signed([_ROW])], [_ROW]))
    hits = _store(db)._resolve_worker(keys=_KEYS, evidence=_EVIDENCE)
    assert all(hit is _EVIDENCE.binding for hit in hits)
    assert _c1(hits, _EVIDENCE.binding, _EVIDENCE.email) is _Scope.PROTECTED
    assert db.calls == _read_calls(" LOCK IN SHARE MODE")
    assert db.closed == len(db.calls)
    assert db.pending == []


def test_signed_empty_scope_supplies_three_proved_misses_to_c1():
    hits = _store(_Connection(_reads([_signed([])], [])))._resolve_worker(keys=_KEYS)
    assert hits == (_Lookup.MISS,) * 3
    assert _c1(hits, _EVIDENCE.binding, _EVIDENCE.email, is_insert=True) is _Scope.BYPASS


def test_profile_prelock_rejects_unauthenticated_set_before_review():
    db = _Connection(_reads([_signed([])], [_ROW]))
    _failure(_store(db)._lock_profile)
    assert db.calls == _read_calls(" FOR UPDATE") and db.pending == []


def test_profile_review_rejects_signed_set_drift_even_with_same_exact_binding():
    db = _Connection(
        _reads([_signed([_ROW])], [_ROW])
        + _reads([_signed([_ROW, _NEW_ROW], generation=5)], [_ROW, _NEW_ROW]),
    )
    store = _store(db)
    expected = store._lock_profile()
    _failure(lambda: store._review_profile(keys=_KEYS, evidence=_EVIDENCE, expected=expected))
    assert db.calls == _read_calls(" FOR UPDATE") * 2 and db.pending == []


def test_profile_miss_does_not_authorize_missing_exact_mapping():
    db = _Connection(_reads([_signed([])], []) * 2)
    store = _store(db)
    expected = store._lock_profile()
    _failure(lambda: store._review_profile(keys=_KEYS, evidence=None, expected=expected))
    assert db.pending == []


def _failure(operation):
    with pytest.raises(_module()._ContactStoreUnavailable, match="caller must roll back") as caught:
        operation()
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert _SECRET not in repr(caught.value)


@pytest.mark.parametrize("keys,evidence", [
    (replace(_KEYS, contact=_NEW_KEYS.contact), _EVIDENCE),
    (_KEYS, replace(_EVIDENCE, child_creation="changed")),
    (_KEYS, None),
    (None, None),
])
def test_worker_unresolved_evidence_cannot_supply_c1_misses(keys, evidence):
    db = _Connection(_reads([_signed([_ROW])], [_ROW]))
    _failure(lambda: _store(db)._resolve_worker(keys=keys, evidence=evidence))
    assert _c1((None, None, None), _EVIDENCE.binding, _EVIDENCE.email) is _Scope.BLOCKED
    assert db.pending == []


@pytest.mark.parametrize("status", [(0, 0), (1, 1), (True, False), ("1", "0"), (1, 0, 0), None])
def test_inactive_autocommit_or_malformed_status_refuses_before_membership(status):
    db = _Connection([_status(status)])
    _failure(lambda: _store(db)._resolve_worker(keys=_KEYS))
    assert db.calls == [(_STATUS, ())]


@pytest.mark.parametrize("status", [(0, 0), (1, 1)])
def test_worker_refuses_lost_transaction_after_valid_locked_reads(status):
    db = _Connection(_reads([_signed([_ROW])], [_ROW], final_status=status))
    store = _store(db)
    _failure(lambda: store._resolve_worker(keys=_KEYS, evidence=_EVIDENCE))
    assert db.calls == _read_calls(" LOCK IN SHARE MODE")
    assert db.pending == []
    assert db.rollbacks == 0
    _failure(lambda: store._resolve_worker(keys=_KEYS, evidence=_EVIDENCE))
    _failure(lambda: store._enroll(keys=_NEW_KEYS, evidence=_NEW_EVIDENCE))
    assert db.calls == _read_calls(" LOCK IN SHARE MODE")


@pytest.mark.parametrize("continuity", [None, False, 1])
def test_absent_independent_continuity_never_reads_membership(continuity):
    db = _Connection([])
    _failure(lambda: _store(db, continuity=continuity)._enroll(keys=_KEYS, evidence=_EVIDENCE))
    assert db.calls == []


@pytest.mark.parametrize("witness,rows", [
    ([], []),
    ([_signed([])] * 2, []),
    ([_signed([]) + (b"extra",)], []),
    ([(_SCOPE, 1, *_signed([])[2:])], []),
    ([(_SCOPE, 2, 7, True, *_signed([])[4:])], []),
    ([(_SCOPE, 2, 7, 4, False, _signed([])[5])], []),
    ([(_SCOPE, 2, 7, 4, 0, bytearray(_signed([])[5]))], []),
    ([_signed([_ROW])], []),
    ([_signed([])], [_ROW] * 1025),
    ([_signed([_ROW, _ROW])], [_ROW, _ROW]),
    ([_signed([_NEW_ROW, _ROW])], [_NEW_ROW, _ROW]),
    ([_signed([_ROW])], [(b"z" * 32, *_ROW[1:])]),
    ([_signed([_ROW])], [(*_ROW[:4], bytearray(b"\x01"), *_ROW[5:])]),
    ([_signed([_ROW])], [(*_ROW[:-1], memoryview(_ROW[-1]))]),
    ([_signed([_ROW])], [_ROW[:-1]]),
    ([_signed([_ROW])], [(*_ROW[:-1], b"x" * 32)]),
    ([_signed([])], RuntimeError(_SECRET)),
])
def test_unavailable_or_corrupt_membership_does_not_return_misses(witness, rows):
    db = _Connection(_reads(witness, rows))
    _failure(lambda: _store(db)._resolve_worker(keys=_NEW_KEYS))
    assert db.pending == []
    assert db.closed == len(db.calls)


def test_existing_review_is_exclusive_and_does_not_enroll():
    db = _Connection(_reads([_signed([_ROW])], [_ROW]))
    assert _store(db)._review_existing(keys=_KEYS, evidence=_EVIDENCE) is _EVIDENCE.binding
    assert db.calls == _read_calls(" FOR UPDATE")
    assert db.pending == []


def test_existing_review_does_not_return_a_miss_as_edit_evidence():
    db = _Connection(_reads([_signed([_ROW])], [_ROW]))
    _failure(lambda: _store(db)._review_existing(keys=_NEW_KEYS, evidence=_NEW_EVIDENCE))
    assert db.calls == _read_calls(" FOR UPDATE")


@pytest.mark.parametrize("keys,evidence", [
    (_KEYS, _EVIDENCE),
    (_NEW_KEYS, replace(_NEW_EVIDENCE, child_name="child", child_creation="then")),
])
def test_enrollment_rejects_existing_binding_and_reused_child(keys, evidence):
    db = _Connection(_reads([_signed([_ROW])], [_ROW]))
    _failure(lambda: _store(db)._enroll(keys=keys, evidence=evidence))
    assert db.calls == _read_calls(" FOR UPDATE")


def test_enrollment_inserts_one_row_uses_exact_prior_witness_and_reads_back_locked_successor():
    prior = _signed([_ROW])
    successor = _signed([_ROW, _NEW_ROW], generation=5)
    db = _Connection([*_reads([prior], [_ROW]), 1, _status(), 1, *_reads([successor], [_ROW, _NEW_ROW])])
    _store(db)._enroll(keys=_NEW_KEYS, evidence=_NEW_EVIDENCE)
    assert db.calls == [
        *_read_calls(" FOR UPDATE"),
        (_INSERT, _NEW_ROW), (_STATUS, ()),
        (_UPDATE, (5, 2, successor[-1], *prior)),
        *_read_calls(" FOR UPDATE"),
    ]
    assert len(db.pending) == 2
    assert db.rollbacks == 0
    assert db.closed == len(db.calls)


@pytest.mark.parametrize("fault,final_status", [
    ("different-signed-set", (1, 0)),
    ("inactive", (0, 0)),
    ("autocommit", (1, 1)),
])
def test_enrollment_requires_exact_signed_successor_and_active_final_status(fault, final_status):
    prior = _signed([_ROW])
    expected = _signed([_ROW, _NEW_ROW], generation=5)
    rows = [_ROW, _NEW_ROW]
    witness = expected
    if fault == "different-signed-set":
        other_evidence = replace(_NEW_EVIDENCE, child_creation="different incarnation")
        rows = [_ROW, _raw_row(_NEW_KEYS, other_evidence)]
        witness = _signed(rows, generation=5)
        assert witness[:5] == expected[:5]
        assert witness[5] != expected[5]
        other_db = _Connection(_reads([witness], rows))
        assert _store(other_db)._resolve_worker(keys=_NEW_KEYS, evidence=other_evidence) == (
            other_evidence.binding,
        ) * 3

    db = _Connection([
        *_reads([prior], [_ROW]), 1, _status(), 1,
        *_reads([witness], rows, final_status=final_status),
    ])
    store = _store(db)
    _failure(lambda: store._enroll(keys=_NEW_KEYS, evidence=_NEW_EVIDENCE))
    writes = [(_INSERT, _NEW_ROW), (_UPDATE, (5, 2, expected[5], *prior))]
    expected_calls = [*_read_calls(" FOR UPDATE"), writes[0], (_STATUS, ()), writes[1], *_read_calls(" FOR UPDATE")]
    assert db.calls == expected_calls
    assert db.pending == writes
    assert db.rollbacks == 0
    _failure(lambda: store._enroll(keys=_NEW_KEYS, evidence=_NEW_EVIDENCE))
    _failure(lambda: store._resolve_worker(keys=_KEYS, evidence=_EVIDENCE))
    assert db.calls == expected_calls
    db.rollback()
    assert db.pending == []
    assert db.rollbacks == 1


@pytest.mark.parametrize("after_read,statement_count", [
    ([0], 1),
    ([True], 1),
    ([RuntimeError(_SECRET)], 1),
    ([1, _status((0, 0))], 2),
    ([1, _status(), 0], 3),
    ([1, _status(), 2], 3),
    ([1, _status(), RuntimeError(_SECRET)], 3),
    ([1, _status(), 1, *_reads([_signed([_ROW, _NEW_ROW], 5)], [_ROW])], 7),
    ([1, _status(), 1, *_reads([_signed([_ROW, _NEW_ROW], 6)], [_ROW, _NEW_ROW])], 7),
])
def test_uncertain_write_or_readback_requires_caller_rollback_never_replays(after_read, statement_count):
    db = _Connection([*_reads([_signed([_ROW])], [_ROW]), *after_read])
    store = _store(db)
    _failure(lambda: store._enroll(keys=_NEW_KEYS, evidence=_NEW_EVIDENCE))
    assert len(db.calls) == 4 + statement_count
    assert db.rollbacks == 0
    _failure(lambda: store._enroll(keys=_NEW_KEYS, evidence=_NEW_EVIDENCE))
    _failure(lambda: store._resolve_worker(keys=_KEYS, evidence=_EVIDENCE))
    assert len(db.calls) == 4 + statement_count
    db.rollback()
    assert db.pending == []
    assert db.rollbacks == 1
