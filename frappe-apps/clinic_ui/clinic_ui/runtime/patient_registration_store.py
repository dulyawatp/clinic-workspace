"""Private, unwired registration storage on a caller-owned MariaDB transaction."""

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import datetime

from clinic_ui.core import patient_registration_schema
from clinic_ui.core.patient_write import OPERATION_KEY_RE
from clinic_ui.core.text import is_valid_text
from clinic_ui.runtime.patient_registration_dispatch import CLAIM_CONFLICT


_DIGEST = re.compile(r"[0-9a-f]{64}")
_DUPLICATE = object()
_ABSENT = object()
_SCOPE = "site = BINARY %s AND actor = BINARY %s AND kind = BINARY %s AND operation_key = BINARY %s"
_KEY_AND_DIGEST = _SCOPE + " AND payload_digest = BINARY %s"
_SELECT_FIELDS = """
SELECT site, actor, kind, operation_key, payload_digest, state,
       native_patient_id, patient_creation, receipt_modified
"""
_SELECT = _SELECT_FIELDS + """FROM clinic_ui_operation
WHERE
"""
_INSERT_VALUES = """
    (site, actor, kind, operation_key, payload_digest, state, creation, modified)
VALUES (%s, %s, %s, %s, %s, 'pending', CURRENT_TIMESTAMP(6), CURRENT_TIMESTAMP(6))
"""
_INSERT = "\nINSERT INTO clinic_ui_operation" + _INSERT_VALUES
_STAGE_FIELDS = """ SET state = 'committed',
    native_patient_id = %s, patient_creation = %s, receipt_modified = %s,
    modified = CURRENT_TIMESTAMP(6)
WHERE
""" + _KEY_AND_DIGEST + """
    AND state = BINARY 'pending' AND native_patient_id IS NULL
    AND patient_creation IS NULL AND receipt_modified IS NULL
"""
_STAGE = "\nUPDATE clinic_ui_operation" + _STAGE_FIELDS


class RegistrationStoreUnavailable(RuntimeError):
    """Generic storage refusal without driver or binding details."""


def _unavailable():
    raise RegistrationStoreUnavailable("registration store unavailable") from None


def _valid_digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _valid_timestamp(value):
    return isinstance(value, datetime) and value.tzinfo is None and value.year >= 1000


def _scope_params(site, actor, kind, operation_key):
    if (
        not all(is_valid_text(value, 140) and value == value.strip() for value in (site, actor))
        or kind != "create"
        or not isinstance(operation_key, str)
        or OPERATION_KEY_RE.fullmatch(operation_key) is None
        or operation_key.startswith("clinic-ui-")
    ):
        _unavailable()
    return (site, actor, kind, operation_key)


@dataclass(frozen=True, slots=True, repr=False)
class RegistrationOperation:
    """Server-bound persisted identity; session and payload stay outside storage."""

    site: str
    actor: str
    kind: str
    operation_key: str
    digest: str

    def __post_init__(self):
        _scope_params(self.site, self.actor, self.kind, self.operation_key)
        if not _valid_digest(self.digest):
            _unavailable()


def _params(bound):
    if type(bound) is not RegistrationOperation:
        _unavailable()
    return (bound.site, bound.actor, bound.kind, bound.operation_key, bound.digest)


@dataclass(frozen=True, slots=True, repr=False)
class RegistrationReceipt:
    """Private native identity, not a response DTO."""

    native_patient_id: str
    patient_creation: datetime
    receipt_modified: datetime

    def __post_init__(self):
        if (
            not is_valid_text(self.native_patient_id, 140)
            or not _valid_timestamp(self.patient_creation)
            or not _valid_timestamp(self.receipt_modified)
        ):
            _unavailable()


class RegistrationStore:
    """Use the live request's existing tuple-cursor DB-API connection.

    Caller owns schema attestation, authorization, transaction boundaries and
    cleanup. Never connect, use Frappe's logging SQL wrapper, or commit here.
    """

    _select = _SELECT
    _insert = _INSERT
    _stage = _STAGE

    def __init__(self, connection):
        self._connection = connection

    def _execute(self, sql, params, *, read=False, claim=False):
        try:
            cursor = self._connection.cursor()
            try:
                try:
                    cursor.execute(sql, params)
                except Exception as error:
                    driver_error = getattr(self._connection, "IntegrityError", None)
                    if (
                        claim
                        and isinstance(driver_error, type)
                        and issubclass(driver_error, Exception)
                        and isinstance(error, driver_error)
                        and error.args
                        and type(error.args[0]) is int
                        and error.args[0] == 1062
                    ):
                        return _DUPLICATE
                    raise
                rows = cursor.fetchall() if read else None
                return cursor.rowcount, rows
            finally:
                cursor.close()
        except Exception:
            _unavailable()

    def _read_row(self, where, params, *, lock=False, distinguish_empty=False):
        sql = self._select + where + " LIMIT 2" + (" FOR UPDATE" if lock else "")
        count, rows = self._execute(sql, params, read=True)
        if (
            distinguish_empty and type(count) is int and count == 0
            and isinstance(rows, (list, tuple)) and not rows
        ):
            return _ABSENT
        if (
            type(count) is not int or count != 1
            or not isinstance(rows, (list, tuple)) or len(rows) != 1
            or type(rows[0]) is not tuple or len(rows[0]) != 9
            or rows[0][:len(params)] != params
        ):
            return None
        return rows[0]

    def schema_ready(self, expected_sha256):
        """Attest the exact server-reported DDL pinned for the reviewed schema."""
        if not _valid_digest(expected_sha256):
            return False
        try:
            count, rows = self._execute("SHOW CREATE TABLE `clinic_ui_operation`", (), read=True)
            if (
                type(count) is not int or count != 1
                or not isinstance(rows, (tuple, list)) or len(rows) != 1
                or type(rows[0]) is not tuple or len(rows[0]) != 2
                or rows[0][0] != "clinic_ui_operation" or not isinstance(rows[0][1], str)
            ):
                return False
            actual = hashlib.sha256(rows[0][1].encode("utf-8")).hexdigest()
            return hmac.compare_digest(actual, expected_sha256)
        except (RegistrationStoreUnavailable, UnicodeError):
            return False

    def lookup_key(self, bound):
        """Classify exact pre-claim evidence without mutation or a row lock."""
        params = _params(bound)
        row = self._read_row(_SCOPE, params[:4], distinguish_empty=True)
        if row is _ABSENT:
            return "new"
        if (
            row is None or not _valid_digest(row[4])
            or (row[5:] != ("pending", None, None, None) and self._receipt(row) is None)
        ):
            return "unknown"
        return "same" if row[4] == bound.digest else "conflict"

    def claim_pending(self, bound):
        params = _params(bound)
        result = self._execute(self._insert, params, claim=True)
        if result is not _DUPLICATE:
            count, _ = result
            return type(count) is int and count == 1

        # A locking current read avoids relying on an older consistent snapshot.
        row = self._read_row(_SCOPE, params[:4], lock=True)
        if row is not None and _valid_digest(row[4]) and row[4] != bound.digest:
            if row[5:] == ("pending", None, None, None) or self._receipt(row) is not None:
                return CLAIM_CONFLICT
        return False

    def lock_pending(self, bound):
        row = self._read_row(_KEY_AND_DIGEST, _params(bound), lock=True)
        return row is not None and row[5:] == ("pending", None, None, None)

    def stage_receipt(self, bound, receipt):
        if type(receipt) is not RegistrationReceipt:
            _unavailable()
        count, _ = self._execute(
            self._stage,
            (receipt.native_patient_id, receipt.patient_creation, receipt.receipt_modified, *_params(bound)),
        )
        return type(count) is int and count == 1

    def read_receipt(self, bound):
        """Private digest-bound create replay; caller proves actor/session scope."""
        return self._receipt(self._read_row(_KEY_AND_DIGEST, _params(bound)))

    def read_status_receipt(self, *, site, actor, operation_key):
        """Private status lookup after caller proves exact actor/session scope."""
        params = _scope_params(site, actor, "create", operation_key)
        return self._receipt(self._read_row(_SCOPE, params))

    @staticmethod
    def _receipt(row):
        if row is None or row[5] != "committed" or not _valid_digest(row[4]):
            return None
        try:
            return RegistrationReceipt(*row[6:])
        except RegistrationStoreUnavailable:
            return None


class ProductionRegistrationStore(RegistrationStore):
    """Fixed dedicated table; not wired to any request or deployment lifecycle."""

    _select = _SELECT_FIELDS + """FROM `clinic_ui_patient_registration_operation`
WHERE
"""
    _insert = "\nINSERT INTO `clinic_ui_patient_registration_operation`" + _INSERT_VALUES
    _stage = "\nUPDATE `clinic_ui_patient_registration_operation`" + _STAGE_FIELDS

    def schema_ready(self):
        """Compare reviewed DDL only; installer owns trigger absence proof."""
        try:
            count, rows = self._execute(patient_registration_schema.SHOW_CREATE, (), read=True)
            return type(count) is int and count == 1 and patient_registration_schema.reviewed_definition(rows)
        except RegistrationStoreUnavailable:
            return False
