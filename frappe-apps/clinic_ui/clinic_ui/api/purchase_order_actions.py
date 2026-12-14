"""Enrolled, permission-checked PO draft editor and submit RPCs."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints.purchase_order_actions import (
    form as load_form,
    save as edit_draft,
    submit as submit_order,
)
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["GET"])
def form(purchase_order=None):
    return load_form(Gateway(), purchase_order)


@frappe.whitelist(methods=["POST"])
def save(**form_data):
    return edit_draft(Gateway(), _body(form_data), _csrf_token(form_data))


@frappe.whitelist(methods=["POST"])
def submit(**form_data):
    return submit_order(Gateway(), _body(form_data), _csrf_token(form_data))
