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
