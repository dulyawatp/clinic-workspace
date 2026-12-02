"""Read-only native stock predecessor for repeat delivery proofs.

The voucher's own rows are never an input. Ordering follows the pinned native
``stock/stock_ledger.py:get_previous_sle_of_current_voucher`` read: latest
``posting_datetime`` first, then latest ``creation``. Ordering that cannot be
proven -- a repeated sort key, a row outside the requested window, or an
unparsable queue -- raises instead of returning a usable baseline.
"""

import json
from collections.abc import Mapping
from datetime import datetime
from decimal import Context, Decimal, InvalidOperation
from types import MappingProxyType

FIELDS = (
    "name", "posting_datetime", "creation", "voucher_type", "voucher_no", "voucher_detail_no",
    "item_code", "warehouse", "is_cancelled", "actual_qty", "incoming_rate",
    "qty_after_transaction", "valuation_rate", "stock_value", "stock_value_difference",
    "stock_queue", "batch_no", "serial_and_batch_bundle", "serial_no", "company", "stock_uom",
)
# Native reads one row; read one more so a repeated sort key cannot hide.
ORDER_BY = "posting_datetime desc, creation desc"
LIMIT = 2
_QUEUE_TEXT_LIMIT = 50 * 128
_MAX_BINS = 100


class StockPredecessorUnavailable(Exception):
    """The predecessor baseline or its native ledger order cannot be proven."""


def _stamp(value):
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and len(value) >= 19:
        try:
            moment = datetime.fromisoformat(value.strip())
        except ValueError:
            raise StockPredecessorUnavailable("predecessor order is not a timestamp") from None
    else:
        raise StockPredecessorUnavailable("predecessor order is not a timestamp")
    if moment.tzinfo is not None:
        raise StockPredecessorUnavailable("predecessor order is not a local timestamp")
    return moment.isoformat(sep=" ", timespec="microseconds")


def _amount(value):
    if value is None or isinstance(value, bool):
        raise StockPredecessorUnavailable("predecessor amount is missing")
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise StockPredecessorUnavailable("predecessor amount is not numeric") from None
    if not amount.is_finite() or len(amount.as_tuple().digits) > 28 or abs(amount.adjusted()) > 28:
        raise StockPredecessorUnavailable("predecessor amount is not a bounded finite decimal")
    return Context(prec=28).normalize(amount) if amount else Decimal(0)


def _reject_constant(_text):
    raise StockPredecessorUnavailable("predecessor queue is not finite")


def _queue(raw):
    """Normalize the native FIFO queue JSON into immutable numeric bins."""
    if raw in (None, ""):
        return ()
    if type(raw) is not str or len(raw) > _QUEUE_TEXT_LIMIT:
        raise StockPredecessorUnavailable("predecessor queue is not bounded JSON text")
    try:
        parsed = json.loads(raw, parse_float=Decimal, parse_int=Decimal,
                            parse_constant=_reject_constant)
    except (ValueError, ArithmeticError, RecursionError):
        raise StockPredecessorUnavailable("predecessor queue is not valid JSON") from None
    if type(parsed) is not list or len(parsed) > _MAX_BINS:
        raise StockPredecessorUnavailable("predecessor queue has an unsupported shape")
    bins = []
    for pair in parsed:
        if type(pair) is not list or len(pair) != 2 or any(type(value) is not Decimal for value in pair):
            raise StockPredecessorUnavailable("predecessor queue has an unsupported shape")
        bins.append(tuple(_amount(value) for value in pair))
    return tuple(bins)


def _read(frappe, filters, *, for_update):
    rows = frappe.db.get_values("Stock Ledger Entry", filters, FIELDS, as_dict=True,
                                order_by=ORDER_BY, limit=LIMIT, for_update=for_update)
    if not isinstance(rows, (list, tuple)) or len(rows) > LIMIT:
        raise StockPredecessorUnavailable("predecessor read is not a bounded row list")
    return list(rows)


def _row_key(row, item, warehouse):
    if not isinstance(row, Mapping) or not all(field in row for field in FIELDS):
        raise StockPredecessorUnavailable("predecessor row is incomplete")
    if row["item_code"] != item or row["warehouse"] != warehouse or row["is_cancelled"] != 0:
        raise StockPredecessorUnavailable("predecessor row is outside the requested pair")
    return _stamp(row["posting_datetime"]), _stamp(row["creation"])


def _canonical(row, key):
    for field in ("name", "voucher_type", "voucher_no", "company", "stock_uom"):
        if not isinstance(row[field], str) or not row[field].strip():
            raise StockPredecessorUnavailable("predecessor identity is missing")
    for field in ("voucher_detail_no", "batch_no", "serial_and_batch_bundle", "serial_no"):
        if row[field] is not None and not isinstance(row[field], str):
            raise StockPredecessorUnavailable("predecessor reference is malformed")
    stamp, creation = key
    return MappingProxyType({
        "name": row["name"], "posting_datetime": stamp, "creation": creation,
        "voucher_type": row["voucher_type"], "voucher_no": row["voucher_no"],
        "voucher_detail_no": row["voucher_detail_no"] or "",
        "item_code": row["item_code"], "warehouse": row["warehouse"],
        "actual_qty": _amount(row["actual_qty"]),
        "incoming_rate": _amount(row["incoming_rate"]),
        "qty_after_transaction": _amount(row["qty_after_transaction"]),
        "valuation_rate": _amount(row["valuation_rate"]),
        "stock_value": _amount(row["stock_value"]),
        "stock_value_difference": _amount(row["stock_value_difference"]),
        "stock_queue": _queue(row["stock_queue"]),
        "batch_no": row["batch_no"] or "",
        "serial_and_batch_bundle": row["serial_and_batch_bundle"] or "",
        "serial_no": row["serial_no"] or "",
        "company": row["company"], "stock_uom": row["stock_uom"],
    })


def _native_order(rows, item, warehouse):
    """Keep rows only when the source honored the native order and it is unique."""
    parsed = [(_row_key(row, item, warehouse), row) for row in rows]
    keys = [key for key, _ in parsed]
    if keys != sorted(keys, reverse=True) or len(set(keys)) != len(keys):
        raise StockPredecessorUnavailable("predecessor order is not native")
    return parsed


def stock_position_is_unique(frappe, item, warehouse, position, name, *, for_update=False):
    """Require exactly the target identity at its native order key."""
    stamp, creation = position
    rows = frappe.db.get_values(
        "Stock Ledger Entry",
        {"item_code": item, "warehouse": warehouse, "is_cancelled": 0,
         "posting_datetime": stamp, "creation": creation},
        ("name",), as_dict=True, limit=2, for_update=for_update,
    )
    return rows == [{"name": name}]


def read_stock_predecessor(frappe, item, warehouse, *, before=None, for_update=False):
    """Return the native predecessor of ``(item, warehouse)``, or None when inactive.

    ``before`` is None for the current draft tail, or the exclusive
    ``(posting_datetime, creation)`` of the first target SLE for the pair.
    Returned values are read-only canonical facts; the caller proves them.
    """
    if (not isinstance(item, str) or not item.strip()
            or not isinstance(warehouse, str) or not warehouse.strip()):
        raise ValueError("item and warehouse must be non-empty names")
    scope = {"item_code": item, "warehouse": warehouse, "is_cancelled": 0}
    if before is None:
        rows = _native_order(_read(frappe, scope, for_update=for_update), item, warehouse)
        return _canonical(rows[0][1], rows[0][0]) if rows else None
    if not isinstance(before, (tuple, list)) or len(before) != 2:
        raise ValueError("before must be a (posting_datetime, creation) pair")
    stamp, creation = _stamp(before[0]), _stamp(before[1])
    tied = _native_order(
        _read(frappe, dict(scope, posting_datetime=stamp, creation=("<", creation)),
              for_update=for_update),
        item, warehouse,
    )
    if tied:
        if any(row_stamp != stamp or row_creation >= creation for (row_stamp, row_creation), _ in tied):
            raise StockPredecessorUnavailable("predecessor read ignored the cursor")
        return _canonical(tied[0][1], tied[0][0])
    earlier = _native_order(
        _read(frappe, dict(scope, posting_datetime=("<", stamp)), for_update=for_update),
        item, warehouse,
    )
    if any(row_stamp >= stamp for (row_stamp, _creation), _ in earlier):
        raise StockPredecessorUnavailable("predecessor read ignored the cursor")
    return _canonical(earlier[0][1], earlier[0][0]) if earlier else None
