"""Dry-run-first, backup-preserving v1→v2 role-review store migration.

This artifact never deletes rows and never connects on import. It only changes
the named private receipt table after exact v1 DDL attestation and an explicit
operator confirmation of an external backup. A separate database-table backup
is also retained before the CHECK constraint is replaced.
"""

from __future__ import annotations

import re

from clinic_ui.core import role_assignment_review_schema as schema


_BACKUP_TABLE = re.compile(
    r"clinic_ui_role_assignment_review_backup_[0-9]{8}", re.ASCII,
)
_TRIGGERS = (
    "SELECT 1 FROM information_schema.TRIGGERS "
    "WHERE BINARY EVENT_OBJECT_SCHEMA = BINARY DATABASE() "
    "AND BINARY EVENT_OBJECT_TABLE = BINARY %s LIMIT 1"
)
_TABLE_EXISTS = (
    "SELECT TABLE_NAME FROM information_schema.TABLES "
    "WHERE BINARY TABLE_SCHEMA = BINARY DATABASE() "
    "AND BINARY TABLE_NAME = BINARY %s"
)
_COUNT = "SELECT COUNT(*) FROM `{}`"


def _sql(connection, statement, params=(), *, read=True):
    cursor = connection.cursor()
    try:
        cursor.execute(statement, params)
        return tuple(cursor.fetchall()) if read else None
    finally:
        cursor.close()


def _definition(connection):
    rows = _sql(connection, schema.SHOW_CREATE)
    if schema.reviewed_v1_definition(rows):
        return "v1"
    if schema.reviewed_definition(rows):
        return "v2"
    return "drift"


def migrate(connection, *, apply=False, backup_table=None,
            external_backup_confirmed=False):
    """Inspect v1 by default; apply requires exact schema, backup and opt-in."""
    try:
        version = _definition(connection)
        if version == "v2":
            return "already_v2"
        if version != "v1":
            return "drift"
        if _sql(connection, _TRIGGERS, (schema.TABLE,)):
            return "drift"
        source_count = _sql(connection, _COUNT.format(schema.TABLE))[0][0]
        if type(source_count) is not int or source_count < 0:
            return "unavailable"
        if apply is not True:
            return "dry_run_ready"
        if external_backup_confirmed is not True:
            return "external_backup_required"
        if not isinstance(backup_table, str) or not _BACKUP_TABLE.fullmatch(backup_table):
            return "backup_name_invalid"
        if _sql(connection, _TABLE_EXISTS, (backup_table,)):
            return "backup_exists"

        # MariaDB DDL implicitly commits. Keep a full, independently named
        # table copy first; do not drop or truncate the source or backup.
        _sql(
            connection,
            f"CREATE TABLE `{backup_table}` LIKE `{schema.TABLE}`",
            read=False,
        )
        _sql(
            connection,
            f"INSERT INTO `{backup_table}` SELECT * FROM `{schema.TABLE}`",
            read=False,
        )
        backup_count = _sql(connection, _COUNT.format(backup_table))[0][0]
        if type(backup_count) is not int or backup_count != source_count:
            return "backup_mismatch"
        _sql(
            connection,
            f"ALTER TABLE `{schema.TABLE}` "
            "DROP CONSTRAINT `ck_role_assignment_state`, "
            "ADD CONSTRAINT `ck_role_assignment_state` "
            f"CHECK ({schema.CLOSED_STATE_CHECK})",
            read=False,
        )
        return "migrated" if _definition(connection) == "v2" else "drift"
    except Exception:
        return "unavailable"
