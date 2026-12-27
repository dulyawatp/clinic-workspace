"""Inspect or apply approved native Clinical Note certificate fields.

Run from the Frappe bench root with the bench Python environment after the
setup wizard has completed and the site has migrated. Check-only is the
default and makes no writes. Apply is explicit and refuses conflicts,
setup-wizard context, or a missing native Custom Field Create permission.

New site (after setup wizard and ``bench migrate``)::

  env/bin/python /absolute/path/to/provision_certificate_fields.py --site EXACT_SITE
  env/bin/python /absolute/path/to/provision_certificate_fields.py --site EXACT_SITE --apply

Existing site upgrade (after an approved backup, checksum and review)::

  env/bin/python /absolute/path/to/provision_certificate_fields.py --site EXACT_SITE
  env/bin/python /absolute/path/to/reviewed/checkout/deploy/clinic-site-template/provision_certificate_fields.py --site EXACT_SITE --apply

Check-only reports missing, matching and incompatible fields. Readiness also
requires the native Clinical Note physical table columns to match stored
metadata; a missing or stray column is a conflict and is never repaired
automatically. Apply inserts only missing approved Custom Field definitions
through the native
``frappe.custom.doctype.custom_field.custom_field.create_custom_fields``
helper with ``ignore_validate=False`` and ``update=False``. Native
provisioning generates the field records, updates the Clinical Note schema
and uses the transient ``in_create_custom_fields`` flag. This operator script
does not change permissions, defaults, existing fields or issued files.
Schema DDL is not a reversible issuance transaction: stop and inspect after
any uncertain result or verification failure instead of automatically
retrying.
"""

import argparse
import json
from pathlib import Path

from clinic_ui.core.text import is_valid_identifier
from clinic_ui.runtime import certificate_fields as fields


class VerificationError(RuntimeError):
    """Fields may be installed, but metadata or physical columns did not verify."""


def _in_setup_wizard(frappe):
    flags = getattr(frappe, "flags", None)
    if flags is None:
        return False
    if isinstance(flags, dict):
        return bool(flags.get("in_setup_wizard"))
    return bool(getattr(flags, "in_setup_wizard", False))


def _install(frappe, definitions):
    create_custom_fields = frappe.get_attr(
        "frappe.custom.doctype.custom_field.custom_field.create_custom_fields"
    )
    create_custom_fields(
        {fields.CLINICAL_NOTE: definitions}, ignore_validate=False, update=False,
    )


def _forget_cache(frappe):
    frappe.clear_cache(doctype=fields.CLINICAL_NOTE)


def reconcile(frappe, *, apply=False):
    """Report stored/effective metadata; on explicit apply insert missing fields."""
    if type(apply) is not bool:
        raise ValueError("apply must be a boolean")
    report = fields.inspect_fields(frappe)
    created = []
    if apply:
        if report["incompatible"]:
            raise ValueError(
                "Incompatible Clinical Note certificate fields: "
                + ", ".join(report["incompatible"])
            )
        if report["missing"]:
            if _in_setup_wizard(frappe):
                raise ValueError("Certificate fields cannot be applied in setup wizard")
            if not frappe.has_permission("Custom Field", "create"):
                raise ValueError("Native Custom Field Create is required")
            definitions = [
                fields.field_definition(name, report["note_permlevel"])
                for name in report["missing"]
            ]
            _install(frappe, definitions)
            created = list(report["missing"])
            _forget_cache(frappe)
            after = fields.inspect_fields(frappe)
            if (
                after["missing"]
                or after["incompatible"]
                or not fields.certificate_fields_ready(frappe)
            ):
                raise VerificationError(
                    "Certificate fields may be installed; effective metadata "
                    "or physical columns failed verification. Inspect before retrying."
                )
            after_commit = getattr(getattr(frappe, "db", None), "after_commit", None)
            add = getattr(after_commit, "add", None)
            if callable(add):
                add(lambda: _forget_cache(frappe))
            report = after
    if report["incompatible"]:
        status = "incompatible"
    elif report["missing"]:
        status = "pending"
    else:
        status = "ready"
    return {
        "site": frappe.local.site,
        "doctype": fields.CLINICAL_NOTE,
        "status": status,
        "missing": list(report["missing"]),
        "matching": list(report["matching"]),
        "incompatible": list(report["incompatible"]),
        "created": created,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, help="Exact site name, not a path")
    parser.add_argument("--sites-path", default="sites", type=Path)
    parser.add_argument("--apply", action="store_true",
                        help="Insert only missing approved Clinical Note certificate fields")
    args = parser.parse_args()
    if not is_valid_identifier(args.site) or args.site in {".", ".."} or any(
        char in args.site for char in "/\\"
    ):
        parser.error("--site must be an exact site name")

    import frappe
    import erpnext

    if (frappe.__version__, erpnext.__version__) != ("16.54.0", "16.52.1"):
        parser.error("Unsupported Frappe/ERPNext versions")
    try:
        frappe.init(site=args.site, sites_path=str(args.sites_path.resolve(strict=True)))
        if frappe.local.site != args.site:
            raise ValueError("Site does not match")
        frappe.connect()
        report = reconcile(frappe, apply=args.apply)
        if args.apply:
            frappe.db.commit()
        print(json.dumps(report, sort_keys=True))
        return 0
    except VerificationError:
        parser.exit(1, "Certificate fields may be installed; metadata or "
                       "physical columns failed verification. Inspect before retrying.\n")
    except Exception:
        # Never print database errors or other site data.
        parser.exit(1, "Refused: site or Clinical Note certificate field validation failed\n")
    finally:
        frappe.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
