"""Private, bounded U1 before/after census on the caller's Tx B connection."""

import hashlib
import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal


_CAP = 256
_DELTA_TABLES = ("Patient", "Customer", "Contact", "Dynamic Link", "Contact Phone", "Contact Email")
_PROTECTED = {
    "Patient Appointment": ("HLC-APP-2026-00010",),
    "Patient Encounter": ("HLC-ENC-2026-00003",),
    "Sales Invoice": ("ACC-SINV-2026-00002",),
    "Purchase Receipt": ("MAT-PRE-2026-00010", "MAT-PRE-2026-00011"),
}
_GL_VOUCHERS = (*_PROTECTED["Sales Invoice"], *_PROTECTED["Purchase Receipt"])
_TABLES = (
    *_DELTA_TABLES, *_PROTECTED, "GL Entry", "Payment Entry", "Stock Ledger Entry",
    "Address", "User", "Communication", "Email Queue", "SMS Log", "Call Log", "Lead",
)
_CHILD_COLUMNS = {
    "Dynamic Link": ("parent", "parenttype", "parentfield", "link_doctype", "link_name"),
    "Contact Phone": ("parent", "parenttype", "parentfield", "is_primary_phone", "is_primary_mobile_no"),
    "Contact Email": ("parent", "parenttype", "parentfield", "is_primary"),
}
_SCALAR_TYPES = (type(None), str, bytes, int, float, Decimal, datetime, date, time, timedelta)


@dataclass(frozen=True, repr=False)
class _Witness:
    connection: object
    tables: dict


def _row_digest(row):
    for value in row:
        kind = type(value)
        if (
            kind not in _SCALAR_TYPES
            or (kind is float and not math.isfinite(value))
            or (kind is Decimal and not value.is_finite())
        ):
            raise ValueError
    # Exact known DB-API scalars only: repr preserves types, byte values and microseconds.
    return hashlib.sha256(repr(row).encode("utf-8")).digest()


def _read_table(cursor, table, before_names=None):
    # Only called with the module's fixed table names. No patient input enters SQL.
    cursor.execute(
        f"SET STATEMENT max_statement_time=1 FOR SELECT * FROM `tab{table}` "
        f"FORCE INDEX (PRIMARY) ORDER BY `name` LIMIT {_CAP + 1}"
    )
    columns = tuple(field[0] for field in cursor.description)
    if any(type(column) is not str or not column for column in columns) or len(set(columns)) != len(columns):
        raise ValueError
    name_idx = columns.index("name")
    child_indices = tuple(columns.index(column) for column in _CHILD_COLUMNS.get(table, ()))
    voucher_idx = columns.index("voucher_no") if table == "GL Entry" else None
    rows = cursor.fetchall()
    if (
        not isinstance(rows, (list, tuple)) or len(rows) > _CAP
        or type(cursor.rowcount) is not int or cursor.rowcount != len(rows)
    ):
        raise ValueError
    digests, added = {}, {}
    has_gl_witness = False
    for row in rows:
        if type(row) is not tuple or len(row) != len(columns):
            raise ValueError
        name = row[name_idx]
        if type(name) is not str or not name or name in digests:
            raise ValueError
        digests[name] = _row_digest(row)
        if before_names is not None and name not in before_names:
            added[name] = tuple(row[index] for index in child_indices)
        if voucher_idx is not None and row[voucher_idx] in _GL_VOUCHERS:
            has_gl_witness = True
    if any(name not in digests for name in _PROTECTED.get(table, ())):
        raise ValueError
    if voucher_idx is not None and not has_gl_witness:
        raise ValueError
    return (columns, digests), added


def capture_registration_witness(connection) -> _Witness | None:
    """Capture private baseline immediately before the U1 insert, or refuse."""
    try:
        cursor = connection.cursor()
        try:
            return _Witness(connection, {table: _read_table(cursor, table)[0] for table in _TABLES})
        finally:
            cursor.close()
    except Exception:
        return None


def _added_rows(connection, before, email_present):
    expected = dict(zip(_DELTA_TABLES, (1, 1, 1, 2, 1, int(email_present)), strict=True))
    cursor = connection.cursor()
    try:
        additions = {}
        for table in _TABLES:
            old_columns, old = before.tables[table]
            (columns, current), added = _read_table(cursor, table, old)
            if (
                columns != old_columns or len(added) != expected.get(table, 0)
                or any(current.get(name) != digest for name, digest in old.items())
            ):
                return None
            additions[table] = added
        return additions
    finally:
        cursor.close()


def matches_registration_witness(connection, before, native_patient_id, *, email_present) -> bool:
    """Allow only the linked U1 delta, inside the same caller-managed Tx B."""
    try:
        if (
            type(before) is not _Witness or before.connection is not connection
            or type(native_patient_id) is not str or not native_patient_id
            or type(email_present) is not bool
        ):
            return False
        added = _added_rows(connection, before, email_present)
        if added is None or native_patient_id not in added["Patient"]:
            return False
        customer = next(iter(added["Customer"]))
        contact = next(iter(added["Contact"]))
        links = set(added["Dynamic Link"].values())
        if links != {
            (contact, "Contact", "links", "Patient", native_patient_id),
            (contact, "Contact", "links", "Customer", customer),
        }:
            return False
        phone = next(iter(added["Contact Phone"].values()))
        if (
            phone[:3] != (contact, "Contact", "phone_nos")
            or any(type(flag) is not int for flag in phone[3:]) or phone[3:] != (0, 1)
        ):
            return False
        if email_present:
            email = next(iter(added["Contact Email"].values()))
            if email[:3] != (contact, "Contact", "email_ids") or type(email[3]) is not int or email[3] != 1:
                return False
        return True
    except Exception:
        return False
