"""Read-only native availability for one selected dispensing lot."""

from datetime import date
from decimal import Decimal

from clinic_ui.runtime.production_linked import _identity


def batch_available(gateway, order, batch_no) -> Decimal:
    """Return native availability in stock UOM; raise when evidence is unavailable."""
    # Preparation can call this adapter without a module-level import cycle.
    from clinic_ui.runtime.dispensing_preparation import (
        _WAREHOUSE_FIELDS,
        _eligible_warehouse,
        _flag,
        _read_doc,
        _require_fields,
    )

    frappe = gateway.frappe
    actor = frappe.session.user
    warehouse, company = order["warehouse"], order["company"]
    item_code, stock_uom = order["item_code"], order["stock_uom"]
    if not all(map(_identity, (actor, warehouse, company, item_code, stock_uom, batch_no))):
        raise ValueError()

    _require_fields(gateway, "Warehouse", _WAREHOUSE_FIELDS)
    if not _eligible_warehouse(frappe, warehouse, company, actor):
        raise ValueError()

    _require_fields(gateway, "Item", ("stock_uom", "is_stock_item", "has_batch_no", "has_serial_no", "disabled"))
    item = _read_doc(frappe, "Item", item_code, actor)
    if (
        item is None or item.stock_uom != stock_uom or not _flag(item.is_stock_item, 1)
        or not _flag(item.has_batch_no, 1) or not _flag(item.has_serial_no, 0)
        or not _flag(item.disabled, 0)
    ):
        raise ValueError()

    _require_fields(gateway, "Batch", ("item", "disabled", "expiry_date"))
    batch = _read_doc(frappe, "Batch", batch_no, actor)
    if batch is None or batch.item != item_code or not _flag(batch.disabled, 0):
        raise ValueError()
    if batch.expiry_date not in (None, ""):
        from frappe.utils import today

        if date.fromisoformat(str(batch.expiry_date)) < date.fromisoformat(today()):
            raise ValueError()

    from erpnext.stock.doctype.batch.batch import get_batch_qty

    qty = get_batch_qty(batch_no=batch_no, warehouse=warehouse, item_code=item_code)
    if type(qty) not in (int, float, Decimal):
        raise ValueError()
    available = Decimal(str(qty))
    if not available.is_finite():
        raise ValueError()
    return available
