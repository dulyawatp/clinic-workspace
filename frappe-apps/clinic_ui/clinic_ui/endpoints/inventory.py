"""Ordinary native Item, Medication and selling Item Price setup and edit."""

import re

from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime import inventory_catalog

_PRODUCT_FIELDS = {"code", "name", "group", "uom", "price_list", "rate", "is_medication"}
_MEDICATION_FIELDS = {"medication_class", "strength", "strength_uom", "dosage_form"}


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
