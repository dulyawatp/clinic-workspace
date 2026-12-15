"""Synthetic MariaDB metadata and DDL contract; no site or database."""

import importlib
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


BINDING = "clinic_ui_staff_contact_binding"
WITNESS = "clinic_ui_staff_contact_witness"
TABLES = (BINDING, WITNESS)
PATCH = "clinic_ui.patches.v0_0_1_staff_contact_registry"
SCHEMA = "clinic_ui.core.staff_contact_schema"
COLUMNS = {
    BINDING: (
        ("scope", "varbinary(32)"),
        ("user_token", "varbinary(32)"),
        ("email_token", "varbinary(32)"),
        ("contact_token", "varbinary(32)"),
        ("state", "varbinary(1)"),
        ("user_exact", "varbinary(32)"),
        ("contact_exact", "varbinary(32)"),
        ("child_exact", "varbinary(32)"),
        ("email_exact", "varbinary(32)"),
    ),
    WITNESS: (
        ("scope", "varbinary(32)"),
        ("schema_version", "tinyint(3) unsigned"),
        ("key_version", "bigint(20) unsigned"),
        ("generation", "bigint(20) unsigned"),
        ("binding_count", "bigint(20) unsigned"),
        ("mac", "varbinary(32)"),
    ),
}
KEYS = {
    BINDING: {
        "PRIMARY": ("scope", "user_token"),
        "uq_email_token": ("scope", "email_token"),
        "uq_contact_token": ("scope", "contact_token"),
        "uq_user_exact": ("scope", "user_exact"),
        "uq_contact_exact": ("scope", "contact_exact"),
        "uq_child_exact": ("scope", "child_exact"),
    },
    WITNESS: {"PRIMARY": ("scope",)},
}


@pytest.fixture
def schema():
    return importlib.import_module(SCHEMA)


class FakeDB:
    def __init__(self):
        self.ddl = []
        self.reads = []
        self.version = [("5.5.5-10.6.18-MariaDB",)]
        self.metadata = {
            "TABLES": [(t, "BASE TABLE", "InnoDB", "utf8mb4_bin", "") for t in TABLES],
            "COLUMNS": [
                (t, name, pos, coltype, "NO", None, None, None, "", "NEVER")
                for t, columns in COLUMNS.items()
                for pos, (name, coltype) in enumerate(columns, 1)
            ],
            "STATISTICS": [
                (t, key, 0, pos, col, None, "A", "BTREE", "NO")
                for t, keys in KEYS.items()
                for key, columns in keys.items()
                for pos, col in enumerate(columns, 1)
            ],
            "TABLE_CONSTRAINTS": [
                (t, key, "PRIMARY KEY" if key == "PRIMARY" else "UNIQUE")
                for t, keys in KEYS.items() for key in keys
            ],
            "KEY_COLUMN_USAGE": [],
            "TRIGGERS": [],
        }

    def sql(self, statement, values=None):
        query = " ".join(statement.upper().split())
        if query == "SELECT VERSION()":
            assert values is None
            self.reads.append("VERSION")
            return self.version
        match = re.fullmatch(
            r"SELECT ([A-Z0-9_, ]+) FROM INFORMATION_SCHEMA\.([A-Z_]+)"
            r" WHERE ([A-Z_]+) = DATABASE\(\) AND ([A-Z_]+) IN \(%S, %S\)", query,
        )
        assert match, query
        projection, relation, namespace, table = match.groups()
        expected = {
            "TABLES": "TABLE_NAME TABLE_TYPE ENGINE TABLE_COLLATION CREATE_OPTIONS",
            "COLUMNS": (
                "TABLE_NAME COLUMN_NAME ORDINAL_POSITION COLUMN_TYPE IS_NULLABLE "
                "CHARACTER_SET_NAME COLLATION_NAME COLUMN_DEFAULT EXTRA IS_GENERATED"
            ),
            "STATISTICS": (
                "TABLE_NAME INDEX_NAME NON_UNIQUE SEQ_IN_INDEX COLUMN_NAME SUB_PART "
                "COLLATION INDEX_TYPE IGNORED"
            ),
            "TABLE_CONSTRAINTS": "TABLE_NAME CONSTRAINT_NAME CONSTRAINT_TYPE",
            "KEY_COLUMN_USAGE": "1",
            "TRIGGERS": "1",
        }[relation]
        assert [column.strip() for column in projection.split(",")] == expected.split(), (
            f"wrong {relation} projection"
        )
        assert (namespace, table) == {
            "TABLE_CONSTRAINTS": ("CONSTRAINT_SCHEMA", "TABLE_NAME"),
            "KEY_COLUMN_USAGE": ("REFERENCED_TABLE_SCHEMA", "REFERENCED_TABLE_NAME"),
            "TRIGGERS": ("EVENT_OBJECT_SCHEMA", "EVENT_OBJECT_TABLE"),
        }.get(relation, ("TABLE_SCHEMA", "TABLE_NAME"))
        assert values == TABLES
        self.reads.append(relation)
        return self.metadata[relation]

    def sql_ddl(self, statement):
        self.ddl.append(statement)


@pytest.mark.parametrize(
    ("projection", "relation", "namespace", "table"),
    [
        ("TABLE_TYPE, TABLE_NAME, ENGINE, TABLE_COLLATION, CREATE_OPTIONS", "TABLES",
         "TABLE_SCHEMA", "TABLE_NAME"),
        ("COLUMN_NAME, TABLE_NAME, ORDINAL_POSITION, COLUMN_TYPE, IS_NULLABLE, "
         "CHARACTER_SET_NAME, COLLATION_NAME, COLUMN_DEFAULT, EXTRA, IS_GENERATED", "COLUMNS",
         "TABLE_SCHEMA", "TABLE_NAME"),
        ("INDEX_NAME, TABLE_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME, SUB_PART, "
         "COLLATION, INDEX_TYPE, IGNORED", "STATISTICS", "TABLE_SCHEMA", "TABLE_NAME"),
        ("CONSTRAINT_NAME, TABLE_NAME, CONSTRAINT_TYPE", "TABLE_CONSTRAINTS",
         "CONSTRAINT_SCHEMA", "TABLE_NAME"),
        ("TABLE_NAME", "KEY_COLUMN_USAGE", "REFERENCED_TABLE_SCHEMA", "REFERENCED_TABLE_NAME"),
        ("TRIGGER_NAME", "TRIGGERS", "EVENT_OBJECT_SCHEMA", "EVENT_OBJECT_TABLE"),
    ],
)
def test_fake_rejects_wrong_metadata_projection(projection, relation, namespace, table):
    db = FakeDB()
    with pytest.raises(AssertionError, match=f"wrong {relation} projection"):
        db.sql(
            f"SELECT {projection} FROM information_schema.{relation}"
            f" WHERE {namespace} = DATABASE() AND {table} IN (%s, %s)",
            TABLES,
        )


def test_apply_emits_only_two_exact_innodb_declarations():
    assert importlib.util.find_spec(SCHEMA) is not None, "Contact schema declaration is missing"
    schema = importlib.import_module(SCHEMA)
    db = FakeDB()
    schema.apply_schema(db)
    assert not db.reads
    assert len(db.ddl) == 2
    for table, statement in zip(TABLES, db.ddl):
        match = re.fullmatch(
            rf"CREATE TABLE IF NOT EXISTS `{table}` \((.*?)\)"
            r" ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin",
            statement.strip(), re.S,
        )
        assert match
        body = tuple(line.strip().rstrip(",").lower() for line in match[1].splitlines() if line.strip())
        cols = tuple(f"`{name}` {coltype} not null" for name, coltype in COLUMNS[table])
        keys = tuple(
            ("primary key" if name == "PRIMARY" else f"unique key `{name}`")
            + " (" + ", ".join(f"`{column}`" for column in columns) + ")"
            for name, columns in KEYS[table].items()
        )
        assert body == cols + keys


def test_verifier_accepts_only_scoped_metadata_without_writes(schema):
    db = FakeDB()
    schema.verify_schema(db)
    assert not db.ddl
    assert sorted(db.reads) == sorted(("VERSION", *db.metadata))


@pytest.mark.parametrize(
    ("relation", "row", "position", "value"),
    [
        ("TABLES", 0, 1, "VIEW"),
        ("TABLES", 0, 2, "MEMORY"),
        ("TABLES", 0, 3, "utf8mb4_general_ci"),
        ("TABLES", 0, 4, "partitioned"),
        ("COLUMNS", 1, 2, 1),
        ("COLUMNS", 1, 3, "binary(32)"),
        ("COLUMNS", 1, 3, "varbinary(31)"),
        ("COLUMNS", 4, 3, "binary(1)"),
        ("COLUMNS", -4, 3, "bigint(20)"),
        ("COLUMNS", -3, 3, "int(10) unsigned"),
        ("COLUMNS", -1, 4, "YES"),
        ("COLUMNS", -1, 5, "utf8mb4"),
        ("COLUMNS", -1, 6, "utf8mb4_bin"),
        ("COLUMNS", -1, 7, "synthetic-private-marker"),
        ("COLUMNS", -1, 8, "INVISIBLE"),
        ("COLUMNS", -1, 9, "ALWAYS"),
        ("STATISTICS", 3, 2, 1),
        ("STATISTICS", 3, 3, 1),
        ("STATISTICS", 3, 4, "contact_token"),
        ("STATISTICS", 3, 5, 31),
        ("STATISTICS", 3, 6, "D"),
        ("STATISTICS", 3, 7, "HASH"),
        ("STATISTICS", 3, 8, "YES"),
    ],
)
def test_verifier_rejects_incompatible_metadata(schema, relation, row, position, value):
    db = FakeDB()
    changed = list(db.metadata[relation][row])
    changed[position] = value
    db.metadata[relation][row] = tuple(changed)
    with pytest.raises(schema.SchemaMismatch) as exc:
        schema.verify_schema(db)
    assert "synthetic-private-marker" not in str(exc.value)
    assert not db.ddl


@pytest.mark.parametrize("relation", ["TABLES", "COLUMNS", "STATISTICS", "TABLE_CONSTRAINTS"])
@pytest.mark.parametrize("change", ["missing", "duplicate", "unexpected", "malformed"])
def test_verifier_rejects_inexact_metadata_sets(schema, relation, change):
    db = FakeDB()
    rows = db.metadata[relation]
    if change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows.append(rows[0])
    elif change == "unexpected":
        rows.append(("unexpected", *rows[0][1:]))
    else:
        rows[-1] = ([],)
    with pytest.raises(schema.SchemaMismatch):
        schema.verify_schema(db)


@pytest.mark.parametrize(
    ("relation", "row"),
    [
        ("TABLE_CONSTRAINTS", (BINDING, "fk", "FOREIGN KEY")),
        ("TABLE_CONSTRAINTS", (WITNESS, "extra_check", "CHECK")),
        ("KEY_COLUMN_USAGE", (1,)),
        ("TRIGGERS", (1,)),
    ],
)
def test_verifier_rejects_extra_database_behavior(schema, relation, row):
    db = FakeDB()
    db.metadata[relation].append(row)
    with pytest.raises(schema.SchemaMismatch):
        schema.verify_schema(db)
    assert not db.ddl


@pytest.mark.parametrize("rows", [[], [("8.0.43",)], [("5.5.5-10.5.99-MariaDB",)], [("MariaDB",)], [("10.6.18-MariaDB",)] * 2])
def test_verifier_rejects_unsupported_or_ambiguous_server(schema, rows):
    db = FakeDB()
    db.version = rows
    with pytest.raises(schema.SchemaMismatch):
        schema.verify_schema(db)
    assert db.reads == ["VERSION"]


def test_verifier_does_not_surface_adapter_error(schema):
    class BrokenDB(FakeDB):
        def sql(self, statement, values=None):
            raise RuntimeError("synthetic-private-marker")

    with pytest.raises(schema.SchemaMismatch) as exc:
        schema.verify_schema(BrokenDB())
    assert "synthetic-private-marker" not in str(exc.value)
    assert exc.value.__context__ is None


def test_patch_is_unregistered_and_only_applies_then_verifies(schema, monkeypatch):
    db = FakeDB()
    monkeypatch.setitem(sys.modules, "frappe", SimpleNamespace(db=db))
    patch = importlib.import_module(PATCH)
    assert not db.ddl and not db.reads
    app = Path(schema.__file__).parents[1]
    for registration in ("patches.txt", "hooks.py"):
        assert PATCH.rsplit(".", 1)[-1] not in (app / registration).read_text()
    db.metadata["TABLES"].pop()
    with pytest.raises(schema.SchemaMismatch):
        patch.execute()
    assert len(db.ddl) == 2
    assert db.reads == ["VERSION", "TABLES"]
