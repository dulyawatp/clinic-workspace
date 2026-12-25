"""Enrolled PHA draft and read-only reconciliation from a submitted receipt."""

from datetime import date

from clinic_ui.endpoints import common, po_receipts as po, production_read
from clinic_ui.endpoints import purchase_receipts as receipts
from clinic_ui.runtime import supplier_invoices as native

INVOICE = native.INVOICE
INVOICE_ITEM = "Purchase Invoice Item"
SOURCE = ("receipt", "receipt_modified")
PARTY = ("company", "supplier")
LINE = ("item_code", "uom", "qty", "rate")
AMOUNTS = ("qty", "rate", "grand_total")
BILL = ("bill_no", "bill_date")
BILL_KEY = (*PARTY, "bill_no")
REVIEW = (*SOURCE, "receipt_item", *PARTY, "item_code", "currency", *AMOUNTS, *BILL)
HEADER = (*PARTY, "currency", "items")
RECEIPT_HEADER = (*HEADER, "is_return", "return_against", "status")
UNSUPPORTED = (
    "is_return", "return_against", "is_paid", "paid_amount", "base_paid_amount",
    "advances", "total_advance", "allocate_advances_automatically", "write_off_amount",
    "base_write_off_amount", "is_internal_supplier", "inter_company_invoice_reference",
    "is_subcontracted",
)


class _Stale(Exception):
    pass


def _invalid(frappe):
    frappe.throw("This purchase invoice is invalid or outside the supported receipt workflow.",
                 frappe.ValidationError)


def _authorize(gateway, csrf_token, *, create=False):
    common.begin(gateway)
    result = production_read.authorize_if_selected(
        gateway, ("PHA",), begun=True, strict_selection=True, current_actor=True,
    )
    frappe = gateway.frappe
    if (result is None or result[2] != "PHA" or not gateway.csrf_token_valid(csrf_token)
            or not frappe.has_permission(receipts.RECEIPT, ptype="read")
            or not frappe.has_permission(INVOICE, ptype="read")
            or (create and not frappe.has_permission(INVOICE, ptype="create"))):
        gateway.deny()
    return frappe


def _bill_date(value):
    if not receipts._text(value):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _validate(frappe, payload, *, review=False):
    fields = REVIEW if review else SOURCE
    if (not isinstance(payload, dict) or set(payload) != set(fields)
            or any(not (receipts._positive if field in AMOUNTS else receipts._text)(payload[field])
                   for field in fields)
            or (review and (not receipts._currency(payload["currency"])
                            or not _bill_date(payload["bill_date"])))):
        _invalid(frappe)


def _named(gateway, doctype, name, *, lock=False):
    frappe = gateway.frappe
    try:
        doc = frappe.get_doc(doctype, name, for_update=lock)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        gateway.deny()
    receipts._require_doc_permission(gateway, doctype, doc, "read")
    if doc.get("doctype") != doctype or doc.get("name") != name:
        gateway.deny()
    return doc


def _visible(gateway, doc, doctype, header, rowtype=None, rowfields=()):
    frappe = gateway.frappe
    po._require_readable(gateway, frappe.get_meta(doctype), doc, header)
    if rowtype:
        po._require_readable(gateway, frappe.get_meta(rowtype), doc, rowfields, doctype)


def _child(row, parent, doctype):
    return (row.get("doctype") == doctype
            and receipts._text(row.get("name"))
            and row.get("parent") == parent.get("name")
            and row.get("parenttype") == parent.get("doctype")
            and row.get("parentfield") == "items"
            and po._docstatus(row, parent.get("docstatus")))


def _po_pair(frappe, row, detail_field):
    pair = row.get("purchase_order"), row.get(detail_field)
    if all(value is None or (isinstance(value, str) and value == "") for value in pair):
        return None
    if not all(receipts._text(value) for value in pair):
        _invalid(frappe)
    return pair


def _source(gateway, payload, *, lock=False, reconcile=False):
    frappe = gateway.frappe
    pr = _named(gateway, receipts.RECEIPT, payload["receipt"], lock=lock)
    _visible(gateway, pr, receipts.RECEIPT, RECEIPT_HEADER,
             receipts.LINE, (*LINE, "purchase_order", "purchase_order_item"))
    if not reconcile and po._version(pr.get("modified")) != payload["receipt_modified"]:
        raise _Stale()
    items = pr.get("items")
    if (not po._docstatus(pr, 1) or pr.get("is_return") or pr.get("return_against")
            or (not reconcile and pr.get("status") == "Closed")
            or not isinstance(items, (list, tuple)) or len(items) != 1
            or not all(receipts._text(pr.get(field)) for field in PARTY)
            or not receipts._currency(pr.get("currency"))):
        _invalid(frappe)
    row, = items
    if (not _child(row, pr, receipts.LINE)
            or not all(receipts._text(row.get(field)) for field in ("item_code", "uom"))
            or not receipts._positive(row.get("rate")) or not receipts._positive(row.get("qty"))):
        _invalid(frappe)
    receipts._require_doc_permission(gateway, receipts.LINE, row, "read")
    source = {**{field: payload[field] for field in SOURCE}, "receipt_item": row.get("name"),
              **{field: pr.get(field) for field in (*PARTY, "currency")},
              "item_code": row.get("item_code")}
    for field in source.keys() & payload.keys():
        if source[field] != payload[field]:
            _invalid(frappe)
    pair = _po_pair(frappe, row, "purchase_order_item")
    if pair is not None:
        order = _named(gateway, po.PURCHASE_ORDER, pair[0], lock=lock)
        _visible(gateway, order, po.PURCHASE_ORDER, HEADER, po.PURCHASE_ORDER_ITEM, ("item_code", "uom"))
        matches = [item for item in order.get("items") or () if item.get("name") == pair[1]]
        if (not po._docstatus(order, 1) or any(order.get(field) != source[field] for field in (*PARTY, "currency"))
                or len(matches) != 1 or not _child(matches[0], order, po.PURCHASE_ORDER_ITEM)
                or any(matches[0].get(field) != row.get(field) for field in ("item_code", "uom"))):
            _invalid(frappe)
        receipts._require_doc_permission(gateway, po.PURCHASE_ORDER_ITEM, matches[0], "read")
    return source, row


def _review(gateway, doc, source, row, *, persisted=False, reconcile=False):
    frappe = gateway.frappe
    if doc is None or doc.get("doctype") != INVOICE:
        _invalid(frappe)
    receipts._require_doc_permission(gateway, INVOICE, doc, "read")
    posted = po._docstatus(doc, 1)
    fields = (*HEADER, "grand_total", "update_stock", "payment_terms_template", *UNSUPPORTED)
    if persisted:
        fields += BILL
    _visible(gateway, doc, INVOICE, fields, INVOICE_ITEM,
             (*LINE, "purchase_receipt", "pr_detail", "purchase_order", "po_detail"))
    lines = doc.get("items")
    if persisted and isinstance(lines, (list, tuple)) and len(lines) == 1:
        if _child(lines[0], doc, INVOICE_ITEM):
            receipts._require_doc_permission(gateway, INVOICE_ITEM, lines[0], "read")
    if (not (po._docstatus(doc, 0) or (reconcile and posted))
            or any(doc.get(field) != source[field] for field in (*PARTY, "currency"))
            or doc.get("update_stock") != 0
            or any(doc.get(field) for field in UNSUPPORTED)
            or doc.get("is_opening") not in (None, "", "No")
            or not native.terms_supported(frappe, doc.get("payment_terms_template"))
            or not isinstance(lines, (tuple, list)) or len(lines) != 1):
        _invalid(frappe)
    line, = lines
    if (line.get("doctype") != INVOICE_ITEM
            or line.get("purchase_receipt") != source["receipt"]
            or line.get("pr_detail") != source["receipt_item"]
            or _po_pair(frappe, line, "po_detail") != _po_pair(frappe, row, "purchase_order_item")
            or any(line.get(field) != row.get(field) for field in ("item_code", "uom", "rate"))
            or any(line.get(field) for field in ("is_fixed_asset", "serial_and_batch_bundle", "from_warehouse"))
            or not all(receipts._positive(line.get(field)) for field in ("qty", "rate"))
            or not receipts._positive(doc.get("grand_total"))):
        _invalid(frappe)
    name = modified = bill_no = bill_date = None
    if persisted:
        name, modified = doc.get("name"), po._version(doc.get("modified"))
        bill_no, bill_date = doc.get("bill_no"), str(doc.get("bill_date") or "")
        if (not receipts._text(name) or name.startswith("new-") or not modified
                or not receipts._text(bill_no) or not _bill_date(bill_date)
                or (not reconcile and not po._owner_ok(frappe, doc))
                or not _child(line, doc, INVOICE_ITEM)):
            _invalid(frappe)
    elif doc.get("name") or doc.get("bill_no"):
        _invalid(frappe)
    return {**source, **{field: line.get(field) for field in ("qty", "rate", "uom")},
            "grand_total": doc.get("grand_total"), "bill_no": bill_no, "bill_date": bill_date,
            "name": name, "modified": modified, "docstatus": int(posted)}


def _map(gateway, source, row):
    frappe = gateway.frappe
    if not receipts._item_price_safe(frappe):
        _invalid(frappe)
    doc = native.map_invoice(frappe, source["receipt"], row.get("name"))
    reviewed = _review(gateway, doc, source, row)
    if _po_pair(frappe, row, "purchase_order_item") is None:
        doc.po_required()
    return doc, reviewed


def preview(gateway, payload, csrf_token):
    frappe = _authorize(gateway, csrf_token)
    _validate(frappe, payload)
    try:
        source, row = _source(gateway, payload)
    except _Stale:
        return po._stale(gateway)
    _, reviewed = _map(gateway, source, row)
    gateway.strip_message_channels()
    return reviewed


def save_draft(gateway, payload, csrf_token):
    frappe = _authorize(gateway, csrf_token, create=True)
    _validate(frappe, payload, review=True)
    initial = _named(gateway, receipts.RECEIPT, payload["receipt"])
    _visible(gateway, initial, receipts.RECEIPT, ("supplier",))
    supplier = payload["supplier"]
    if initial.get("supplier") != supplier:
        _invalid(frappe)
    receipts._require_choice(gateway, "Supplier", supplier, **receipts.SUPPLIER_FILTERS)
    receipts._lock_supplier(gateway, supplier)
    try:
        source, row = _source(gateway, payload, lock=True)
    except _Stale:
        return po._stale(gateway)
    # The native mapper reads without FOR UPDATE. Reject when the ordinary
    # transaction snapshot points at a different version from the locked PR.
    if po._version(initial.get("modified")) != payload["receipt_modified"]:
        return po._stale(gateway)
    if native.locked_bill_exists(frappe, {field: payload[field] for field in BILL_KEY}):
        return po._conflict(gateway)
    doc, reviewed = _map(gateway, source, row)
    if any(reviewed[field] != payload[field] for field in AMOUNTS):
        _invalid(frappe)
    for field in BILL:
        po._assign(doc, field, payload[field])
    receipts._require_doc_permission(gateway, INVOICE, doc, "create")
    # No catch after dispatch: any failed effect or readback check rolls back.
    name = native.insert_and_check_effects(frappe, doc)
    saved = _named(gateway, INVOICE, name, lock=True)
    result = _review(gateway, saved, source, row, persisted=True)
    if result["uom"] != reviewed["uom"] or any(result[field] != payload[field] for field in REVIEW):
        _invalid(frappe)
    gateway.strip_message_channels()
    return result


def status(gateway, payload, csrf_token):
    frappe = _authorize(gateway, csrf_token)
    _validate(frappe, payload, review=True)
    source, row = _source(gateway, payload, reconcile=True)
    try:
        matches = native.readable_bill_candidates(frappe, {field: payload[field] for field in BILL_KEY})
    except frappe.PermissionError:
        matches = ()
    result = None
    for match in matches:
        try:
            doc = _named(gateway, INVOICE, match["name"])
            reviewed = _review(gateway, doc, source, row, persisted=True, reconcile=True)
        except frappe.PermissionError:
            continue
        except frappe.ValidationError:
            gateway.strip_message_channels()
            return po._conflict(gateway)
        if result is not None or any(reviewed[field] != payload[field] for field in REVIEW):
            return po._conflict(gateway)
        result = reviewed
    gateway.strip_message_channels()
    return result
