"""Real MariaDB proof for the reviewed synthetic v1→v2 table migration only."""

import importlib.util
import os
import unittest
from datetime import datetime
from pathlib import Path

REQUIRED_ENV = (
    "CLINIC_UI_REVIEW_TEST_HOST",
    "CLINIC_UI_REVIEW_TEST_USER",
    "CLINIC_UI_REVIEW_TEST_DATABASE",
)
BACKUP = "clinic_ui_role_assignment_review_backup_20261209"


def _migration_module():
    path = (
        Path(__file__).resolve().parents[4]
        / "deploy" / "clinic-site-template"
        / "migrate_owner_role_assignment_review_v1.py"
    )
    spec = importlib.util.spec_from_file_location("owner_review_migration_mariadb", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OwnerAssignmentReviewMigrationMariaDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if any(not os.environ.get(name) for name in REQUIRED_ENV):
            raise unittest.SkipTest("disposable MariaDB credentials are not configured")
        try:
            import pymysql
        except Exception:
            raise unittest.SkipTest("PyMySQL is not installed") from None
        from clinic_ui.core import role_assignment_review_schema as schema
        from clinic_ui.runtime.owner_assignment_writer import RoleAssignmentReviewStore

        cls.pymysql = pymysql
        cls.schema = schema
        cls.store_type = RoleAssignmentReviewStore
        cls.migration = _migration_module()

    def setUp(self):
        self.connection = self.pymysql.connect(
            host=os.environ["CLINIC_UI_REVIEW_TEST_HOST"],
            port=int(os.environ.get("CLINIC_UI_REVIEW_TEST_PORT", "3306")),
            user=os.environ["CLINIC_UI_REVIEW_TEST_USER"],
            password=os.environ.get("CLINIC_UI_REVIEW_TEST_PASSWORD", ""),
            database=os.environ["CLINIC_UI_REVIEW_TEST_DATABASE"],
            charset="utf8mb4",
            autocommit=False,
        )
        cursor = self.connection.cursor()
        try:
            cursor.execute(f"DROP TABLE IF EXISTS `{BACKUP}`")
            cursor.execute(f"DROP TABLE IF EXISTS `{self.schema.TABLE}`")
            cursor.execute(self.schema.V1_CREATE_DDL)
            cursor.execute("SELECT UTC_TIMESTAMP(6)")
            self.now = cursor.fetchone()[0]
            self._seed(cursor)
        finally:
            cursor.close()
        self.connection.commit()

    def tearDown(self):
        try:
            self.connection.rollback()
            cursor = self.connection.cursor()
            try:
                cursor.execute(f"DROP TABLE IF EXISTS `{BACKUP}`")
                cursor.execute(f"DROP TABLE IF EXISTS `{self.schema.TABLE}`")
            finally:
                cursor.close()
            self.connection.commit()
        finally:
            self.connection.close()

    def _seed(self, cursor):
        base = {
            "target_user": "staff@example.test",
            "target_version": "v1",
            "catalog_digest": "c" * 64,
            "catalog_json": '{"CLINICAL_MASTER_MAINTAINER":["Clinic Clinical Master Maintainer"]}',
            "roles_json": '["Clinic Admin"]',
            "profile_json": '{"role_profile_name":null,"role_profiles":[]}',
            "profile_digest": "d" * 64,
            "allowed_keys_json": '["CLINICAL_MASTER_MAINTAINER"]',
            "creation": self.now,
            "modified": self.now,
        }
        rows = (
            ("a" * 64, "pending", None, None, None, None),
            ("b" * 64, "applied", "e" * 64,
             '["CLINICAL_MASTER_MAINTAINER"]',
             '{"v":"validated applied fixture"}', self.now),
            ("c" * 64, "unknown", "f" * 64,
             '["CLINICAL_MASTER_MAINTAINER"]', None, self.now),
        )
        sql = (
            f"INSERT INTO `{self.schema.TABLE}` "
            "(site, actor, review_id, target_user, target_version, catalog_digest, "
            "catalog_json, roles_json, profile_json, profile_digest, allowed_keys_json, "
            "state, expires_at, request_digest, requested_additions_json, outcome_json, "
            "receipt_modified, creation, modified) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        )
        for review_id, state, digest, additions, outcome, receipt_modified in rows:
            cursor.execute(sql, (
                "migration.example", "owner@example.test", review_id,
                base["target_user"], base["target_version"], base["catalog_digest"],
                base["catalog_json"], base["roles_json"], base["profile_json"],
                base["profile_digest"], base["allowed_keys_json"], state,
                self.now.replace(year=self.now.year + 1), digest, additions, outcome,
                receipt_modified, base["creation"], base["modified"],
            ))

    def _rows(self, table):
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                f"SELECT site, actor, review_id, target_user, target_version, "
                f"catalog_digest, catalog_json, roles_json, profile_json, "
                f"profile_digest, allowed_keys_json, state, expires_at, "
                f"request_digest, requested_additions_json, outcome_json, "
                f"receipt_modified, creation, modified FROM `{table}` "
                "ORDER BY review_id"
            )
            return tuple(cursor.fetchall())
        finally:
            cursor.close()

    def test_migration_dry_run_backup_gate_exact_v1_drift_and_retention(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute(self.schema.SHOW_CREATE)
            v1 = cursor.fetchall()
            self.assertTrue(self.schema.reviewed_v1_definition(v1))
            self.assertFalse(self.schema.reviewed_definition(v1))
        finally:
            cursor.close()

        original = self._rows(self.schema.TABLE)
        store = self.store_type(self.connection)
        self.assertFalse(store.schema_ready())
        self.assertEqual(self.migration.migrate(self.connection), "dry_run_ready")
        self.assertEqual(self._rows(self.schema.TABLE), original)
        self.assertEqual(self.migration.migrate(
            self.connection, apply=True, backup_table=BACKUP,
        ), "external_backup_required")
        self.assertEqual(self.migration.migrate(
            self.connection, apply=True, backup_table=BACKUP,
            external_backup_confirmed=True,
        ), "migrated")

        cursor = self.connection.cursor()
        try:
            cursor.execute(self.schema.SHOW_CREATE)
            v2 = cursor.fetchall()
            cursor.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE BINARY TABLE_SCHEMA = BINARY DATABASE() "
                "AND BINARY TABLE_NAME = BINARY %s",
                (BACKUP,),
            )
            backup_exists = cursor.fetchall()
        finally:
            cursor.close()
        self.assertTrue(self.schema.reviewed_definition(v2))
        self.assertTrue(store.schema_ready())
        self.assertEqual(backup_exists, ((BACKUP,),))
        self.assertEqual(self._rows(self.schema.TABLE), original)
        self.assertEqual(self._rows(BACKUP), original)
        self.assertEqual(
            {row[11] for row in self._rows(self.schema.TABLE)},
            {"pending", "applied", "unknown"},
        )

    def test_exact_v1_drift_refuses_real_migration_without_mutation(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                f"ALTER TABLE `{self.schema.TABLE}` ADD COLUMN `unreviewed` int NULL"
            )
        finally:
            cursor.close()
        self.connection.commit()
        before = self._rows(self.schema.TABLE)
        self.assertEqual(self.migration.migrate(
            self.connection, apply=True, backup_table=BACKUP,
            external_backup_confirmed=True,
        ), "drift")
        self.assertEqual(self._rows(self.schema.TABLE), before)
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE BINARY TABLE_SCHEMA = BINARY DATABASE() "
                "AND BINARY TABLE_NAME = BINARY %s",
                (BACKUP,),
            )
            self.assertEqual(cursor.fetchall(), ())
        finally:
            cursor.close()


if __name__ == "__main__":
    unittest.main()
