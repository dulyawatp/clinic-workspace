"""Internal stock reservations from native Pick List Items."""

from clinic_ui.runtime.dispensing_preparation import _LOCATION, _PICK
from clinic_ui.runtime.doctor_billing_handoff_source import _identifier
from clinic_ui.runtime.production_linked import _identity
from clinic_ui.runtime.visit_settlement import _money


_PAGE_SIZE = 20
_STOCK_FIELDS = [
    "name", "parent", "parenttype", "parentfield", "item_code", "warehouse",
    "docstatus", "stock_qty", "stock_uom", "picked_qty", "delivered_qty",
]


def outstanding_quantity(db, order, excluded):
    """Count competing stock, including unreadable rows, without locking discovery."""
    filters = {
        "item_code": order["item_code"], "warehouse": order["warehouse"],
        "docstatus": ["in", [0, 1]],
    }
    expected = (_PICK, "locations", order["item_code"], order["warehouse"], order["stock_uom"])
    outstanding = 0
    while True:
        page = db.get_values(
            _LOCATION, filters, _STOCK_FIELDS,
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
        if len(page) < _PAGE_SIZE:
            return outstanding
        filters = {**filters, "name": [">", page[-1]["name"]]}
