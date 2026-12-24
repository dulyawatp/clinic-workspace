"""Internal stock reservations from native Pick List Items."""

from decimal import Decimal

from clinic_ui.runtime.dispensing_bundles import _BUNDLE, _ENTRY, _ENTRY_FIELDS, _outward_fields, _outward_total, _single_batch
from clinic_ui.runtime.dispensing_preparation import _LOCATION, _PICK
from clinic_ui.runtime.doctor_billing_handoff_source import _identifier
from clinic_ui.runtime.production_linked import _identity
from clinic_ui.runtime.visit_settlement import _money


_PAGE_SIZE = 20
_STOCK_FIELDS = [
    "name", "parent", "parenttype", "parentfield", "item_code", "warehouse",
    "docstatus", "stock_qty", "stock_uom", "picked_qty", "delivered_qty",
]
_LOT_FIELDS = [
    "batch_no", "serial_no", "serial_and_batch_bundle", "stock_reserved_qty", "sales_order", "sales_order_item",
]


def outstanding_quantity(db, order, excluded):
    """Count competing stock, including unreadable rows, without locking discovery."""
    return _outstanding(db, order, excluded, tracked=False)[0]


def outstanding_quantities(db, order, excluded, *, tracked=False) -> tuple[Decimal, dict[str, Decimal]]:
    """Return competing Bin and per-lot demand without exposing Pick List identities."""
    outstanding, lots = _outstanding(db, order, excluded, tracked=tracked)
    return Decimal(outstanding), lots


def _outstanding(db, order, excluded, *, tracked):
    filters = {
        "item_code": order["item_code"], "warehouse": order["warehouse"],
        "docstatus": ["in", [0, 1]],
    }
    expected = (_PICK, "locations", order["item_code"], order["warehouse"], order["stock_uom"])
    fields = _STOCK_FIELDS + _LOT_FIELDS if tracked else _STOCK_FIELDS
    outstanding = 0
    lots = {}
    while True:
        page = db.get_values(
            _LOCATION, filters, fields,
            as_dict=True, cache=False, order_by="name asc", limit=_PAGE_SIZE,
        )
        if not isinstance(page, (tuple, list)) or len(page) > _PAGE_SIZE:
            raise ValueError()
        others = [row for row in page if row["name"] not in excluded]
        if any(not _identifier(row["parent"]) for row in others):
            raise ValueError()
        names = sorted({row["parent"] for row in others})
        parents = {
            parent["name"]: parent for parent in db.get_values(
                _PICK, {"name": ["in", names]}, ["name", "docstatus", "company"],
                as_dict=True, cache=False, order_by=None, limit=len(names),
            )
        } if names else {}
        for row in others:
            qty, picked, delivered = (_money(row[field]) for field in ("stock_qty", "picked_qty", "delivered_qty"))
            parent = parents.get(row["parent"])
            if (
                not _identity(row["name"]) or not parent
                or (row["parenttype"], row["parentfield"], row["item_code"], row["warehouse"], row["stock_uom"])
                != expected
                or parent["company"] != order["company"] or parent["docstatus"] != row["docstatus"]
                or None in (qty, picked, delivered) or qty <= 0 or not 0 <= delivered <= picked <= qty
                or (row["docstatus"] == 0 and delivered != 0)
            ):
                raise ValueError()
            outstanding += qty - delivered
            if tracked:
                demand = qty if row["docstatus"] == 0 else picked - delivered
                if demand:
                    batch = _outstanding_batch(db, order, row, qty, picked)
                    lots[batch] = lots.get(batch, 0) + demand
        if len(page) < _PAGE_SIZE:
            return outstanding, lots
        filters = {**filters, "name": [">", page[-1]["name"]]}


def _outstanding_batch(db, order, row, qty, picked):
    if row["serial_no"]:
        raise ValueError()
    _check_reservation_overlap(db, row)
    batch = row["batch_no"]
    if row["serial_and_batch_bundle"]:
        bundled = _bundle_batch(db, order, row, qty, picked)
        if batch and batch != bundled:
            raise ValueError()
        batch = bundled
    if not _identity(batch):
        raise ValueError()
    native = db.get_value("Batch", batch, ["name", "item"], as_dict=True, cache=False)
    if not native or native["name"] != batch or native["item"] != row["item_code"]:
        raise ValueError()
    return batch


def _bundle_batch(db, order, row, qty, picked):
    name = row["serial_and_batch_bundle"]
    if not _identity(name):
        raise ValueError()
    fields = _outward_fields(
        name, _PICK, row["parent"], row["name"], order["company"], row["item_code"], row["warehouse"], row["docstatus"],
    )
    bundle = db.get_value(_BUNDLE, name, [*fields, "total_qty"], as_dict=True, cache=False)
    # Native manual Submit bundles stock_qty, even if picked_qty differs.
    allowed = (-qty,) if row["docstatus"] == 0 else (-qty, -picked)
    total = _outward_total(bundle, fields, allowed)
    entries = db.get_values(
        _ENTRY, {"parent": name, "parenttype": _BUNDLE, "parentfield": "entries"}, list(_ENTRY_FIELDS),
        as_dict=True, cache=False, order_by=None,
    )
    # A split bundle does not prove which lot retains the undelivered quantity.
    return _single_batch(entries, row["docstatus"], row["warehouse"], total)


def _check_reservation_overlap(db, row):
    counter = _money(row["stock_reserved_qty"])
    if counter is None or counter < 0:
        raise ValueError()
    # ERPNext's counter sums gross submitted qty on the exact Pick List source link.
    linked_total = _settled_reserved_qty(db, row, {
        "from_voucher_type": _PICK, "from_voucher_no": row["parent"], "from_voucher_detail_no": row["name"],
    })
    if counter and linked_total != counter:
        raise ValueError()

    # A Sales Order reservation may also overlap lot availability but is not
    # additional evidence for the Pick List counter.
    sales_order, sales_order_item = row["sales_order"], row["sales_order_item"]
    if sales_order or sales_order_item:
        if not _identity(sales_order) or not _identity(sales_order_item):
            raise ValueError()
        _settled_reserved_qty(db, row, {
            "voucher_type": "Sales Order", "voucher_no": sales_order, "voucher_detail_no": sales_order_item,
            "reservation_based_on": "Serial and Batch", "item_code": row["item_code"], "warehouse": row["warehouse"],
        })


def _settled_reserved_qty(db, row, link):
    reservations = db.get_values(
        "Stock Reservation Entry", {**link, "docstatus": 1},
        ["item_code", "warehouse", "reservation_based_on", "reserved_qty", "delivered_qty"],
        as_dict=True, cache=False, order_by=None,
    )
    total = 0
    for reservation in reservations:
        reserved, delivered = (_money(reservation[key]) for key in ("reserved_qty", "delivered_qty"))
        if (
            reservation["item_code"] != row["item_code"] or reservation["warehouse"] != row["warehouse"]
            or reservation["reservation_based_on"] not in ("Qty", "Serial and Batch")
            or reserved is None or reserved < 0 or delivered != reserved
        ):
            raise ValueError()
        total += reserved
    return total
