"""Install the Clinic Pharmacy Purchasing native role on a new Clinic site."""

import argparse
from collections import Counter
from pathlib import Path

from clinic_ui.core.text import is_valid_identifier


ROLE = "Clinic Pharmacy Purchasing"
PROFILE = "Clinic Pharmacy"
DOCTYPES = ("Purchase Order", "Purchase Invoice", "Payment Entry")
ENABLED = {"read", "create", "write", "submit"}
REQUIRED_ROLES = ("Stock Manager", "Purchase Master Manager", ROLE)
METADATA = {
    "role_name": ROLE, "is_custom": 1, "disabled": 0, "desk_access": 0,
    "two_factor_auth": 0, "home_page": None, "restrict_to_domain": None,
}


def _rights(frappe, doctype):
    flags = {field.get("fieldname") for meta in ("DocPerm", "Custom DocPerm")
             for field in frappe.get_meta(meta, cached=False).fields
             if field.get("fieldtype") == "Check"}
    return tuple(sorted((flags | set(frappe.permissions.get_rights(doctype))) - {"if_owner"}))


def _effective(frappe, doctype, rights):
    return Counter(
        (row.get("role"), row.get("permlevel"), row.get("if_owner"),
         tuple(right for right in rights if row.get(right)))
        for row in frappe.get_meta(doctype, cached=False).permissions
    )


def install(frappe, *, apply=False):
    """Read-only by default; explicitly install exact role, profile and ACL."""
    for required in REQUIRED_ROLES[:-1]:
        if not frappe.get_all("Role", filters={"name": required}, fields=["name"]):
            raise ValueError("Required Pharmacy baseline role is missing")
    role_rows = frappe.get_all("Role", filters={"name": ROLE}, fields=["*"])
    if len(role_rows) > 1:
        raise ValueError("Conflicting Pharmacy Purchasing role")
    if role_rows and any(role_rows[0].get(key) != value for key, value in METADATA.items()):
        raise ValueError("Conflicting Pharmacy Purchasing role")
    profile_rows = frappe.get_all("Role Profile", filters={"name": PROFILE}, fields=["*"])
    if len(profile_rows) > 1:
        raise ValueError("Conflicting Pharmacy Role Profile")
    expected_profile_roles = set(REQUIRED_ROLES)
    if profile_rows:
        profile = frappe.get_doc("Role Profile", PROFILE)
        profile_roles = profile.get("roles", [])
        actual = {row.get("role") for row in profile_roles}
        if len(profile_roles) != len(expected_profile_roles) or actual != expected_profile_roles:
            raise ValueError("Conflicting Pharmacy Role Profile")

    all_custom = frappe.get_all("Custom DocPerm", filters={"role": ROLE}, fields=["*"])
    if any(row.get("parent") not in DOCTYPES for row in all_custom):
        raise ValueError("Conflicting Pharmacy Purchasing permissions")
    if frappe.get_all("DocPerm", filters={"role": ROLE}, fields=["name"]):
        raise ValueError("Conflicting Pharmacy Purchasing permissions")

    planned = []
    expected_effective = {}
    for doctype in DOCTYPES:
        rights = _rights(frappe, doctype)
        existing = frappe.get_all("Custom DocPerm",
                                  filters={"role": ROLE, "parent": doctype}, fields=["*"])
        if len(existing) > 1:
            raise ValueError("Conflicting Pharmacy Purchasing permissions")
        # Custom DocPerm is standalone; only parent is persisted on Frappe 16.
        expected = {
            "parent": doctype,
            "role": ROLE, "permlevel": 0, "if_owner": 0,
            **{right: int(right in ENABLED) for right in rights},
        }
        if existing:
            row = existing[0]
            if (any(row.get(key) != value for key, value in expected.items())
                    or row.get("parenttype", "DocType") != "DocType"
                    or row.get("parentfield", "permissions") != "permissions"):
                raise ValueError("Conflicting Pharmacy Purchasing permissions")

        effective = _effective(frappe, doctype, rights)
        grant = (ROLE, 0, 0, tuple(right for right in rights if right in ENABLED))
        role_grants = {entry: count for entry, count in effective.items() if entry[0] == ROLE}
        if role_grants != ({grant: 1} if existing else {}):
            raise ValueError("Effective permissions changed unexpectedly")
        if not existing:
            planned.append(expected)
            effective[grant] += 1
        expected_effective[doctype] = effective

    status = "ready" if role_rows and not planned and profile_rows else "pending"
    if not apply:
        return {"role": ROLE, "profile": PROFILE, "status": status,
                "doctypes": list(DOCTYPES)}
    if planned and frappe.get_all(
        "Has Role",
        filters={"role": ROLE, "parenttype": "User", "parentfield": "roles"},
        fields=["parent"],
    ):
        raise ValueError("Pharmacy Purchasing role is already assigned; refusing new permissions")
    try:
        if not role_rows:
            frappe.get_doc({"doctype": "Role", **METADATA}).insert()
        if not profile_rows:
            frappe.get_doc({
                "doctype": "Role Profile", "role_profile": PROFILE,
                "roles": [{"role": role} for role in REQUIRED_ROLES],
            }).insert()
        for row in planned:
            doctype = row["parent"]
            frappe.permissions.setup_custom_perms(doctype)
            frappe.get_doc({"doctype": "Custom DocPerm", **row}).insert()
            frappe.get_attr("frappe.core.doctype.doctype.doctype.validate_permissions")(
                frappe.get_meta(doctype, cached=False)
            )
        changed = {row["parent"] for row in planned}
        for doctype in DOCTYPES:
            rights = _rights(frappe, doctype)
            if _effective(frappe, doctype, rights) != expected_effective[doctype]:
                raise ValueError("Effective permissions changed unexpectedly")
            if doctype in changed:
                frappe.db.after_commit.add(lambda dt=doctype: frappe.clear_cache(doctype=dt))
    except Exception:
        frappe.db.rollback()
        for doctype in DOCTYPES:
            frappe.clear_cache(doctype=doctype)
        raise
    return {"role": ROLE, "profile": PROFILE, "status": "ready",
            "doctypes": list(DOCTYPES)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, help="Exact site name, not a path")
    parser.add_argument("--sites-path", default="sites", type=Path)
    parser.add_argument("--apply", action="store_true", help="Install role, profile and permissions")
    args = parser.parse_args()
    if not is_valid_identifier(args.site) or args.site in {".", ".."} or any(
        c in args.site for c in "/\\"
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
        parser.exit(1, "Refused: Pharmacy Purchasing role validation failed\n")
    finally:
        frappe.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
