"""Internal invoice evidence for preparation before or after payment."""

from clinic_ui.runtime.cashier_estimate_sources import _exists
from clinic_ui.runtime.cashier_posted_charges import (
    INVOICE, INVOICE_ITEM, MEDICATION_REQUEST, POSTED_FIELDS, SUBMITTED_STATUSES,
    _direct_appointment, _fields_readable, _invoice_items, _submitted,
)
from clinic_ui.runtime.dispensing_settlement import _exact_doc
from clinic_ui.runtime.production_linked import _identity
from clinic_ui.runtime.visit_settlement import _money


_INVOICE_FIELDS = (*POSTED_FIELDS, "company", "patient", "update_stock")
_DELIVERY_LINKS = ("delivery_note", "dn_detail")
_LINE_FIELDS = (
    "item_code", "qty", "stock_qty", "uom", "stock_uom", "conversion_factor", "delivered_qty", *_DELIVERY_LINKS,
)


def matching_billed_invoice(gateway, request, actor, *, for_update=False):
    """Return locked or unlocked invoice evidence for an authorized request, never for projection.

    Numeric zero remains unbilled. This helper never locks the Medication Request.
    """
    frappe = gateway.frappe
    invoiced = request.qty_invoiced
    if type(invoiced) not in (int, float):
        raise ValueError()
    if invoiced == 0:
        return None
    quantity = request.quantity
    if (
        not _identity(actor) or actor != frappe.session.user or request.doctype != MEDICATION_REQUEST
        or not _identity(request.name) or not _submitted(request)
        or type(quantity) is not int or quantity <= 0 or invoiced != quantity
    ):
        raise ValueError()

    reference = dict(reference_dt=MEDICATION_REQUEST, reference_dn=request.name)
    identity = dict(parenttype=INVOICE, parentfield="items", docstatus=1, **reference)
    db = frappe.db
    hit, = db.get_values(
        INVOICE_ITEM, reference, ["name", "parent", *identity], as_dict=True, cache=False, order_by=None, limit=2,
    )
    if not _identity(hit["name"]) or any(hit[key] != value for key, value in identity.items()):
        raise ValueError()

    invoice = _exact_doc(frappe, INVOICE, hit["parent"], for_update=for_update)
    if (
        not _fields_readable(gateway, frappe.get_meta(INVOICE), _INVOICE_FIELDS)
        or not _submitted(invoice) or invoice.status not in SUBMITTED_STATUSES
        or _money(invoice.is_return) != 0 or invoice.return_against not in (None, "")
        or _money(invoice.update_stock) != 0 or not _identity(invoice.owner)
        or _exists(db, INVOICE, {"return_against": invoice.name})
    ):
        raise ValueError()
    rows = _invoice_items(gateway, invoice, _LINE_FIELDS)
    appointment = _direct_appointment(rows)
    if appointment is None:
        raise ValueError()
    line, = (row for row in rows if (row.reference_dt, row.reference_dn) == (MEDICATION_REQUEST, request.name))
    if (
        line.name != hit["name"] or not _submitted(line) or line.item_code != request.medication_item
        or not _identity(line.uom) or line.uom != line.stock_uom
        or any(_money(qty) != quantity for qty in (line.qty, line.stock_qty))
        or _money(line.conversion_factor) != 1 or _money(line.delivered_qty) != 0
        or any(getattr(line, field) not in (None, "") for field in _DELIVERY_LINKS)
        or _exists(db, "Delivery Note Item", {"si_detail": line.name})
    ):
        raise ValueError()

    # Handover owns the billed release evidence. Import lazily since it reuses
    # the shared order authorization helpers.
    from clinic_ui.runtime.dispensing_handover import _billed_request

    verified = _billed_request(gateway, invoice, appointment, request.name, actor, for_update=False)
    if verified.modified != request.modified:
        raise ValueError()
    item = _exact_doc(frappe, "Item", verified.medication_item)
    if (
        not gateway._fields_readable(frappe.get_meta("Item"), ("stock_uom",))
        or line.stock_uom != item.stock_uom
    ):
        raise ValueError()
    return invoice
