"""Native automatic-batch receipt mapping and transactional posting checks."""

from datetime import date

from clinic_ui.endpoints import purchase_receipts as receipts
from clinic_ui.runtime import purchase_receipts as native


def map_receipt(frappe, order, line):
    mapper = frappe.get_attr(
        "erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_receipt"
    )
    return mapper(order, args={"filtered_children": [line]})


def _lock_progress_sources(db, line_id):
    """ERPNext sums both sources with ordinary reads, not current locking reads."""
    def stable_rows(doctype, filters, fields):
        current = db.get_values(doctype, filters, fields, order_by="name asc", for_update=True)
        snapshot = db.get_values(doctype, filters, fields, order_by="name asc")
        if current != snapshot:
            raise ValueError("Receipt progress sources changed during review")
        return current

    fields = ["name", "parent", "docstatus", "received_qty", "conversion_factor", "modified"]
    stable_rows("Purchase Receipt Item", {"purchase_order_item": line_id}, fields)
    invoices = stable_rows("Purchase Invoice Item", {"po_detail": line_id}, fields)
    for parent in sorted({row[1] for row in invoices}):
        stable_rows("Purchase Invoice", {"name": parent}, ["name", "update_stock"])


def post_and_verify(gateway, doc, po, poi):
    """Submit the locked draft; let any failed postcondition abort the request."""
    frappe = gateway.frappe
    if not native._posting_boundary(frappe):
        raise ValueError("Unverified receipt posting environment")
    line, = doc.get("items")
    name = doc.get("name")
    ordered = poi.get("qty")
    received = poi.get("received_qty") or 0
    qty = line.get("qty")
    if (
        not receipts._positive(qty) or not receipts._positive(ordered)
        or received < 0 or qty > ordered - received
        or not receipts._matches(qty, line.get("stock_qty"))
        or line.get("purchase_order") != po.get("name")
        or line.get("purchase_order_item") != poi.get("name")
        or line.get("serial_and_batch_bundle") or line.get("batch_no")
    ):
        raise ValueError("Invalid automatic batch receipt line")
    header = {key: doc.get(key) for key in (*receipts.DELIVERY_KEY, "posting_date")}
    fields = ("name", "purchase_order", "purchase_order_item", "item_code", "warehouse", "qty", "stock_qty")
    expected = {key: line.get(key) for key in fields}
    doc.check_permission("submit")
    shelf_life = frappe.db.get_value(
        "Item", line.get("item_code"), "shelf_life_in_days", for_update=True,
    )
    if type(shelf_life) is not int or shelf_life <= 0:
        raise ValueError("Missing automatic Batch shelf life")
    _lock_progress_sources(frappe.db, poi.get("name"))
    native.post_receipt(doc)
    posted = frappe.get_doc(receipts.RECEIPT, name, for_update=True)
    posted.check_permission("read")
    row, = posted.get("items")
    if (
        posted.get("name") != name or posted.get("docstatus") != 1
        or any(posted.get(key) != value for key, value in header.items())
        or any(row.get(key) != value for key, value in expected.items())
        or not receipts._lot_ledger_matches(frappe, posted, row, posted=True)
    ):
        raise ValueError("Posted receipt or stock ledger mismatch")
    progress = frappe.db.get_value(
        "Purchase Order Item", {"name": poi.get("name"), "parent": po.get("name")},
        "received_qty", for_update=True,
    )
    if not receipts._matches(progress, received + qty):
        raise ValueError("Purchase Order receipt progress mismatch")
    bundle = receipts._lot_bundle(gateway, posted, row, lock=True)
    lot, = receipts._lot_allocations(gateway, row, bundle)
    batch = frappe.db.get_value(
        "Batch", lot["batch_no"],
        ["item", "reference_doctype", "reference_name", "manufacturing_date", "expiry_date", "disabled"],
        as_dict=True, for_update=True,
    )
    if (
        not batch or batch.get("disabled") or batch.get("item") != row.get("item_code")
        or batch.get("reference_doctype") != receipts.RECEIPT or batch.get("reference_name") != name
        or not receipts._matches(lot["qty"], qty)
        or not batch.get("manufacturing_date") or not batch.get("expiry_date")
        or str(batch["expiry_date"]) != lot["expiry_date"]
        or str(batch["manufacturing_date"]) != str(posted.get("posting_date"))
        or (date.fromisoformat(str(batch["expiry_date"]))
            - date.fromisoformat(str(batch["manufacturing_date"]))).days != shelf_life
    ):
        raise ValueError("Automatic Batch readback mismatch")
    return posted
