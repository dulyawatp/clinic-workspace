"""Native product catalog and purchase stock Item setup."""

import re

from clinic_ui.core import write_fence
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime import inventory_catalog

_PRODUCT_FIELDS = {"code", "name", "group", "uom", "price_list", "rate", "is_medication"}
_MEDICATION_FIELDS = {"medication_class", "strength", "strength_uom", "dosage_form"}
_STOCK_ITEM_FLAG = "clinic_ui_purchase_stock_item_create_enabled"
_STOCK_ITEM_FIELDS = {"code", "name", "group", "uom", "tracking", "track_expiry"}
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
    return {
        "price_list": price_list["name"],
        "currency": price_list["currency"],
        "item_groups": _choices(frappe, "Item Group", {"is_group": 0}),
        "uoms": _choices(frappe, "UOM", {"enabled": 1}),
        "medication_classes": _optional_choices(gateway, "Medication Class") if include_medication else [],
        "dosage_forms": _optional_choices(gateway, "Dosage Form") if include_medication else [],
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
    if (type(is_medication) is not bool or payload.keys() != expected
            or not all(_text(payload[field]) for field in expected - {"rate", "strength", "is_medication"})
            or not _positive_number(payload["rate"])
            or (is_medication and not _positive_number(payload["strength"]))):
        frappe.throw("Invalid product setup fields.", frappe.ValidationError)
    if is_medication and not _can_create_medication(frappe):
        gateway.deny()
    options = _options(gateway, is_medication)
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
    if payload:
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
    return {**choices, "can_create": bool(
        enabled and all(choices.values()) and gateway.stock_item_setup_defaults_permitted()
    )}


def stock_item_setup_status(gateway, payload, csrf_token):
    _authorize_stock_item(gateway, csrf_token)
    if payload.keys() != {"code"} or not _stock_text(payload["code"]):
        gateway.frappe.throw("Invalid stock Item code.", gateway.frappe.ValidationError)
    return _stock_item_snapshot(gateway, payload["code"])


def _stock_item_snapshot(gateway, code, *, for_update=False, require_authoritative_miss=True):
    item = gateway.find_setup_stock_item(
        code, for_update=for_update, require_authoritative_miss=require_authoritative_miss,
    )
    if item is None:
        return None
    projected = gateway.project_setup_stock_item(item, code)
    if projected is None or not all(_stock_text(projected[key]) for key in ("code", "name", "group", "uom")):
        gateway.deny()
    return projected


def create_stock_item(gateway, payload, csrf_token):
    user = _authorize_stock_item(gateway, csrf_token)
    frappe = gateway.frappe
    if (payload.keys() != _STOCK_ITEM_FIELDS
            or not all(_stock_text(payload[key]) for key in ("code", "name", "group", "uom"))
            or payload["code"] == "Item" or payload["code"].startswith("New Item")
            or payload["tracking"] not in ("ordinary", "batch")
            or type(payload["track_expiry"]) is not bool
            or (payload["tracking"] == "ordinary" and payload["track_expiry"])):
        frappe.throw("Invalid stock Item setup fields.", frappe.ValidationError)
    if not _stock_item_enabled(gateway, user):
        gateway.deny()
    if (payload["tracking"] == "batch"
            and frappe.db.get_single_value("Stock Settings", "enable_serial_and_batch_no_for_item") != 1):
        frappe.throw("Batch tracking is disabled in native Stock Settings.", frappe.ValidationError)
    scopes = _stock_item_link_scopes(frappe)
    for field, option in (("group", "item_groups"), ("uom", "uoms")):
        doctype, filters = _STOCK_ITEM_LINKS[option]
        name = payload[field]
        if (name not in _choices(frappe, doctype, {**filters, "name": name})
                or not _stock_link_allowed(gateway, doctype, filters, name, scopes[doctype])):
            gateway.deny()
    draft = gateway.prepare_setup_stock_item(payload)
    if _stock_item_snapshot(gateway, payload["code"], require_authoritative_miss=False) is not None:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    try:
        gateway.insert_setup_stock_item(draft)
        saved = _stock_item_snapshot(gateway, payload["code"], for_update=True)
        if draft.get("name") == payload["code"] and saved == payload:
            return saved
        raise RuntimeError("Native stock Item readback did not match.")
    except Exception as error:
        try:
            gateway.rollback()
            if isinstance(error, (frappe.DuplicateEntryError, frappe.UniqueValidationError)):
                saved = _stock_item_snapshot(gateway, payload["code"], require_authoritative_miss=False)
                if saved is not None:
                    return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
        except Exception:
            pass
    # Do not let an exception after insert dispatch masquerade as a preflight
    # denial (including native PermissionError during exact readback).
    gateway.suppress_traceback()
    raise RuntimeError("Native stock Item creation outcome unavailable.") from None
