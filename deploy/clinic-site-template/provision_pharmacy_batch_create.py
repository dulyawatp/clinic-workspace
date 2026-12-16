"""Status and explicit native provisioning for the reviewed Pharmacy Batch grant."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path

from clinic_ui.core import admin_contract, config, policy, production_enrollment
from clinic_ui.core.text import is_valid_identifier


ROLE = policy.PHARMACY_BATCH_CREATOR_ROLE


def _effective_batch(frappe, rights, *, cached=False):
    return Counter(
        admin_contract.batch_permission_signature(row, rights)
        for row in frappe.get_meta("Batch", cached=cached).permissions
    )


def _role_status(frappe, role, apply):
    if admin_contract.pharmacy_batch_role_ready(frappe, role):
        return "ready"
    if not apply:
        return "pending"

    rights = admin_contract.batch_permission_rights(frappe)
    permission, metadata = admin_contract.pharmacy_batch_grant(role)
    expected = _effective_batch(frappe, rights)
    expected[(role, 0, 0, (permission,))] += 1
    try:
        if not frappe.get_all("Role", filters={"name": role}, fields=["name"]):
            frappe.get_doc({"doctype": "Role", **metadata}).insert()
        # Native first-overlay setup preserves standard rows. Insert explicitly
        # because Custom DocPerm defaults Read to 1 if left unspecified.
        frappe.permissions.setup_custom_perms("Batch")
        frappe.get_doc({
            "doctype": "Custom DocPerm", "parent": "Batch",
            "role": role, "permlevel": 0, "if_owner": 0,
            **{right: int(right == permission) for right in rights},
        }).insert()
        # Validate effective rows without validate_permissions_for_doctype's
        # db_update of standard DocPerm rows.
        frappe.get_attr("frappe.core.doctype.doctype.doctype.validate_permissions")(
            frappe.get_meta("Batch", cached=False)
        )
        if (
            not admin_contract.pharmacy_batch_role_ready(frappe, role)
            or _effective_batch(frappe, rights) != expected
        ):
            raise ValueError("Effective Batch permissions changed unexpectedly")
        # An insert-time clear can be followed by another worker caching the
        # old Batch ACL before commit. Clear again once the new rows are visible.
        frappe.db.after_commit.add(lambda: frappe.clear_cache(doctype="Batch"))
    except Exception:
        frappe.db.rollback()
        frappe.clear_cache(doctype="Batch")
        raise
    return "ready"


def _target_report(frappe, site, target, before, role_status):
    if (
        not is_valid_identifier(target) or target in {"Administrator", "Guest"}
        or frappe.conf.get("clinic_ui_production_read_enabled") is not True
        or not production_enrollment.verify_production_enrollment(
            site, os.path.abspath(frappe.get_site_path("private")),
            os.environ.get("CLINIC_UI_PRODUCTION_MARKER_PATH"),
            frappe.conf.get("clinic_ui_production_site"),
            frappe.conf.get("clinic_ui_production_marker_sha256"),
        )
    ):
        raise ValueError("Target is not on an enrolled production site")
    user = frappe.db.get_value(
        "User", target, ["name", "enabled", "user_type", "role_profile_name"],
        as_dict=True, cache=False,
    )
    if not user or user.get("name") != target or user.get("enabled") != 1 or user.get("user_type") != "System User":
        raise ValueError("Exact enabled System User target required")
    if user.get("role_profile_name") or frappe.get_all(
        "User Role Profile",
        filters={"parent": target, "parenttype": "User", "parentfield": "role_profiles"},
        fields=["name"],
    ):
        raise ValueError("Target role profiles can replace direct roles")

    raw_roles = frappe.get_all(
        "Has Role", filters={"parent": target, "parenttype": "User", "parentfield": "roles"},
        fields=["role"],
    )
    roles = {row["role"] for row in raw_roles}
    native_roles = set(frappe.get_roles(target))
    automatic = set(policy.AUTOMATIC_FRAMEWORK_ROLES)
    automatic_names = {role.casefold() for role in automatic}
    parsed_map = config._role_map(frappe.conf.get("clinic_ui_production_role_map"))
    if (
        not parsed_map or any(role.casefold() in automatic_names | {"system manager"} for role in roles)
        or len(roles) != len(raw_roles)
        or native_roles - automatic != roles
        or any(name.casefold() in automatic_names for _, names in parsed_map for name in names)
        or policy.fresh_role_problem(tuple(roles), dict(parsed_map), "PHA") is not None
    ):
        raise ValueError("Target is not an exact enrolled Pharmacy actor")

    rights = admin_contract.batch_permission_rights(frappe)
    if _effective_batch(frappe, rights, cached=True) != _effective_batch(frappe, rights):
        raise ValueError("Cached and current Batch permissions disagree")
    batch = {
        right: bool(frappe.has_permission("Batch", right, user=target, ignore_share_permissions=True))
        for right in sorted(set(frappe.permissions.get_rights("Batch")))
    }
    if not batch["read"]:
        raise ValueError("Target lacks native Batch Read")
    current = {"roles": sorted(roles), "batch": batch, "user_type": user["user_type"]}
    identity = {"site": site, "target": target}
    if before is not None:
        if (
            not isinstance(before, dict) or before.get("status") != "proposal"
            or any(before.get(key) != value for key, value in identity.items())
            or role_status != "ready" or ROLE not in roles
            or before.get("after") != current
        ):
            raise ValueError("Target or effective Batch rights differ from the approved proposal")
        return {**identity, "status": "verified", "after": current}
    if ROLE in roles:
        return {**identity, "status": role_status, "current": current}
    expected = {**current, "roles": sorted(roles | {ROLE}), "batch": {**batch, "create": True}}
    return {**identity, "status": "proposal", "role_status": role_status,
            "before": current, "after": expected}


def reconcile(frappe, *, apply=False, target=None, before=None):
    """Report by default. Explicit apply changes only Role/Batch overlay rows."""
    if (apply and target is not None) or (before is not None and target is None):
        raise ValueError("Target reconciliation is always read-only")
    status = _role_status(frappe, ROLE, apply)
    site = frappe.local.site
    if target is None:
        return {"site": site, "status": status, "role": ROLE, "doctype": "Batch", "permission": "create"}
    return _target_report(frappe, site, target, before, status)


def reconcile_reader(frappe, *, apply=False):
    """Report or provision only the Reader Role and exact Batch Read grant."""
    role = policy.PHARMACY_BATCH_READER_ROLE
    status = _role_status(frappe, role, apply)
    return {"site": frappe.local.site, "status": status, "role": role,
            "doctype": "Batch", "permission": "read"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, help="Exact site name, not a path")
    parser.add_argument("--sites-path", default="sites", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true", help="Provision Role and Batch grant only")
    modes.add_argument("--target", help="Read-only exact enrolled Pharmacy user proposal/check")
    parser.add_argument("--reader", action="store_true", help="Reconcile only Batch Reader metadata")
    parser.add_argument("--before", type=Path, help="Previously reviewed --target proposal JSON")
    args = parser.parse_args()
    if not is_valid_identifier(args.site) or args.site in {".", ".."} or any(c in args.site for c in "/\\"):
        parser.error("--site must be an exact site name")
    if args.reader and (args.target is not None or args.before is not None):
        parser.error("--reader cannot be used with --target or --before")
    if args.before and not args.target:
        parser.error("--before requires --target")

    import frappe
    import frappe.permissions
    import erpnext

    if (frappe.__version__, erpnext.__version__) != ("16.54.0", "16.52.1"):
        parser.error("Unsupported Frappe/ERPNext versions")
    try:
        before = json.loads(args.before.read_text(encoding="utf-8")) if args.before else None
        if args.before and not isinstance(before, dict):
            parser.error("--before requires a proposal JSON object")
        frappe.init(site=args.site, sites_path=str(args.sites_path.resolve(strict=True)))
        if frappe.local.site != args.site:
            raise ValueError("Site does not match")
        frappe.connect()
        if args.reader:
            report = reconcile_reader(frappe, apply=args.apply)
        else:
            report = reconcile(frappe, apply=args.apply, target=args.target, before=before)
        if args.apply:
            frappe.db.commit()
        print(json.dumps(report, sort_keys=True))
        return 0
    except Exception:
        # Do not dump database errors, enrollment configuration or other site data.
        label = "Reader" if args.reader else "Creator"
        parser.exit(1, f"Refused: site, target, or Pharmacy Batch {label} validation failed\n")
    finally:
        frappe.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
