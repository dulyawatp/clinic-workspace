"""Read-only, sanitized inventory of the six observed Clinic UAT role mappings.

Run from the bench Python environment. This reports observed configuration and
effective Frappe permissions; it does not establish or authorize assignments.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

EXPECTED_SITE = "clinic-18093-uat.local"
ROLE_MAP_KEY = "clinic_ui_production_role_map"
ROLE_KEYS = {
    "REC": "Healthcare Administrator",
    "DOC": "Physician",
    "PHA": "Stock Manager",
    "CAS": "Accounts User",
    "MGR": "Purchase User",
    "ADM": "Item Manager",
}
SUPPLEMENTAL = {
    "PHA": ("Purchase Master Manager", "Clinic Pharmacy Purchasing"),
}
# Frappe 16.54.0 native DocPerm permission/right fields. Keep the closed list:
# newly introduced permission semantics must be reported, not silently ignored.
RIGHTS = (
    "read", "write", "create", "delete", "submit", "cancel", "amend",
    "print", "email", "report", "import", "export", "share", "select",
    "set_user_permissions", "impersonate",
)
IMPERSONATE = "impersonate"
SYSTEM_ROW_METADATA = {"_assign", "_comments", "_liked_by", "_user_tags"}
CONSTRAINTS = ("if_owner", "permlevel")
ROW_METADATA = {
    "role", "parent", "doctype", "permlevel", "if_owner", "parenttype",
    "parentfield", "name", "idx", "owner", "creation", "modified", "match",
    "modified_by", "docstatus", "mask",
} | SYSTEM_ROW_METADATA
PERMISSION_VALUES = (0, 1, False, True, None)


def _reason(reasons, code):
    reasons.add(code)


def _is_nonzero(value):
    if value not in PERMISSION_VALUES:
        return None
    return value is True or value == 1
ROLE_FIELDS = (
    "name", "role_name", "is_custom", "disabled", "desk_access",
    "two_factor_auth", "home_page", "restrict_to_domain",
)


def _hash(value):
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _truth(value):
    return value is True or value == 1 or value == "1"


def _role_inventory(frappe, role_name):
    roles = frappe.get_all(
        "Role", filters={"name": role_name}, fields=list(ROLE_FIELDS), limit_page_length=2
    )
    if len(roles) != 1:
        return {"status": "role_unavailable", "role": role_name}
    definition = {key: roles[0].get(key) for key in ROLE_FIELDS}
    if definition.get("disabled") not in PERMISSION_VALUES:
        return {
            "status": "unsupported_semantics",
            "role": role_name,
            "definition": definition,
            "definition_sha256": _hash(definition),
            "reason_codes": ["UNCLASSIFIED_ROLE_STATE"],
        }
    if _truth(definition.get("disabled")):
        return {
            "status": "role_disabled",
            "role": role_name,
            "definition": definition,
            "definition_sha256": _hash(definition),
            "reason_codes": ["ROLE_DISABLED"],
        }

    # Use the pinned native effective-permission API (includes Custom DocPerm
    # overlay selection), then canonicalize its effective permission rows.
    effective = frappe.permissions.get_all_perms(role_name)
    rows = []
    reasons = set()
    stage = "validate_effective_result"
    try:
        if not isinstance(effective, (tuple, list)):
            raise TypeError("unexpected get_all_perms result")
        for raw in effective:
            stage = "normalize_effective_row"
            # Frappe _dict falls back to dict.get from __getattr__, so hasattr
            # reports absent keys (including "as_dict") as present. Prefer
            # native mappings; for other row objects invoke only a real method.
            if isinstance(raw, dict):
                perm = raw
            else:
                converter = getattr(raw, "as_dict", None)
                perm = converter() if callable(converter) else raw
            if not isinstance(perm, dict) or perm.get("role") != role_name:
                _reason(reasons, "UNCLASSIFIED_EFFECTIVE_ROW")
                continue
            doctype = perm.get("parent")
            stage = "read_native_rights"
            rights = frappe.permissions.get_rights(doctype) if doctype else ()
            if not isinstance(doctype, str) or not isinstance(rights, (tuple, list, set)):
                _reason(reasons, "UNCLASSIFIED_PERMISSION_RIGHTS")
                continue
            rights = set(rights)
            if not rights.issubset(RIGHTS):
                _reason(reasons, "UNRECOGNIZED_PERMISSION_RIGHT")
            if set(perm).difference(ROW_METADATA | set(RIGHTS)):
                _reason(reasons, "UNRECOGNIZED_ROW_FIELD")
            if perm.get("mask", 0) not in (0, False, None):
                _reason(reasons, "MASK_SEMANTICS_UNSUPPORTED")
            for flag in rights:
                if perm.get(flag, 0) not in PERMISSION_VALUES:
                    _reason(reasons, "UNCLASSIFIED_PERMISSION_VALUE")
            impersonate = _is_nonzero(perm.get(IMPERSONATE, 0))
            if impersonate is None:
                _reason(reasons, "UNCLASSIFIED_IMPERSONATE_VALUE")
            elif impersonate:
                _reason(reasons, "IMPERSONATE_ENABLED")
            stage = "inspect_permission_schema"
            active_extra = sorted(
                field.get("fieldname")
                for field in frappe.get_meta("DocPerm", cached=False).fields
                if field.get("fieldtype") == "Check"
                and field.get("fieldname") not in RIGHTS + CONSTRAINTS
                and _truth(perm.get(field.get("fieldname")))
            )
            if active_extra:
                _reason(reasons, "UNRECOGNIZED_ACTIVE_CHECK_FLAG")
            canonical = {
                "doctype": doctype,
                "flags": {right: _truth(perm.get(right)) for right in sorted(rights & set(RIGHTS))},
                "permlevel": perm.get("permlevel", 0) or 0,
                "if_owner": _truth(perm.get("if_owner")),
                "set_user_permissions": _truth(perm.get("set_user_permissions")),
                "impersonate": bool(impersonate),
            }
            rows.append(canonical)
    except Exception as exc:
        return {
            "status": "unsupported_semantics",
            "role": role_name,
            "definition": definition,
            "definition_sha256": _hash(definition),
            "diagnostic": {
                "stage": stage,
                "exception_class": type(exc).__name__,
            },
            "reason_codes": [f"INSPECTION_EXCEPTION:{stage}:{type(exc).__name__}"],
        }

    rows.sort(key=lambda row: json.dumps(row, sort_keys=True, separators=(",", ":")))
    return {
        "status": "unsupported_semantics" if reasons else "available",
        "role": role_name,
        "definition": definition,
        "definition_sha256": _hash(definition),
        "effective_flags_constraints_sha256": _hash(rows),
        "effective_doctype_count": len({row["doctype"] for row in rows}),
        "effective_permission_row_count": len(rows),
        "reason_codes": sorted(reasons),
    }


def inspect(frappe):
    site = getattr(frappe.local, "site", None)
    if site != EXPECTED_SITE:
        raise ValueError("Refusing inspection: exact UAT site identity mismatch")

    raw_map = frappe.conf.get(ROLE_MAP_KEY)
    mapping_status = "available" if isinstance(raw_map, dict) else "mapping_unavailable"
    result = {
        "site": site,
        "mapping_source": ROLE_MAP_KEY,
        "mapping_status": mapping_status,
        "assignment_authority": "not_established_by_observed_mapping",
        "roles": [],
    }
    for key, observed_role in ROLE_KEYS.items():
        configured = raw_map.get(key) if isinstance(raw_map, dict) else None
        if not isinstance(configured, (list, tuple)) or not all(
            isinstance(item, str) for item in configured
        ):
            mapping = {"status": "mapping_unavailable", "observed_role": observed_role}
        else:
            # The selected configuration key is used only for workspace mapping
            # evidence; it is not interpreted as a user assignment.
            mapping = {
                "status": "observed_mapping" if observed_role in configured else "mapping_not_observed",
                "observed_role": observed_role,
            }
        native = _role_inventory(frappe, observed_role)
        supplemental = []
        for name in SUPPLEMENTAL.get(key, ()):
            supplemental.append(_role_inventory(frappe, name))
        result["roles"].append({
            "key": key,
            "mapping": mapping,
            "native_role": native,
            "supplemental_provisioning": supplemental,
        })
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, help="Must be exactly clinic-18093-uat.local")
    parser.add_argument("--sites-path", type=Path, default=Path("sites"))
    args = parser.parse_args()
    if args.site != EXPECTED_SITE:
        parser.error(f"--site must be exactly {EXPECTED_SITE}")
    import frappe

    if frappe.__version__ != "16.54.0":
        parser.error("Unsupported Frappe version; expected 16.54.0")
    frappe.init(site=args.site, sites_path=str(args.sites_path.resolve(strict=True)))
    try:
        if frappe.local.site != EXPECTED_SITE:
            raise ValueError("Refusing inspection: exact UAT site identity mismatch")
        frappe.connect()
        print(json.dumps(inspect(frappe), sort_keys=True, indent=2))
    finally:
        frappe.destroy()


if __name__ == "__main__":
    main()
