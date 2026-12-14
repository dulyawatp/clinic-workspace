"""Install the Clinic Clinical Master Maintainer native role and DocPerms."""

import argparse
from collections import Counter
from pathlib import Path

from clinic_ui.core.text import is_valid_identifier


ROLE = "Clinic Clinical Master Maintainer"
RIGHTS = ("read", "create", "write", "submit", "delete", "share", "export")
PERMISSION_MATRIX = {
    "Healthcare Practitioner": {"read", "write"},
    "Lab Test Template": {"read", "create"},
    "Item Price": {"read", "create"},
    "Medical Department": {"read"},
    "Price List": {"read"},
}
METADATA = {
    "role_name": ROLE,
    "is_custom": 0,
    "disabled": 0,
    "desk_access": 0,
    "two_factor_auth": 0,
    "home_page": None,
    "restrict_to_domain": None,
}


def _rights(frappe, doctype):
    flags = {
        field.get("fieldname")
        for meta in ("DocPerm", "Custom DocPerm")
        for field in frappe.get_meta(meta, cached=False).fields
        if field.get("fieldtype") == "Check"
    }
    return tuple(sorted((flags | set(frappe.permissions.get_rights(doctype))) - {"if_owner"}))


def _effective(frappe, doctype, rights):
    return Counter(
        (
            row.get("role"),
            row.get("permlevel"),
            row.get("if_owner"),
            tuple(right for right in rights if row.get(right)),
        )
        for row in frappe.get_meta(doctype, cached=False).permissions
    )


def install(frappe, *, apply=False):
    """Read-only by default; install the exact role and supplemental ACL."""
    role_rows = frappe.get_all("Role", filters={"name": ROLE}, fields=["*"])
    if len(role_rows) > 1 or (
        role_rows
        and any(role_rows[0].get(key) != value for key, value in METADATA.items())
    ):
        raise ValueError("Conflicting Clinical Master Maintainer role")

    all_custom = frappe.get_all("Custom DocPerm", filters={"role": ROLE}, fields=["*"])
    if any(row.get("parent") not in PERMISSION_MATRIX for row in all_custom):
        raise ValueError("Conflicting Clinical Master Maintainer permissions")
    if frappe.get_all("DocPerm", filters={"role": ROLE}, fields=["name"]):
        raise ValueError("Conflicting Clinical Master Maintainer permissions")

    before = {}
    planned = []
    for doctype, enabled in PERMISSION_MATRIX.items():
        rights = _rights(frappe, doctype)
        before[doctype] = _effective(frappe, doctype, rights)
        existing = frappe.get_all(
            "Custom DocPerm",
            filters={"role": ROLE, "parent": doctype},
            fields=["*"],
        )
        if len(existing) > 1:
            raise ValueError("Conflicting Clinical Master Maintainer permissions")
        expected = {
            "parent": doctype,
            "role": ROLE,
            "permlevel": 0,
            "if_owner": 0,
            **{right: int(right in enabled) for right in rights},
        }
        if existing:
            if any(existing[0].get(key) != value for key, value in expected.items()):
                raise ValueError("Conflicting Clinical Master Maintainer permissions")
        else:
            planned.append(expected)

    status = "ready" if role_rows and not planned else "pending"
    report = {
        "role": ROLE,
        "status": status,
        "permissions": {doctype: sorted(rights) for doctype, rights in PERMISSION_MATRIX.items()},
    }
    if not apply:
        return report
    if planned and frappe.get_all(
        "Has Role",
        filters={"role": ROLE, "parenttype": "User", "parentfield": "roles"},
        fields=["parent"],
    ):
        raise ValueError(
            "Clinical Master Maintainer role is already assigned; refusing permission backfill"
        )

    try:
        if not role_rows:
            frappe.get_doc({"doctype": "Role", **METADATA}).insert()
        for row in planned:
            doctype = row["parent"]
            frappe.permissions.setup_custom_perms(doctype)
            frappe.get_doc({"doctype": "Custom DocPerm", **row}).insert()
            frappe.get_attr("frappe.core.doctype.doctype.doctype.validate_permissions")(
                frappe.get_meta(doctype, cached=False)
            )

        changed = {row["parent"] for row in planned}
        for doctype, enabled in PERMISSION_MATRIX.items():
            rights = _rights(frappe, doctype)
            expected = before[doctype]
            if doctype in changed:
                expected[(ROLE, 0, 0, tuple(right for right in rights if right in enabled))] += 1
            if _effective(frappe, doctype, rights) != expected:
                raise ValueError("Effective permissions changed unexpectedly")
            if doctype in changed:
                frappe.db.after_commit.add(lambda dt=doctype: frappe.clear_cache(doctype=dt))
    except Exception:
        frappe.db.rollback()
        for doctype in PERMISSION_MATRIX:
            frappe.clear_cache(doctype=doctype)
        raise
    report["status"] = "ready"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, help="Exact site name, not a path")
    parser.add_argument("--sites-path", default="sites", type=Path)
    parser.add_argument("--apply", action="store_true", help="Install role and permissions")
    args = parser.parse_args()
    if not is_valid_identifier(args.site) or args.site in {".", ".."} or any(
        character in args.site for character in "/\\"
    ):
        parser.error("--site must be an exact site name")

    import frappe
    import erpnext

    if (frappe.__version__, erpnext.__version__) != ("16.54.0", "16.52.1"):
        parser.error("Unsupported Frappe/ERPNext versions")
    try:
        frappe.init(site=args.site, sites_path=str(args.sites_path.resolve(strict=True)))
        frappe.connect()
        if frappe.local.site != args.site:
            raise ValueError("Site does not match")
        report = install(frappe, apply=args.apply)
        if args.apply:
            frappe.db.commit()
        print(report)
        return 0
    except Exception:
        parser.exit(1, "Refused: Clinical Master Maintainer validation failed\n")
    finally:
        frappe.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
