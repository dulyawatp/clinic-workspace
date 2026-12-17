"""Enrolled Pharmacy purchase invoice draft RPCs."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import supplier_invoices
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def preview(**form):
    return supplier_invoices.preview(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def save(**form):
    return supplier_invoices.save_draft(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def status(**form):
    result = supplier_invoices.status(Gateway(), _body(form), _csrf_token(form))
    if result is None:
        # Frappe v1 otherwise omits the message entirely.
        frappe.local.response["message"] = None
    return result
