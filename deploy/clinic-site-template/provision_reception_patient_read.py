"""Status and explicit native provisioning for the reviewed Reception Patient read."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path

from clinic_ui.core import production_enrollment
from clinic_ui.core.text import is_valid_identifier


ROLE = "Clinic Reception Patient Reader"
ROLE_METADATA = {
    "role_name": ROLE,
    "is_custom": 1,
    "disabled": 0,
    "desk_access": 0,
    "two_factor_auth": 0,
    "home_page": None,
    "restrict_to_domain": None,
}
EXPECTED = (ROLE, 0, 0, ("read",))


def _patient_meta(frappe):
    """Fresh in-transaction Patient metadata without publishing a cache entry."""
    return frappe.get_attr("frappe.model.meta.Meta")("Patient")


def _effective_patient(meta, rights):
    return Counter(
        _permission_signature(row, rights)
        for row in meta.permissions
    )


def _permission_signature(row, rights):
    """Role, permission level, owner scope, and all enabled native rights."""
    return (
        row.get("role"), row.get("permlevel"), row.get("if_owner"),
        tuple(key for key in rights if row.get(key)),
    )


def _patient_rights(frappe):
    checks = [
        {field.get("fieldname") for field in frappe.get_meta(doctype, cached=False).fields
         if field.get("fieldtype") == "Check"}
        for doctype in ("DocPerm", "Custom DocPerm")
    ]
    if not checks[0].issubset(checks[1]):
        raise ValueError("Custom DocPerm cannot preserve all stock permission flags")
    return tuple(sorted((checks[1] | set(frappe.permissions.get_rights("Patient"))) - {"if_owner"}))


def _has_foreign_role_references(frappe, role):
    for meta, parent_key in (("DocField", "parent"), ("Custom Field", "dt")):
        links = frappe.get_all(
            meta, filters={"fieldtype": "Link", "options": "Role"}, fields=[parent_key, "fieldname"],
        )
        for field in links:
            doctype, key = field[parent_key], field["fieldname"]
            if (doctype, key) in {("DocPerm", "role"), ("Custom DocPerm", "role"),
                                  ("Has Role", "role")}:
                continue  # Checked against the closed set below.
            if frappe.db.table_exists(doctype) and frappe.get_all(
                    doctype, filters={key: role}, fields=["name"]):
                return True
    return False


def patient_reader_ready(frappe, meta=None):
    """Validate reserved native metadata; raise on conflict, false if pending."""
    rights = _patient_rights(frappe)
    role_rows = frappe.get_all("Role", filters={"name": ROLE}, fields=["*"])
    custom = frappe.get_all("Custom DocPerm", filters={"role": ROLE}, fields=["*"])
    standard = frappe.get_all("DocPerm", filters={"role": ROLE}, fields=["name", "parent"])
    assignments = frappe.get_all(
        "Has Role", filters={"role": ROLE}, fields=["parenttype", "parentfield"],
    )
    if (
        len(role_rows) > 1 or len(custom) > 1 or standard
        or any(row.get("parenttype") != "User" or row.get("parentfield") != "roles"
               for row in assignments)
        # A same-name Role must never be adopted by the installer: without the
        # exact owned grant its provenance and semantics are unknown.
        or (not custom and (role_rows or assignments))
        or _has_foreign_role_references(frappe, ROLE)
    ):
        raise ValueError("Conflicting Clinic Reception Patient Reader privileges")
    if role_rows:
        row = role_rows[0]
        if (
            row.get("name") != ROLE
            or any((row.get(key) if value is not None else row.get(key) or None) != value
                   for key, value in ROLE_METADATA.items())
            or any(row.get(field.get("fieldname")) for field in frappe.get_meta("Role", cached=False).fields
                   if field.get("is_custom_field"))
        ):
            raise ValueError("Conflicting Clinic Reception Patient Reader Role metadata")
    if not custom:
        return False
    if (
        not role_rows or custom[0].get("parent") != "Patient"
        or _permission_signature(custom[0], rights) != EXPECTED
        or any(custom[0].get(field.get("fieldname"))
               for field in frappe.get_meta("Custom DocPerm", cached=False).fields
               if field.get("is_custom_field"))
    ):
        raise ValueError("Conflicting Clinic Reception Patient Reader permissions")
    if meta is None:
        meta = _patient_meta(frappe)
    native = [row for row in meta.permissions if row.get("role") == ROLE]
    if len(native) != 1 or _permission_signature(native[0], rights) != EXPECTED:
        raise ValueError("Clinic Reception Patient Reader is not effective as configured")
    return True


def _require_enrolled(frappe, site):
    if (
        frappe.conf.get("clinic_ui_production_read_enabled") is not True
        or not production_enrollment.verify_production_enrollment(
            site, os.path.abspath(frappe.get_site_path("private")),
            os.environ.get("CLINIC_UI_PRODUCTION_MARKER_PATH"),
            frappe.conf.get("clinic_ui_production_site"),
            frappe.conf.get("clinic_ui_production_marker_sha256"),
        )
    ):
        raise ValueError("Target is not on an enrolled production site")


def _role_status(frappe, apply):
    if patient_reader_ready(frappe):
        return "ready"
    if not apply:
        return "pending"

    rights = _patient_rights(frappe)
    expected = _effective_patient(_patient_meta(frappe), rights)
    expected[EXPECTED] += 1
    try:
        frappe.get_doc({"doctype": "Role", **ROLE_METADATA}).insert()
        # Native first-overlay setup preserves standard rows. Insert explicitly
        # because Custom DocPerm defaults Read to 1 if left unspecified.
        frappe.permissions.setup_custom_perms("Patient")
        # Custom DocPerm persists ``parent`` only; it has no parenttype or
        # parentfield columns. Those belong to the Has Role child table.
        frappe.get_doc({
            "doctype": "Custom DocPerm", "parent": "Patient",
            "role": ROLE, "permlevel": 0, "if_owner": 0,
            **{right: int(right == "read") for right in rights},
        }).insert()
        # Take a private in-transaction snapshot (not the publishing getter) and
        # compare/readiness-check the raw rows before the native validator.
        # Frappe v16.54.0 normalizes permission rows in place (for example
        # clears higher-level create), so comparing afterwards can both fail
        # valid historical rows and hide real persisted drift.
        meta = _patient_meta(frappe)
        observed = _effective_patient(meta, rights)
        if not patient_reader_ready(frappe, meta=meta) or observed != expected:
            raise ValueError("Effective Patient permissions changed unexpectedly")
        # Validate the same private snapshot before the commit hook. A validator
        # refusal still takes the rollback/cache-clear path below.
        frappe.get_attr("frappe.core.doctype.doctype.doctype.validate_permissions")(meta)
        # An insert-time clear can be followed by another worker caching the
        # old Patient ACL before commit. Clear again once the new rows are visible.
        frappe.db.after_commit.add(lambda: frappe.clear_cache(doctype="Patient"))
    except Exception:
        frappe.db.rollback()
        frappe.clear_cache(doctype="Patient")
        raise
    return "ready"


def reconcile(frappe, *, apply=False, confirm_single_clinic=False):
    """Report by default. Explicit apply changes only Role/Custom DocPerm rows."""
    if confirm_single_clinic and not apply:
        raise ValueError("Single-clinic confirmation requires apply")
    site = frappe.local.site
    if apply:
        if not confirm_single_clinic:
            raise ValueError("Explicit single-clinic confirmation required")
        _require_enrolled(frappe, site)
    status = _role_status(frappe, apply)
    return {
        "site": site, "status": status, "role": ROLE,
        "doctype": "Patient", "permission": "read",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, help="Exact site name, not a path")
    parser.add_argument("--sites-path", default="sites", type=Path)
    parser.add_argument("--apply", action="store_true",
                        help="Provision Role and Patient Read only")
    parser.add_argument("--confirm-single-clinic", action="store_true",
                        help="Confirm the exact enrolled site is a single-clinic layout")
    args = parser.parse_args()
    if not is_valid_identifier(args.site) or args.site in {".", ".."} or any(
            c in args.site for c in "/\\"):
        parser.error("--site must be an exact site name")
    if args.apply and not args.confirm_single_clinic:
        parser.error("--apply requires --confirm-single-clinic")
    if args.confirm_single_clinic and not args.apply:
        parser.error("--confirm-single-clinic requires --apply")

    import frappe
    import frappe.permissions
    import erpnext

    if (frappe.__version__, erpnext.__version__) != ("16.54.0", "16.52.1"):
        parser.error("Unsupported Frappe/ERPNext versions")
    try:
        frappe.init(site=args.site, sites_path=str(args.sites_path.resolve(strict=True)))
        if frappe.local.site != args.site:
            raise ValueError("Site does not match")
        frappe.connect()
        report = reconcile(frappe, apply=args.apply,
                           confirm_single_clinic=args.confirm_single_clinic)
        if args.apply:
            frappe.db.commit()
        print(json.dumps(report, sort_keys=True))
        return 0
    except Exception:
        # Do not dump database errors, enrollment configuration or other site data.
        parser.exit(1, "Refused: site enrollment, single-clinic confirmation, or "
                       "Clinic Reception Patient Reader validation failed\n")
    finally:
        frappe.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
