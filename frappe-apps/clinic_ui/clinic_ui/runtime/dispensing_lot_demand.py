"""Shared capacity evidence for a whole group of batch-tracked selections."""

from collections.abc import Mapping, Sequence
from decimal import Decimal

from clinic_ui.runtime import dispensing_lots, dispensing_stock
from clinic_ui.runtime.production_linked import _identity
from clinic_ui.runtime.visit_settlement import _money


def _nonnegative(value):
    quantity = _money(value)
    if quantity is None or quantity < 0:
        raise ValueError()
    return quantity


def check_lot_demand(gateway, selections) -> None:
    """Require enough Bin and lot stock; callers must verify any excluded child."""
    if not isinstance(selections, Sequence) or not selections:
        raise ValueError()
    bins = {}
    requests, children = set(), set()
    existing = None
    for selection in selections:
        if not isinstance(selection, (tuple, list)) or len(selection) != 3:
            raise ValueError()
        order, stock, child = selection
        if not isinstance(order, Mapping):
            raise ValueError()
        request, company, item, warehouse, uom, batch = (
            order.get(key) for key in ("request", "company", "item_code", "warehouse", "stock_uom", "batch_no")
        )
        if (
            not all(map(_identity, (request, company, item, warehouse, uom, batch))) or request in requests
            or (child is not None and (not _identity(child) or child in children))
            or (existing is not None and existing != (child is not None))
        ):
            raise ValueError()
        requests.add(request)
        existing = child is not None
        actual, qty = _nonnegative(stock), _nonnegative(order.get("quantity"))
        if not qty:
            raise ValueError()

        first, first_actual, lots, excluded = bins.setdefault((item, warehouse), (order, actual, {}, set()))
        if (first["company"], first["stock_uom"], first_actual) != (company, uom, actual):
            raise ValueError()
        lots[batch] = lots.get(batch, Decimal(0)) + qty
        if existing:
            excluded.add(child)
            children.add(child)

    for order, actual, selected_lots, excluded in bins.values():
        try:
            other_bin, other_lots = dispensing_stock.outstanding_quantities(
                gateway.frappe.db, order, excluded, tracked=True,
            )
            if actual < sum(selected_lots.values()) + _nonnegative(other_bin) or not isinstance(other_lots, dict):
                raise ValueError()
            competing = {}
            for batch, qty in other_lots.items():
                if not _identity(batch):
                    raise ValueError()
                competing[batch] = _nonnegative(qty)
            for batch, qty in selected_lots.items():
                available = dispensing_lots.batch_available(gateway, {**order, "batch_no": batch}, batch)
                if _nonnegative(available) < qty + competing.get(batch, Decimal(0)):
                    raise ValueError()
        except Exception:
            raise ValueError() from None
