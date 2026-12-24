"""Read-only native availability for dispensing lots."""

from datetime import date, datetime
from decimal import Decimal
from math import isfinite
from typing import NamedTuple

from clinic_ui.runtime.production_linked import _identity
from clinic_ui.runtime.visit_settlement import _money


_BATCH_FIELDS = ("item", "disabled", "expiry_date")


class BatchEvidence(NamedTuple):
    batch_no: str
    version: str
    expiry_date: str | None
    available: Decimal


def _authorize_scope(gateway, order):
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
    if not all(map(_identity, (actor, warehouse, company, item_code, stock_uom))):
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

    _require_fields(gateway, "Batch", _BATCH_FIELDS)


def _authorized_batch(gateway, order, batch_no):
    from clinic_ui.runtime.dispensing_preparation import _flag, _read_doc

    if not _identity(batch_no):
        raise ValueError()
    _authorize_scope(gateway, order)
    frappe = gateway.frappe
    batch = _read_doc(frappe, "Batch", batch_no, frappe.session.user)
    if batch is None or batch.item != order["item_code"] or not _flag(batch.disabled, 0):
        raise ValueError()
    expiry = None if batch.expiry_date in (None, "") else date.fromisoformat(str(batch.expiry_date))
    if expiry is not None:
        from frappe.utils import today

        if expiry < date.fromisoformat(today()):
            raise ValueError()
    return batch, expiry


def _batch_quantity(order, batch_no):
    from erpnext.stock.doctype.batch.batch import get_batch_qty

    qty = get_batch_qty(batch_no=batch_no, warehouse=order["warehouse"], item_code=order["item_code"])
    if type(qty) not in (int, float, Decimal):
        raise ValueError()
    available = Decimal(str(qty))
    if not available.is_finite():
        raise ValueError()
    return available


def batch_available(gateway, order, batch_no) -> Decimal:
    """Return native availability in stock UOM; raise when evidence is unavailable."""
    _authorized_batch(gateway, order, batch_no)
    return _batch_quantity(order, batch_no)


def batch_evidence(gateway, order, batch_no) -> BatchEvidence:
    """Bind current availability to the selected Batch and its native revision."""
    batch, expiry = _authorized_batch(gateway, order, batch_no)
    version = getattr(batch, "modified", None)
    if isinstance(version, datetime):
        version = str(version)
    if not _identity(version):
        raise ValueError()
    return BatchEvidence(
        batch.name, version, expiry.isoformat() if expiry is not None else None, _batch_quantity(order, batch_no),
    )


def _finite_qty(raw):
    qty = _money(raw)
    if qty is None or not isfinite(number := float(qty)) or (qty and not number):
        raise ValueError()
    return qty


def _native_available(item_code, warehouse):
    from erpnext.stock.doctype.batch.batch import get_batch_qty

    # With default flags and no batch_no, ERPNext returns every positive lot
    # after reservations. A complete result proves omitted lots are nonpositive.
    rows = get_batch_qty(item_code=item_code, warehouse=warehouse)
    if not isinstance(rows, list):
        raise ValueError()
    available = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError()
        name = row.get("batch_no")
        qty = _finite_qty(row.get("qty"))
        if not _identity(name) or name in available or row.get("warehouse") != warehouse or qty <= 0:
            raise ValueError()
        available[name] = qty
    return available


def available_lots(gateway, order, actual_qty):
    """List accessible, eligible lots with Bin and lot limits applied independently."""
    from frappe.utils import today

    from clinic_ui.runtime.dispensing_preparation import _flag, _list_names, _read_doc
    from clinic_ui.runtime.dispensing_stock import outstanding_quantities

    _authorize_scope(gateway, order)
    actual = _finite_qty(actual_qty)
    frappe = gateway.frappe
    item_code, warehouse = order["item_code"], order["warehouse"]
    try:
        names = _list_names(frappe, "Batch", {"item": item_code}, 0)
    except (KeyError, TypeError):
        raise ValueError() from None
    native = _native_available(item_code, warehouse)
    bin_outstanding, lot_demand = outstanding_quantities(frappe.db, order, set(), tracked=True)
    bin_outstanding = _finite_qty(bin_outstanding)
    if bin_outstanding < 0 or not isinstance(lot_demand, dict):
        raise ValueError()
    bin_remaining = actual - bin_outstanding
    cutoff = date.fromisoformat(today())

    rows = []
    for name in names:
        if name not in native and name not in lot_demand:
            continue
        batch = _read_doc(frappe, "Batch", name, frappe.session.user)
        if batch is None:
            continue
        if batch.item != item_code or not (_flag(batch.disabled, 0) or _flag(batch.disabled, 1)):
            raise ValueError()
        if batch.disabled:
            continue
        expiry = None if batch.expiry_date in (None, "") else date.fromisoformat(str(batch.expiry_date))
        if expiry is not None and expiry < cutoff:
            continue
        available = native.get(name, Decimal(0))
        outstanding = _finite_qty(lot_demand.get(name, 0))
        if outstanding < 0:
            raise ValueError()
        pickable = max(0, min(bin_remaining, available - outstanding))
        rows.append({
            "batch_no": name, "expiry_date": expiry.isoformat() if expiry is not None else None,
            "available_qty": float(available), "outstanding_qty": float(outstanding),
            "pickable_qty": float(pickable),
        })
    return rows
