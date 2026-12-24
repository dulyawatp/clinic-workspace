"""Read-only native outward lot evidence."""

from clinic_ui.runtime.dispensing_preparation import _read_doc, _require_fields
from clinic_ui.runtime.production_linked import _identity
from clinic_ui.runtime.visit_settlement import _money


_BUNDLE = "Serial and Batch Bundle"
_ENTRY = "Serial and Batch Entry"
_CHILDREN = {"Pick List": ("Pick List Item", "locations"), "Delivery Note": ("Delivery Note Item", "items")}
_ROW_FIELDS = ("item_code", "warehouse", "stock_qty", "batch_no", "serial_no", "serial_and_batch_bundle")
_PARENT_LINK = ("parent", "parenttype", "parentfield")
_ENTRY_FIELDS = ("batch_no", "serial_no", "qty", "docstatus", "warehouse", "is_cancelled")
_ENTRY_MIRRORS = ("voucher_type", "voucher_no", "voucher_detail_no", "type_of_transaction", "item_code")
_MISSING = object()


def _outward_fields(name, voucher_type, voucher_no, detail, company, item, warehouse, docstatus):
    return {
        "name": name, "voucher_type": voucher_type, "voucher_no": voucher_no, "voucher_detail_no": detail,
        "company": company, "item_code": item, "warehouse": warehouse, "type_of_transaction": "Outward",
        "docstatus": docstatus, "is_cancelled": 0, "has_batch_no": 1, "has_serial_no": 0,
    }


def _native_int(value, expected):
    return isinstance(value, int) and not isinstance(value, bool) and value == expected


def _outward_total(bundle, expected, allowed):
    if not bundle or any(
        not _native_int(bundle.get(field), value) if isinstance(value, int) else bundle.get(field) != value
        for field, value in expected.items()
    ):
        raise ValueError()
    total = _money(bundle.get("total_qty"))
    if total not in allowed:
        raise ValueError()
    return total


def _single_batch(entries, docstatus, warehouse, total):
    batches = set()
    entry_total = 0
    for entry in entries:
        amount = _money(entry["qty"])
        if (
            not _identity(entry["batch_no"]) or entry["serial_no"] not in (None, "") or amount is None or amount >= 0
            or not _native_int(entry["docstatus"], docstatus) or not _native_int(entry["is_cancelled"], 0)
            or entry["warehouse"] != warehouse
        ):
            raise ValueError()
        batches.add(entry["batch_no"])
        entry_total += amount
    if len(batches) != 1 or entry_total != total:
        raise ValueError()
    return batches.pop()


def _values(doc, fields):
    return {field: getattr(doc, field, _MISSING) for field in fields}


def _readable(frappe, doctype, doc, actor, *, parent_doctype=None):
    options = {"parent_doctype": parent_doctype} if parent_doctype else {}
    if not frappe.permissions.has_permission(doctype, ptype="read", doc=doc, user=actor, print_logs=False, **options):
        raise ValueError()


def _verify_unique_link(db, child_type, child, expected):
    voucher = {key: expected[key] for key in ("voucher_type", "voucher_no", "voucher_detail_no")}
    active = {"docstatus": ["in", [0, 1]]}
    bundles = db.get_values(
        _BUNDLE, {**voucher, **active, "is_cancelled": 0}, ["name"],
        as_dict=True, cache=False, order_by=None, limit=2,
    )
    if bundles != [{"name": expected["name"]}]:
        raise ValueError()

    # Internal checks include otherwise unreadable references without exposing them.
    for doctype, _ in _CHILDREN.values():
        rows = db.get_values(
            doctype, {**active, "serial_and_batch_bundle": expected["name"]}, ["name", *_PARENT_LINK, "docstatus"],
            as_dict=True, cache=False, order_by=None, limit=2,
        )
        if rows != ([_values(child, ("name", *_PARENT_LINK, "docstatus"))] if doctype == child_type else []):
            raise ValueError()


def verify_outward_bundle(gateway, doc, row, batch_no, quantity) -> None:
    """Verify exact native bundle for one submitted Pick List or Delivery Note child."""
    frappe = gateway.frappe
    actor = frappe.session.user
    voucher_type = getattr(doc, "doctype", None)
    voucher_no = getattr(doc, "name", None)
    detail = getattr(row, "name", None)
    amount = _money(quantity)
    if (
        not isinstance(voucher_type, str) or voucher_type not in _CHILDREN
        or not _native_int(getattr(doc, "docstatus", None), 1)
        or not all(map(_identity, (actor, voucher_no, detail, batch_no))) or amount is None or amount <= 0
    ):
        raise ValueError()
    child_type, child_field = _CHILDREN[voucher_type]
    _require_fields(gateway, voucher_type, ("company", child_field))
    _require_fields(gateway, child_type, _ROW_FIELDS, parenttype=voucher_type)
    _readable(frappe, voucher_type, doc, actor)

    children = getattr(doc, child_field, None)
    if not isinstance(children, (tuple, list)):
        raise ValueError()
    matches = [child for child in children if getattr(child, "name", None) == detail]
    child_fields = ("doctype", "docstatus", *_PARENT_LINK, *_ROW_FIELDS)
    if len(matches) != 1 or _values(matches[0], child_fields) != _values(row, child_fields):
        raise ValueError()
    child = matches[0]
    fields = _values(child, child_fields)
    company = getattr(doc, "company", None)
    item, warehouse, name = (fields[field] for field in ("item_code", "warehouse", "serial_and_batch_bundle"))
    if (
        fields["doctype"] != child_type or not _native_int(fields["docstatus"], 1)
        or tuple(fields[key] for key in _PARENT_LINK) != (voucher_no, voucher_type, child_field)
        or not all(map(_identity, (company, item, warehouse, name)))
        or _money(fields["stock_qty"]) != amount or fields["serial_no"] not in (None, "")
        or fields["batch_no"] not in (None, "", batch_no)
    ):
        raise ValueError()
    _readable(frappe, child_type, child, actor, parent_doctype=voucher_type)

    expected = _outward_fields(name, voucher_type, voucher_no, detail, company, item, warehouse, 1)
    bundle_fields = tuple(key for key in expected if key not in ("name", "docstatus"))
    entry_fields = tuple(key for key in _ENTRY_FIELDS if key != "docstatus")
    _require_fields(gateway, _BUNDLE, (*bundle_fields, "total_qty", "entries"))
    _require_fields(gateway, _ENTRY, (*entry_fields, *_ENTRY_MIRRORS), parenttype=_BUNDLE)
    try:
        bundle = _read_doc(frappe, _BUNDLE, name, actor)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        raise ValueError() from None
    if bundle is None:
        raise ValueError()
    total = _outward_total(_values(bundle, (*expected, "total_qty")), expected, (-amount,))
    entries = getattr(bundle, "entries", None)
    if not isinstance(entries, (list, tuple)):
        raise ValueError()
    values = []
    seen = set()
    for entry in entries:
        entry_name = getattr(entry, "name", None)
        if (
            not _identity(entry_name) or entry_name in seen or getattr(entry, "doctype", None) != _ENTRY
            or tuple(getattr(entry, key, None) for key in _PARENT_LINK) != (name, _BUNDLE, "entries")
            or _values(entry, _ENTRY_MIRRORS) != {key: expected[key] for key in _ENTRY_MIRRORS}
        ):
            raise ValueError()
        _readable(frappe, _ENTRY, entry, actor, parent_doctype=_BUNDLE)
        seen.add(entry_name)
        values.append(_values(entry, _ENTRY_FIELDS))
    if _single_batch(values, 1, warehouse, total) != batch_no:
        raise ValueError()
    _verify_unique_link(frappe.db, child_type, child, expected)
