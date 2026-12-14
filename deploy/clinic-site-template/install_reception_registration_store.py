"""Status or explicit one-table install for the dormant Reception receipt store."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import re

from clinic_ui.core import patient_registration_schema as schema, production_enrollment
from clinic_ui.core.text import is_valid_text


_VERSION = re.compile(r"11\.8\.\d+-MariaDB(?:[-+][A-Za-z0-9._+~-]+)?")
_ACCOUNT = re.compile(r"([A-Za-z0-9_.-]+)@([A-Za-z0-9_.:%-]+)")
_SQL_MODES = {
    "ERROR_FOR_DIVISION_BY_ZERO", "NO_AUTO_CREATE_USER", "NO_ENGINE_SUBSTITUTION",
    "NO_ZERO_DATE", "NO_ZERO_IN_DATE", "ONLY_FULL_GROUP_BY", "STRICT_ALL_TABLES",
    "STRICT_TRANS_TABLES",
}
_SESSION = (
    "SELECT DATABASE(), VERSION(), @@in_transaction, @@sql_quote_show_create, "
    "@@sql_mode, @@check_constraint_checks, @@innodb_page_size, CURRENT_USER()"
)
# Require a direct grant, not a guess based on empty trigger metadata or role
# membership. Exact scope only; wildcard-pattern schema grants need separate review.
_TRIGGER_VISIBILITY = """
SELECT 1 FROM information_schema.SCHEMA_PRIVILEGES
WHERE BINARY GRANTEE = BINARY %s AND BINARY TABLE_SCHEMA = BINARY DATABASE()
  AND PRIVILEGE_TYPE = 'TRIGGER'
UNION ALL
SELECT 1 FROM information_schema.USER_PRIVILEGES
WHERE BINARY GRANTEE = BINARY %s AND PRIVILEGE_TYPE = 'TRIGGER'
UNION ALL
SELECT 1 FROM information_schema.TABLE_PRIVILEGES
WHERE BINARY GRANTEE = BINARY %s AND BINARY TABLE_SCHEMA = BINARY DATABASE()
  AND BINARY TABLE_NAME = BINARY %s AND PRIVILEGE_TYPE = 'TRIGGER'
LIMIT 1
""".strip()
_TABLE_TYPE = (
    "SELECT TABLE_TYPE FROM information_schema.TABLES "
    "WHERE BINARY TABLE_SCHEMA = BINARY DATABASE() AND BINARY TABLE_NAME = BINARY %s"
)
_TRIGGERS = (
    "SELECT 1 FROM information_schema.TRIGGERS "
    "WHERE BINARY EVENT_OBJECT_SCHEMA = BINARY DATABASE() AND BINARY EVENT_OBJECT_TABLE = BINARY %s LIMIT 1"
)


def _sql(connection, statement, params=(), *, read=True):
    cursor = connection.cursor()
    try:
        cursor.execute(statement, params)
        return tuple(cursor.fetchall()) if read else None
    finally:
        cursor.close()


def _operator_account(connection, database):
    rows = _sql(connection, _SESSION)
    if len(rows) != 1 or type(rows[0]) is not tuple or len(rows[0]) != 8:
        return None
    db, version, in_transaction, quote, modes, checks, page, account = rows[0]
    if (
        not isinstance(database, str) or not database or db != database
        or not isinstance(version, str) or not _VERSION.fullmatch(version)
        or type(in_transaction) is not int or in_transaction != 0
        or quote != 1 or checks != 1 or type(page) is not int or page < 16384
        or not isinstance(modes, str) or not (set(modes.split(",")) - {""}) <= _SQL_MODES
        or not isinstance(account, str)
    ):
        return None
    match = _ACCOUNT.fullmatch(account)
    return f"'{match[1]}'@'{match[2]}'" if match else None


def _status(connection, account):
    if _sql(connection, _TRIGGER_VISIBILITY, (account, account, account, schema.TABLE)) != ((1,),):
        return "unavailable"
    rows = _sql(connection, _TABLE_TYPE, (schema.TABLE,))
    if rows not in ((), (("BASE TABLE",),)):
        return "mismatch"
    if _sql(connection, _TRIGGERS, (schema.TABLE,)):
        return "mismatch"
    if not rows:
        return "absent"
    return "ready" if schema.reviewed_definition(_sql(connection, schema.SHOW_CREATE)) else "mismatch"


def reconcile(connection, *, database, apply=False):
    """Only for a fresh, dedicated operator connection; never implicitly commit DML."""
    try:
        account = _operator_account(connection, database)
        if account is None:
            return "unavailable"
        status = _status(connection, account)
        if status != "absent" or apply is not True:
            return status
        # CREATE implicitly commits even when unsuccessful. Recheck cleanliness
        # directly before DDL; this routine never starts a transaction or runs DML.
        if _operator_account(connection, database) != account:
            return "unavailable"
        _sql(connection, schema.CREATE_DDL, read=False)
        status = _status(connection, account)
        return {"ready": "installed", "mismatch": "mismatch"}.get(status, "unavailable")
    except Exception:
        return "unavailable"


def run(frappe, *, site, sites_path, apply=False):
    if (not is_valid_text(site, 140) or site != site.strip() or site in {".", ".."}
            or any(char in site for char in "/\\")):
        return "unavailable"
    status = "unavailable"
    try:
        frappe.init(site=site, sites_path=str(sites_path.resolve(strict=True)))
        if (
            frappe.local.site == site and frappe.conf.get("db_type") == "mariadb"
            and frappe.conf.get("clinic_ui_production_read_enabled") is True
            and production_enrollment.verify_production_enrollment(
                site, os.path.abspath(frappe.get_site_path("private")),
                os.environ.get("CLINIC_UI_PRODUCTION_MARKER_PATH"),
                frappe.conf.get("clinic_ui_production_site"),
                frappe.conf.get("clinic_ui_production_marker_sha256"),
            )
        ):
            frappe.connect()
            if frappe.db._conn is None:
                frappe.db.connect()
            status = reconcile(frappe.db._conn, database=frappe.conf.get("db_name"), apply=apply)
    except Exception:
        status = "unavailable"
    finally:
        try:
            frappe.destroy()
        except Exception:
            status = "unavailable"
    return status


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError from None


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument("--site", required=True, help="Exact enrolled site name, not a path")
    parser.add_argument("--sites-path", default="sites", type=Path)
    parser.add_argument("--apply", action="store_true", help="Create only the reviewed absent table")
    try:
        args = parser.parse_args(argv)
        with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
            import frappe

            status = run(frappe, site=args.site, sites_path=args.sites_path, apply=args.apply)
    except Exception:
        status = "unavailable"
    print(json.dumps({"status": status, "scope": "Storage only; does not enable production registration."}))
    return 0 if status in {"ready", "installed"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
