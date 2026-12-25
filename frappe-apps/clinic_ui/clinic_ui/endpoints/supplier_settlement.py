"""Native detail and submission for one receipt-linked Purchase Invoice."""

from math import isfinite

from clinic_ui.endpoints import po_receipts as po
from clinic_ui.endpoints import purchase_receipts as receipts
from clinic_ui.endpoints import supplier_invoices as invoices

INVOICE = invoices.INVOICE
ITEM = invoices.INVOICE_ITEM
PAYMENT = "Payment Entry"
RECEIPT_BINDING = ("purchase_receipt", "pr_detail")
BINDING = (*RECEIPT_BINDING, "purchase_order", "po_detail")
SUBMIT_RIGHTS = ("write", "submit")
EMBEDDED_SETTLEMENT = (
    "is_paid", "paid_amount", "base_paid_amount", "advances", "total_advance",
    "allocate_advances_automatically", "write_off_amount", "base_write_off_amount",
)


def _validate(gateway, payload, fields):
    if (not isinstance(payload, dict) or set(payload) != set(fields)
            or not all(receipts._text(payload[field]) for field in fields)):
        invoices._invalid(gateway.frappe)


def _can_submit(frappe, doc):
    return not _has_embedded_settlement(doc) and all(
        frappe.has_permission(INVOICE, ptype=right, doc=doc)
        and frappe.permissions.has_user_permission(doc, user=frappe.session.user, ptype=right)
        for right in SUBMIT_RIGHTS
    )


def _has_embedded_settlement(doc):
    # Check the native values, including fields hidden from the read DTO.
    return any(doc.get(field) for field in EMBEDDED_SETTLEMENT)


def load_invoice(gateway, name, *, lock=False):
    """Read the admitted actor's exact invoice and validate its native links."""
    frappe = gateway.frappe
    doc = invoices._named(gateway, INVOICE, name, lock=lock)
    posted = po._docstatus(doc, 1)
    fields = (*invoices.HEADER, *invoices.BILL, "grand_total", "update_stock", "is_return", "return_against")
    if posted:
        fields += ("outstanding_amount",)
    invoices._visible(gateway, doc, INVOICE, fields, ITEM, (*invoices.LINE, *BINDING))
    items = doc.get("items")
    modified = po._version(doc.get("modified"))
    bill_date = str(doc.get("bill_date") or "")
    if (not (posted or po._docstatus(doc, 0)) or doc.get("update_stock") != 0
            or doc.get("is_return") or doc.get("return_against")
            or not modified or not receipts._text(doc.get("bill_no"))
            or not invoices._bill_date(bill_date)
            or not isinstance(items, (list, tuple)) or len(items) != 1):
        invoices._invalid(frappe)
    item, = items
    if (not invoices._child(item, doc, ITEM)
            or not all(receipts._text(item.get(field)) for field in RECEIPT_BINDING)
            or not receipts._positive(item.get("qty")) or not receipts._positive(item.get("rate"))
            or not receipts._positive(doc.get("grand_total"))):
        invoices._invalid(frappe)
    receipts._require_doc_permission(gateway, ITEM, item, "read")
    pair = invoices._po_pair(frappe, item, "po_detail")
    _, source_item = invoices._source(gateway, {
        "receipt": item.get("purchase_receipt"), "receipt_modified": None,
        "receipt_item": item.get("pr_detail"), "item_code": item.get("item_code"),
        **{field: doc.get(field) for field in (*invoices.PARTY, "currency")},
    }, lock=lock, reconcile=True)
    if (pair != invoices._po_pair(frappe, source_item, "purchase_order_item")
            or item.get("uom") != source_item.get("uom")):
        invoices._invalid(frappe)
    outstanding = doc.get("outstanding_amount") if posted else None
    if posted and (type(outstanding) not in (int, float) or not isfinite(outstanding)):
        invoices._invalid(frappe)
    return doc, {
        "invoice": name, "modified": modified, "docstatus": int(posted),
        **{field: doc.get(field) for field in (*invoices.PARTY, "bill_no", "grand_total", "currency")},
        "bill_date": bill_date, "receipt": item.get("purchase_receipt"), "receipt_item": item.get("pr_detail"),
        **{field: item.get(field) for field in invoices.LINE},
        "outstanding": outstanding,
        "can_submit": not posted and _can_submit(frappe, doc),
        "can_pay": posted and outstanding > 0 and all(
            frappe.has_permission(PAYMENT, ptype=right) for right in ("create", "submit")
        ),
    }


def detail(gateway, payload, csrf_token):
    invoices._authorize(gateway, csrf_token)
    _validate(gateway, payload, ("invoice",))
    _, result = load_invoice(gateway, payload["invoice"])
    gateway.strip_message_channels()
    return result


def _line_identity(frappe, doc):
    item, = doc.get("items")
    return (item.get("name"), item.get("purchase_receipt"), item.get("pr_detail"),
            invoices._po_pair(frappe, item, "po_detail"))


def submit_invoice(gateway, payload, csrf_token):
    frappe = invoices._authorize(gateway, csrf_token)
    _validate(gateway, payload, ("invoice", "modified"))
    doc, reviewed = load_invoice(gateway, payload["invoice"], lock=True)
    if reviewed["docstatus"] != 0 or reviewed["modified"] != payload["modified"]:
        return po._stale(gateway)
    if not reviewed["can_submit"]:
        gateway.deny()
    links = _line_identity(frappe, doc)
    gateway.submit_supplier_invoice(doc)
    # Exceptions after native dispatch escape so the request rolls back.
    saved, result = load_invoice(gateway, payload["invoice"], lock=True)
    changing = {"docstatus", "modified", "outstanding", "can_submit", "can_pay"}
    if (result["docstatus"] != 1 or result["modified"] == reviewed["modified"]
            or _has_embedded_settlement(saved)
            or _line_identity(frappe, saved) != links
            or any(result[key] != reviewed[key] for key in reviewed.keys() - changing)):
        invoices._invalid(frappe)
    gateway.strip_message_channels()
    return result
