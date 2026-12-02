"""Native product setup and saved catalog edits for enrolled pharmacy staff."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import inventory
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["GET"])
def product_setup_options():
    return inventory.product_setup_options(Gateway())


@frappe.whitelist(methods=["POST"])
def create_product(**form):
    return inventory.create_product(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def product_detail(**form):
    return inventory.product_detail(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def update_product(**form):
    return inventory.update_product(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def stock_item_setup_options(**form):
    return inventory.stock_item_setup_options(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_stock_item(**form):
    return inventory.create_stock_item(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def stock_item_setup_status(**form):
    result = inventory.stock_item_setup_status(Gateway(), _body(form), _csrf_token(form))
    if result is None:
        # Frappe's RPC dispatcher skips writing message when a method returns None.
        frappe.local.response["message"] = None
    return result


@frappe.whitelist(methods=["POST"])
def stock_item_price_options(**form):
    return inventory.stock_item_price_options(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_stock_item_price(**form):
    return inventory.create_stock_item_price(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def stock_item_price_status(**form):
    result = inventory.stock_item_price_status(Gateway(), _body(form), _csrf_token(form))
    if result is None:
        frappe.local.response["message"] = None
    return result
