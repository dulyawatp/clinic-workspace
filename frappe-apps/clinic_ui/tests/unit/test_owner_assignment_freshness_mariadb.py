"""Multi-connection freshness/locking proof against a disposable MariaDB only.

Set CLINIC_UI_FRESHNESS_TEST_SOCKET, USER, PASSWORD and DATABASE to the socket
and credentials of a disposable database named ``owner_role_freshness_test_*``.
The suite creates and drops only its ``oaf_test_*`` tables. It never opens a
Frappe site or touches the 18093 UAT database.
"""

import os
import threading
import unittest

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.runtime import owner_assignment_freshness as freshness


PREFIX = "oaf_test_"
TABLES = freshness.AssignmentFreshnessTables(
    users=f"{PREFIX}user",
    user_roles=f"{PREFIX}has_role",
    roles=f"{PREFIX}role",
    permissions=f"{PREFIX}docperm",
    custom_permissions=f"{PREFIX}custom_docperm",
)
TABLE_NAMES = (
    TABLES.custom_permissions, TABLES.permissions, TABLES.user_roles,
    TABLES.roles, TABLES.users,
)
USER = "owner@example.test"
TARGET = "staff@example.test"
TARGET_VERSION = "2026-12-09 09:00:00.000001"


def _connect():
    import pymysql

    return pymysql.connect(
        unix_socket=os.environ["CLINIC_UI_FRESHNESS_TEST_SOCKET"],
        user=os.environ["CLINIC_UI_FRESHNESS_TEST_USER"],
        password=os.environ.get("CLINIC_UI_FRESHNESS_TEST_PASSWORD", ""),
        database=os.environ["CLINIC_UI_FRESHNESS_TEST_DATABASE"],
        charset="utf8mb4",
        autocommit=False,
    )


class OwnerAssignmentFreshnessMariaDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        required = (
            "CLINIC_UI_FRESHNESS_TEST_SOCKET",
            "CLINIC_UI_FRESHNESS_TEST_USER",
            "CLINIC_UI_FRESHNESS_TEST_DATABASE",
        )
        if any(not os.environ.get(key) for key in required):
            raise unittest.SkipTest(
                "set CLINIC_UI_FRESHNESS_TEST_* to a disposable MariaDB socket"
            )
        if not os.environ["CLINIC_UI_FRESHNESS_TEST_DATABASE"].startswith(
            "owner_role_freshness_test_"
        ):
            raise unittest.SkipTest(
                "database name must start with owner_role_freshness_test_"
            )
        try:
            import pymysql  # noqa: F401
        except Exception as exc:
            raise unittest.SkipTest("PyMySQL is unavailable") from exc

    def setUp(self):
        self.connection = _connect()
        cursor = self.connection.cursor()
        try:
            for table in TABLE_NAMES:
                cursor.execute(f"DROP TABLE IF EXISTS `{table}`")
            flag_columns = ", ".join(
                f"`{flag}` tinyint NOT NULL DEFAULT 0"
                for flag in sorted(assignment.KNOWN_PERMISSION_FLAGS)
            )
            row_columns = (
                "`name` varchar(140) NOT NULL PRIMARY KEY, "
                "`parent` varchar(140) NOT NULL, "
                "`role` varchar(140) NOT NULL, "
                "`permlevel` int NOT NULL DEFAULT 0, "
                "`docstatus` int NOT NULL DEFAULT 0, "
                "`if_owner` tinyint NOT NULL DEFAULT 0, "
                "`mask` tinyint NOT NULL DEFAULT 0, "
                "`match` varchar(255) NULL, "
                f"{flag_columns}"
            )
            cursor.execute(
                f"CREATE TABLE `{TABLES.users}` ("
                "`name` varchar(140) NOT NULL PRIMARY KEY, "
                "`modified` varchar(64) NOT NULL, `enabled` tinyint NOT NULL, "
                "`user_type` varchar(32) NOT NULL) ENGINE=InnoDB"
            )
            cursor.execute(
                f"CREATE TABLE `{TABLES.user_roles}` ("
                "`name` varchar(140) NOT NULL PRIMARY KEY, "
                "`parent` varchar(140) NOT NULL, "
                "`parenttype` varchar(32) NOT NULL, "
                "`parentfield` varchar(32) NOT NULL, "
                "`role` varchar(140) NOT NULL, KEY `parent` (`parent`)) "
                "ENGINE=InnoDB"
            )
            cursor.execute(
                f"CREATE TABLE `{TABLES.roles}` ("
                "`name` varchar(140) NOT NULL PRIMARY KEY, "
                "`disabled` tinyint NOT NULL DEFAULT 0, "
                "`desk_access` tinyint NOT NULL DEFAULT 0, "
                "`is_custom` tinyint NOT NULL DEFAULT 0, "
                "`restrict_to_domain` varchar(140) DEFAULT NULL, "
                "`owner` varchar(140) NOT NULL DEFAULT 'Administrator') ENGINE=InnoDB"
            )
            cursor.execute(
                f"CREATE TABLE `{TABLES.permissions}` ({row_columns}) ENGINE=InnoDB"
            )
            cursor.execute(
                f"CREATE TABLE `{TABLES.custom_permissions}` ({row_columns}) "
                "ENGINE=InnoDB"
            )
        finally:
            cursor.close()
        self.connection.commit()
        self._seed()

    def tearDown(self):
        if not hasattr(self, "connection"):
            return
        try:
            self.connection.rollback()
            cursor = self.connection.cursor()
            try:
                for table in TABLE_NAMES:
                    cursor.execute(f"DROP TABLE IF EXISTS `{table}`")
            finally:
                cursor.close()
            self.connection.commit()
        finally:
            self.connection.close()

    def _seed(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                f"INSERT INTO `{TABLES.users}` VALUES "
                "(%s, %s, 1, 'System User'), (%s, %s, 1, 'System User')",
                (USER, TARGET_VERSION, TARGET, TARGET_VERSION),
            )
            role_names = {
                "Clinic Admin", "System Manager", "Reception",
                *(assignment.REVIEWED_CATALOG[key]["role"]
                  for key in assignment.OWNER_ASSIGNMENT_VERIFIED_KEYS),
            }
            cursor.executemany(
                f"INSERT INTO `{TABLES.roles}` (name, disabled, desk_access) "
                "VALUES (%s, 0, 0)",
                [(role,) for role in sorted(role_names)],
            )
            cursor.executemany(
                f"INSERT INTO `{TABLES.user_roles}` "
                "(name, parent, parenttype, parentfield, role) "
                "VALUES (%s, %s, 'User', 'roles', %s)",
                [
                    ("owner-system-manager", USER, "System Manager"),
                    ("owner-clinic-admin", USER, "Clinic Admin"),
                    ("target-reception", TARGET, "Reception"),
                ],
            )
            idx = 0
            for key in sorted(assignment.OWNER_ASSIGNMENT_VERIFIED_KEYS):
                role = assignment.REVIEWED_CATALOG[key]["role"]
                for doctype, permissions in (
                    assignment.REVIEWED_CATALOG[key]["permissions"].items()
                ):
                    idx += 1
                    self._insert_permission(
                        cursor, TABLES.permissions, f"dp-{idx}", doctype,
                        role, permissions,
                    )
            # Keep interior and supremum primary-key gaps available to race tests.
            self._insert_permission(
                cursor, TABLES.custom_permissions, "custom-unrelated",
                "Unrelated Doctype", "Unrelated Role", {"read"},
            )
            self._insert_permission(
                cursor, TABLES.custom_permissions, "custom-z-last",
                "Z Unrelated Doctype", "Unrelated Role", {"read"},
            )
        finally:
            cursor.close()
        self.connection.commit()

    @staticmethod
    def _insert_permission(cursor, table, name, doctype, role, rights):
        columns = [
            "name", "parent", "role", "permlevel", "docstatus", "if_owner",
            "mask", "match",
        ] + sorted(assignment.KNOWN_PERMISSION_FLAGS)
        values = [name, doctype, role, 0, 0, 0, 0, None] + [
            int(flag in rights)
            for flag in sorted(assignment.KNOWN_PERMISSION_FLAGS)
        ]
        column_sql = ", ".join(f"`{column}`" for column in columns)
        value_sql = ", ".join(["%s"] * len(values))
        cursor.execute(
            f"INSERT INTO `{table}` ({column_sql}) VALUES ({value_sql})",
            tuple(values),
        )

    def _verify(self, connection=None, target_version=TARGET_VERSION, site_catalog=None):
        connection = connection or self.connection
        connection.begin()
        return freshness.lock_assignment_database_facts(
            connection,
            actor=USER,
            target=TARGET,
            target_version=target_version,
            site_catalog=assignment.release_catalog_definition() if site_catalog is None else site_catalog,
            tables=TABLES,
        )

    def _assert_competing_write_waits(self, statement, params):
        self.connection.begin()
        report = freshness.lock_assignment_database_facts(
            self.connection,
            actor=USER,
            target=TARGET,
            target_version=TARGET_VERSION,
            site_catalog=assignment.release_catalog_definition(),
            tables=TABLES,
        )
        self.assertTrue(report["database_facts_match"], report)
        self.assertEqual(report["proof_status"], "database_facts_only")

        attempting = threading.Event()
        completed = threading.Event()
        failures = []

        def compete():
            connection = _connect()
            try:
                connection.begin()
                attempting.set()
                cursor = connection.cursor()
                try:
                    cursor.execute(statement, params)
                finally:
                    cursor.close()
                connection.commit()
            except Exception as exc:  # surfaced in the test thread
                failures.append(exc)
                connection.rollback()
            finally:
                connection.close()
                completed.set()

        thread = threading.Thread(target=compete, daemon=True)
        thread.start()
        self.assertTrue(attempting.wait(2), "competing writer did not start")
        finished_early = completed.wait(0.3)
        if finished_early and failures:
            self.fail(f"competing writer failed instead of waiting: {failures!r}")
        self.assertFalse(
            finished_early,
            "competing writer was not serialized behind the confirmation locks",
        )
        self.connection.commit()
        self.assertTrue(completed.wait(5), "competing writer stayed blocked after commit")
        thread.join(timeout=1)
        self.assertFalse(failures, failures)

    @staticmethod
    def _permission_insert(table, name, doctype, role, rights):
        columns = ", ".join(
            [f"`{column}`" for column in (
                "name", "parent", "role", "permlevel", "docstatus", "if_owner",
                "mask", "match",
            )]
            + [f"`{flag}`" for flag in sorted(assignment.KNOWN_PERMISSION_FLAGS)]
        )
        placeholders = ", ".join(["%s"] * (8 + len(assignment.KNOWN_PERMISSION_FLAGS)))
        values = [name, doctype, role, 0, 0, 0, 0, None] + [
            int(flag in rights)
            for flag in sorted(assignment.KNOWN_PERMISSION_FLAGS)
        ]
        return (
            f"INSERT INTO `{table}` ({columns}) "
            f"VALUES ({placeholders})",
            tuple(values),
        )

    def _custom_permission_insert(self, name="custom-reader-patient",
                                  doctype="Patient",
                                  role="Clinic Reception Patient Reader"):
        return self._permission_insert(
            TABLES.custom_permissions, name, doctype, role, {"read", "write"},
        )

    def _assert_primary_scan_write_waits(self, table, statement, params):
        self.connection.begin()
        cursor = self.connection.cursor()
        try:
            cap = (
                freshness.MAX_DOCPERM_ROWS
                if table == TABLES.permissions
                else freshness.MAX_CUSTOM_DOCPERM_ROWS
            )
            rows = freshness.lock_bounded_primary_rows(cursor, table, cap=cap)
            self.assertLessEqual(len(rows), cap)
        finally:
            cursor.close()

        attempting = threading.Event()
        completed = threading.Event()
        failures = []

        def compete():
            connection = _connect()
            try:
                connection.begin()
                attempting.set()
                cursor = connection.cursor()
                try:
                    cursor.execute(statement, params)
                finally:
                    cursor.close()
                connection.commit()
            except Exception as exc:
                failures.append(exc)
                connection.rollback()
            finally:
                connection.close()
                completed.set()

        thread = threading.Thread(target=compete, daemon=True)
        thread.start()
        self.assertTrue(attempting.wait(2), "competing writer did not start")
        finished_early = completed.wait(0.3)
        if finished_early and failures:
            self.fail(f"competing writer failed instead of waiting: {failures!r}")
        self.assertFalse(
            finished_early,
            "writer bypassed the bounded shared PRIMARY scan locks",
        )
        self.connection.commit()
        self.assertTrue(completed.wait(5), "writer stayed blocked after scan transaction")
        thread.join(timeout=1)
        self.assertFalse(failures, failures)

    def test_target_version_change_wins_and_confirmation_refuses(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                f"UPDATE `{TABLES.users}` SET modified = %s WHERE name = %s",
                ("2026-12-09 09:00:00.000002", TARGET),
            )
        finally:
            cursor.close()
        self.connection.commit()
        report = self._verify()
        self.assertFalse(report["target_version_matches"])
        self.assertFalse(report["database_facts_match"])

    def test_last_actor_role_revocation_wins_and_confirmation_refuses(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                f"DELETE FROM `{TABLES.user_roles}` "
                "WHERE parent = %s",
                (USER,),
            )
        finally:
            cursor.close()
        self.connection.commit()
        report = self._verify()
        self.assertTrue(report["target_version_matches"])
        self.assertFalse(report["actor_account_matches"])
        self.assertFalse(report["database_facts_match"])

    def test_confirmation_rechecks_warmed_owner_authority_after_independent_revocation(self):
        # Exercise the actual private confirmation mixin with its pre-lock
        # authority result deliberately warmed, then revoke through another
        # MariaDB connection before confirmation acquires its fresh row locks.
        from tests.unit.test_owner_assignment_gateway import AssignmentGateway

        gateway = AssignmentGateway()
        def set_context(command):
            gateway.frappe.local.request.method = "POST"
            gateway.frappe.local.request.path = f"/api/method/{command}"
            gateway.frappe.local.form_dict.cmd = command

        review = gateway.store.issue_review(
            site=gateway.site,
            actor=USER,
            target_user=TARGET,
            target_version=TARGET_VERSION,
            catalog={
                key: (assignment.REVIEWED_CATALOG[key]["role"],)
                for key in assignment.OWNER_ASSIGNMENT_VERIFIED_KEYS
            },
            roles=["Clinic Admin"],
            profile={"role_profile_name": None, "role_profiles": ()},
            allowed_keys=tuple(assignment.OWNER_ASSIGNMENT_VERIFIED_KEYS),
            created_at=gateway.now,
            expires_at=gateway.now.replace(minute=gateway.now.minute + 1),
        )
        review_id = review.review_id
        self.assertTrue(review_id)
        gateway.framework_commit()
        self.assertTrue(gateway.owner_assignment_actor_authorized(gateway.frappe.session))

        connection = _connect()
        try:
            connection.begin()
            cursor = connection.cursor()
            try:
                cursor.execute(
                    f"DELETE FROM `{TABLES.user_roles}` "
                    "WHERE parent = %s",
                    (USER,),
                )
            finally:
                cursor.close()
            connection.commit()
        finally:
            connection.close()

        def locked_facts(*, company, **kwargs):
            report = freshness.lock_assignment_database_facts(self.connection, tables=TABLES, **kwargs)
            self.assertTrue(report["target_version_matches"])
            self.assertFalse(report["actor_account_matches"])
            return report
        gateway.owner_assignment_lock_database_facts = locked_facts
        # The adapter's real policy gate remains closed; bypass only this
        # independent source gate so the test isolates fresh DB authority.
        gateway.owner_assignment_native_policy_attested = lambda facts, *, actor, target: True
        set_context("clinic_ui.api.owner_staff.confirm_role_assignment")
        review = gateway.store.read_review(
            site=gateway.site, actor=USER, review_id=review_id,
        )
        receipt = gateway._assignment_receipt(review)
        self.connection.begin()
        response = gateway.owner_role_assignment_additive_save(
            actor=USER,
            review_id=review_id,
            target=TARGET,
            version=TARGET_VERSION,
            additions=["CLINICAL_MASTER_MAINTAINER"],
            receipt=receipt,
            csrf="csrf",
        )
        self.assertEqual(response, (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(gateway.doc.save_calls, [])
        self.assertEqual(gateway.store.claims, 0)
        self.connection.rollback()

    def test_docperm_role_delta_wins_and_confirmation_refuses(self):
        cursor = self.connection.cursor()
        try:
            self._insert_permission(
                cursor, TABLES.permissions, "reader-extra-doctype",
                "Unrelated Doctype", "Clinic Reception Patient Reader", {"read"},
            )
        finally:
            cursor.close()
        self.connection.commit()
        report = self._verify()
        self.assertFalse(report["catalog_matches"], report)
        self.assertFalse(report["database_facts_match"])

    def test_custom_docperm_role_delta_wins_and_confirmation_refuses(self):
        cursor = self.connection.cursor()
        try:
            self._insert_permission(
                cursor, TABLES.custom_permissions, "reader-extra-custom-doctype",
                "Unrelated Doctype", "Clinic Reception Patient Reader", {"read"},
            )
        finally:
            cursor.close()
        self.connection.commit()
        report = self._verify()
        self.assertFalse(report["catalog_matches"])
        self.assertFalse(report["database_facts_match"])

    def test_target_role_delta_wins_and_confirmation_refuses(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                f"INSERT INTO `{TABLES.user_roles}` "
                "(name, parent, parenttype, parentfield, role) "
                "VALUES ('target-system-manager', %s, 'User', 'roles', %s)",
                (TARGET, "System Manager"),
            )
        finally:
            cursor.close()
        self.connection.commit()
        report = self._verify()
        self.assertIn("System Manager", report["target_roles"])
        self.assertFalse(report["database_facts_match"])

    def test_custom_docperm_override_wins_and_confirmation_refuses(self):
        cursor = self.connection.cursor()
        try:
            self._insert_permission(
                cursor, TABLES.custom_permissions, "custom-reader-patient",
                "Patient", "Clinic Reception Patient Reader", {"read", "write"},
            )
        finally:
            cursor.close()
        self.connection.commit()
        report = self._verify()
        self.assertFalse(report["catalog_matches"])
        self.assertFalse(report["database_facts_match"])

    def test_custom_docperm_update_wins_and_confirmation_refuses(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                f"UPDATE `{TABLES.custom_permissions}` "
                "SET parent = %s, role = %s, `read` = 1, `write` = 1 "
                "WHERE name = %s",
                ("Patient", "Clinic Reception Patient Reader", "custom-unrelated"),
            )
        finally:
            cursor.close()
        self.connection.commit()
        report = self._verify()
        self.assertFalse(report["catalog_matches"])
        self.assertFalse(report["database_facts_match"])

    def test_target_update_waits_when_confirmation_locks_first(self):
        self._assert_competing_write_waits(
            f"UPDATE `{TABLES.users}` SET modified = %s WHERE name = %s",
            ("2026-12-09 09:00:00.000002", TARGET),
        )

    def test_owner_revocation_waits_when_confirmation_locks_first(self):
        self._assert_competing_write_waits(
            f"DELETE FROM `{TABLES.user_roles}` WHERE parent = %s AND role = %s",
            (USER, "System Manager"),
        )

    def test_docperm_role_delta_waits_when_confirmation_locks_first(self):
        statement, values = self._permission_insert(
            TABLES.permissions, "reader-extra-doctype", "Unrelated Doctype",
            "Clinic Reception Patient Reader", {"read"},
        )
        self._assert_competing_write_waits(statement, values)

    def test_custom_docperm_role_delta_waits_when_confirmation_locks_first(self):
        statement, values = self._permission_insert(
            TABLES.custom_permissions, "reader-extra-custom-doctype",
            "Unrelated Doctype", "Clinic Reception Patient Reader", {"read"},
        )
        self._assert_competing_write_waits(statement, values)

    def test_target_role_delta_waits_when_confirmation_locks_first(self):
        self._assert_competing_write_waits(
            f"INSERT INTO `{TABLES.user_roles}` "
            "(name, parent, parenttype, parentfield, role) "
            "VALUES ('target-system-manager', %s, 'User', 'roles', %s)",
            (TARGET, "System Manager"),
        )

    def test_custom_docperm_insertion_waits_when_confirmation_locks_first(self):
        statement, values = self._custom_permission_insert()
        self._assert_competing_write_waits(
            statement, values,
        )

    def test_custom_docperm_update_waits_when_confirmation_locks_first(self):
        self._assert_competing_write_waits(
            f"UPDATE `{TABLES.custom_permissions}` "
            "SET parent = %s, role = %s, `read` = 1, `write` = 1 WHERE name = %s",
            ("Patient", "Clinic Reception Patient Reader", "custom-unrelated"),
        )

    def test_matching_database_snapshot_still_fails_closed_on_unproven_sources(self):
        report = self._verify()
        self.assertTrue(report["catalog_matches"], report)
        self.assertTrue(report["catalog_serialized"])
        self.assertTrue(report["database_facts_match"])
        self.assertEqual(report["proof_status"], "database_facts_only")
        self.assertIn("site_config_cache_and_external_edits", report["unproven_sources"])
        self.assertIn("non_database_permission_hooks", report["unproven_sources"])
        self.connection.rollback()

    def test_freshness_refuses_non_release_config_despite_matching_native_grants(self):
        release = assignment.release_catalog_definition()
        reader = "REC_PATIENT_READER"
        for catalog in (
            {reader: release[reader]},
            assignment.site_catalog_definition(),
            dict(release, **{reader: dict(release[reader], permissions={"Patient": {"read": 1}})}),
            {key: (value["role"],) for key, value in release.items()},
        ):
            with self.subTest(catalog=catalog):
                report = self._verify(site_catalog=catalog)
                self.assertFalse(report["catalog_matches"])
                self.assertFalse(report["database_facts_match"])
                self.connection.rollback()

    def test_docperm_primary_scan_has_no_role_index_dependency(self):
        report = self._verify()
        self.assertTrue(report["catalog_matches"])
        self.assertTrue(report["catalog_serialized"])
        self.assertTrue(report["database_facts_match"])
        self.connection.rollback()

    def test_docperm_primary_shared_scan_blocks_insertions_in_each_key_gap(self):
        for name in ("00-before", "dp-3a-interior", "zz-after"):
            statement, values = self._permission_insert(
                TABLES.permissions, name, f"Unrelated {name}",
                "Unrelated Role", {"read"},
            )
            with self.subTest(name=name):
                self._assert_primary_scan_write_waits(
                    TABLES.permissions, statement, values,
                )

    def test_custom_docperm_primary_shared_scan_blocks_insertions_in_each_key_gap(self):
        for name in ("00-before", "n-interior", "zz-after"):
            statement, values = self._permission_insert(
                TABLES.custom_permissions, name, f"Unrelated {name}",
                "Unrelated Role", {"read"},
            )
            with self.subTest(name=name):
                self._assert_primary_scan_write_waits(
                    TABLES.custom_permissions, statement, values,
                )

    def test_primary_shared_scans_block_existing_permission_updates_and_deletes(self):
        for table, name in (
            (TABLES.permissions, "dp-1"),
            (TABLES.custom_permissions, "custom-unrelated"),
        ):
            with self.subTest(table=table, operation="update"):
                self._assert_primary_scan_write_waits(
                    table,
                    f"UPDATE `{table}` SET parent = %s WHERE name = %s",
                    ("Changed Unrelated Doctype", name),
                )
            with self.subTest(table=table, operation="delete"):
                self._assert_primary_scan_write_waits(
                    table,
                    f"DELETE FROM `{table}` WHERE name = %s",
                    (name,),
                )

    def test_empty_primary_scans_block_first_insert_and_supremum_insert(self):
        for table in (TABLES.permissions, TABLES.custom_permissions):
            cursor = self.connection.cursor()
            try:
                cursor.execute(f"DELETE FROM `{table}`")
            finally:
                cursor.close()
            self.connection.commit()
            statement, values = self._permission_insert(
                table, "first-empty-row", "Unrelated Empty Doctype",
                "Unrelated Role", {"read"},
            )
            with self.subTest(table=table):
                self._assert_primary_scan_write_waits(table, statement, values)

    def test_permission_scan_caps_refuse_oversized_tables(self):
        for table, cap in (
            (TABLES.permissions, freshness.MAX_DOCPERM_ROWS),
            (TABLES.custom_permissions, freshness.MAX_CUSTOM_DOCPERM_ROWS),
        ):
            cursor = self.connection.cursor()
            try:
                for idx in range(cap + 1):
                    self._insert_permission(
                        cursor, table, f"cap-{idx:05d}", f"Unrelated {idx}",
                        "Unrelated Role", {"read"},
                    )
            finally:
                cursor.close()
            self.connection.commit()
            self.connection.begin()
            cursor = self.connection.cursor()
            try:
                with self.subTest(table=table):
                    with self.assertRaises(
                        freshness.AssignmentFreshnessUnavailable
                    ):
                        freshness.lock_bounded_primary_rows(
                            cursor, table, cap=cap,
                        )
            finally:
                cursor.close()
                self.connection.rollback()

    def test_read_committed_connection_fails_closed(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
        finally:
            cursor.close()
        self.connection.begin()
        with self.assertRaises(freshness.AssignmentFreshnessUnavailable):
            freshness.lock_assignment_database_facts(
                self.connection,
                actor=USER,
                target=TARGET,
                target_version=TARGET_VERSION,
                site_catalog=assignment.release_catalog_definition(),
                tables=TABLES,
            )

    def test_empty_custom_docperm_table_insertion_waits_on_reviewed_doctype_gap(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute(f"DELETE FROM `{TABLES.custom_permissions}`")
        finally:
            cursor.close()
        self.connection.commit()
        statement, values = self._custom_permission_insert()
        self._assert_competing_write_waits(statement, values)
