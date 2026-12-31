"""Native Purchase Receipt and Supplier lifecycle calls; the request owns the transaction."""

from clinic_ui.runtime.traceback import OVER_RECEIPT_ALLOWANCE, RECEIPT_ERROR_FLAG


def insert_draft(doc):
    doc.insert()


def save_draft(doc):
    doc.save()


def _mark_over_allowance_error(error):
    try:
        from erpnext.controllers.status_updater import OverAllowanceError
    except Exception:
        return
    if type(error) is not OverAllowanceError:
        return
    try:
        import frappe

        setattr(frappe.local.flags, RECEIPT_ERROR_FLAG, OVER_RECEIPT_ALLOWANCE)
    except Exception:
        return


def post_receipt(doc):
    try:
        doc.submit()
    except Exception as error:
        _mark_over_allowance_error(error)
        raise


_MEDICAL_RECORD_MODULE = (
    "healthcare.healthcare.doctype.patient_history_settings.patient_history_settings"
)
_MEDICAL_RECORD_SOURCE_SHA256 = "8e7014737bcc1ebe31565339fe8741d1e3ae77ce475d3511760a3dc9e225cac8"
# Frappe runs update/submit for draft -> submitted, not cancel/delete/rename
# or update-after-submit. Native PR posting also involves Bundle/SLE/GL.
_NON_POSTING_WILDCARD_EVENTS = {
    "after_delete", "after_rename", "on_trash", "on_cancel", "on_update_after_submit",
}


def _posting_medical_record_source(frappe, doctypes):
    """Pin the wildcard's non-Healthcare early-return predicate."""
    from hashlib import sha256
    from importlib.util import find_spec
    from pathlib import Path

    try:
        if "healthcare" not in frappe.get_installed_apps():
            return None
        source = Path(frappe.get_app_path(
            "healthcare", "healthcare", "doctype", "patient_history_settings", "patient_history_settings.py",
        )).resolve(strict=False)
        spec = find_spec(_MEDICAL_RECORD_MODULE)
        if not spec or not spec.origin or Path(spec.origin).resolve(strict=False) != source:
            return None
        with open(source, "rb") as handle:
            digest = sha256(handle.read()).hexdigest()
        if digest != _MEDICAL_RECORD_SOURCE_SHA256:
            return None
        for doctype in doctypes:
            module = getattr(frappe.get_meta(doctype), "module", None)
            if not isinstance(module, str) or not module.strip() or module.strip() == "Healthcare":
                return None
        return digest
    except (ImportError, OSError, ValueError, TypeError, RuntimeError):
        return None


def _posting_boundary(frappe):
    from clinic_ui.core import purchase_contract
    from clinic_ui.runtime.frappe_gateway import Gateway

    hooks = frappe.get_hooks() or {}
    wildcard = (hooks.get("doc_events") or {}).get("*") or {}
    submit_handlers = tuple(wildcard.get("on_submit") or ())
    gateway = Gateway(frappe)
    problem = gateway.native_purchase_boundary_problem()
    versions = dict(purchase_contract.REVIEWED_VERSIONS)
    if problem is not None:
        if (problem != "versions drift for healthcare" or submit_handlers
                or "healthcare" in frappe.get_installed_apps()):
            return None
        # The shared pin assumes Healthcare is installed. Check every other
        # invariant using the same validator without attesting its version.
        try:
            snapshot = gateway._collect_purchase_boundary_snapshot()
            if snapshot["versions"]["healthcare"] is not None:
                return None
            compatible = {**snapshot, "versions": {**snapshot["versions"], "healthcare": versions["healthcare"]}}
            if purchase_contract.boundary_problem(compatible) is not None:
                return None
        except Exception:
            return None
        del versions["healthcare"]
    affected = ("Purchase Receipt Item", "Serial and Batch Bundle", "Serial and Batch Entry",
                "Stock Ledger Entry", "GL Entry", "Bin", "Repost Item Valuation")
    regional_gl = (
        "erpnext.stock.doctype.purchase_receipt.purchase_receipt.update_regional_gl_entries",
        "erpnext.controllers.accounts_controller.update_gl_dict_with_regional_fields",
    )
    if (hooks.get("update_gl_dict_with_app_based_fields")
            or any(any(path in overrides for path in regional_gl)
                   for overrides in (hooks.get("regional_overrides") or {}).values())
            or any((hooks.get(kind) or {}).get(doctype) for doctype in affected
                   for kind in ("doc_events", "override_doctype_class", "extend_doctype_class"))
            or any(handlers and event != "on_submit" and event not in _NON_POSTING_WILDCARD_EVENTS
                   and event not in purchase_contract.REVIEWED_WILDCARD_EVENTS
                   for event, handlers in wildcard.items())):
        return None
    sources = dict(purchase_contract.REVIEWED_SOURCE_SHA256)
    if submit_handlers:
        if submit_handlers != (f"{_MEDICAL_RECORD_MODULE}.create_medical_record",):
            return None
        digest = _posting_medical_record_source(frappe, ("Purchase Receipt", "Batch", *affected))
        if digest is None:
            return None
        sources["healthcare_medical_record"] = digest
    return (tuple(sorted(versions.items())), tuple(sorted(sources.items())))


def posting_cost_center(doc):
    """Return the common native line cost center, without rewriting Link names."""
    center = None
    for row in doc.get("items") or ():
        value = row.get("cost_center")
        if type(value) is not str or not value or value != value.strip():
            return None
        if center is not None and value != center:
            return None
        center = value
    return center if doc.get("cost_center") in (None, "", center) else None


def allocate_bundle(frappe, doc, line, entries, warehouse, *, bundle=None):
    if bundle is not None:
        # Native controller save uses the current actor's permissions, unlike
        # the ERPNext selector helper's update branch.
        bundle.voucher_detail_no = line.get("name")
        bundle.set("entries", [])
        for entry in entries:
            bundle.append("entries", {**entry, "warehouse": warehouse})
        bundle.save()
        return bundle

    from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
        add_serial_batch_ledgers,
    )

    # New bundle only. Never pass a client-supplied or existing bundle ID.
    return add_serial_batch_ledgers(
        entries=entries,
        child_row=frappe._dict(parenttype="Purchase Receipt", item_code=line.get("item_code")),
        doc=frappe._dict(doctype="Purchase Receipt", company=doc.get("company"),
                         posting_date=doc.get("posting_date"), posting_time=doc.get("posting_time")),
        warehouse=warehouse,
    )


def select_link(doctype, txt, filters, page_length):
    """Native link-selector scope; separate from a document read permission."""
    from frappe.desk.search import search_widget

    # Do not invoke the whitelisted link RPC's HTTP cache decorator.
    return search_widget(doctype=doctype, txt=txt, filters=filters, page_length=page_length,
                         reference_doctype="Purchase Receipt")


def supplier_with_defaults(frappe):
    return frappe.new_doc("Supplier")


def insert_supplier(doc):
    return doc.insert()
