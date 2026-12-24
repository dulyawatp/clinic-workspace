"""Read-only evidence for releasing one Pick-owned outward bundle."""

from clinic_ui.runtime.dispensing_preparation import _positive
from clinic_ui.runtime.production_linked import _identity


_PICK = "Pick List"
_ROW = "Pick List Item"
_BUNDLE = "Serial and Batch Bundle"


def _values(frappe, doctype, filters, fields=("name",), *, limit=2):
    rows = frappe.db.get_values(
        doctype, filters, list(fields), as_dict=True, cache=False, order_by=None, limit=limit,
    )
    if not isinstance(rows, (list, tuple)) or len(rows) > limit:
        raise ValueError()
    return list(rows)


def _exact_doc(frappe, doctype, name):
    if not _identity(name):
        raise ValueError()
    doc = frappe.get_doc(doctype, name)
    if (doc.doctype, doc.name) != (doctype, name):
        raise ValueError()
    return doc


def _pick_row(frappe, pick, status):
    if pick.doctype != _PICK or not isinstance(pick.locations, (tuple, list)):
        raise ValueError()
    selected, = pick.locations
    current = _exact_doc(frappe, _PICK, pick.name)
    if (current.docstatus, current.status) != (status, "Open" if status == 1 else "Cancelled"):
        raise ValueError()
    row, = current.locations
    if row.doctype != _ROW or not _identity(row.name) or (selected.doctype, selected.name) != (_ROW, row.name):
        raise ValueError()
    # Native hydration can supply parent fields; verify the stored child too.
    expected = {
        "name": row.name, "parent": current.name, "parenttype": _PICK, "parentfield": "locations",
        "docstatus": status, "serial_and_batch_bundle": row.serial_and_batch_bundle,
    }
    if _values(frappe, _ROW, {"name": row.name}, tuple(expected)) != [expected]:
        raise ValueError()
    return current, row


def _bundle(frappe, pick, row, name, *, cancelled):
    bundle = _exact_doc(frappe, _BUNDLE, name)
    voucher_no = (None, "") if cancelled else (pick.name,)
    if (
        bundle.docstatus != (2 if cancelled else 1) or bundle.is_cancelled != int(cancelled)
        or bundle.voucher_type != _PICK or bundle.voucher_no not in voucher_no
        or bundle.voucher_detail_no != row.name
        or any(getattr(bundle, field) not in (None, "") for field in ("amended_from", "returned_against"))
    ):
        raise ValueError()
    return bundle


def _check_backlinks(pick, row, bundle, *, cancelled):
    from frappe.model.delete_doc import get_dynamic_linked_docs, get_linked_docs

    # Delete-mode exposes draft links. Native Cancel-mode omits drafts and
    # may honor document-specific ignores; never use those exemptions here.
    def link(target, reference):
        return {"doc": target.name, "reference_doctype": reference.doctype, "reference_docname": reference.name}

    for doc in (pick, row, bundle):
        static = [link(bundle, pick)] if not cancelled and doc is bundle else []
        dynamic = [link(pick, bundle) | {"at_position": ""}] if not cancelled and doc is pick else []
        if get_linked_docs(doc) != static or get_dynamic_linked_docs(doc) != dynamic:
            raise ValueError()


def _check_stock_evidence(frappe, pick, row, bundle, *, cancelled):
    attached = [] if cancelled else [{"name": row.name}]
    owned = [] if cancelled else [{"name": bundle.name}]
    if (
        _values(frappe, _ROW, {"serial_and_batch_bundle": bundle.name}) != attached
        or _values(frappe, _BUNDLE, {"voucher_type": _PICK, "voucher_no": pick.name}) != owned
        or _values(frappe, _BUNDLE, {"voucher_detail_no": row.name}) != [{"name": bundle.name}]
    ):
        raise ValueError()
    for doctype, refs in (
        ("Delivery Note Item", {
            "against_pick_list": pick.name, "pick_list_item": row.name, "serial_and_batch_bundle": bundle.name,
        }),
        ("Stock Ledger Entry", {"serial_and_batch_bundle": bundle.name, "voucher_detail_no": row.name}),
        ("Stock Reservation Entry", {"voucher_detail_no": row.name, "from_voucher_detail_no": row.name}),
    ):
        if any(_values(frappe, doctype, {field: value}, limit=1) for field, value in refs.items()):
            raise ValueError()
    for doctype, prefix in (
        ("Stock Ledger Entry", ""), ("Stock Reservation Entry", ""), ("Stock Reservation Entry", "from_"),
    ):
        if _values(frappe, doctype, {f"{prefix}voucher_type": _PICK, f"{prefix}voucher_no": pick.name}, limit=1):
            raise ValueError()


def verify_bundle_release(gateway, pick):
    """Require current outward allocation and only the two reciprocal links."""
    try:
        from clinic_ui.runtime.dispensing_bundles import verify_outward_bundle

        frappe = gateway.frappe
        current, row = _pick_row(frappe, pick, 1)
        selected = pick.locations[0]
        if (
            (pick.docstatus, selected.docstatus) != (1, 1)
            or (row.serial_and_batch_bundle, row.batch_no, row.picked_qty)
            != (selected.serial_and_batch_bundle, selected.batch_no, selected.picked_qty)
            or not _identity(row.batch_no) or not _positive(row.picked_qty)
        ):
            raise ValueError()
        bundle = _bundle(frappe, current, row, row.serial_and_batch_bundle, cancelled=False)
        if verify_outward_bundle(gateway, current, row, row.batch_no, row.picked_qty) is not None:
            raise ValueError()
        _check_stock_evidence(frappe, current, row, bundle, cancelled=False)
        _check_backlinks(current, row, bundle, cancelled=False)
    except Exception:
        raise ValueError("bundle release evidence unavailable") from None


def verify_bundle_cancelled(gateway, pick, bundle_name):
    """Check persisted cancellation and no remaining stock use of the bundle."""
    try:
        frappe = gateway.frappe
        current, row = _pick_row(frappe, pick, 2)
        if row.serial_and_batch_bundle not in (None, ""):
            raise ValueError()
        bundle = _bundle(frappe, current, row, bundle_name, cancelled=True)
        _check_stock_evidence(frappe, current, row, bundle, cancelled=True)
        _check_backlinks(current, row, bundle, cancelled=True)
    except Exception:
        raise ValueError("bundle cancellation evidence unavailable") from None
