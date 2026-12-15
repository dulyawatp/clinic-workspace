"""Private v2 registry I/O; no hook, edit authority or transaction ownership.

Use one instance per qualified outer transaction on its pinned writer connection.
Caller locks Contact first and fences writer identity, isolation, connection and
transaction lifecycle, and current schema (including temporary table shadowing).
All registry writers must honor the exclusive witness protocol. Caller supplies
independent site/restore continuity, authentic key provenance, DB-equivalent
tokens and exact evidence from locked facts. Session flags do not prove any of
those facts, nor that the connection still belongs to the same transaction.

Locks must survive until caller commit or rollback. Do not upgrade from worker
shared locks into registration. On any store failure roll back the entire outer
transaction, never continue or replay. No implicit initialization or recovery.
"""

from clinic_ui.core.staff_contact_membership import (
    _LIMIT,
    _MISSES,
    _UNAVAILABLE,
    _Keys,
    _Row,
    _State,
    _Witness,
    _add,
    _fingerprints,
    _fixed,
    _positive_u64,
    _resolve,
    _verified,
)
from clinic_ui.core.staff_contact_schema import BINDING_TABLE, WITNESS_TABLE
from clinic_ui.core.staff_contact_sync import _Binding

_STATUS = "SELECT @@session.in_transaction, @@session.autocommit"
_WITNESS = f"""
SELECT scope, schema_version, key_version, generation, binding_count, mac
FROM `{WITNESS_TABLE}` WHERE scope = %s LIMIT 2
"""
_COLUMNS = "scope, user_token, email_token, contact_token, state, user_exact, contact_exact, child_exact, email_exact"
_ROWS = f"""
SELECT {_COLUMNS} FROM `{BINDING_TABLE}` FORCE INDEX (PRIMARY)
WHERE scope = %s ORDER BY user_token LIMIT %s
"""
_INSERT = f"""
INSERT INTO `{BINDING_TABLE}` ({_COLUMNS})
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
_UPDATE = f"""
UPDATE `{WITNESS_TABLE}` SET generation = %s, binding_count = %s, mac = %s
WHERE scope = %s AND schema_version = %s AND key_version = %s AND generation = %s
  AND binding_count = %s AND mac = %s
"""
_SHARED = "LOCK IN SHARE MODE"
_EXCLUSIVE = "FOR UPDATE"


class _ContactStoreUnavailable(RuntimeError):
    """Caller must roll back; no failure detail is safe to expose here."""


def _fields(row, size):
    if type(row) is not tuple or len(row) != size:
        raise ValueError
    return row


def _witness(raw):
    scope, schema, key_version, generation, count, mac = _fields(raw, 6)
    if (
        not _fixed(scope) or type(schema) is not int or not _positive_u64(key_version)
        or not _positive_u64(generation) or type(count) is not int or not 0 <= count <= _LIMIT
        or not _fixed(mac)
    ):
        raise ValueError
    return _Witness(scope, schema, key_version, generation, count, mac)


def _row(raw, scope):
    stored_scope, user, email, contact, state, *exact = _fields(raw, 9)
    if (
        not all(_fixed(value) for value in (stored_scope, user, email, contact, *exact))
        or stored_scope != scope or type(state) is not bytes or state != _State.BOUND.value
    ):
        raise ValueError
    return _Row(_Keys(user, email, contact), _State.BOUND, *exact)


class _ContactStore:
    """Adapter for a qualified DB-API tuple cursor; never reconnects."""

    def __init__(self, connection, *, scope, key_version, key, continuity):
        self._connection = connection
        self._scope = scope
        self._key_version = key_version
        self._key = key
        self._continuity = continuity
        self._failed = False

    def _execute(self, sql, params=(), *, read=False):
        cursor = self._connection.cursor()
        try:
            cursor.execute(sql, params)
            if read:
                rows = cursor.fetchall()
                if type(rows) not in (tuple, list):
                    raise ValueError
                return rows
            if type(count := cursor.rowcount) is not int or count != 1:
                raise ValueError
        finally:
            cursor.close()

    def _require_transaction(self):
        rows = self._execute(_STATUS, read=True)
        if len(rows) != 1:
            raise ValueError
        active, autocommit = _fields(rows[0], 2)
        if type(active) is not int or active != 1 or type(autocommit) is not int or autocommit != 0:
            raise ValueError

    def _locked(self, lock):
        self._require_transaction()
        witnesses = self._execute(_WITNESS + lock, (self._scope,), read=True)
        if len(witnesses) != 1:
            raise ValueError
        witness = _witness(witnesses[0])
        if witness.scope != self._scope or witness.key_version != self._key_version:
            raise ValueError
        raw_rows = self._execute(_ROWS + lock, (self._scope, _LIMIT + 1), read=True)
        if len(raw_rows) > _LIMIT:
            raise ValueError
        rows = tuple(_row(raw, self._scope) for raw in raw_rows)
        self._require_transaction()
        return rows, witness

    def _run(self, operation, *, keys, evidence, lock, **options):
        if not self._failed:
            try:
                if (
                    self._continuity is not True or not _fixed(self._scope)
                    or not _fixed(self._key) or not _positive_u64(self._key_version)
                ):
                    raise ValueError
                rows, witness = self._locked(lock)
                return operation(
                    rows=rows, witness=witness, scope=self._scope, key_version=self._key_version,
                    key=self._key, continuity=self._continuity, keys=keys, evidence=evidence,
                    **options,
                )
            except Exception:
                self._failed = True
        # Outside except: never retain driver diagnostics or internal row data.
        raise _ContactStoreUnavailable("staff Contact membership unavailable; caller must roll back") from None

    def _resolve_worker(self, *, keys, evidence=None):
        """Return only proved C1 lookup inputs, not permission to sync."""
        return self._run(self._worker_hits, keys=keys, evidence=evidence, lock=_SHARED)

    @staticmethod
    def _worker_hits(**inputs):
        hits = _resolve(**inputs)
        if hits is _UNAVAILABLE:
            raise ValueError
        return hits

    def _review_existing(self, *, keys, evidence):
        """Require exact existing binding under exclusive locks, without writes."""
        return self._run(self._existing_binding, keys=keys, evidence=evidence, lock=_EXCLUSIVE)

    @staticmethod
    def _existing_binding(**inputs):
        hits = _resolve(**inputs)
        if type(hits[0]) is not _Binding:
            raise ValueError
        return hits[0]

    def _lock_profile(self):
        """Hold the authenticated exclusive current set before any User lock."""
        return self._run(self._profile_snapshot, keys=None, evidence=None, lock=_EXCLUSIVE)

    @staticmethod
    def _profile_snapshot(*, keys, evidence, **registry):
        if not _verified(**registry):
            raise ValueError
        return registry["rows"], registry["witness"]

    def _review_profile(self, *, keys, evidence, expected):
        """Classify only exact retention or a proved miss on the pinned set."""
        return self._run(
            self._profile_hits, keys=keys, evidence=evidence, lock=_EXCLUSIVE, expected=expected,
        )

    @staticmethod
    def _profile_hits(*, expected, **inputs):
        if (inputs["rows"], inputs["witness"]) != expected:
            raise ValueError
        hits = _resolve(**inputs)
        # A negative lookup alone does not prove the intended mapping.
        if hits is _UNAVAILABLE or (
            hits is _MISSES and _fingerprints(inputs["key"], inputs["witness"], inputs["evidence"]) is None
        ):
            raise ValueError
        return hits

    def _enroll(self, *, keys, evidence, expected=None, before_insert=None, fence=None):
        """Stage exactly one new binding; caller decides whether to commit."""
        return self._run(
            self._insert_successor, keys=keys, evidence=evidence, lock=_EXCLUSIVE,
            expected=expected, before_insert=before_insert, fence=fence,
        )

    def _insert_successor(self, *, expected, before_insert, fence, **inputs):
        if expected is not None and (inputs["rows"], inputs["witness"]) != expected:
            raise ValueError
        proposal = _add(**inputs)
        if proposal is None:
            raise ValueError
        expected_rows, successor = proposal
        added = next(row for row in expected_rows if row.keys == inputs["keys"])
        prior = inputs["witness"]
        if before_insert is not None:
            before_insert()
        self._execute(_INSERT, (
            prior.scope, added.keys.user, added.keys.email, added.keys.contact, added.state.value,
            added.user_exact, added.contact_exact, added.child_exact, added.email_exact,
        ))
        if fence is not None:
            fence()
        self._require_transaction()
        self._execute(_UPDATE, (
            successor.generation, successor.count, successor.mac,
            prior.scope, prior.schema, prior.key_version, prior.generation, prior.count, prior.mac,
        ))
        if fence is not None:
            fence()
        if self._locked(_EXCLUSIVE) != proposal:
            raise ValueError
        return proposal
