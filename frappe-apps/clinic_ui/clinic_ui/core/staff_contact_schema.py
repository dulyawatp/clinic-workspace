"""Private MariaDB storage declaration for Contact membership v2.

No row I/O, witness creation or migration registration. VARBINARY preserves
short values instead of padding them into valid-looking proofs. Membership v2
still checks exact widths, BOUND state, witness bounds and authentication.
An adapter must validate before writes, not rely on SQL mode to reject input.
"""

import re

BINDING_TABLE = "clinic_ui_staff_contact_binding"
WITNESS_TABLE = "clinic_ui_staff_contact_witness"
_TABLES = (BINDING_TABLE, WITNESS_TABLE)
_ENGINE = "InnoDB"
_COLLATION = "utf8mb4_bin"

_TOKEN = "varbinary(32)"
_U64 = "bigint(20) unsigned"
_COLUMNS = {
    BINDING_TABLE: (
        ("scope", _TOKEN),
        ("user_token", _TOKEN),
        ("email_token", _TOKEN),
        ("contact_token", _TOKEN),
        ("state", "varbinary(1)"),  # _State.BOUND.value == b"\x01"
        ("user_exact", _TOKEN),
        ("contact_exact", _TOKEN),
        ("child_exact", _TOKEN),
        ("email_exact", _TOKEN),
    ),
    WITNESS_TABLE: (
        ("scope", _TOKEN),
        ("schema_version", "tinyint(3) unsigned"),
        ("key_version", _U64),
        ("generation", _U64),
        ("binding_count", _U64),
        ("mac", _TOKEN),
    ),
}
_INDEXES = {
    BINDING_TABLE: (
        ("PRIMARY", ("scope", "user_token")),
        ("uq_email_token", ("scope", "email_token")),
        ("uq_contact_token", ("scope", "contact_token")),
        ("uq_user_exact", ("scope", "user_exact")),
        ("uq_contact_exact", ("scope", "contact_exact")),
        ("uq_child_exact", ("scope", "child_exact")),
    ),
    WITNESS_TABLE: (("PRIMARY", ("scope",)),),
}


def _create_statement(table):
    # Only called during import with the fixed declarations above.
    definitions = [f"`{name}` {kind} NOT NULL" for name, kind in _COLUMNS[table]]
    for key, columns in _INDEXES[table]:
        prefix = "PRIMARY KEY" if key == "PRIMARY" else f"UNIQUE KEY `{key}`"
        parts = ", ".join(f"`{column}`" for column in columns)
        definitions.append(f"{prefix} ({parts})")
    body = ",\n    ".join(definitions)
    return (
        f"CREATE TABLE IF NOT EXISTS `{table}` (\n    {body}\n)"
        f" ENGINE={_ENGINE} DEFAULT CHARSET=utf8mb4 COLLATE={_COLLATION}"
    )


SCHEMA_STATEMENTS = tuple(_create_statement(table) for table in _TABLES)

_TABLES_SQL = """
SELECT TABLE_NAME, TABLE_TYPE, ENGINE, TABLE_COLLATION, CREATE_OPTIONS
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN (%s, %s)
"""

_COLUMNS_SQL = """
SELECT TABLE_NAME, COLUMN_NAME, ORDINAL_POSITION, COLUMN_TYPE, IS_NULLABLE,
       CHARACTER_SET_NAME, COLLATION_NAME, COLUMN_DEFAULT, EXTRA, IS_GENERATED
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN (%s, %s)
"""

_INDEXES_SQL = """
SELECT TABLE_NAME, INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME, SUB_PART,
       COLLATION, INDEX_TYPE, IGNORED
FROM information_schema.STATISTICS
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN (%s, %s)
"""

_CONSTRAINTS_SQL = """
SELECT TABLE_NAME, CONSTRAINT_NAME, CONSTRAINT_TYPE
FROM information_schema.TABLE_CONSTRAINTS
WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME IN (%s, %s)
"""

_REFERENCES_SQL = """
SELECT 1 FROM information_schema.KEY_COLUMN_USAGE
WHERE REFERENCED_TABLE_SCHEMA = DATABASE() AND REFERENCED_TABLE_NAME IN (%s, %s)
"""

_TRIGGERS_SQL = """
SELECT 1 FROM information_schema.TRIGGERS
WHERE EVENT_OBJECT_SCHEMA = DATABASE() AND EVENT_OBJECT_TABLE IN (%s, %s)
"""

_EXPECTED_TABLES = {(t, "BASE TABLE", _ENGINE, _COLLATION, "") for t in _TABLES}
_EXPECTED_COLUMNS = {
    (table, name, pos, kind, "NO", None, None, None, "", "NEVER")
    for table, columns in _COLUMNS.items()
    for pos, (name, kind) in enumerate(columns, 1)
}
_EXPECTED_INDEXES = {
    (table, key, 0, pos, name, None, "A", "BTREE", "NO")
    for table, keys in _INDEXES.items()
    for key, columns in keys
    for pos, name in enumerate(columns, 1)
}
_EXPECTED_CONSTRAINTS = {
    (table, key, "PRIMARY KEY" if key == "PRIMARY" else "UNIQUE")
    for table, keys in _INDEXES.items()
    for key, _ in keys
}


class SchemaMismatch(Exception):
    """Expected schema could not be established without disclosing metadata."""


def apply_schema(db) -> None:
    """Operator-only DDL. Each statement can commit; partial DDL may survive."""
    for statement in SCHEMA_STATEMENTS:
        db.sql_ddl(statement)


def _read(db, statement, *args):
    try:
        rows = db.sql(statement, *args)
        if type(rows) in (tuple, list):
            return rows
    except Exception:
        pass
    # Raise outside except so the driver error isn't attached to diagnostics.
    raise SchemaMismatch("staff Contact schema metadata unavailable")


def _verify_server(db):
    rows = _read(db, "SELECT VERSION()")
    if len(rows) == 1 and type(rows[0]) in (tuple, list) and len(rows[0]) == 1:
        version = rows[0][0]
        if isinstance(version, str):
            match = re.match(r"^(?:5\.5\.5-)?([0-9]{1,3})\.([0-9]{1,3})\.[0-9]+-MariaDB\b", version, re.I)
            if match and tuple(map(int, match.groups())) >= (10, 6):
                return
    raise SchemaMismatch("staff Contact schema requires MariaDB 10.6 or later")


def _verify_rows(db, statement, expected, section):
    rows = _read(db, statement, _TABLES)
    if len(rows) == len(expected):
        try:
            if set(rows) == expected:
                return
        except TypeError:
            pass
    raise SchemaMismatch(f"staff Contact schema mismatch: {section}")


def verify_schema(db) -> None:
    """Read-only check, requiring visible metadata and stable schema.

    Caller must qualify metadata visibility (including triggers and incoming
    foreign keys). This is not data verification or protection from concurrent
    DDL or session-local temporary tables.
    """
    _verify_server(db)
    _verify_rows(db, _TABLES_SQL, _EXPECTED_TABLES, "tables")
    _verify_rows(db, _COLUMNS_SQL, _EXPECTED_COLUMNS, "columns")
    _verify_rows(db, _INDEXES_SQL, _EXPECTED_INDEXES, "indexes")
    _verify_rows(db, _CONSTRAINTS_SQL, _EXPECTED_CONSTRAINTS, "constraints")
    _verify_rows(db, _REFERENCES_SQL, set(), "incoming references")
    _verify_rows(db, _TRIGGERS_SQL, set(), "triggers")
