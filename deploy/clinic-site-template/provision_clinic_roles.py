"""Check or explicitly apply clinic role metadata after app migration.

Run in the target bench environment, in a dedicated maintenance session. This
step never writes staff memberships, site settings or Owner assignment pins.
"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from clinic_ui.core import owner_clinic_role_assignment as assignment
from inspect_clinic_job_role_grants import RIGHTS, ROW_METADATA
from provision_pharmacy_payment_selector import (
    _has_foreign_role_links,
    _validate_dispensing_fields,
    _validate_pick_list_fields,
)
from provision_pharmacy_purchasing import DOCTYPES as PURCHASING_DOCTYPES, ENABLED as POSTING_RIGHTS
from provision_physician_file_share import DOCTYPE as FILE, GRANT as PHYSICIAN_FILE_GRANT


ACCOUNTING_SETUP = {
    "role": "Clinic Accounting Setup",
    "desk_access": 0,
    "permlevel": 0,
    "permissions": {
        "Company": {"read": True},
        "Account": {"read": True, "create": True},
        "Mode of Payment": {"read": True, "write": True},
        "Bank": {"read": True, "create": True},
        "Bank Account": {"read": True, "create": True, "write": True},
    },
}
STANDARD_CATALOG_ROLES = {"REC_PATIENT_CREATOR", "CLINICAL_MASTER_MAINTAINER"}
CASHIER = "Clinic Cashier"
CASHIER_PREVIOUS_PERMISSIONS = {"Company": ("read",), "Sales Invoice": ("read",)}
EXTRA_ROLES = {
    CASHIER: (1, {**CASHIER_PREVIOUS_PERMISSIONS, "Customer": ("read",)}),
    "Clinic Cashier Bank Selector": (0, {"Bank Account": ("select",)}),
    "Clinic Doctor Lab Template Reader": (0, {"Lab Test Template": ("read",)}),
    "Clinic Owner Practitioner Creator": (0, {"Healthcare Practitioner": ("create",)}),
    "Clinic Owner Practitioner Editor": (0, {"Healthcare Practitioner": ("read", "write")}),
    "Clinic Payment Settings Maintainer": (0, {"Account": ("read", "create"), "Mode of Payment": ("read", "write")}),
    "Clinic Pharmacy Batch PO Reader": (0, {"Batch": ("read",), **dict.fromkeys(PURCHASING_DOCTYPES, POSTING_RIGHTS)}),
}
APP_ROLES = {
    "Clinic Finance Reader": {"Clinic Financial Summary": ("read",)},
    "Clinic Finance Publisher": {"Clinic Financial Summary": ("read", "create")},
    "Clinic UI Handoff Internal": {"Clinic UI Cashier Billing Handoff": ("select",)},
}
WORKSPACE_EXTRAS = {"CAS": ("Clinic Cashier",), "MGR": ("Clinic Owner Practitioner Editor",)}
PIN = "clinic_ui_owner_role_assignment_catalog"
WORKSPACES = "clinic_ui_production_role_map"


def _same_json(left, right):
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _rows(name, permissions, level=0, owner=False):
    return Counter((doctype, name, level, int(owner), tuple(sorted(rights)))
                   for doctype, rights in permissions.items())


def _catalog_rows(definition):
    name = definition["role"]
    rows = _rows(name, definition["permissions"], definition["permlevel"], definition.get("if_owner", False))
    for extra in definition.get("additional_permissions", ()):
        rights = [right for right in RIGHTS if extra.get(right)]
        rows.update(_rows(name, {extra["doctype"]: rights}, extra["permlevel"], extra["if_owner"]))
    return rows


def _inventory(manifest, report):
    catalog = manifest["owner_assignment_catalog"]
    if "ACCOUNTING_SETUP" not in catalog:
        report["accounting_definition"] = "missing"
    elif not _same_json(catalog["ACCOUNTING_SETUP"], ACCOUNTING_SETUP):
        report["accounting_definition"] = "mismatch"
    else:
        report["accounting_definition"] = "ready"
    if report["accounting_definition"] != "ready":
        report["conflicts"].append("ACCOUNTING_SETUP: reviewed manifest definition required")

    reviewed = assignment.site_catalog_definition()
    if not _same_json(
        {key: value for key, value in catalog.items() if key != "ACCOUNTING_SETUP"},
        {key: value for key, value in reviewed.items() if key != "ACCOUNTING_SETUP"},
    ):
        report["conflicts"].append("Catalog manifest does not match reviewed Owner definitions")
        return {}
    return {
        definition["role"]: (int(key not in STANDARD_CATALOG_ROLES), definition["desk_access"], _catalog_rows(definition))
        for key, definition in catalog.items() if key != "ACCOUNTING_SETUP" or report["accounting_definition"] == "ready"
    } | {
        role: (1, desk, _rows(role, permissions))
        for role, (desk, permissions) in EXTRA_ROLES.items()
    }


def _settings(frappe, manifest):
    expected = {key: {entry["native_role"], *WORKSPACE_EXTRAS.get(key, ())}
                for key, entry in manifest["role_mappings"].items()}
    mapping = frappe.conf.get(WORKSPACES)
    differences = sorted(
        key for key, names in expected.items()
        if not isinstance(mapping, dict)
        or not isinstance(actual := mapping.get(key), (list, tuple))
        or not all(isinstance(name, str) for name in actual)
        or len(actual) != len(names) or set(actual) != names
    )
    if isinstance(mapping, dict) and set(mapping).difference(expected):
        differences.append("unexpected_workspace")
    workspace = {"status": "missing" if mapping is None else "mismatch" if differences else "ready",
                 "mismatches": differences}
    pin = frappe.conf.get(PIN)
    if pin is None:
        return workspace, {"status": "missing"}
    catalog = manifest["owner_assignment_catalog"]
    if (not isinstance(pin, dict) or not assignment.release_catalog_matches(pin)
            or not set(pin).issubset(catalog)
            or not _same_json(pin, {key: catalog[key] for key in pin})):
        return workspace, {"status": "mismatch"}
    return workspace, {"status": "ready" if "ACCOUNTING_SETUP" in pin else "accounting_not_pinned"}


def _stored(frappe, table, **filters):
    return frappe.get_all(table, filters=filters, fields=["*"])


def _role_status(frappe, name, *, custom=None, desk=None):
    rows = _stored(frappe, "Role", name=name)
    if not rows:
        return "missing"
    row = rows[0]
    if len(rows) != 1 or row.get("role_name") != name or row.get("disabled") != 0:
        return "conflict"
    if custom is not None and (
        row.get("is_custom") != custom or row.get("desk_access") != desk
        or row.get("two_factor_auth") != 0
        or row.get("restrict_to_domain") or row.get("home_page")
        or any(row.get(field.get("fieldname")) for field in frappe.get_meta("Role", cached=False).fields
               if field.get("is_custom_field"))
    ):
        return "conflict"
    return "ready"


def _schema(frappe):
    stock, overlay = (
        {field.get("fieldname") for field in frappe.get_meta(table, cached=False).fields
         if field.get("fieldtype") == "Check"}
        for table in ("DocPerm", "Custom DocPerm")
    )
    if not stock.issubset(overlay) or not overlay.issubset({*RIGHTS, "mask", "if_owner"}):
        raise ValueError("Unsupported native permission schema")
    return tuple(sorted(overlay - {"if_owner"}))


def _signatures(rows, rights, parent=None):
    def number(row, field, *, level=False):
        value = row.get(field)
        if value is None:
            return 0
        if type(value) not in (int, bool) or value < 0 or (not level and value > 1):
            raise ValueError("Invalid native permission flag")
        return int(value)

    known = (ROW_METADATA - {"mask"}) | set(rights)
    result = Counter()
    for row in rows:
        doctype = parent or row.get("parent")
        role = row.get("role")
        if not doctype or not role or row.get("match") or row.get("parent") not in (None, doctype):
            raise ValueError("Unsupported native permission row")
        fields = row if isinstance(row, dict) else row.as_dict(no_private_properties=True)
        unknown = sorted(
            key for key in fields if key not in known and row.get(key) not in (None, "", 0)
        )
        result[(doctype, role, number(row, "permlevel", level=True), number(row, "if_owner"),
                tuple(sorted([right for right in rights if number(row, right)] + unknown)))] += 1
    return result


def _observe(frappe, manifest, *, check_cached):
    workspace, pin = _settings(frappe, manifest)
    report = {"site": frappe.local.site, "roles": {}, "app_roles": {}, "native": {},
              "workspace": workspace, "catalog_pin": pin, "conflicts": []}
    managed = _inventory(manifest, report)
    native = manifest["required_custom_docperms"]["DOC"]
    role = native["role"]
    native_rows = _rows(role, dict.fromkeys(native["doctypes"], native["permissions"]), native["permlevel"])
    native_rows[(FILE, *PHYSICIAN_FILE_GRANT)] += 1
    app_rows = {name: _rows(name, permissions) for name, permissions in APP_ROLES.items()}
    expected = native_rows + sum((rows for _, _, rows in managed.values()), Counter()) + sum(app_rows.values(), Counter())
    rights = _schema(frappe)
    doctype_names = sorted({row[0] for row in expected})
    before, overlays = {}, set()
    meta = frappe.get_attr("frappe.model.meta.Meta")
    for doctype in doctype_names:
        if not frappe.get_all("DocType", filters={"name": doctype}, fields=["name"]):
            report["conflicts"].append(f"{doctype}: missing DocType")
            continue
        if (not set(frappe.permissions.get_rights(doctype)).issubset(rights)
                or any(not set(row[4]).issubset(rights) for row in expected if row[0] == doctype)):
            report["conflicts"].append(f"{doctype}: unsupported native rights")
            continue
        overlay = _stored(frappe, "Custom DocPerm", parent=doctype)
        if overlay:
            overlays.add(doctype)
        before[doctype] = _signatures(overlay or _stored(frappe, "DocPerm", parent=doctype), rights)
        if any(set(row[4]).difference(rights) for row in before[doctype]):
            report["conflicts"].append(f"{doctype}: unreviewed permission field with an active value")
        fresh = _signatures(meta(doctype).permissions, rights, doctype)
        if before[doctype] != fresh or (check_cached and fresh != _signatures(
            frappe.get_meta(doctype).permissions, rights, doctype
        )):
            report["conflicts"].append(f"{doctype}: effective permissions differ from stored rows")

    for doctype, validate_fields in (("Delivery Note", _validate_dispensing_fields), ("Pick List", _validate_pick_list_fields)):
        if doctype in before:
            try:
                validate_fields(frappe)
            except ValueError:
                report["conflicts"].append(f"{doctype}: restricted field schema mismatch")

    new_roles = {}
    additions = defaultdict(Counter)
    for name, (custom, desk, reviewed) in sorted(managed.items()):
        status = _role_status(frappe, name, custom=custom, desk=desk)
        stock = _signatures(_stored(frappe, "DocPerm", role=name), rights)
        overlay = _signatures(_stored(frappe, "Custom DocPerm", role=name), rights)
        effective = _signatures(frappe.permissions.get_all_perms(name), rights)
        if status == "missing":
            if stock or overlay or effective or _stored(frappe, "Has Role", role=name) or _has_foreign_role_links(frappe, name):
                status = "conflict"
            else:
                new_roles[name] = {"role_name": name, "is_custom": custom, "desk_access": desk, "disabled": 0}
                for row in reviewed:
                    additions[row[0]][row] += reviewed[row]
        elif name == CASHIER and status == "ready":
            previous = _rows(name, CASHIER_PREVIOUS_PERMISSIONS)
            # The prior provisioner installed both rows as native custom grants.
            # Do not upgrade hidden stock, merged grants or unrelated Role links.
            if stock or overlay != effective or _has_foreign_role_links(frappe, name):
                status = "conflict"
            elif effective == previous:
                status = "upgrade"
                additions["Customer"].update(reviewed - previous)
            elif effective != reviewed:
                status = "conflict"
        elif (effective != reviewed or stock - reviewed or overlay - reviewed):
            status = "conflict"
        report["roles"][name] = status
        if status == "conflict":
            report["conflicts"].append(f"{name}: conflicting role metadata or grants")

    for name, reviewed in app_rows.items():
        status = _role_status(frappe, name, custom=0, desk=1)
        if status == "ready" and (
            _signatures(_stored(frappe, "DocPerm", role=name), rights) != reviewed
            or _signatures(frappe.permissions.get_all_perms(name), rights) != reviewed
        ):
            status = "conflict"
        report["app_roles"][name] = status
        if status != "ready":
            report["conflicts"].append(f"{name}: app definition not ready; check app migration")

    workspace_roles = {entry["native_role"] for entry in manifest["role_mappings"].values()}
    for name in workspace_roles | {"Purchase Master Manager"}:
        if _role_status(frappe, name) != "ready":
            report["conflicts"].append(f"{name}: required native role missing or disabled")
    for row in native_rows:
        doctype, name, *_ = row
        observed = Counter({r: count for r, count in before.get(doctype, {}).items() if r[1] == name})
        if _role_status(frappe, name) != "ready" or (observed and observed != Counter([row])):
            status = "conflict"
        elif observed:
            status = "ready"
        elif any(_stored(frappe, table, parent=doctype, role=name) for table in ("DocPerm", "Custom DocPerm")):
            status = "conflict"  # A hidden stock grant must not be reactivated.
        else:
            status = "missing"
            additions[doctype][row] += 1
        report["native"][doctype] = status
        if status == "conflict":
            report["conflicts"].append(f"{name}/{doctype}: conflicting native overlay")

    report["conflicts"].sort()
    report["status"] = "blocked" if report["conflicts"] else "pending" if additions else "ready"
    report["release_ready"] = (
        report["status"] == "ready" and workspace["status"] == pin["status"] == "ready"
    )
    report["planned_grants"] = [
        {"doctype": doctype, "role": name, "permlevel": level, "if_owner": bool(owner), "rights": list(allowed)}
        for doctype, rows in sorted(additions.items())
        for _, name, level, owner, allowed in sorted(rows.elements())
    ]
    return report, new_roles, additions, before, overlays, rights


class CommittedVerificationError(ValueError):
    """Role metadata committed, but native post-commit verification failed."""


def reconcile(frappe, manifest, *, site, apply=False):
    """Plan by default; apply only in a fresh, caller-dedicated transaction."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,139}", site) or frappe.local.site != site:
        raise ValueError("Target site must match the initialized site exactly")
    if type(apply) is not bool:
        raise ValueError("Apply must be explicitly enabled")
    report, roles, additions, before, overlays, rights = _observe(frappe, manifest, check_cached=True)
    if not apply or report["status"] != "pending":
        return report
    planned_grants = report["planned_grants"]
    if (roles and not frappe.has_permission("Role", "create")) or not frappe.has_permission("Custom DocPerm", "create"):
        raise ValueError("Native Role and Custom DocPerm Create permissions required")

    meta = frappe.get_attr("frappe.model.meta.Meta")
    validate = frappe.get_attr("frappe.core.doctype.doctype.doctype.validate_permissions")
    try:
        for definition in roles.values():
            frappe.get_doc({"doctype": "Role", **definition}).insert()
        for doctype, rows in sorted(additions.items()):
            # A first overlay replaces every stock row. Carry each grant and
            # restriction forward before adding reviewed rows; never edit stock.
            to_insert = rows if doctype in overlays else before[doctype] + rows
            for _, role, level, owner, allowed in to_insert.elements():
                frappe.get_doc({
                    "doctype": "Custom DocPerm", "parent": doctype, "role": role,
                    "permlevel": level, "if_owner": owner,
                    **{right: int(right in allowed) for right in rights},
                }).insert()
            fresh = meta(doctype)
            if _signatures(fresh.permissions, rights, doctype) != before[doctype] + rows:
                raise ValueError("Native permissions changed unexpectedly during apply")
            validate(fresh)  # Validates an unshared snapshot; never writes stock permissions.
        if _observe(frappe, manifest, check_cached=False)[0]["status"] != "ready":
            raise ValueError("In-transaction role readback failed")
    except Exception:
        frappe.db.rollback()
        for doctype in additions:
            frappe.clear_cache(doctype=doctype)
        raise
    frappe.db.commit()
    try:
        for doctype in additions:
            frappe.clear_cache(doctype=doctype)
        report = _observe(frappe, manifest, check_cached=True)[0]
        if report["status"] != "ready" or any(
            _signatures(frappe.get_meta(doctype).permissions, rights, doctype) != before[doctype] + rows
            for doctype, rows in additions.items()
        ):
            raise ValueError("Post-commit metadata differs from planned grants")
    except Exception as exc:
        raise CommittedVerificationError("Metadata committed; native readback failed. Inspect before retrying.") from exc
    report["applied_roles"] = sorted(roles)
    report["applied_grants"] = planned_grants
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, help="Exact target site name, not a path")
    parser.add_argument("--sites-path", type=Path, default=Path("sites"))
    parser.add_argument("--apply", action="store_true", help="Apply only approved role metadata")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,139}", args.site):
        parser.error("--site must be an exact site name")

    import erpnext
    import frappe
    import frappe.permissions

    manifest = json.loads(Path(__file__).with_name("manifest.json").read_text())
    versions = manifest["reference_18093"]["observed_versions"]
    if (frappe.__version__, erpnext.__version__) != (versions["frappe"], versions["erpnext"]):
        parser.error("Unsupported Frappe/ERPNext versions")
    try:
        frappe.init(site=args.site, sites_path=str(args.sites_path.resolve(strict=True)))
        if frappe.local.site != args.site:
            raise ValueError("Site does not match")
        frappe.connect()
        report = reconcile(frappe, manifest, site=args.site, apply=args.apply)
        print(json.dumps(report, sort_keys=True, indent=2))
        return 0 if report["release_ready"] else 1
    except CommittedVerificationError as exc:
        parser.exit(1, f"{exc}\n")
    except Exception:
        parser.exit(1, "Refused: clinic role metadata validation failed\n")
    finally:
        frappe.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
