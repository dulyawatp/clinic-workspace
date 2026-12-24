"""Native product catalog and purchase stock Item setup."""

import math
import re

from clinic_ui.core import write_fence
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime import inventory_catalog

_PRODUCT_FIELDS = {"code", "name", "group", "uom", "price_list", "rate", "is_medication"}
_MEDICATION_FIELDS = {"medication_class", "strength", "strength_uom", "dosage_form"}
_STOCK_ITEM_FLAG = "clinic_ui_purchase_stock_item_create_enabled"
_STOCK_ITEM_FIELDS = {"code", "name", "group", "uom", "tracking", "track_expiry"}
_ITEM_IDENTITY = {"code", "name", "group", "uom"}
_ITEM_CHECKS = {"is_stock_item", "is_purchase_item", "is_sales_item", "has_batch_no", "has_expiry_date"}
_NATIVE_ITEM_FIELDS = _ITEM_IDENTITY | _ITEM_CHECKS | {"shelf_life_in_days"}
_STOCK_PRICE_FIELDS = {"item_code", "price_list", "price_list_rate"}
_STOCK_ITEM_LINKS = {
    "item_groups": ("Item Group", {"is_group": 0}),
    "uoms": ("UOM", {"enabled": 1}),
}


def _authorize_pharmacy(gateway):
    common.begin(gateway)
    if production_read.authorize_if_selected(gateway, ("PHA",), begun=True, strict_selection=True) is None:
        gateway.deny()
    return gateway.frappe


def _authorize(gateway):
    frappe = _authorize_pharmacy(gateway)
    if not all(frappe.has_permission(doctype, ptype="create") for doctype in ("Item", "Item Price")):
        gateway.deny()
    return frappe


def _can_create_medication(frappe):
    return all(frappe.has_permission("Medication", ptype=ptype) for ptype in ("create", "write"))


def _choices(frappe, doctype, filters):
    return frappe.get_list(doctype, filters=filters, pluck="name", order_by="name asc", limit_page_length=0)


def _optional_choices(gateway, doctype):
    try:
        return _choices(gateway.frappe, doctype, {})
    except gateway.frappe.PermissionError:
        gateway.suppress_traceback()
        return []


def _options(gateway, include_medication):
    frappe = gateway.frappe
    default_list = frappe.db.get_single_value("Selling Settings", "selling_price_list")
    if not default_list:
        gateway.deny()
    price_lists = frappe.get_list(
        "Price List", filters={"name": default_list, "enabled": 1, "selling": 1},
        fields=["name", "currency"], limit_page_length=1,
    )
    if not price_lists or not price_lists[0].get("currency"):
        gateway.deny()
    price_list = price_lists[0]
    batch, expiry = (False, False)
    if include_medication and _stock_batch_available(frappe):
        batch, expiry = gateway.medication_tracking_fields_available()
    return {
        "price_list": price_list["name"],
        "currency": price_list["currency"],
        "item_groups": _choices(frappe, "Item Group", {"is_group": 0}),
        "uoms": _choices(frappe, "UOM", {"enabled": 1}),
        "medication_classes": _optional_choices(gateway, "Medication Class") if include_medication else [],
        "dosage_forms": _optional_choices(gateway, "Dosage Form") if include_medication else [],
        "batch_tracking_available": batch,
        "expiry_tracking_available": expiry,
    }


def _text(value):
    return (isinstance(value, str) and 0 < len(value) <= 140
            and value == value.strip() and not re.search(r"[<>\x00-\x1f\x7f]", value))


def _positive_number(value):
    # Frappe stores Float and Currency as DECIMAL(21,9).
    return type(value) in (int, float) and 0 < value < 10**12


def product_setup_options(gateway):
    frappe = _authorize(gateway)
    return _options(gateway, _can_create_medication(frappe))


def create_product(gateway, payload, csrf_token):
    frappe = _authorize(gateway)
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    is_medication = payload.get("is_medication")
    expected = _PRODUCT_FIELDS | _MEDICATION_FIELDS if is_medication is True else _PRODUCT_FIELDS
    text_fields = expected - {"rate", "strength", "is_medication"}
    track_batch = is_medication is True and "has_batch_no" in payload
    track_expiry = track_batch and "has_expiry_date" in payload
    if track_batch:
        expected |= {"has_batch_no"}
    if track_expiry:
        expected |= {"has_expiry_date", "shelf_life_in_days"}
    if (type(is_medication) is not bool or payload.keys() != expected
            or not all(_text(payload[field]) for field in text_fields)
            or not _positive_number(payload["rate"])
            or (is_medication and not _positive_number(payload["strength"]))
            or (track_batch and payload["has_batch_no"] is not True)
            or (track_expiry and (payload["has_expiry_date"] is not True
                                 or type(payload["shelf_life_in_days"]) is not int
                                 or payload["shelf_life_in_days"] < 0))):
        frappe.throw("Invalid product setup fields.", frappe.ValidationError)
    if is_medication and not _can_create_medication(frappe):
        gateway.deny()
    options = _options(gateway, is_medication)
    if ((track_batch and not options["batch_tracking_available"])
            or (track_expiry and not options["expiry_tracking_available"])):
        gateway.deny()
    if (payload["price_list"] != options["price_list"]
            or payload["group"] not in options["item_groups"]
            or payload["uom"] not in options["uoms"]
            or (is_medication and (
                payload["medication_class"] not in options["medication_classes"]
                or payload["dosage_form"] not in options["dosage_forms"]
                or payload["strength_uom"] not in options["uoms"]
            ))):
        frappe.throw("Choose product setup values from the available options.", frappe.ValidationError)

    return gateway.create_inventory_product(payload, options["currency"])


def product_detail(gateway, payload, csrf_token):
    frappe = _authorize_pharmacy(gateway)
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    if (payload.keys() - {"code", "price_cursor"} or not _text(payload.get("code"))
            or ("price_cursor" in payload and not _text(payload["price_cursor"]))):
        frappe.throw("Invalid product detail fields.", frappe.ValidationError)
    return inventory_catalog.Catalog(gateway, csrf_token).detail(payload["code"], payload.get("price_cursor"))


def update_product(gateway, payload, csrf_token):
    frappe = _authorize_pharmacy(gateway)
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    changes = payload.get("changes")
    version = payload.get("version")
    price_edit = "price_id" in payload
    expected = {"code", "version", "changes", "price_id"} if price_edit else {"code", "version", "changes"}
    if (payload.keys() != expected or not _text(payload.get("code"))
            or not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{64}", version)
            or not isinstance(changes, dict) or not changes):
        frappe.throw("Invalid catalog update fields.", frappe.ValidationError)
    if price_edit:
        rate = changes.get("rate")
        if (not _text(payload["price_id"]) or changes.keys() != {"rate"}
                or type(rate) not in (int, float) or not -(10**12) < rate < 10**12):
            frappe.throw("Invalid selling price update fields.", frappe.ValidationError)
    elif changes.keys() - {"name", "group"} or not all(_text(value) for value in changes.values()):
        frappe.throw("Invalid item update fields.", frappe.ValidationError)
    return inventory_catalog.Catalog(gateway, csrf_token).update(
        payload["code"], version, changes, payload.get("price_id"),
    )


def _authorize_stock_item(gateway, csrf_token):
    common.begin(gateway)
    context = production_read.authorize_if_selected(gateway, ("PHA",), begun=True, strict_selection=True)
    if context is None or not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    return context[1].user


def _stock_item_enabled(gateway, user):
    return (user != write_fence.LATCH_ACTOR and gateway.setting(_STOCK_ITEM_FLAG) is True
            and gateway.frappe.has_permission("Item", ptype="create", ignore_share_permissions=True)
            and gateway.frappe.has_permission("Item", ptype="read", ignore_share_permissions=True)
            and gateway.stock_item_setup_supported())


def _stock_text(value):
    return (is_wire_safe_text(value) and "\ufeff" not in value and "<" not in value and ">" not in value
            and len(value.encode("utf-16-le")) // 2 <= 140)


def _stock_item_link_scopes(frappe):
    permissions = frappe.permissions.get_user_permissions(frappe.session.user)
    # A permission applicable only to Item does not constrain a standalone
    # Item Group/UOM lookup. Apply the native link scope on top of that lookup.
    return {
        doctype: frappe.permissions.get_allowed_docs_for_doctype(permissions[doctype], "Item")
        if permissions.get(doctype) else ()
        for doctype, _ in _STOCK_ITEM_LINKS.values()
    }


def _stock_link_allowed(gateway, doctype, filters, name, scoped_names):
    if scoped_names and name not in scoped_names:
        return False
    frappe = gateway.frappe
    try:
        ref = frappe.get_doc(doctype, name)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        return False
    return (
        ref.get("name") == name
        and all(ref.get(field) == value for field, value in filters.items())
        and any(gateway.stock_item_doc_permitted(doctype, ref, ptype) for ptype in ("select", "read"))
    )


def stock_item_setup_options(gateway, payload, csrf_token):
    user = _authorize_stock_item(gateway, csrf_token)
    frappe = gateway.frappe
    unified = payload.keys() == {"unified"} and payload["unified"] is True
    if payload and not unified:
        frappe.throw("Invalid stock Item setup options request.", frappe.ValidationError)
    choices = {key: [] for key in _STOCK_ITEM_LINKS}
    enabled = _stock_item_enabled(gateway, user)
    if enabled:
        scopes = _stock_item_link_scopes(frappe)
        for field, (doctype, filters) in _STOCK_ITEM_LINKS.items():
            try:
                choices[field] = [
                    name for name in _choices(frappe, doctype, filters)
                    if _stock_text(name) and _stock_link_allowed(gateway, doctype, filters, name, scopes[doctype])
                ]
            except frappe.PermissionError:
                gateway.suppress_traceback()
    if unified:
        defaults, safe = gateway.stock_item_native_defaults() if enabled else (None, False)
        return {**choices, "can_create": bool(defaults is not None and safe and all(choices.values())),
                "batch_tracking_available": bool(enabled and _stock_batch_available(frappe)),
                "item_defaults": defaults}
    return {**choices, "can_create": bool(
        enabled and all(choices.values()) and gateway.stock_item_setup_defaults_permitted()
    )}


def _stock_batch_available(frappe):
    return frappe.db.get_single_value("Stock Settings", "enable_serial_and_batch_no_for_item") == 1


def stock_item_setup_status(gateway, payload, csrf_token):
    user = _authorize_stock_item(gateway, csrf_token)
    if payload.keys() == {"item"}:
        if user == write_fence.LATCH_ACTOR:
            gateway.deny()
        item = payload["item"]
        _validate_stock_setup(gateway.frappe, item, native=True)
        saved = _stock_item_snapshot(gateway, item["code"], native=True)
        return saved if saved == item else None
    if payload.keys() != {"code"} or not _stock_text(payload["code"]):
        gateway.frappe.throw("Invalid stock Item code.", gateway.frappe.ValidationError)
    return _stock_item_snapshot(gateway, payload["code"])


def _stock_item_snapshot(gateway, code, *, for_update=False, require_authoritative_miss=True, native=False):
    item = gateway.find_setup_stock_item(
        code, for_update=for_update, require_authoritative_miss=require_authoritative_miss,
    )
    if item is None:
        return None
    projected = gateway.project_setup_stock_item(item, code, native=native)
    if projected is None or not all(_stock_text(projected[key]) for key in ("code", "name", "group", "uom")):
        gateway.deny()
    return projected


def _validate_stock_setup(frappe, payload, *, native):
    if (not isinstance(payload, dict)
            or payload.keys() != (_NATIVE_ITEM_FIELDS if native else _STOCK_ITEM_FIELDS)
            or not all(_stock_text(payload[key]) for key in _ITEM_IDENTITY)
            or payload["code"] == "Item" or payload["code"].startswith("New Item")
            or (native and (any(type(payload[field]) is not bool for field in _ITEM_CHECKS)
                            or type(payload["shelf_life_in_days"]) is not int))
            or (not native and (payload["tracking"] not in ("ordinary", "batch")
                                or type(payload["track_expiry"]) is not bool
                                or (payload["tracking"] == "ordinary" and payload["track_expiry"])))):
        frappe.throw("Invalid stock Item setup fields.", frappe.ValidationError)


def create_stock_item(gateway, payload, csrf_token):
    user = _authorize_stock_item(gateway, csrf_token)
    frappe = gateway.frappe
    native = isinstance(payload, dict) and payload.keys() == _NATIVE_ITEM_FIELDS
    _validate_stock_setup(frappe, payload, native=native)
    if not _stock_item_enabled(gateway, user):
        gateway.deny()
    if not native and payload["tracking"] == "batch" and not _stock_batch_available(frappe):
        frappe.throw("Batch tracking is disabled in native Stock Settings.", frappe.ValidationError)
    scopes = _stock_item_link_scopes(frappe)
    for field, option in (("group", "item_groups"), ("uom", "uoms")):
        doctype, filters = _STOCK_ITEM_LINKS[option]
        name = payload[field]
        if (name not in _choices(frappe, doctype, {**filters, "name": name})
                or not _stock_link_allowed(gateway, doctype, filters, name, scopes[doctype])):
            gateway.deny()
    draft = gateway.prepare_setup_stock_item(payload, native=native)
    if native:
        existing = gateway.find_setup_stock_item(payload["code"], require_authoritative_miss=False)
    else:
        existing = _stock_item_snapshot(gateway, payload["code"], require_authoritative_miss=False)
    if existing is not None:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    item_inserted = False
    native_rejected = False
    try:
        gateway.insert_setup_stock_item(draft)
        item_inserted = True
        if draft.get("name") != payload["code"]:
            raise RuntimeError("Native stock Item naming changed.")
        saved = _stock_item_snapshot(gateway, payload["code"], for_update=True, native=native)
        if saved == payload:
            return saved
        raise RuntimeError("Native stock Item readback did not match.")
    except Exception as error:
        try:
            gateway.rollback()
            if not item_inserted and isinstance(error, (frappe.DuplicateEntryError, frappe.UniqueValidationError)):
                saved = _stock_item_snapshot(gateway, payload["code"], require_authoritative_miss=False,
                                             native=native)
                if saved is not None:
                    return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
            elif native and not item_inserted and type(error) is frappe.ValidationError:
                native_rejected = gateway.find_setup_stock_item(payload["code"]) is None
        except Exception:
            pass
    # Do not let an exception after insert dispatch masquerade as a preflight
    # denial (including native PermissionError during exact readback).
    gateway.suppress_traceback()
    if native_rejected:
        frappe.throw("Native Item validation rejected the submitted fields.", frappe.ValidationError)
    raise RuntimeError("Native stock Item creation outcome unavailable.") from None


def _authorize_stock_price(gateway, csrf_token):
    if _authorize_stock_item(gateway, csrf_token) == write_fence.LATCH_ACTOR:
        gateway.deny()


def _validate_stock_price(frappe, payload, *, options=False):
    fields = {"item_code"} if options else _STOCK_PRICE_FIELDS
    rate = payload.get("price_list_rate")
    if (payload.keys() != fields or not all(_stock_text(payload[field]) for field in fields - {"price_list_rate"})
            or (not options and not (type(rate) is int or (type(rate) is float and math.isfinite(rate))))):
        frappe.throw("Invalid native Item Price fields.", frappe.ValidationError)


def stock_item_price_options(gateway, payload, csrf_token):
    _authorize_stock_price(gateway, csrf_token)
    frappe = gateway.frappe
    _validate_stock_price(frappe, payload, options=True)
    price_lists = []
    default = None
    if gateway.stock_item_price_write_supported():
        gateway.stock_item_price_uom(payload["item_code"])
        price_lists = [row for row in gateway.stock_item_price_lists()
                       if _stock_text(row["name"]) and _stock_text(row["currency"])]
        configured = frappe.db.get_single_value("Selling Settings", "selling_price_list")
        default = configured if any(row["name"] == configured for row in price_lists) else None
    return {"price_lists": price_lists, "default_price_list": default}


def create_stock_item_price(gateway, payload, csrf_token):
    _authorize_stock_price(gateway, csrf_token)
    _validate_stock_price(gateway.frappe, payload)
    if not gateway.stock_item_price_write_supported():
        gateway.deny()
    uom = gateway.stock_item_price_uom(payload["item_code"], for_update=True)
    currency = gateway.stock_item_price_currency(payload["price_list"])
    if not _stock_text(currency):
        gateway.deny()
    draft = gateway.prepare_stock_item_price(payload, uom, currency)
    try:
        gateway.insert_stock_item_price(draft)
        if _stock_text(draft.name):
            saved = gateway.read_stock_item_price(payload, uom, currency, inserted_name=draft.name)
            if saved is not None:
                return saved
    except Exception:
        pass
    try:
        gateway.rollback()
    except Exception:
        pass
    gateway.suppress_traceback()
    raise RuntimeError("Native Item Price creation outcome unavailable.") from None


def stock_item_price_status(gateway, payload, csrf_token):
    _authorize_stock_price(gateway, csrf_token)
    _validate_stock_price(gateway.frappe, payload)
    uom = gateway.stock_item_price_uom(payload["item_code"])
    currency = gateway.stock_item_price_currency(payload["price_list"])
    if not _stock_text(currency):
        gateway.deny()
    return gateway.read_stock_item_price(payload, uom, currency)
