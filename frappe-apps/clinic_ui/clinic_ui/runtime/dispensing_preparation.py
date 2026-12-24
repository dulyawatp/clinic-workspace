"""Read-only native preparation evidence for one authorized prescription."""

from datetime import date
from math import isfinite

from clinic_ui.runtime import dispensing_lots, dispensing_orders
from clinic_ui.runtime.cashier_estimate_sources import _exists
from clinic_ui.runtime.medication_billing_evidence import _fields_readable
from clinic_ui.runtime.production_linked import _identity


_DETAIL_FIELDS = ("request", "version", "company", "item_code", "quantity", "stock_uom")
_PICK, _LOCATION = "Pick List", "Pick List Item"
_LINK = "custom_medication_request"
_OTHER_REFERENCES = (
    "batch_no", "serial_no", "serial_and_batch_bundle",
    "sales_order", "sales_order_item", "material_request", "material_request_item", "product_bundle_item",
)
_BATCH_REFERENCES = ("batch_no", "serial_and_batch_bundle")
_LOCATION_FIELDS = (
    _LINK, "item_code", "qty", "stock_qty", "picked_qty", "conversion_factor",
    "uom", "stock_uom", "warehouse", "delivered_qty", *_OTHER_REFERENCES,
)
_WAREHOUSE_FIELDS = ("company", "is_group", "disabled")
_MAX_BALANCES = 20
_PICK_PAGE_SIZE = 20


def _positive(value):
    return type(value) in (int, float) and value > 0 and isfinite(value)


def _numeric_zero(value):
    return type(value) in (int, float) and value == 0


def _flag(value, expected):
    return type(value) is int and value == expected


def _pick_status(value):
    # Frappe DocStatus is an int subclass.
    return isinstance(value, int) and not isinstance(value, bool) and value in (0, 1)


def _require_fields(gateway, doctype, fields, *, parenttype=None, meta=None):
    if meta is None:
        meta = gateway.frappe.get_meta(doctype)
    if not _fields_readable(gateway, meta, fields, parenttype):
        raise ValueError()


def _read_doc(frappe, doctype, name, actor):
    if not _identity(name):
        raise ValueError()
    doc = frappe.get_doc(doctype, name)
    if doc.doctype != doctype or doc.name != name:
        raise ValueError()
    if frappe.permissions.has_permission(doctype, ptype="read", doc=doc, user=actor, print_logs=False):
        return doc
    return None


def _list_names(frappe, doctype, filters, limit):
    rows = frappe.get_list(
        doctype, filters=filters, fields=["name"], order_by="name asc", limit_page_length=limit,
    )
    if not isinstance(rows, list):
        raise ValueError()
    names = [row["name"] for row in rows]
    if not all(map(_identity, names)) or len(set(names)) != len(names):
        raise ValueError()
    return names


def _eligible_warehouse(frappe, name, company, actor):
    warehouse = _read_doc(frappe, "Warehouse", name, actor)
    return (
        warehouse is not None and warehouse.company == company
        and _flag(warehouse.is_group, 0) and _flag(warehouse.disabled, 0)
    )


def _require_pick_fields(gateway, *, parent_meta=None, location_meta=None):
    _require_fields(
        gateway, _PICK, ("company", "purpose", "pick_manually", "status", "per_delivered", "delivery_status"),
        meta=parent_meta,
    )
    _require_fields(gateway, _LOCATION, _LOCATION_FIELDS, parenttype=_PICK, meta=location_meta)


def _active_pick_hit(db, request):
    # Internal conflict evidence includes hidden and malformed rows. Never use
    # it in place of authorizing the exact active parent and child fields.
    filters = {_LINK: request}
    fields = ["name", "parent", "parenttype", "parentfield", _LINK, "docstatus"]
    active = cursor = None
    while True:
        page = db.get_values(
            _LOCATION, filters, fields, as_dict=True, cache=False, order_by="name asc", limit=_PICK_PAGE_SIZE,
        )
        if not isinstance(page, (list, tuple)) or len(page) > _PICK_PAGE_SIZE:
            raise ValueError()
        seen = {cursor}
        for hit in page:
            name, parent, status = hit["name"], hit["parent"], hit["docstatus"]
            if (
                not _identity(name) or not _identity(parent) or name in seen
                or (hit["parenttype"], hit["parentfield"], hit[_LINK]) != (_PICK, "locations", request)
            ):
                raise ValueError()
            seen.add(name)
            if isinstance(status, int) and status == 2:
                cancelled, = db.get_values(
                    _PICK, {"name": parent}, ["name", "docstatus", "status"],
                    as_dict=True, cache=False, order_by=None, limit=2,
                )
                if (
                    cancelled["name"] != parent or not isinstance(cancelled["docstatus"], int)
                    or cancelled["docstatus"] != 2 or cancelled["status"] != "Cancelled"
                ):
                    raise ValueError()
            elif active is not None or not _pick_status(status):
                raise ValueError()
            else:
                active = hit
        if len(page) < _PICK_PAGE_SIZE:
            return active
        cursor = page[-1]["name"]
        filters["name"] = [">", cursor]


def _existing_pick(gateway, order, actor, *, required=True, allow_tracked=False):
    frappe = gateway.frappe
    hit = _active_pick_hit(frappe.db, order["request"])
    if hit is None:
        if required:
            raise ValueError()
        return None
    _require_pick_fields(gateway)
    names = _list_names(
        frappe, _PICK, {"name": hit["parent"], f"locations.{_LINK}": order["request"]}, 2,
    )
    if names != [hit["parent"]]:
        raise ValueError()
    pick = _read_doc(frappe, _PICK, names[0], actor)
    if allow_tracked:
        if pick is None:
            raise ValueError()
        fields = ["name", "parent", "parenttype", "parentfield", _LINK, "docstatus"]
        stored, = frappe.db.get_values(
            _LOCATION, {"name": hit["name"]}, [*fields, "batch_no"],
            as_dict=True, cache=False, order_by=None, limit=2,
        )
        if any(stored[field] != hit[field] for field in fields):
            raise ValueError()
        batch = stored["batch_no"]
        if order.get("batch_no") not in (None, "", batch):
            raise ValueError()
        order = {**order, "batch_no": batch}
    elif order.get("batch_no") not in (None, ""):
        raise ValueError()
    _check_pick(gateway, order, actor, pick)
    if pick.docstatus != hit["docstatus"] or pick.locations[0].name != hit["name"]:
        raise ValueError()
    if any(_exists(frappe.db, "Delivery Note Item", {field: value}) for field, value in (
        ("against_pick_list", pick.name), ("pick_list_item", pick.locations[0].name),
    )):
        raise ValueError()
    return pick


def _check_pick(gateway, order, actor, pick, *, for_update=False):
    frappe = gateway.frappe
    batch_no = order.get("batch_no")
    tracked = batch_no not in (None, "")
    if (
        pick is None or pick.company != order["company"] or pick.purpose != "Delivery"
        or not _flag(pick.pick_manually, 1) or not _pick_status(pick.docstatus)
        or pick.status != ("Draft" if pick.docstatus == 0 else "Open")
        or not _numeric_zero(pick.per_delivered) or pick.delivery_status != "Not Delivered"
        or not isinstance(pick.locations, (list, tuple)) or len(pick.locations) != 1
    ):
        raise ValueError()
    row = pick.locations[0]
    # Require literal full stock quantities and no delivery via the native pick row.
    if (
        row.doctype != _LOCATION or not _identity(row.name) or row.parent != pick.name
        or row.parenttype != _PICK or row.parentfield != "locations"
        or not _pick_status(row.docstatus) or row.docstatus != pick.docstatus
        or row.custom_medication_request != order["request"] or row.item_code != order["item_code"]
        or row.uom != order["stock_uom"] or row.stock_uom != order["stock_uom"]
        or not _positive(row.conversion_factor) or row.conversion_factor != 1
        or any(not _positive(qty) or qty != order["quantity"] for qty in (row.qty, row.stock_qty, row.picked_qty))
        or not _numeric_zero(row.delivered_qty)
        or any(
            getattr(row, field) not in (None, "")
            for field in _OTHER_REFERENCES if not tracked or field not in _BATCH_REFERENCES
        )
    ):
        raise ValueError()
    _require_fields(gateway, "Warehouse", _WAREHOUSE_FIELDS)
    if not _eligible_warehouse(frappe, row.warehouse, order["company"], actor):
        raise ValueError()
    # Hydration can replace child parent fields. Check stored identity after
    # authorizing the parent and child fields; never project these values.
    stored = frappe.db.sql(
        "SELECT name, parent, parenttype, parentfield, custom_medication_request "
        "FROM `tabPick List Item` WHERE name = %s LIMIT 2" + (" FOR UPDATE" if for_update else ""),
        (row.name,),
    )
    expected = (row.name, pick.name, _PICK, "locations", order["request"])
    if not isinstance(stored, (list, tuple)) or tuple(stored) != (expected,):
        raise ValueError()
    if tracked:
        _check_batch_structure(gateway, order, actor, pick, row, batch_no)


def _check_batch_structure(gateway, order, actor, pick, row, batch_no):
    fields = (*_LOCATION_FIELDS, "use_serial_batch_fields")
    _require_fields(gateway, _LOCATION, fields, parenttype=_PICK)
    _require_fields(gateway, "Batch", ("item",))
    frappe = gateway.frappe
    batch = _read_doc(frappe, "Batch", batch_no, actor)
    bundle = row.serial_and_batch_bundle
    if (
        batch is None or batch.item != order["item_code"] or row.batch_no != batch_no
        or not _flag(getattr(row, "use_serial_batch_fields", None), 1)
        or (bundle not in (None, "") if pick.docstatus == 0 else not _identity(bundle))
    ):
        raise ValueError()
    # Verify the persisted allocation separately from the existing identity/lock check.
    stored_fields = ["name", "parent", "parenttype", "parentfield", "docstatus", *fields]
    stored, = frappe.db.get_values(
        _LOCATION, {"name": row.name}, stored_fields,
        as_dict=True, cache=False, order_by=None, limit=2,
    )
    if (
        stored != {field: getattr(row, field) for field in stored_fields}
        or not _flag(stored["use_serial_batch_fields"], 1) or not _pick_status(stored["docstatus"])
    ):
        raise ValueError()
    if pick.docstatus == 1:
        from clinic_ui.runtime.dispensing_bundles import verify_outward_bundle

        verify_outward_bundle(gateway, pick, row, batch_no, order["quantity"])


def _stock_balances(gateway, order, actor):
    frappe = gateway.frappe
    _require_fields(gateway, "Warehouse", _WAREHOUSE_FIELDS)
    _require_fields(gateway, "Bin", ("item_code", "company", "warehouse", "stock_uom", "actual_qty"))
    names = _list_names(frappe, "Bin", {
        "item_code": order["item_code"], "company": order["company"], "actual_qty": [">", 0],
    }, _MAX_BALANCES + 1)
    if len(names) > _MAX_BALANCES:
        raise ValueError()
    balances = {}
    for name in names:
        bin_doc = _read_doc(frappe, "Bin", name, actor)
        if bin_doc is None or not _eligible_warehouse(frappe, bin_doc.warehouse, order["company"], actor):
            continue
        if (
            bin_doc.item_code != order["item_code"] or bin_doc.company != order["company"]
            or bin_doc.stock_uom != order["stock_uom"] or not _positive(bin_doc.actual_qty)
            or bin_doc.warehouse in balances
        ):
            raise ValueError()
        balances[bin_doc.warehouse] = bin_doc.actual_qty
    return [{"warehouse": warehouse, "actual_qty": qty} for warehouse, qty in balances.items()]


def review_preparation(gateway, request_name, version):
    """Reauthorize detail; ambiguity or missing native evidence discloses no stock."""
    detail = dispensing_orders.review_order(gateway, request_name, version)
    return preparation_for_order(gateway, detail, discover_lots=True)


def preparation_for_order(gateway, detail, *, discover_lots=False, batch_no=None):
    order = {field: detail[field] for field in _DETAIL_FIELDS}
    try:
        frappe = gateway.frappe
        actor = frappe.session.user
        if not _positive(order["quantity"]) or not frappe.permissions.has_permission(
            _PICK, ptype="read", user=actor, print_logs=False, ignore_share_permissions=True,
        ):
            raise ValueError()
        _require_fields(gateway, _PICK, ("locations",))
        _require_fields(gateway, _LOCATION, (_LINK,), parenttype=_PICK)
        _require_fields(gateway, "Item", ("stock_uom", "is_stock_item", "has_batch_no", "has_serial_no", "disabled"))
        item = _read_doc(frappe, "Item", order["item_code"], actor)
        if (
            item is None or item.stock_uom != order["stock_uom"] or not _flag(item.is_stock_item, 1)
            or not _flag(item.has_serial_no, 0) or not _flag(item.disabled, 0)
        ):
            raise ValueError()
        tracked = _flag(item.has_batch_no, 1)
        if (
            not tracked and not _flag(item.has_batch_no, 0)
            or batch_no is not None and (not tracked or not _identity(batch_no))
            or tracked and not (discover_lots or batch_no is not None)
        ):
            raise ValueError()

        selected = {**order, "batch_no": batch_no} if batch_no is not None else order
        pick = _existing_pick(gateway, selected, actor, required=False, allow_tracked=tracked)
        if pick is not None:
            batch = pick.locations[0].batch_no
            if tracked != _identity(batch):
                raise ValueError()
            result = {**order, "state": "draft" if pick.docstatus == 0 else "submitted", "balances": []}
            if tracked and discover_lots:
                _require_fields(gateway, "Batch", ("item", "expiry_date"))
                batch_doc = _read_doc(frappe, "Batch", batch, actor)
                if batch_doc is None or batch_doc.item != order["item_code"]:
                    raise ValueError()
                expiry = batch_doc.expiry_date
                result.update(batch_no=batch, expiry_date=None if expiry in (None, "") else date.fromisoformat(str(expiry)).isoformat())
            return result
        balances = _stock_balances(gateway, order, actor)
        if tracked and discover_lots:
            for balance in balances:
                try:
                    lots = dispensing_lots.available_lots(
                        gateway, {**order, "warehouse": balance["warehouse"]}, balance["actual_qty"],
                    )
                except Exception:
                    lots = None
                balance["lots"] = lots if isinstance(lots, list) else None
        return {**order, "state": "unpicked", "balances": balances}
    except Exception:
        return {**order, "state": "manual_review", "balances": []}
