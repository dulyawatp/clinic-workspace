"""Control fixtures only; no native connection or DDL execution."""

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from clinic_ui.core import production_enrollment

try:
    import install_reception_registration_store as installer
except ModuleNotFoundError as error:
    if error.name != "install_reception_registration_store":
        raise
    installer = None


TABLE = "clinic_ui_patient_registration_operation"
SITE = "enrolled.example.invalid"
DB = "_registration_test"
# Controlled expected SHOW CREATE shape; not a server-captured native fixture.
REVIEWED_DDL = f"""CREATE TABLE `{TABLE}` (
  `site` varchar(140) NOT NULL,
  `actor` varchar(140) NOT NULL,
  `kind` varchar(16) NOT NULL,
  `operation_key` varchar(128) NOT NULL,
  `payload_digest` varchar(64) NOT NULL,
  `state` varchar(16) NOT NULL,
  `native_patient_id` varchar(140) DEFAULT NULL,
  `patient_creation` datetime(6) DEFAULT NULL,
  `receipt_modified` datetime(6) DEFAULT NULL,
  `creation` datetime(6) NOT NULL,
  `modified` datetime(6) NOT NULL,
  PRIMARY KEY (`site`,`actor`,`kind`,`operation_key`),
  CONSTRAINT `ck_registration_kind` CHECK (`kind` = 'create'),
  CONSTRAINT `ck_registration_digest` CHECK (`payload_digest` REGEXP '^[0-9a-f]{{64}}$'),
  CONSTRAINT `ck_registration_receipt` CHECK (`state` = 'pending' AND `native_patient_id` IS NULL AND `patient_creation` IS NULL AND `receipt_modified` IS NULL OR `state` = 'committed' AND `native_patient_id` IS NOT NULL AND `patient_creation` IS NOT NULL AND `receipt_modified` IS NOT NULL)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_nopad_bin ROW_FORMAT=DYNAMIC"""


class FakeConnection:
    def __init__(self, ddl=REVIEWED_DDL):
        self.ddl = ddl
        self.session = (DB, "11.8.4-MariaDB", 0, 1, "STRICT_TRANS_TABLES", 1, 16384, "operator@localhost")
        self.visibility = ((1,),)
        self.triggers = ()
        self.calls = []

    def cursor(self):
        return FakeCursor(self)


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, params):
        connection = self.connection
        connection.calls.append((sql, params))
        if sql.startswith("SELECT DATABASE()"):
            self.rows = (connection.session,)
        elif sql.startswith("SELECT 1 FROM information_schema.SCHEMA_PRIVILEGES"):
            self.rows = connection.visibility
        elif "FROM information_schema.TRIGGERS" in sql:
            assert params == (TABLE,)
            self.rows = connection.triggers
        elif "FROM information_schema.TABLES" in sql:
            assert params == (TABLE,)
            self.rows = () if connection.ddl is None else (("BASE TABLE",),)
        elif sql == f"SHOW CREATE TABLE `{TABLE}`":
            self.rows = ((TABLE, connection.ddl),)
        elif sql.startswith(f"CREATE TABLE `{TABLE}` ("):
            assert self.connection.ddl is None and params == ()
            self.connection.ddl = REVIEWED_DDL
            self.rows = ()
        else:
            raise AssertionError(sql)

    def fetchall(self):
        return self.rows

    def close(self):
        pass


class InstallerTests(unittest.TestCase):
    def reconcile(self, connection, *, apply=False):
        self.assertIsNotNone(installer, "dedicated operator installer missing")
        return installer.reconcile(connection, database=DB, apply=apply)

    def test_exact_schema_is_noop_even_with_apply(self):
        connection = FakeConnection()
        self.assertEqual(self.reconcile(connection, apply=True), "ready")
        self.assertFalse(any(sql.startswith("CREATE TABLE") for sql, _ in connection.calls))
        self.assertTrue(all("clinic_ui_operation" not in sql for sql, _ in connection.calls))

    def test_status_absent_uses_no_ddl_then_apply_creates_only_dedicated_table(self):
        connection = FakeConnection(None)
        self.assertEqual(self.reconcile(connection), "absent")
        self.assertEqual(self.reconcile(connection, apply=True), "installed")
        creates = [sql for sql, _ in connection.calls if sql.startswith("CREATE TABLE")]
        self.assertEqual(len(creates), 1)
        self.assertNotIn("IF NOT EXISTS", creates[0])
        self.assertEqual(self.reconcile(connection, apply=True), "ready")

    def test_mismatch_extra_constraint_key_prefix_or_wrong_collation_refuses(self):
        for ddl in (
            REVIEWED_DDL.replace("datetime(6)", "datetime"),
            REVIEWED_DDL.replace("`operation_key`)", "`operation_key`(16))"),
            REVIEWED_DDL.replace("ROW_FORMAT=DYNAMIC", "ROW_FORMAT=COMPACT"),
            REVIEWED_DDL.replace("utf8mb4_nopad_bin", "utf8mb4_bin"),
            REVIEWED_DDL.replace("PRIMARY KEY", "CONSTRAINT `extra` CHECK (1), PRIMARY KEY"),
            REVIEWED_DDL.replace("PRIMARY KEY", "FOREIGN KEY (`site`) REFERENCES `elsewhere` (`id`), PRIMARY KEY"),
        ):
            with self.subTest(ddl=ddl):
                connection = FakeConnection(ddl)
                self.assertEqual(self.reconcile(connection, apply=True), "mismatch")
                self.assertFalse(any(sql.startswith("CREATE TABLE") for sql, _ in connection.calls))

    def test_dirty_or_unsupported_session_and_unproven_visibility_cannot_create(self):
        for field, value in ((0, "wrong_db"), (1, "11.4.0-MariaDB"), (2, 1),
                             (3, 0), (4, "NO_KEY_OPTIONS"), (5, 0), (6, 4096)):
            with self.subTest(field=field):
                connection = FakeConnection(None)
                session = list(connection.session)
                session[field] = value
                connection.session = tuple(session)
                self.assertEqual(self.reconcile(connection, apply=True), "unavailable")
        connection = FakeConnection(None)
        connection.visibility = ()
        self.assertEqual(self.reconcile(connection, apply=True), "unavailable")
        self.assertFalse(any(sql.startswith("CREATE TABLE") for sql, _ in connection.calls))

    def test_extra_trigger_refuses_even_when_ddl_matches(self):
        connection = FakeConnection()
        connection.triggers = ((1,),)
        self.assertEqual(self.reconcile(connection, apply=True), "mismatch")
        self.assertFalse(any(sql.startswith("CREATE TABLE") for sql, _ in connection.calls))

    def test_site_requires_exact_verified_enrollment_before_operator_connects(self):
        self.assertIsNotNone(installer, "dedicated operator installer missing")
        for resolved, enrolled, expected in ((SITE, True, "ready"), (SITE, False, "unavailable"),
                                             ("wrong.example.invalid", True, "unavailable")):
            with self.subTest(resolved=resolved, enrolled=enrolled):
                calls = []
                frappe = SimpleNamespace(
                    local=SimpleNamespace(site=resolved),
                    conf={"db_type": "mariadb", "db_name": DB, "clinic_ui_production_site": SITE,
                          "clinic_ui_production_read_enabled": True},
                    get_site_path=lambda part: f"/sites/{SITE}/{part}",
                    db=SimpleNamespace(_conn=FakeConnection()),
                    init=lambda **kwargs: calls.append(("init", kwargs["site"])),
                    connect=lambda: calls.append(("connect",)),
                    destroy=lambda: calls.append(("destroy",)),
                )
                with patch.object(production_enrollment, "verify_production_enrollment", return_value=enrolled):
                    self.assertEqual(installer.run(frappe, site=SITE, sites_path=Path(".")), expected)
                self.assertEqual(("connect",) in calls, expected == "ready")
                self.assertEqual(calls[-1], ("destroy",))
