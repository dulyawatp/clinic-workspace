"""Private exact-key persistence for immutable Cashier billing snapshots.

The caller supplies the existing request DB-API connection and owns the outer
transaction. This adapter uses only savepoints, exact-key insert/re-read and an
exact-recipient lookup; it never commits, lists, shares or exports records.
"""

from dataclasses import dataclass
from hashlib import sha256
import json

from clinic_ui.core.cashier_billing_handoff import (
    BillingHandoff,
    BillingHandoffError,
    BillingHandoffRow,
    cashier_projection,
    validate_handoff,
)

_SAVEPOINT = "SAVEPOINT clinic_ui_cashier_handoff"
_ROLLBACK_SAVEPOINT = "ROLLBACK TO SAVEPOINT clinic_ui_cashier_handoff"
_RELEASE_SAVEPOINT = "RELEASE SAVEPOINT clinic_ui_cashier_handoff"
_INSERT = """
INSERT INTO `tabClinic UI Cashier Billing Handoff`
    (name, idempotency_key, site, company, appointment_number, source_revision,
     event_id, source_event, producer_user, recipient_user, recipient_role_code,
     payload_fingerprint, payload_json, binding_key, owner, creation, modified, modified_by,
     docstatus, idx)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
        UTC_TIMESTAMP(6), UTC_TIMESTAMP(6), %s, 0, 0)
"""
_SELECT_COLUMNS = """
SELECT name, idempotency_key, site, company, appointment_number,
       source_revision, event_id, source_event, producer_user, recipient_user,
       recipient_role_code, payload_fingerprint, payload_json, binding_key
FROM `tabClinic UI Cashier Billing Handoff`
"""
_SELECT_KEY = _SELECT_COLUMNS + " WHERE name = BINARY %s LIMIT 2 FOR UPDATE"
_SELECT_RECIPIENT = _SELECT_COLUMNS + """
WHERE name = BINARY %s AND site = BINARY %s AND company = BINARY %s
  AND appointment_number = BINARY %s AND recipient_user = BINARY %s
LIMIT 2
"""
_SELECT_BINDING = _SELECT_COLUMNS + """
WHERE binding_key = BINARY %s LIMIT 2 FOR UPDATE
"""
_SELECT_VISIT_BINDINGS = """
SELECT name, site, company, appointment_number, recipient_user, recipient_role_code
FROM `tabClinic UI Cashier Billing Handoff`
WHERE site = BINARY %s AND appointment_number = BINARY %s
  AND recipient_user = BINARY %s AND recipient_role_code = BINARY 'CAS'
LIMIT 2
"""
_SELECT_SHARED_QUEUE = """
SELECT name
FROM `tabClinic UI Cashier Billing Handoff`
WHERE site = BINARY %s AND company = BINARY %s
  AND recipient_user = BINARY %s AND recipient_role_code = BINARY 'CAS_SHARED'
ORDER BY appointment_number ASC, name ASC
LIMIT 51
"""
_SELECT_SHARED_VISIT = _SELECT_COLUMNS + """
WHERE site = BINARY %s AND company = BINARY %s
  AND appointment_number = BINARY %s
  AND recipient_user = BINARY %s
  AND recipient_role_code = BINARY 'CAS_SHARED'
LIMIT 2
"""
_PAYLOAD_KEYS = {
    "site", "company", "appointment_number", "source_revision", "event_id",
    "source_event", "producer_user", "recipient_user", "recipient_role_code",
    "idempotency_key", "payload_fingerprint", "rows",
}
_ROW_KEYS = {
    "source_ref", "item_ref", "kind", "service_display", "quantity",
    "billing_status_at_snapshot", "state",
}
_RECIPIENT_KEYS = {"user", "role_code", "site", "company", "authorized"}


class BillingHandoffStoreUnavailable(RuntimeError):
    """Private store failure without DB, binding or payload details."""


class BillingHandoffStoreRollbackUncertain(BillingHandoffStoreUnavailable):
    """The adapter could not prove its partial insert was rolled back."""


class BillingHandoffConflict(RuntimeError):
    """The idempotency key exists with a conflicting immutable payload."""


@dataclass(frozen=True)
class StoredBillingHandoff:
    handoff: BillingHandoff
    outcome: str


def _unavailable():
    raise BillingHandoffStoreUnavailable("billing handoff store unavailable") from None


def _binding_key(handoff):
    parts = (
        handoff.site,
        handoff.company,
        handoff.appointment_number,
        handoff.recipient_user,
    )
    return sha256(
        (
            "\0".join(("CAS_SHARED", *parts))
            if handoff.recipient_role_code == "CAS_SHARED"
            else "\0".join(parts)
        ).encode("utf-8")
    ).hexdigest()


def _canonical_payload(handoff):
    return json.dumps(
        {
            "site": handoff.site,
            "company": handoff.company,
            "appointment_number": handoff.appointment_number,
            "source_revision": handoff.source_revision,
            "event_id": handoff.event_id,
            "source_event": handoff.source_event,
            "producer_user": handoff.producer_user,
            "recipient_user": handoff.recipient_user,
            "recipient_role_code": handoff.recipient_role_code,
            "idempotency_key": handoff.idempotency_key,
            "payload_fingerprint": handoff.payload_fingerprint,
            "rows": [
                {
                    "source_ref": row.source_ref,
                    "item_ref": row.item_ref,
                    "kind": row.kind,
                    "service_display": row.service_display,
                    "quantity": row.quantity,
                    "billing_status_at_snapshot": row.billing_status_at_snapshot,
                    "state": row.state,
                    **({"stock_uom": row.stock_uom} if row.kind == "medication" else {}),
                }
                for row in handoff.rows
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _decode_handoff(payload_json):
    try:
        payload = json.loads(payload_json)
        if not isinstance(payload, dict) or set(payload) != _PAYLOAD_KEYS:
            _unavailable()
        if not isinstance(payload["rows"], list):
            _unavailable()
        rows = []
        for row in payload["rows"]:
            if not isinstance(row, dict):
                _unavailable()
            keys = _ROW_KEYS | {"stock_uom"} if row.get("kind") == "medication" else _ROW_KEYS
            if set(row) != keys:
                _unavailable()
            rows.append(BillingHandoffRow(**row))
        handoff = BillingHandoff(
            site=payload["site"],
            company=payload["company"],
            appointment_number=payload["appointment_number"],
            source_revision=payload["source_revision"],
            event_id=payload["event_id"],
            source_event=payload["source_event"],
            producer_user=payload["producer_user"],
            recipient_user=payload["recipient_user"],
            recipient_role_code=payload["recipient_role_code"],
            idempotency_key=payload["idempotency_key"],
            payload_fingerprint=payload["payload_fingerprint"],
            rows=tuple(rows),
        )
        validate_handoff(handoff)
        if (
            any(row.kind in ("medication", "procedure") for row in rows)
            and payload_json != _canonical_payload(handoff)
        ):
            _unavailable()
        return handoff
    except BillingHandoffStoreUnavailable:
        raise
    except Exception:
        _unavailable()


def _row_handoff(row):
    if (
        type(row) is not tuple
        or len(row) != 14
        or not isinstance(row[12], str)
    ):
        _unavailable()
    handoff = _decode_handoff(row[12])
    expected = (
        handoff.idempotency_key,
        handoff.site,
        handoff.company,
        handoff.appointment_number,
        handoff.source_revision,
        handoff.event_id,
        handoff.source_event,
        handoff.producer_user,
        handoff.recipient_user,
        handoff.recipient_role_code,
        handoff.payload_fingerprint,
    )
    if (
        row[0] != handoff.idempotency_key
        or row[1:12] != expected
        or row[13] != _binding_key(handoff)
    ):
        _unavailable()
    return handoff


class BillingHandoffStore:
    """Use a caller-owned connection and never commit the request transaction."""

    def __init__(self, connection):
        self._connection = connection

    def _execute(self, sql, params=(), *, read=False):
        try:
            cursor = self._connection.cursor()
            try:
                cursor.execute(sql, params)
                rows = cursor.fetchall() if read else None
                return cursor.rowcount, rows
            finally:
                cursor.close()
        except BillingHandoffStoreUnavailable:
            raise
        except Exception:
            _unavailable()

    def _read_key(self, idempotency_key):
        count, rows = self._execute(
            _SELECT_KEY, (idempotency_key,), read=True
        )
        if (
            type(count) is not int
            or count not in (0, 1)
            or not isinstance(rows, (list, tuple))
            or len(rows) != count
        ):
            _unavailable()
        return None if count == 0 else _row_handoff(rows[0])

    def _read_binding(self, binding_key):
        count, rows = self._execute(_SELECT_BINDING, (binding_key,), read=True)
        if (
            type(count) is not int
            or count not in (0, 1)
            or not isinstance(rows, (list, tuple))
            or len(rows) != count
        ):
            _unavailable()
        return None if count == 0 else _row_handoff(rows[0])

    def _rollback_savepoint(self):
        try:
            self._execute(_ROLLBACK_SAVEPOINT)
        except Exception:
            raise BillingHandoffStoreRollbackUncertain(
                "billing handoff rollback uncertain"
            ) from None

    def _release_savepoint(self):
        try:
            self._execute(_RELEASE_SAVEPOINT)
        except Exception:
            self._rollback_savepoint()
            _unavailable()

    @staticmethod
    def _same_payload(existing, incoming, incoming_json):
        return (
            existing.idempotency_key == incoming.idempotency_key
            and existing.payload_fingerprint == incoming.payload_fingerprint
            and _canonical_payload(existing) == incoming_json
        )

    def create_or_replay(self, handoff):
        """Insert exactly once, re-read duplicate/uncertain outcomes, never update."""
        if type(handoff) is not BillingHandoff:
            _unavailable()
        try:
            validate_handoff(handoff)
            payload_json = _canonical_payload(handoff)
        except Exception:
            _unavailable()
        try:
            self._execute(_SAVEPOINT)
        except Exception:
            _unavailable()
        insert_params = (
            handoff.idempotency_key,
            handoff.idempotency_key,
            handoff.site,
            handoff.company,
            handoff.appointment_number,
            handoff.source_revision,
            handoff.event_id,
            handoff.source_event,
            handoff.producer_user,
            handoff.recipient_user,
            handoff.recipient_role_code,
            handoff.payload_fingerprint,
            payload_json,
            _binding_key(handoff),
            handoff.producer_user,
            handoff.producer_user,
        )
        try:
            _count, _ = self._execute(_INSERT, insert_params)
        except BillingHandoffStoreUnavailable:
            try:
                persisted = self._read_key(handoff.idempotency_key)
                if persisted is None:
                    persisted = self._read_binding(_binding_key(handoff))
            except Exception:
                self._rollback_savepoint()
                _unavailable()
            if persisted is None:
                self._rollback_savepoint()
                _unavailable()
            if not self._same_payload(persisted, handoff, payload_json):
                self._release_savepoint()
                raise BillingHandoffConflict(
                    "billing handoff idempotency conflict"
                ) from None
            self._release_savepoint()
            return StoredBillingHandoff(persisted, "replayed")

        try:
            persisted = self._read_key(handoff.idempotency_key)
        except Exception:
            self._rollback_savepoint()
            _unavailable()
        if persisted is None:
            self._rollback_savepoint()
            _unavailable()
        if not self._same_payload(persisted, handoff, payload_json):
            self._rollback_savepoint()
            raise BillingHandoffConflict(
                "billing handoff idempotency conflict"
            ) from None
        self._release_savepoint()
        return StoredBillingHandoff(persisted, "created")

    def read_for_recipient(self, idempotency_key, appointment_number, recipient):
        """Return one sanitized projection after an exact recipient-bound lookup.

        The caller must create ``recipient`` from a fresh native server-side
        session/role/policy check; this adapter never accepts a caller-facing
        permission flag or performs generic DocType/list reads.
        """
        if (
            not isinstance(recipient, dict)
            or set(recipient) != _RECIPIENT_KEYS
            or recipient.get("authorized") is not True
            or recipient.get("role_code") != "CAS"
            or not isinstance(idempotency_key, str)
            or not isinstance(appointment_number, str)
        ):
            return None
        params = (
            idempotency_key,
            recipient["site"],
            recipient["company"],
            appointment_number,
            recipient["user"],
        )
        count, rows = self._execute(_SELECT_RECIPIENT, params, read=True)
        if (
            type(count) is not int
            or count not in (0, 1)
            or not isinstance(rows, (list, tuple))
            or len(rows) != count
        ):
            _unavailable()
        if count == 0:
            return None
        handoff = _row_handoff(rows[0])
        try:
            return cashier_projection(handoff, recipient)
        except BillingHandoffError:
            return None

    def read_unique_visit_handoff(self, site, appointment_number, recipient_user):
        """Resolve a visit without requiring the internal idempotency key.

        Ambiguous snapshots fail closed. The caller must freshly authorize the
        returned binding before using it to create a public projection.
        """
        if not all(
            isinstance(value, str) and value
            for value in (site, appointment_number, recipient_user)
        ):
            return None
        count, rows = self._execute(
            _SELECT_VISIT_BINDINGS,
            (site, appointment_number, recipient_user),
            read=True,
        )
        if (
            type(count) is not int
            or count not in (0, 1)
            or not isinstance(rows, (list, tuple))
            or len(rows) != count
        ):
            return None
        if count == 0:
            return None
        binding = rows[0]
        if (
            type(binding) is not tuple
            or len(binding) != 6
            or binding[1] != site
            or binding[3] != appointment_number
            or binding[4] != recipient_user
            or binding[5] != "CAS"
        ):
            _unavailable()
        handoff = self._read_key(binding[0])
        if handoff is None or (
            handoff.site,
            handoff.company,
            handoff.appointment_number,
            handoff.recipient_user,
            handoff.recipient_role_code,
        ) != binding[1:6]:
            _unavailable()
        return handoff

    def read_shared_queue(self, recipient, *, limit=50):
        """Read only the bounded CAS_SHARED queue for a fresh CAS scope."""
        if (
            not isinstance(recipient, dict)
            or set(recipient) != _RECIPIENT_KEYS
            or recipient.get("authorized") is not True
            or recipient.get("role_code") != "CAS"
            or not isinstance(recipient.get("site"), str)
            or not isinstance(recipient.get("company"), str)
            or type(limit) is not int
            or limit != 50
        ):
            return (), False
        count, rows = self._execute(
            _SELECT_SHARED_QUEUE,
            (recipient["site"], recipient["company"], recipient["company"]),
            read=True,
        )
        if (
            type(count) is not int
            or count < 0
            or count > limit + 1
            or not isinstance(rows, (list, tuple))
            or len(rows) != count
        ):
            _unavailable()
        truncated = count > limit
        handoffs = []
        for row in rows[:limit]:
            if type(row) is not tuple or len(row) != 1 or not isinstance(row[0], str):
                _unavailable()
            handoff = self._read_key(row[0])
            if handoff is None or (
                handoff.site != recipient["site"]
                or handoff.company != recipient["company"]
                or handoff.recipient_user != recipient["company"]
                or handoff.recipient_role_code != "CAS_SHARED"
            ):
                _unavailable()
            handoffs.append(handoff)
        if [row.appointment_number for row in handoffs] != sorted(
            row.appointment_number for row in handoffs
        ):
            _unavailable()
        return tuple(handoffs), truncated

    def read_shared_visit(self, recipient, appointment_number):
        """Read one exact company-bound shared row; never inspect private rows."""
        if (
            not isinstance(recipient, dict)
            or set(recipient) != _RECIPIENT_KEYS
            or recipient.get("authorized") is not True
            or recipient.get("role_code") != "CAS"
            or not isinstance(appointment_number, str)
            or not appointment_number
        ):
            return None
        count, rows = self._execute(
            _SELECT_SHARED_VISIT,
            (
                recipient["site"], recipient["company"], appointment_number,
                recipient["company"],
            ),
            read=True,
        )
        if (
            type(count) is not int
            or count not in (0, 1)
            or not isinstance(rows, (list, tuple))
            or len(rows) != count
        ):
            _unavailable()
        if not count:
            return None
        handoff = _row_handoff(rows[0])
        if (
            handoff.site != recipient["site"]
            or handoff.company != recipient["company"]
            or handoff.appointment_number != appointment_number
            or handoff.recipient_user != recipient["company"]
            or handoff.recipient_role_code != "CAS_SHARED"
        ):
            _unavailable()
        return handoff
