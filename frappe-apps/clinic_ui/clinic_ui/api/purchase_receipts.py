"""Enrolled pharmacy's narrow native Purchase Receipt API."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import purchase_receipts
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def options(**form):
    return purchase_receipts.options(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_draft(**form):
    return purchase_receipts.create_draft(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def status(**form):
    result = purchase_receipts.status(Gateway(), _body(form), _csrf_token(form))
    if result is None:
        # Frappe v1 omits `message` when a method returns None.
        frappe.local.response["message"] = None
    return result


@frappe.whitelist(methods=["POST"])
def submit(**form):
    return purchase_receipts.submit_receipt(Gateway(), _body(form), _csrf_token(form))
