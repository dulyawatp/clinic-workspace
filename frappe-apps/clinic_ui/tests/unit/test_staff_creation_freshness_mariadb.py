"""Opt-in read-visibility characterization on disposable MariaDB only.

Set CLINIC_UI_STAFF_CREATION_FRESHNESS_TEST_SOCKET, USER, DATABASE and
optionally PASSWORD with the same prefix. The database name must start with
staff_creation_freshness_test_. Only unique synthetic scf_test_* tables are
created and removed; no Frappe site or production table is used.
"""

import os
from types import SimpleNamespace
import unittest
from uuid import uuid4

from clinic_ui.runtime.staff_creation_freshness import staff_creation_current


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
            self.addCleanup(writer.rollback)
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

    def test_actual_writer_guard_denies_committed_revocation_against_stale_native_inputs(self):
        suffix = uuid4().hex
        tables = tuple(f"scf_test_{key}_{suffix}" for key in ("user", "grant", "role", "std", "custom", "types"))
        users, grants, roles, standard, custom, _ = tables
        actor = "staff-clerk@example.test"
        actor_role = "Custom Staff Clerk"
        candidate = "Clinic Cashier"
        acl_flags = (
            "if_owner", "read", "create", "write", "mask", "select",
            "delete", "share", "submit", "cancel", "amend",
        )
        acl_columns = ", ".join(f"`{flag}` tinyint NOT NULL DEFAULT 0" for flag in acl_flags)
        permission_schema = (
            "name varchar(140) PRIMARY KEY, parent varchar(140) NOT NULL, "
            "role varchar(140) NOT NULL, permlevel int NOT NULL, "
            f"{acl_columns}, KEY `parent` (`parent`)"
        )
        schemas = (
            "name varchar(140) PRIMARY KEY, enabled tinyint NOT NULL, user_type varchar(32) NOT NULL",
            "name varchar(140) PRIMARY KEY, parent varchar(140) NOT NULL, "
            "parenttype varchar(32) NOT NULL, parentfield varchar(32) NOT NULL, "
            "role varchar(140) NOT NULL, KEY `parent` (`parent`)",
            "name varchar(140) PRIMARY KEY, disabled tinyint NOT NULL, desk_access tinyint NOT NULL, "
            "is_custom tinyint NOT NULL, restrict_to_domain varchar(140) NULL",
            "parenttype varchar(32) NOT NULL DEFAULT 'DocType', "
            "parentfield varchar(32) NOT NULL DEFAULT 'permissions', " + permission_schema,
            permission_schema,
            "name varchar(140) PRIMARY KEY, doc_type varchar(140), perm_type varchar(140), docstatus tinyint",
        )
        metadata = {parent: [{
            **dict.fromkeys(acl_flags, 0), "read": 1, "create": int(parent == "User"),
            "role": actor_role, "permlevel": 0,
        }] for parent in ("Company", "Role", "User")}
        metadata["User"].append({
            **metadata["User"][0], "permlevel": 1, "create": 0, "write": 1,
        })
        writer = _connect()
        self.addCleanup(writer.close)
        with writer.cursor() as cursor:
            for table, schema in zip(tables, schemas):
                cursor.execute(f"CREATE TABLE `{table}` ({schema}) ENGINE=InnoDB")
                self.addCleanup(_drop, writer, table)
            self.addCleanup(writer.rollback)
            cursor.execute(f"INSERT INTO `{users}` VALUES (%s, 1, 'System User')", (actor,))
            cursor.execute(
                f"INSERT INTO `{grants}` VALUES ('grant-1', %s, 'User', 'roles', %s)",
                (actor, actor_role),
            )
            cursor.execute(f"INSERT INTO `{roles}` VALUES (%s, 0, 1, 1, NULL), (%s, 0, 1, 1, NULL)",
                           (actor_role, candidate))
            for parent, rows in metadata.items():
                for row in rows:
                    level = row["permlevel"]
                    cursor.execute(
                        f"INSERT INTO `{standard}` "
                        "(name, parent, role, permlevel, `read`, `create`, `write`) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (f"{parent}-{level}", parent, actor_role, level,
                         row["read"], row["create"], row["write"]),
                    )
        writer.commit()

        reader = _connect()
        self.addCleanup(reader.close)
        with reader.cursor() as cursor:
            cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            reader.begin()
            query = f"SELECT role FROM `{grants}` WHERE parent = %s"
            cursor.execute(query, (actor,))
            stored_roles = [row[0] for row in cursor.fetchall()]
            self.assertEqual(stored_roles, [actor_role])
            gateway = SimpleNamespace(frappe=SimpleNamespace(
                get_roles=lambda _actor: ["All", "Guest", "Desk User", *stored_roles],
                permissions=SimpleNamespace(get_doctype_ptype_map=lambda: {}),
                get_meta=lambda parent: SimpleNamespace(permissions=metadata[parent]),
                get_doc=lambda _, name: SimpleNamespace(
                    name=name, disabled=0, desk_access=1, is_custom=1, restrict_to_domain=None,
                ),
            ))
            self.assertTrue(staff_creation_current(gateway, reader, actor, (candidate,), tables=tables))
            reader.rollback()  # Release the positive control's locks before the second transaction.

            reader.begin()
            cursor.execute(query, (actor,))
            self.assertEqual(cursor.fetchall(), ((actor_role,),))
            with writer.cursor() as update:
                update.execute(f"DELETE FROM `{grants}` WHERE name = %s", ("grant-1",))
                self.assertEqual(update.rowcount, 1)
            writer.commit()

            cursor.execute(query, (actor,))
            self.assertEqual(cursor.fetchall(), ((actor_role,),))
            self.assertFalse(staff_creation_current(gateway, reader, actor, (candidate,), tables=tables))
        reader.rollback()
