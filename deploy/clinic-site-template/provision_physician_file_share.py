"""Dry-run or explicitly provision the reviewed owner-only Physician File grant."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path

from clinic_ui.core import production_enrollment
from clinic_ui.core.text import is_valid_identifier


DOCTYPE = "File"
ROLE = "Physician"
GRANT = (ROLE, 0, 1, ("read", "share"))
# Reviewed File DocPerm rows from Frappe v16.54.0. A custom overlay replaces
# all stock rows, so a first overlay must carry both forward unchanged.
BASELINE = Counter([
    ("All", 0, 0, ("create", "delete", "read", "write")),
    ("System Manager", 0, 0,
     ("create", "delete", "email", "export", "import", "print", "read", "report", "share", "write")),
])
EXPECTED = BASELINE + Counter([GRANT])


class CommittedVerificationError(ValueError):
    """Apply committed, but the post-commit verification did not pass."""


def _rights(frappe):
    standard, custom = (
        {field.get("fieldname") for field in frappe.get_meta(table, cached=False).fields
         if field.get("fieldtype") == "Check"}
        for table in ("DocPerm", "Custom DocPerm")
    )
    required = {"if_owner", *GRANT[3], *frappe.permissions.get_rights(DOCTYPE)}
    if not required.issubset(standard) or not standard.issubset(custom):
        raise ValueError("Custom DocPerm cannot preserve all File permission flags")
    return tuple(sorted(custom - {"if_owner"}))


def _signatures(rows, rights):
    def number(row, key):
        value = row.get(key)
        if value is None:
            return 0
        if type(value) is not int or (key != "permlevel" and value not in (0, 1)):
            raise ValueError("Invalid File permission value")
        return value

    return Counter(
        (row.get("role"), number(row, "permlevel"), number(row, "if_owner"),
         tuple(right for right in rights if number(row, right)))
        for row in rows
    )


def _state(frappe, rights, *, check_cached):
    def stored(table):
        return _signatures(frappe.get_all(table, filters={"parent": DOCTYPE}, fields=["*"]), rights)

    if stored("DocPerm") != BASELINE:
        raise ValueError("Stock File permissions differ from the reviewed baseline")
    overlay = stored("Custom DocPerm")
    if overlay and overlay != BASELINE and overlay != EXPECTED:
        raise ValueError("Custom File permissions differ from the reviewed rows")
    expected = overlay or BASELINE
    # get_meta(cached=False) still publishes its result. Keep uncommitted
    # File permissions private until the transaction commits.
    fresh = frappe.get_attr("frappe.model.meta.Meta")(DOCTYPE)
    if _signatures(fresh.permissions, rights) != expected:
        raise ValueError("Fresh File permissions differ from the reviewed rows")
    if check_cached and _signatures(frappe.get_meta(DOCTYPE).permissions, rights) != expected:
        raise ValueError("Cached File permissions differ from the reviewed rows")
    return overlay, fresh


def _apply(frappe, rights, overlay):
    if not frappe.has_permission("Custom DocPerm", "create"):
        raise ValueError("Native Custom DocPerm Create is required")

    def verify_committed():
        try:
            frappe.clear_cache(doctype=DOCTYPE)
            committed, _ = _state(frappe, rights, check_cached=True)
            if committed != EXPECTED:
                raise ValueError("Committed File permissions differ from the reviewed rows")
        except Exception as exc:
            raise CommittedVerificationError(
                "File permissions committed; fresh/cached verification failed"
            ) from exc

    try:
        for role, level, owner, allowed in ((GRANT,) if overlay else (*BASELINE, GRANT)):
            frappe.get_doc({
                "doctype": "Custom DocPerm", "parent": DOCTYPE, "role": role,
                "permlevel": level, "if_owner": owner,
                # Explicit zeros prevent native Read/Export defaults from adding rights.
                **{right: int(right in allowed) for right in rights},
            }).insert()
        observed, fresh = _state(frappe, rights, check_cached=False)
        if observed != EXPECTED:
            raise ValueError("Physician File grant was not installed")
        # Validate a private snapshot, not the native helper that writes stock rows.
        frappe.get_attr("frappe.core.doctype.doctype.doctype.validate_permissions")(fresh)
        frappe.db.after_commit.add(verify_committed)
    except Exception:
        frappe.db.rollback()
        frappe.clear_cache(doctype=DOCTYPE)
        raise


def reconcile(frappe, *, apply=False, confirm_single_clinic=False):
    """Report by default. On apply, caller commits a dedicated transaction."""
    site = frappe.local.site
    if (type(apply) is not bool or type(confirm_single_clinic) is not bool
            or apply != confirm_single_clinic):
        raise ValueError("Apply and single-clinic confirmation must both be explicit")
    if apply and (
        frappe.conf.get("clinic_ui_production_read_enabled") is not True
        or not production_enrollment.verify_production_enrollment(
            site, os.path.abspath(frappe.get_site_path("private")),
            os.environ.get("CLINIC_UI_PRODUCTION_MARKER_PATH"),
            frappe.conf.get("clinic_ui_production_site"),
            frappe.conf.get("clinic_ui_production_marker_sha256"),
        )
    ):
        raise ValueError("Target is not on an enrolled production site")
    roles = frappe.get_all("Role", filters={"name": ROLE}, fields=["name", "role_name", "disabled"])
    if len(roles) != 1 or roles[0] != {"name": ROLE, "role_name": ROLE, "disabled": 0}:
        raise ValueError("Exact enabled Physician Role required")

    rights = _rights(frappe)
    overlay, _ = _state(frappe, rights, check_cached=True)
    if apply and overlay != EXPECTED:
        _apply(frappe, rights, overlay)
    return {
        "site": site, "status": "ready" if apply or overlay == EXPECTED else "pending",
        "doctype": DOCTYPE, "role": ROLE, "permlevel": GRANT[1], "if_owner": GRANT[2],
        "permissions": list(GRANT[3]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, help="Exact site name, not a path")
    parser.add_argument("--sites-path", default="sites", type=Path)
    parser.add_argument("--apply", action="store_true", help="Provision only the reviewed File grant")
    parser.add_argument("--confirm-single-clinic", action="store_true",
                        help="Confirm the exact enrolled site is a single-clinic layout")
    args = parser.parse_args()
    if not is_valid_identifier(args.site) or args.site in {".", ".."} or any(
        char in args.site for char in "/\\"
    ):
        parser.error("--site must be an exact site name")
    if args.apply != args.confirm_single_clinic:
        parser.error("--apply and --confirm-single-clinic must be used together")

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
        report = reconcile(frappe, apply=args.apply, confirm_single_clinic=args.confirm_single_clinic)
        if args.apply:
            frappe.db.commit()
        print(json.dumps(report, sort_keys=True))
        return 0
    except CommittedVerificationError:
        parser.exit(1, "File permissions committed; fresh/cached verification failed. Inspect before retrying.\n")
    except Exception:
        # Never print database errors, enrollment configuration, or other site data.
        parser.exit(1, "Refused: site enrollment or Physician File permissions validation failed\n")
    finally:
        frappe.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
