"""Opt-in read-visibility characterization on disposable MariaDB only.

Set CLINIC_UI_STAFF_CREATION_FRESHNESS_TEST_SOCKET, USER, DATABASE and
optionally PASSWORD with the same prefix. The database name must start with
staff_creation_freshness_test_. Only unique synthetic scf_test_* tables are
created and removed; no Frappe site or production table is used.
"""

import os
import unittest
from uuid import uuid4


_ENV = "CLINIC_UI_STAFF_CREATION_FRESHNESS_TEST_"


def _connect():
    import pymysql

    return pymysql.connect(
        unix_socket=os.environ[_ENV + "SOCKET"],
        user=os.environ[_ENV + "USER"],
        password=os.environ.get(_ENV + "PASSWORD", ""),
        database=os.environ[_ENV + "DATABASE"],
        charset="utf8mb4",
        autocommit=False,
    )


def _drop(connection, table):
    with connection.cursor() as cursor:
        cursor.execute(f"DROP TABLE `{table}`")
    connection.commit()


class StaffCreationFreshnessMariaDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if any(not os.environ.get(_ENV + key) for key in ("SOCKET", "USER", "DATABASE")):
            raise unittest.SkipTest(f"set {_ENV}* to a disposable MariaDB socket")
        if not os.environ[_ENV + "DATABASE"].startswith("staff_creation_freshness_test_"):
            raise unittest.SkipTest("database name must start with staff_creation_freshness_test_")
        try:
            import pymysql  # noqa: F401
        except ImportError as exc:
            raise unittest.SkipTest("PyMySQL is unavailable") from exc

    def test_repeatable_read_can_hide_actor_revocation_and_extra_cashier_grant(self):
        suffix = uuid4().hex
        actor_roles = f"scf_test_actor_{suffix}"
        permissions = f"scf_test_perm_{suffix}"
        actor = "staff-clerk@example.test"
        role = "Clinic Cashier"
        unrelated_parent = "Payment Entry"
        writer = _connect()
        self.addCleanup(writer.close)
        with writer.cursor() as cursor:
            for table in (actor_roles, permissions):
                cursor.execute(
                    f"CREATE TABLE `{table}` ("
                    "name varchar(140) PRIMARY KEY, parent varchar(140) NOT NULL, "
                    "role varchar(140) NOT NULL, KEY `parent` (`parent`)) ENGINE=InnoDB"
                )
                self.addCleanup(_drop, writer, table)
            cursor.execute(f"INSERT INTO `{actor_roles}` VALUES (%s, %s, %s)", (
                "grant-1", actor, "Custom Staff Clerk",
            ))
            cursor.execute(f"INSERT INTO `{permissions}` VALUES (%s, %s, %s), (%s, %s, %s)", (
                "perm-1", "Company", role, "perm-2", "Sales Invoice", role,
            ))
        writer.commit()

        reader = _connect()
        self.addCleanup(reader.close)
        with reader.cursor() as cursor:
            cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            reader.begin()
            actor_query = f"SELECT role FROM `{actor_roles}` WHERE parent = %s"
            catalog_query = f"SELECT parent FROM `{permissions}` WHERE role = %s ORDER BY parent"
            cursor.execute(actor_query, (actor,))
            self.assertEqual(cursor.fetchall(), (("Custom Staff Clerk",),))
            cursor.execute(catalog_query, (role,))
            self.assertEqual(cursor.fetchall(), (("Company",), ("Sales Invoice",)))

            with writer.cursor() as update:
                update.execute(f"DELETE FROM `{actor_roles}` WHERE name = %s", ("grant-1",))
                self.assertEqual(update.rowcount, 1)
                update.execute(f"INSERT INTO `{permissions}` VALUES (%s, %s, %s)", (
                    "perm-3", unrelated_parent, role,
                ))
            writer.commit()

            cursor.execute(actor_query, (actor,))
            self.assertEqual(cursor.fetchall(), (("Custom Staff Clerk",),))
            cursor.execute(catalog_query, (role,))
            self.assertEqual(cursor.fetchall(), (("Company",), ("Sales Invoice",)))

            cursor.execute(actor_query + " FOR UPDATE", (actor,))
            self.assertEqual(cursor.fetchall(), ())
            # Current read of the known injected parent proves visibility only.
            # It does not show how to cover an arbitrary parent or gap with
            # bounded locks, or prove anything about stock indexes or the app.
            cursor.execute(
                f"SELECT role FROM `{permissions}` WHERE parent = %s LOCK IN SHARE MODE",
                (unrelated_parent,),
            )
            self.assertEqual(cursor.fetchall(), ((role,),))
        reader.rollback()
