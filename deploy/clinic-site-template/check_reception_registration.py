"""Read-only diagnostic for an existing Reception account on one enrolled site."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
from types import SimpleNamespace


# Reviewed deployment profile (clinic-site-template/manifest.json). Version
# agreement is not attestation of installed source or image bytes.
_VERSIONS = ("16.54.0", "16.52.1", "16.6.1")
_RIGHTS = {"read": True, "create": True, "write": False, "delete": False, "export": False}
# Fields named by RegistrationStore's select, claim, and receipt update.
_RECEIPT_COLUMNS = {
    "site", "actor", "kind", "operation_key", "payload_digest", "state", "native_patient_id",
    "patient_creation", "receipt_modified", "creation", "modified",
}
_CHECKS = (
    "site_enrollment", "reviewed_versions", "database_read_only",
    "reception_account", "patient_permissions", "patient_naming", "patient_nickname",
    "contact_indexes", "healthcare_flags", "hook_manifest", "receipt_schema",
)
_SCOPE = "Diagnostic preflight only; this does not enable production registration or prove U1."


def _report(checks):
    statuses = checks.values()
    status = "fail" if "fail" in statuses else "unavailable" if "unavailable" in statuses else "pass"
    return {"status": status, "scope": _SCOPE, "checks": checks}


def _probe(checks, name, check):
    try:
        result = check()
    except Exception:
        result = None
    checks[name] = "pass" if result is True else "fail" if result is False else "unavailable"
    return result is True


def _enrolled(frappe, site, sites_path):
    from clinic_ui.core.production_enrollment import verify_production_enrollment

    frappe.init(site=site, sites_path=str(sites_path.resolve(strict=True)))
    return (
        frappe.local.site == site
        and frappe.conf.get("clinic_ui_production_read_enabled") is True
        and verify_production_enrollment(
            site, os.path.abspath(frappe.get_site_path("private")),
            os.environ.get("CLINIC_UI_PRODUCTION_MARKER_PATH"),
            frappe.conf.get("clinic_ui_production_site"),
            frappe.conf.get("clinic_ui_production_marker_sha256"),
        )
    )


def _reception_account(frappe, target):
    from clinic_ui.core import config, policy
    from clinic_ui.core.text import is_valid_identifier

    if (not is_valid_identifier(target) or target != target.strip()
            or target.casefold() in {"administrator", "guest"}):
        return False
    user = frappe.db.get_value(
        "User", target, ["name", "enabled", "user_type", "role_profile_name"],
        as_dict=True, cache=False,
    )
    if not user or user.get("name") != target or user.get("enabled") != 1 or user.get("user_type") != "System User":
        return False
    if user.get("role_profile_name") or frappe.get_all(
        "User Role Profile", filters={"parent": target, "parenttype": "User", "parentfield": "role_profiles"},
        fields=["name"], limit_page_length=1,
    ):
        return False
    rows = frappe.get_all(
        "Has Role", filters={"parent": target, "parenttype": "User", "parentfield": "roles"},
        fields=["role"],
    )
    roles = tuple(row["role"] for row in rows)
    automatic = set(policy.AUTOMATIC_FRAMEWORK_ROLES)
    reserved = {name.casefold() for name in automatic} | {"system manager"}
    role_map = config._role_map(frappe.conf.get("clinic_ui_production_role_map"))
    mapped = [name.casefold() for _, names in role_map or () for name in names]
    return (
        bool(role_map)
        and len(set(mapped)) == len(mapped) and not reserved.intersection(mapped)
        and len({role.casefold() for role in roles}) == len(roles)
        and not reserved.intersection(role.casefold() for role in roles)
        and set(frappe.get_roles(target)) - automatic == set(roles)
        and policy.fresh_role_problem(roles, dict(role_map), "REC") is None
    )


def _patient_permissions(frappe, target):
    from clinic_ui.core import owner_clinic_role_assignment as assignment
    from clinic_ui.core.patient_registration_roles import ORDINARY_RECEPTION_EDITOR_ROLE

    roles = set(frappe.get_roles(target))
    editor = ORDINARY_RECEPTION_EDITOR_ROLE
    grants = [
        row for row in frappe.get_meta("Patient", cached=False).permissions
        if row.get("role") in roles
    ]
    if editor in roles:
        editor_rows = [row for row in grants if row.get("role") == editor]
        if len(editor_rows) != 1 or editor_rows[0].get("parent") != "Patient":
            return False
        row = editor_rows[0]
        fields = row if isinstance(row, dict) else row.as_dict(no_private_properties=True)
        normalized = assignment.normalize_native_permission_row(
            editor, fields, tuple(assignment.KNOWN_PERMISSION_FLAGS),
        )
        if not assignment.reviewed_native_permissions_match(
            assignment.RECEPTION_EDITOR_KEY, [normalized],
        ):
            return False
    # A positive cached permission alone does not establish the current grant.
    base = [row for row in grants if row.get("permlevel") == 0]
    if (
        any(row.get("delete") or row.get("export") or (row.get("write") and row.get("role") != editor)
            for row in grants)
        or not any(row.get("read") == 1 and row.get("if_owner") == 0 for row in base)
        or not any(row.get("create") == 1 for row in base)
    ):
        return False
    patient_rules = frappe.get_all(
        "User Permission", filters={"user": target, "allow": "Patient"},
        fields=["apply_to_all_doctypes", "applicable_for"],
    )
    if any(
        row["apply_to_all_doctypes"] == 1 or row["applicable_for"] in (None, "", "Patient")
        for row in patient_rules
    ):
        return False
    if any(frappe.db.exists("DocShare", {"share_doctype": "Patient", "write": 1, **audience})
           for audience in ({"user": target}, {"everyone": 1})):
        return False
    return all(
        bool(frappe.has_permission("Patient", right, user=target, ignore_share_permissions=True)) == expected
        for right, expected in dict(_RIGHTS, write=editor in roles).items()
    )


def _patient_naming(frappe):
    meta = frappe.get_meta("Patient", cached=False)
    field = meta.get_field("naming_series")
    options = getattr(field, "options", None)
    default = getattr(field, "default", None)
    return (
        frappe.db.get_single_value("Healthcare Settings", "patient_name_by", cache=False) == "Naming Series"
        and meta.autoname == "naming_series:" and getattr(field, "fieldtype", None) == "Select"
        and isinstance(options, str) and bool(options.strip())
        and (default in (None, "") or default in options.splitlines())
        and not frappe.get_all("Document Naming Rule", filters={"document_type": "Patient", "disabled": 0},
                               fields=["name"], limit_page_length=1)
    )


def _patient_nickname(frappe):
    field = frappe.get_meta("Patient", cached=False).get_field("custom_nickname")
    return (
        getattr(field, "fieldtype", None) == "Data"
        and getattr(field, "reqd", None) == 0 and getattr(field, "permlevel", None) == 0
        and getattr(field, "options", None) in (None, "") and getattr(field, "default", None) in (None, "")
        and bool(frappe.db.has_column("Patient", "custom_nickname"))
    )


def _contact_indexes(frappe):
    rows = frappe.db.sql("SHOW INDEX FROM `tabPatient`", as_dict=True)
    columns = ("Column_name", "Non_unique", "Seq_in_index", "Sub_part", "Index_type", "Ignored")
    return all(
        [tuple(row[column] for column in columns) for row in rows
         if row["Key_name"] == f"clinic_patient_{field}_idx"]
        == [(field, 1, 1, None, "BTREE", "NO")]
        for field in ("mobile", "email")
    )


def _receipt_schema(frappe):
    from clinic_ui.runtime.patient_registration_store import RegistrationStore

    expected = frappe.conf.get("clinic_ui_patient_registration_schema_sha256")
    if expected is None:
        return None
    if not RegistrationStore(frappe.db._conn).schema_ready(expected):
        return False
    rows = frappe.db.sql(
        "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",
        ("clinic_ui_operation",), as_dict=True,
    )
    columns = {row["COLUMN_NAME"].lower() for row in rows}
    # The old ledger requires a committed workspace alias the store never
    # writes. Refuse the legacy footprint rather than guess its constraints.
    return _RECEIPT_COLUMNS <= columns and "workspace_patient_id" not in columns


def run(frappe, *, site, target, sites_path, versions):
    from clinic_ui.core.text import is_valid_identifier
    from clinic_ui.runtime.patient_registration_safety import _healthcare_safe, _hook_manifest_matches

    checks = dict.fromkeys(_CHECKS, "unavailable")
    _probe(checks, "reviewed_versions", lambda: versions == _VERSIONS if all(versions) else None)
    if (not is_valid_identifier(site) or site != site.strip() or site in {".", ".."}
            or any(char in site for char in "/\\")):
        checks["site_enrollment"] = "fail"
        return _report(checks)

    connected = False
    try:
        if _probe(checks, "site_enrollment", lambda: _enrolled(frappe, site, sites_path)):
            if frappe.conf.get("db_type") != "mariadb":
                checks["database_read_only"] = "fail"
            else:
                frappe.connect()
                connected = True
                frappe.db.sql("START TRANSACTION READ ONLY")
                checks["database_read_only"] = "pass"
                if _probe(checks, "reception_account", lambda: _reception_account(frappe, target)):
                    _probe(checks, "patient_permissions", lambda: _patient_permissions(frappe, target))
                _probe(checks, "patient_naming", lambda: _patient_naming(frappe))
                _probe(checks, "patient_nickname", lambda: _patient_nickname(frappe))
                _probe(checks, "contact_indexes", lambda: _contact_indexes(frappe))
                _probe(checks, "healthcare_flags", lambda: _healthcare_safe(frappe))
                gateway = SimpleNamespace(frappe=frappe, setting=frappe.conf.get)
                _probe(checks, "hook_manifest", lambda: _hook_manifest_matches(gateway))
                _probe(checks, "receipt_schema", lambda: _receipt_schema(frappe))
    except Exception:
        checks["database_read_only"] = "unavailable"
    finally:
        try:
            if connected:
                frappe.db.rollback()
        except Exception:
            checks["database_read_only"] = "unavailable"
        finally:
            try:
                frappe.destroy()
            except Exception:
                checks["database_read_only"] = "unavailable"
    return _report(checks)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse can echo input values on errors.
        raise ValueError from None


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument("--site", required=True, help="Exact site name, not a path")
    parser.add_argument("--sites-path", default="sites", type=Path)
    parser.add_argument("--target", required=True, help="Exact existing Reception System User")
    try:
        args = parser.parse_args(argv)
    except ValueError:
        report = _report({"arguments": "fail"})
    else:
        try:
            with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
                import frappe
                import erpnext
                import healthcare

                versions = tuple(getattr(app, "__version__", None) for app in (frappe, erpnext, healthcare))
                report = run(frappe, site=args.site, target=args.target, sites_path=args.sites_path,
                             versions=versions)
        except Exception:
            report = _report(dict.fromkeys(_CHECKS, "unavailable"))
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
