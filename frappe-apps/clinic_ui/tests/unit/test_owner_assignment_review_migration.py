import importlib.util
import unittest
from pathlib import Path

from clinic_ui.core import role_assignment_review_schema as schema


SCRIPT = (
    Path(__file__).resolve().parents[4]
    / "deploy" / "clinic-site-template"
    / "migrate_owner_role_assignment_review_v1.py"
)
SPEC = importlib.util.spec_from_file_location("owner_review_migration", SCRIPT)
migration = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(migration)


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.rows = ()
        self.rowcount = 1

    def execute(self, sql, params=()):
        self.connection.statements.append((sql, params))
        if sql == schema.SHOW_CREATE:
            ddl = (
                schema.CREATE_DDL if self.connection.version == "v2"
                else schema.V1_CREATE_DDL if self.connection.version == "v1"
                else "CREATE TABLE drift"
            )
            self.rows = ((schema.TABLE, ddl),)
        elif sql.startswith("SELECT 1 FROM information_schema.TRIGGERS"):
            self.rows = ()
        elif sql.startswith("SELECT TABLE_NAME FROM information_schema.TABLES"):
            self.rows = (("already-there",),) if self.connection.backup_exists else ()
        elif sql.startswith("SELECT COUNT(*) FROM"):
            self.rows = ((self.connection.row_count,),)
        elif sql.startswith("CREATE TABLE"):
            self.connection.backup_created = True
            self.rows = ()
        elif sql.startswith("INSERT INTO"):
            self.connection.backup_copied = True
            self.rows = ()
        elif sql.startswith("ALTER TABLE"):
            self.connection.version = "v2"
            self.rows = ()
        else:
            raise AssertionError(f"unexpected SQL: {sql}")

    def fetchall(self):
        return self.rows

    def close(self):
        pass


class FakeConnection:
    def __init__(self, *, version="v1", row_count=4, backup_exists=False):
        self.version = version
        self.row_count = row_count
        self.backup_exists = backup_exists
        self.backup_created = False
        self.backup_copied = False
        self.statements = []

    def cursor(self):
        return FakeCursor(self)


class OwnerReviewMigrationTests(unittest.TestCase):
    def test_dry_run_attests_exact_v1_and_executes_no_ddl(self):
        connection = FakeConnection()
        self.assertEqual(
            migration.migrate(connection),
            "dry_run_ready",
        )
        self.assertFalse(any(
            sql.startswith(("CREATE ", "INSERT ", "ALTER ", "DROP ", "DELETE "))
            for sql, _ in connection.statements
        ))

    def test_schema_drift_refuses_without_ddl(self):
        connection = FakeConnection(version="drift")
        self.assertEqual(migration.migrate(
            connection, apply=True, backup_table="clinic_ui_role_assignment_review_backup_20261209",
            external_backup_confirmed=True,
        ), "drift")
        self.assertFalse(any(
            sql.startswith(("CREATE ", "INSERT ", "ALTER ", "DROP ", "DELETE "))
            for sql, _ in connection.statements
        ))

    def test_apply_requires_explicit_external_backup_confirmation(self):
        connection = FakeConnection()
        self.assertEqual(migration.migrate(
            connection, apply=True,
            backup_table="clinic_ui_role_assignment_review_backup_20261209",
        ), "external_backup_required")
        self.assertFalse(connection.backup_created)

    def test_apply_copies_before_alter_and_preserves_backup(self):
        connection = FakeConnection()
        result = migration.migrate(
            connection, apply=True,
            backup_table="clinic_ui_role_assignment_review_backup_20261209",
            external_backup_confirmed=True,
        )
        self.assertEqual(result, "migrated")
        sql = [statement for statement, _ in connection.statements]
        create = next(index for index, statement in enumerate(sql)
                      if statement.startswith("CREATE TABLE"))
        copy = next(index for index, statement in enumerate(sql)
                    if statement.startswith("INSERT INTO"))
        alter = next(index for index, statement in enumerate(sql)
                     if statement.startswith("ALTER TABLE"))
        self.assertLess(create, copy)
        self.assertLess(copy, alter)
        self.assertFalse(any(
            statement.startswith(("DROP TABLE", "TRUNCATE ", "DELETE "))
            for statement in sql
        ))
        self.assertTrue(connection.backup_created)
        self.assertTrue(connection.backup_copied)

    def test_existing_backup_refuses_without_ddl(self):
        connection = FakeConnection(backup_exists=True)
        self.assertEqual(migration.migrate(
            connection, apply=True,
            backup_table="clinic_ui_role_assignment_review_backup_20261209",
            external_backup_confirmed=True,
        ), "backup_exists")
        self.assertFalse(any(
            sql.startswith(("CREATE ", "INSERT ", "ALTER ", "DROP ", "DELETE "))
            for sql, _ in connection.statements
        ))


if __name__ == "__main__":
    unittest.main()
