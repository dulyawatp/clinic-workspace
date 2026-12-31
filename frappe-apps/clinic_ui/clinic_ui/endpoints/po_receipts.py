"""Enrolled PHA Purchase Receipt preview and automatic-batch PO workflow."""

from datetime import datetime
from decimal import Decimal

from clinic_ui.endpoints import common, production_read, purchase_receipts as receipts
from clinic_ui.runtime import po_receipts as runtime_po
from clinic_ui.runtime import purchase_receipts as native

RECEIPT = receipts.RECEIPT
LINE = receipts.LINE
PURCHASE_ORDER = "Purchase Order"
PURCHASE_ORDER_ITEM = "Purchase Order Item"
ITEM = "Item"
WAREHOUSE = "Warehouse"
BATCH = "Batch"
BUNDLE = receipts.BUNDLE
ENTRY = receipts.ENTRY
CREATE_FLAG = "clinic_ui_receipt_batch_create_enabled"
SUBMIT_FLAG = "clinic_ui_po_receipt_submit_enabled"
BASE_FIELDS = (
    "purchase_order",
    "purchase_order_item",
    "po_modified",
    "company",
    "supplier",
    "item_code",
)
SAVE_FIELDS = (*BASE_FIELDS, "supplier_delivery_note", "qty", "warehouse")
SUBMIT_FIELDS = (*SAVE_FIELDS, "name", "modified")
STATUS_FIELDS = (*BASE_FIELDS, "supplier_delivery_note")
RECEIPT_HEADER_FIELDS = ("company", "supplier", "supplier_delivery_note", "items")
RECEIPT_LINE_FIELDS = (
    "item_code",
    "warehouse",
    "uom",
    "stock_uom",
    "conversion_factor",
    "qty",
    "stock_qty",
    "purchase_order",
    "purchase_order_item",
)
PO_FIELDS = ("company", "supplier", "currency", "items", "status")
POI_FIELDS = ("item_code", "uom", "conversion_factor", "qty", "received_qty", "rate")
ITEM_FIELDS = (
    "stock_uom",
    "has_batch_no",
    "create_new_batch",
    "batch_number_series",
    "has_serial_no",
    "has_expiry_date",
    "shelf_life_in_days",
    "disabled",
    "is_stock_item",
    "is_purchase_item",
    "is_fixed_asset",
    "has_variants",
    "inspection_required_before_purchase",
)


class _Stale(Exception):
    pass


def _invalid(frappe):
    frappe.throw(
        "This purchase receipt is invalid or outside the supported PO receipt workflow.",
        frappe.ValidationError,
    )


def _stale(gateway):
    return gateway.respond_write(409, {"code": "STALE_VERSION"})


def _conflict(gateway):
    return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})


def _authorize(gateway, csrf_token):
    common.begin(gateway)
    result = production_read.authorize_if_selected(
        gateway,
        ("PHA",),
        begun=True,
        strict_selection=True,
        current_actor=True,
    )
    if result is None:
        gateway.deny()
    settings, view, role = result
    frappe = gateway.frappe
    if (
        role != "PHA"
        or gateway.setting(CREATE_FLAG) is not True
        or not gateway.csrf_token_valid(csrf_token)
        or not frappe.has_permission(RECEIPT, ptype="read")
    ):
        gateway.deny()
    return frappe, view


def _valid_payload(frappe, payload, keys, *, quantity=False, extra_text=()):
    if not isinstance(payload, dict) or set(payload) != set(keys):
        _invalid(frappe)
    text_fields = set(BASE_FIELDS) | set(extra_text)
    for field in text_fields:
        if not receipts._text(payload.get(field)):
            _invalid(frappe)
    if quantity and not receipts._positive(payload.get("qty")):
        _invalid(frappe)
    return {field: payload[field] for field in keys}


def _base(payload):
    return {field: payload[field] for field in BASE_FIELDS}


def _version(value):
    if isinstance(value, datetime):
        try:
            value = value.isoformat(sep=" ", timespec="microseconds")
        except (TypeError, ValueError):
            return None
    return value if receipts._text(value) else None


def _docstatus(doc, expected):
    value = doc.get("docstatus")
    return isinstance(value, int) and not isinstance(value, bool) and value == expected


def _access(doc):
    getter = getattr(doc, "get_permlevel_access", None)
    if callable(getter):
        try:
            return getter("read")
        except Exception:
            return []
    return [0]


def _require_readable(gateway, meta, doc, fields, parenttype=None):
    receipts._require_lot_fields(gateway, meta, _access(doc), fields, parenttype)


def _check_receipt_fields(gateway, doc):
    frappe = gateway.frappe
    _require_readable(gateway, frappe.get_meta(RECEIPT), doc, RECEIPT_HEADER_FIELDS)
    _require_readable(
        gateway, frappe.get_meta(LINE), doc, RECEIPT_LINE_FIELDS, RECEIPT,
    )


def _assign(target, field, value):
    try:
        setattr(target, field, value)
    except AttributeError:
        target[field] = value


def _owner_ok(frappe, doc):
    owner = doc.get("owner")
    return (
        isinstance(owner, str)
        and receipts._text(owner)
        and owner == frappe.session.user
    )


def _has_batch_permissions(frappe, *, create):
    checks = [
        (BATCH, "read", {}),
        (BUNDLE, "read", {}),
        (ENTRY, "read", {"parent_doctype": BUNDLE}),
    ]
    if create:
        checks += [(BATCH, "create", {}), (BUNDLE, "create", {})]
    try:
        return all(
            bool(frappe.has_permission(doctype, ptype=ptype, **kwargs))
            for doctype, ptype, kwargs in checks
        )
    except Exception:
        return False


def _require_batch_permissions(gateway, *, create):
    if not _has_batch_permissions(gateway.frappe, create=create):
        gateway.deny()


def _po_rate_currency(po, poi):
    currency = po.get("currency")
    return receipts._currency(currency) and receipts._positive(poi.get("rate"))


def _require_choices(gateway, base, *, warehouse=None):
    receipts._require_choice(gateway, "Company", base["company"])
    receipts._require_choice(
        gateway, "Supplier", base["supplier"], **receipts.SUPPLIER_FILTERS,
    )
    receipts._require_choice(gateway, ITEM, base["item_code"])
    if warehouse is not None:
        receipts._require_choice(
            gateway, WAREHOUSE, warehouse,
            is_group=0, disabled=0, company=base["company"],
        )


def _load_item(gateway, item_code, stock_uom=None, *, allow_manual=False):
    frappe = gateway.frappe
    try:
        item = frappe.get_doc(ITEM, item_code)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        gateway.deny()
    receipts._require_doc_permission(gateway, ITEM, item, "read")
    if allow_manual:
        _require_readable(gateway, frappe.get_meta(ITEM), item, ("create_new_batch",))
        if item.get("create_new_batch") in (0, False, None):
            receipts._check_lot_item(gateway, item, item_code, stock_uom, invalid=_invalid)
            return item
    _require_readable(gateway, frappe.get_meta(ITEM), item, ITEM_FIELDS)
    if (
        item.get("name") not in (None, item_code)
        or not receipts._text(item.get("stock_uom"))
        or (stock_uom is not None and item.get("stock_uom") != stock_uom)
        or item.get("has_batch_no") not in (1, True)
        or item.get("create_new_batch") not in (1, True)
        or not receipts._text(item.get("batch_number_series"))
        or item.get("has_serial_no") not in (0, False, None)
        or item.get("has_expiry_date") not in (1, True)
        or type(item.get("shelf_life_in_days")) is not int
        or item.get("shelf_life_in_days") <= 0
        or item.get("disabled") not in (0, False, None)
        or item.get("is_stock_item") in (0, False)
        or item.get("is_purchase_item") in (0, False)
        or item.get("is_fixed_asset") not in (0, False, None)
        or item.get("has_variants") not in (0, False, None)
        or item.get("inspection_required_before_purchase") not in (0, False, None)
        or item.get("taxes")
    ):
        _invalid(frappe)
    return item


def _require_price_safe(frappe):
    if receipts._item_price_safe(frappe) is not True:
        _invalid(frappe)


def _remaining(po, poi):
    if not _docstatus(po, 1) or po.get("status") in ("Closed", "On Hold", "Completed"):
        return None
    ordered, received = poi.get("qty"), poi.get("received_qty")
    if not receipts._positive(ordered) or not (
        received in (0, None) or receipts._positive(received)
    ):
        return None
    remaining = Decimal(str(ordered)) - Decimal(str(received or 0))
    return remaining if remaining > 0 else None


def _load_order_line(gateway, base, *, lock, mode):
    """Load the locked or read-only PO and child row; mode: full/status."""
    frappe = gateway.frappe
    options = {"for_update": True} if lock else {}
    try:
        po = frappe.get_doc(PURCHASE_ORDER, base["purchase_order"], **options)
        poi = frappe.get_doc(PURCHASE_ORDER_ITEM, base["purchase_order_item"], **options)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        gateway.deny()
    receipts._require_doc_permission(gateway, PURCHASE_ORDER, po, "read")
    receipts._require_doc_permission(gateway, PURCHASE_ORDER_ITEM, poi, "read")
    _require_readable(gateway, frappe.get_meta(PURCHASE_ORDER), po, PO_FIELDS)
    _require_readable(
        gateway, frappe.get_meta(PURCHASE_ORDER_ITEM), poi, POI_FIELDS, PURCHASE_ORDER,
    )
    if (
        po.get("name") != base["purchase_order"]
        or poi.get("name") != base["purchase_order_item"]
        or po.get("company") != base["company"]
        or po.get("supplier") != base["supplier"]
        or poi.get("parent") != po.get("name")
        or poi.get("parenttype") != PURCHASE_ORDER
        or poi.get("parentfield") != "items"
        or poi.get("item_code") != base["item_code"]
        or not receipts._text(poi.get("uom"))
        or poi.get("conversion_factor") != 1
        or not _po_rate_currency(po, poi)
    ):
        _invalid(frappe)
    if mode == "full":
        if _version(po.get("modified")) != base["po_modified"]:
            raise _Stale()
        remaining = _remaining(po, poi)
        if remaining is None:
            _invalid(frappe)
        return po, poi, remaining
    return po, poi, None


def _item_and_order(gateway, base, *, lock, mode="full", allow_manual=False):
    _require_batch_permissions(gateway, create=False)
    _require_choices(gateway, base)
    po, poi, remaining = _load_order_line(gateway, base, lock=lock, mode=mode)
    item = _load_item(gateway, base["item_code"], allow_manual=allow_manual)
    if poi.get("uom") != item.get("stock_uom"):
        _invalid(gateway.frappe)
    _require_price_safe(gateway.frappe)
    return po, poi, item, remaining


def _matches_po_fields(doc, po, poi):
    items = doc.get("items")
    if not isinstance(items, (list, tuple)) or len(items) != 1:
        return False
    line = items[0]
    return (
        doc.get("currency") == po.get("currency")
        and receipts._matches(line.get("rate"), poi.get("rate"))
    )


def _mapped(gateway, doc, base, remaining, item, po, poi):
    frappe = gateway.frappe
    if doc is None:
        _invalid(frappe)
    _check_receipt_fields(gateway, doc)
    items = doc.get("items")
    if (
        doc.get("doctype") != RECEIPT
        or doc.get("docstatus") not in (0, None)
        or isinstance(doc.get("docstatus"), bool)
        or doc.get("company") != base["company"]
        or doc.get("supplier") != base["supplier"]
        or doc.get("supplier_delivery_note") not in (None, "")
        or doc.get("is_return")
        or doc.get("return_against")
        or doc.get("is_subcontracted")
        or doc.get("is_old_subcontracting_flow")
        or doc.get("subcontracting_receipt")
        or doc.get("supplied_items")
        or not _matches_po_fields(doc, po, poi)
    ):
        _invalid(frappe)
    if not isinstance(items, (list, tuple)) or len(items) != 1:
        _invalid(frappe)
    line = items[0]
    if (
        line.get("item_code") != base["item_code"]
        or line.get("purchase_order") != base["purchase_order"]
        or line.get("purchase_order_item") != base["purchase_order_item"]
        or not receipts._text(line.get("warehouse"))
        or not receipts._text(line.get("uom"))
        or line.get("uom") != item.get("stock_uom")
        or line.get("stock_uom") not in (None, item.get("stock_uom"))
        or line.get("conversion_factor") not in (None, 1)
        or line.get("batch_no")
        or line.get("serial_no")
        or line.get("serial_and_batch_bundle")
        or line.get("rejected_qty")
        or line.get("rejected_warehouse")
        or line.get("rejected_serial_no")
        or line.get("rejected_serial_and_batch_bundle")
        or not receipts._positive(line.get("qty"))
    ):
        _invalid(frappe)
    qty = Decimal(str(line.get("qty")))
    if qty != remaining:
        _invalid(frappe)
    stock_qty = line.get("stock_qty")
    if stock_qty is not None and not (
        receipts._positive(stock_qty) and stock_qty == line.get("qty")
    ):
        _invalid(frappe)
    received_qty = line.get("received_qty")
    if received_qty is not None and not (
        type(received_qty) in (int, float)
        and received_qty in (0, line.get("qty"))
    ):
        _invalid(frappe)
    receipts._require_choice(
        gateway, WAREHOUSE, line.get("warehouse"),
        is_group=0, disabled=0, company=base["company"],
    )
    return line


def _map_manual_receipt(gateway, base, item, po, poi):
    frappe = gateway.frappe
    remaining = _remaining(po, poi)
    if remaining is None:
        _invalid(frappe)
    doc = runtime_po.map_receipt(frappe, base["purchase_order"], base["purchase_order_item"])
    line = _mapped(gateway, doc, base, remaining, item, po, poi)
    _require_readable(gateway, frappe.get_meta(RECEIPT), doc, ("currency",))
    _require_readable(gateway, frappe.get_meta(LINE), doc, ("rate",), RECEIPT)
    receipts._lot_write_context(
        gateway, doc.get("company"), doc.get("supplier"), line.get("warehouse"), doc.get("currency"),
    )
    if (doc.get("conversion_rate") != 1
            or any(doc.get(field) for field in receipts.HEADER_EXCLUDED if field != "buying_price_list")
            or receipts._lot_line_excluded(line)
            or line.get("item_tax_rate") not in (None, "", "{}")
            or doc.get("set_warehouse") not in (None, "", line.get("warehouse"))):
        _invalid(frappe)
    receipts._buying_price_list_facts(frappe, doc, invalid=_invalid)
    return doc, line, remaining


def _has_return_or_subcontract(doc, line):
    return bool(
        doc.get("is_return")
        or doc.get("return_against")
        or doc.get("is_subcontracted")
        or doc.get("is_old_subcontracting_flow")
        or doc.get("subcontracting_receipt")
        or doc.get("supplied_items")
        or line.get("rejected_qty")
        or line.get("rejected_warehouse")
        or line.get("rejected_serial_no")
        or line.get("rejected_serial_and_batch_bundle")
    )


def _receipt_shape_ok(doc, base, *, posted=False):
    items = doc.get("items")
    if not isinstance(items, (list, tuple)) or len(items) != 1:
        return False
    line = items[0]
    draft_batch = (
        False if posted else bool(
            line.get("batch_no")
            or line.get("serial_no")
            or line.get("serial_and_batch_bundle")
        )
    )
    return bool(
        not _has_return_or_subcontract(doc, line)
        and doc.get("company") == base["company"]
        and doc.get("supplier") == base["supplier"]
        and receipts._text(doc.get("supplier_delivery_note"))
        and line.get("item_code") == base["item_code"]
        and line.get("purchase_order") == base["purchase_order"]
        and line.get("purchase_order_item") == base["purchase_order_item"]
        and receipts._text(line.get("warehouse"))
        and receipts._text(line.get("uom"))
        and line.get("conversion_factor") in (None, 1)
        and receipts._positive(line.get("qty"))
        and receipts._positive(line.get("received_qty"))
        and line.get("received_qty") == line.get("qty")
        and (
            line.get("stock_qty") is None
            or (
                receipts._positive(line.get("stock_qty"))
                and line.get("stock_qty") == line.get("qty")
            )
        )
        and not draft_batch
    )


def _safe_review(gateway, doc, base):
    """Validate a native Purchase Receipt readback against the requested base."""
    frappe = gateway.frappe
    _check_receipt_fields(gateway, doc)
    name = doc.get("name")
    modified = _version(doc.get("modified"))
    if (
        not receipts._text(name)
        or name.startswith("new-")
        or not modified
        or not (_docstatus(doc, 0) or _docstatus(doc, 1))
        or not _owner_ok(frappe, doc)
        or not _receipt_shape_ok(doc, base, posted=_docstatus(doc, 1))
    ):
        _invalid(frappe)
    line = doc.get("items")[0]
    receipts._require_choice(
        gateway, WAREHOUSE, line.get("warehouse"),
        is_group=0, disabled=0, company=base["company"],
    )
    return {
        "name": name,
        "modified": modified,
        "docstatus": int(doc.get("docstatus")),
        "supplier_delivery_note": doc.get("supplier_delivery_note"),
        "qty": float(line.get("qty")),
        "warehouse": line.get("warehouse"),
        "uom": line.get("uom"),
    }


def _can_submit(gateway, doc, base, po, poi):
    frappe = gateway.frappe
    if not (
        _docstatus(doc, 0)
        and receipts._delivery_scope(frappe)
        and _receipt_shape_ok(doc, base)
        and _owner_ok(frappe, doc)
        and _matches_po_fields(doc, po, poi)
    ):
        return False
    if (
        gateway.setting(SUBMIT_FLAG) is not True
        or not receipts._item_price_safe(frappe)
        or not _has_batch_permissions(frappe, create=True)
    ):
        return False
    try:
        return all(
            frappe.has_permission(RECEIPT, ptype=ptype, doc=doc)
            and frappe.permissions.has_user_permission(
                doc, user=frappe.session.user, ptype=ptype,
            )
            for ptype in ("write", "submit")
        )
    except Exception:
        return False


def _dto(base, review, *, po_modified=None, can_submit=False):
    result = {field: base[field] for field in BASE_FIELDS}
    if po_modified is not None:
        result["po_modified"] = po_modified
    result.update(
        supplier_delivery_note=review["supplier_delivery_note"],
        name=review["name"],
        modified=review["modified"],
        docstatus=review["docstatus"],
        qty=review["qty"],
        warehouse=review["warehouse"],
        uom=review["uom"],
        can_submit=bool(can_submit),
    )
    return result


def preview(gateway, payload, csrf_token):
    frappe, _view = _authorize(gateway, csrf_token)
    _valid_payload(frappe, payload, BASE_FIELDS)
    base = _base(payload)
    try:
        po, poi, item, remaining = _item_and_order(gateway, base, lock=False, allow_manual=True)
    except _Stale:
        return _stale(gateway)
    manual = item.get("create_new_batch") in (0, False, None)
    if manual:
        if (not receipts._lot_settings_supported(frappe, linked=True)
                or not _docstatus(poi, 1) or not receipts._po_selectable(gateway, po)):
            _invalid(frappe)
        doc, line, _ = _map_manual_receipt(gateway, base, item, po, poi)
    else:
        doc = runtime_po.map_receipt(
            frappe, base["purchase_order"], base["purchase_order_item"],
        )
        line = _mapped(gateway, doc, base, remaining, item, po, poi)
    gateway.strip_message_channels()
    return {
        **base,
        "supplier_delivery_note": None,
        "name": None,
        "modified": None,
        "docstatus": 0,
        "qty": float(line.get("qty")),
        "warehouse": line.get("warehouse"),
        "uom": line.get("uom"),
        "can_submit": False,
        **({"batch_mode": "manual", "rate": float(line.get("rate")), "currency": doc.get("currency")}
           if manual else {}),
    }


def save_draft_from_order(gateway, payload, csrf_token):
    frappe, view = _authorize(gateway, csrf_token)
    if not frappe.has_permission(RECEIPT, ptype="create"):
        gateway.deny()
    _require_batch_permissions(gateway, create=True)
    _valid_payload(
        frappe, payload, SAVE_FIELDS, quantity=True,
        extra_text=("supplier_delivery_note", "warehouse"),
    )
    base = _base(payload)
    key = {
        "company": base["company"],
        "supplier": base["supplier"],
        "supplier_delivery_note": payload["supplier_delivery_note"],
    }
    matches, _exact = receipts._delivery_matches(gateway, key, lock=True)
    if matches:
        return _conflict(gateway)
    try:
        po, poi, item, remaining = _item_and_order(
            gateway, base, lock=True, mode="full",
        )
    except _Stale:
        return _stale(gateway)
    qty, warehouse = payload["qty"], payload["warehouse"]
    receipts._require_choice(
        gateway, WAREHOUSE, warehouse,
        is_group=0, disabled=0, company=base["company"],
    )
    doc = runtime_po.map_receipt(
        frappe, base["purchase_order"], base["purchase_order_item"],
    )
    line = _mapped(gateway, doc, base, remaining, item, po, poi)
    if (
        warehouse != line.get("warehouse")
        or Decimal(str(qty)) > remaining
    ):
        _invalid(frappe)
    receipts._require_doc_permission(gateway, RECEIPT, doc, "create")
    _assign(doc, "supplier_delivery_note", key["supplier_delivery_note"])
    _assign(line, "qty", qty)
    _assign(line, "stock_qty", qty)
    _assign(line, "received_qty", qty)
    native.insert_draft(doc)
    created = doc.get("name")
    readback = receipts._named(gateway, created, lock=True)
    review = _safe_review(gateway, readback, base)
    if (
        review["docstatus"] != 0
        or review["supplier_delivery_note"] != key["supplier_delivery_note"]
        or review["qty"] != float(qty)
        or review["warehouse"] != warehouse
        or review["uom"] != item.get("stock_uom")
        or not _owner_ok(frappe, readback)
        or not _matches_po_fields(readback, po, poi)
    ):
        _invalid(frappe)
    result = _dto(
        base, review,
        can_submit=_can_submit(gateway, readback, base, po, poi),
    )
    gateway.strip_message_channels()
    return result


def _status_po(gateway, base):
    frappe = gateway.frappe
    try:
        po = frappe.get_doc(PURCHASE_ORDER, base["purchase_order"])
        poi = frappe.get_doc(PURCHASE_ORDER_ITEM, base["purchase_order_item"])
    except (frappe.DoesNotExistError, frappe.PermissionError):
        gateway.deny()
    receipts._require_doc_permission(gateway, PURCHASE_ORDER, po, "read")
    receipts._require_doc_permission(gateway, PURCHASE_ORDER_ITEM, poi, "read")
    _require_readable(gateway, frappe.get_meta(PURCHASE_ORDER), po, PO_FIELDS)
    _require_readable(
        gateway, frappe.get_meta(PURCHASE_ORDER_ITEM), poi, POI_FIELDS, PURCHASE_ORDER,
    )
    if (
        po.get("name") != base["purchase_order"]
        or poi.get("name") != base["purchase_order_item"]
        or po.get("company") != base["company"]
        or po.get("supplier") != base["supplier"]
        or poi.get("parent") != po.get("name")
        or poi.get("parenttype") != PURCHASE_ORDER
        or poi.get("parentfield") != "items"
        or poi.get("item_code") != base["item_code"]
        or not _po_rate_currency(po, poi)
    ):
        _invalid(frappe)
    return po, poi


def status(gateway, payload, csrf_token):
    frappe, _view = _authorize(gateway, csrf_token)
    _require_batch_permissions(gateway, create=False)
    _valid_payload(
        frappe, payload, STATUS_FIELDS, extra_text=("supplier_delivery_note",),
    )
    base = _base(payload)
    key = {
        "company": base["company"],
        "supplier": base["supplier"],
        "supplier_delivery_note": payload["supplier_delivery_note"],
    }
    docs, exact = receipts._delivery_matches(gateway, key)
    if len(docs) > 1 or not exact:
        return _conflict(gateway)
    if not docs:
        return None
    doc = docs[0]
    review = _safe_review(gateway, doc, base)
    if (
        review["supplier_delivery_note"] != key["supplier_delivery_note"]
        or review["docstatus"] not in (0, 1)
    ):
        _invalid(frappe)
    _require_choices(gateway, base, warehouse=review["warehouse"])
    item = _load_item(gateway, base["item_code"])
    if review["uom"] != item.get("stock_uom"):
        _invalid(frappe)
    po, poi = _status_po(gateway, base)
    version = _version(po.get("modified"))
    if version is None:
        _invalid(frappe)
    can_submit = False
    if review["docstatus"] == 0 and version == base["po_modified"]:
        ordered, received = poi.get("qty"), poi.get("received_qty")
        if (
            _docstatus(po, 1)
            and po.get("status") not in ("Closed", "On Hold", "Completed")
            and receipts._positive(ordered)
            and (received in (0, None) or receipts._positive(received))
        ):
            remaining = Decimal(str(ordered)) - Decimal(str(received or 0))
            can_submit = (
                remaining > 0
                and Decimal(str(review["qty"])) <= remaining
                and _can_submit(gateway, doc, base, po, poi)
            )
    result = _dto(base, review, po_modified=version, can_submit=can_submit)
    gateway.strip_message_channels()
    return result


def submit_order_receipt(gateway, payload, csrf_token):
    frappe, _view = _authorize(gateway, csrf_token)
    if gateway.setting(SUBMIT_FLAG) is not True:
        gateway.deny()
    _require_batch_permissions(gateway, create=True)
    _valid_payload(
        frappe, payload, SUBMIT_FIELDS, quantity=True,
        extra_text=("supplier_delivery_note", "warehouse", "name", "modified"),
    )
    base = _base(payload)
    key = {
        "company": base["company"],
        "supplier": base["supplier"],
        "supplier_delivery_note": payload["supplier_delivery_note"],
    }
    matches, exact = receipts._delivery_matches(gateway, key, lock=True)
    if len(matches) > 1 or not exact:
        return _conflict(gateway)
    if len(matches) == 1 and matches[0].get("name") != payload["name"]:
        return _conflict(gateway)
    if matches:
        doc = matches[0]
    else:
        doc = receipts._named(gateway, payload["name"], lock=True)
        if (
            doc.get("company") != key["company"]
            or doc.get("supplier") != key["supplier"]
            or doc.get("supplier_delivery_note") != key["supplier_delivery_note"]
        ):
            return _stale(gateway)
        # A positive exact delivery lookup is mandatory; never submit through
        # a named read when the locked key lookup missed this doc.
        return _conflict(gateway)
    if (
        doc.get("company") != key["company"]
        or doc.get("supplier") != key["supplier"]
        or doc.get("supplier_delivery_note") != key["supplier_delivery_note"]
    ):
        return _stale(gateway)
    if not _docstatus(doc, 0) or _version(doc.get("modified")) != payload["modified"]:
        return _stale(gateway)
    if not _owner_ok(frappe, doc):
        return _stale(gateway)
    review = _safe_review(gateway, doc, base)
    if (
        review["supplier_delivery_note"] != key["supplier_delivery_note"]
        or review["qty"] != float(payload["qty"])
        or review["warehouse"] != payload["warehouse"]
        or review["name"] != payload["name"]
    ):
        _invalid(frappe)
    receipts._require_choice(
        gateway, WAREHOUSE, payload["warehouse"],
        is_group=0, disabled=0, company=base["company"],
    )
    try:
        po, poi, item, remaining = _item_and_order(
            gateway, base, lock=True, mode="full",
        )
    except _Stale:
        return _stale(gateway)
    if (
        review["uom"] != item.get("stock_uom")
        or Decimal(str(review["qty"])) > remaining
        or not _matches_po_fields(doc, po, poi)
    ):
        _invalid(frappe)
    if not _can_submit(gateway, doc, base, po, poi):
        gateway.deny()
    receipts._require_doc_permission(gateway, RECEIPT, doc, "write")
    receipts._require_doc_permission(gateway, RECEIPT, doc, "submit")
    posted = runtime_po.post_and_verify(gateway, doc, po, poi)
    posted_review = _safe_review(gateway, posted, base)
    if (
        posted_review["name"] != payload["name"]
        or posted_review["docstatus"] != 1
        or posted_review["modified"] == payload["modified"]
        or posted_review["supplier_delivery_note"] != key["supplier_delivery_note"]
        or posted_review["qty"] != float(payload["qty"])
        or posted_review["warehouse"] != payload["warehouse"]
        or posted_review["uom"] != review["uom"]
        or not _matches_po_fields(posted, po, poi)
    ):
        _invalid(frappe)
    result = _dto(base, posted_review, can_submit=False)
    gateway.strip_message_channels()
    return result
