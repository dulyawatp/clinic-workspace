"""Internal evidence of a posted lot delivery against an authorized Pick List."""

from clinic_ui.runtime.dispensing_bundles import (
    _BUNDLE, _ENTRY, _ENTRY_FIELDS, _ENTRY_MIRRORS, _outward_fields, _outward_total,
    _readable, _single_batch, _values, verify_outward_bundle,
)
from clinic_ui.runtime.dispensing_preparation import _read_doc, _require_fields
from clinic_ui.runtime.production_linked import _identity
from clinic_ui.runtime.visit_settlement import _matches, _money


_NOTE = "Delivery Note"
_PICK = "Pick List"
_LEDGER = "Stock Ledger Entry"
_STOCK = ("item_code", "warehouse", "stock_uom", "uom")


def _require(condition):
    if not condition:
        raise ValueError("Delivery unavailable")


def _submitted_child(parent, row, doctype, table):
    name = getattr(row, "name", None)
    children = getattr(parent, table, None)
    _require(
        _matches(parent, {"doctype": doctype})
        and _identity(getattr(parent, "name", None))
        and _identity(name)
        and all(_money(getattr(doc, "docstatus", None)) == 1 for doc in (parent, row))
        and _matches(row, {
            "doctype": f"{doctype} Item", "parent": parent.name, "parenttype": doctype, "parentfield": table,
        })
        and isinstance(children, (list, tuple))
        and [child for child in children if getattr(child, "name", None) == name] == [row]
    )


def verify_draft_delivery_bundle(gateway, note, row, location, quantity) -> None:
    """Verify native DN allocation after insert and before submit binds its voucher."""
    frappe = gateway.frappe
    actor = frappe.session.user
    name = getattr(row, "serial_and_batch_bundle", None)
    _require(_identity(name) and name != location.serial_and_batch_bundle)

    # DeliveryNote.validate duplicates after SellingController binds existing bundles.
    # duplicate_package retains Pick List type but clears both no-copy voucher IDs.
    expected = _outward_fields(name, _PICK, None, None, note.company, row.item_code, row.warehouse, 0)
    unbound = ("voucher_no", "voucher_detail_no")
    _require_fields(gateway, _BUNDLE, (*[key for key in expected if key not in ("name", "docstatus")],
                                      "total_qty", "entries"))
    _require_fields(gateway, _ENTRY, (*[key for key in _ENTRY_FIELDS if key != "docstatus"], *_ENTRY_MIRRORS),
                    parenttype=_BUNDLE)
    try:
        bundle = _read_doc(frappe, _BUNDLE, name, actor)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        raise ValueError("Delivery unavailable") from None
    _require(
        bundle is not None and getattr(bundle, "owner", None) == actor
        and all(getattr(bundle, key, None) in (None, "") for key in unbound)
    )
    allowed = {key: value for key, value in expected.items() if key not in unbound}
    total = _outward_total(_values(bundle, (*allowed, "total_qty")), allowed, (-quantity,))
    mirrors = {key: value for key, value in allowed.items() if key in _ENTRY_MIRRORS}
    entries = getattr(bundle, "entries", None)
    _require(isinstance(entries, (list, tuple)))
    seen, values = set(), []
    for entry in entries:
        entry_name = getattr(entry, "name", None)
        _require(
            _identity(entry_name) and entry_name not in seen
            and _matches(entry, {"doctype": _ENTRY, "parent": name, "parenttype": _BUNDLE,
                                 "parentfield": "entries", **mirrors})
            and all(getattr(entry, key, None) in (None, "") for key in unbound)
        )
        _readable(frappe, _ENTRY, entry, actor, parent_doctype=_BUNDLE)
        seen.add(entry_name)
        values.append(_values(entry, _ENTRY_FIELDS))
    _require(_single_batch(values, 0, row.warehouse, total) == location.batch_no)

    db = frappe.db
    active = {"docstatus": ["in", [0, 1]], "serial_and_batch_bundle": name}
    for doctype, links in (("Delivery Note Item", [{"name": row.name}]), ("Pick List Item", [])):
        _require(db.get_values(doctype, active, ["name"], as_dict=True, cache=False, order_by=None, limit=2) == links)
    _require(not db.get_values(
        _LEDGER, {"serial_and_batch_bundle": name, "is_cancelled": 0}, ["name"],
        as_dict=True, cache=False, order_by=None, limit=1,
    ))


def verify_delivery_lot(gateway, note, row, pick, location, batch_no, quantity) -> None:
    """Prove one whole stock decrement; caller owns authority and Pick allocation verification."""
    _submitted_child(note, row, _NOTE, "items")
    _submitted_child(pick, location, _PICK, "locations")
    amount = _money(quantity)
    company = getattr(note, "company", None)
    bundle = getattr(row, "serial_and_batch_bundle", None)
    pick_bundle = getattr(location, "serial_and_batch_bundle", None)
    stock = {field: getattr(row, field, None) for field in _STOCK}
    _require(
        _identity(batch_no) and amount is not None and amount > 0
        and _identity(company) and company == getattr(pick, "company", None)
        and _matches(row, {"against_pick_list": pick.name, "pick_list_item": location.name})
        and all(_identity(value) for value in stock.values()) and _matches(location, stock)
        and _identity(bundle) and _identity(pick_bundle) and bundle != pick_bundle
        and all(
            getattr(child, "serial_no", None) in (None, "")
            and getattr(child, "batch_no", None) in (None, "", batch_no)
            and _money(getattr(child, "stock_qty", None)) == amount
            for child in (row, location)
        )
        and _money(getattr(location, "picked_qty", None)) == amount
    )
    verify_outward_bundle(gateway, note, row, batch_no, quantity)

    # Internal ORM read only. Check child and bundle separately so an extra posting
    # cannot be hidden by filtering on the expected voucher or allocation.
    expected = {
        "voucher_type": _NOTE, "voucher_no": note.name, "voucher_detail_no": row.name,
        "company": company, "item_code": stock["item_code"], "warehouse": stock["warehouse"],
        "stock_uom": stock["stock_uom"], "serial_and_batch_bundle": bundle,
    }
    fields = [*expected, "name", "docstatus", "actual_qty", "serial_no", "batch_no"]
    db = gateway.frappe.db
    child_entries = db.get_values(
        _LEDGER, {"voucher_type": _NOTE, "voucher_detail_no": row.name, "is_cancelled": 0},
        fields, as_dict=True, cache=False, order_by=None, limit=2,
    )
    _require(len(child_entries) == 1)
    entry = child_entries[0]
    # Native batch availability also counts direct ledger batches, even with a bundle.
    _require(
        _identity(entry.get("name")) and _money(entry.get("docstatus")) == 1
        and all(entry.get(field) == value for field, value in expected.items())
        and _money(entry.get("actual_qty")) == -amount
        and entry.get("serial_no") in (None, "") and entry.get("batch_no") in (None, "")
    )
    bundle_entries = db.get_values(
        _LEDGER, {"serial_and_batch_bundle": bundle, "is_cancelled": 0},
        fields, as_dict=True, cache=False, order_by=None, limit=2,
    )
    _require(bundle_entries == child_entries)
    _require(not db.get_values(
        _LEDGER, {"serial_and_batch_bundle": pick_bundle, "is_cancelled": 0},
        ["name"], as_dict=True, cache=False, order_by=None, limit=1,
    ))
