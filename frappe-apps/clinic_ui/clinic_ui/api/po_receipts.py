"""Enrolled PHA automatic-batch Purchase Order receipt RPCs."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import po_receipts
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def preview(**form):
    return po_receipts.preview(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def save(**form):
    return po_receipts.save_draft_from_order(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def status(**form):
    result = po_receipts.status(Gateway(), _body(form), _csrf_token(form))
    if result is None:
        # Frappe v1 omits `message` when a method returns None.
        frappe.local.response["message"] = None
    return result


@frappe.whitelist(methods=["POST"])
def submit(**form):
    return po_receipts.submit_order_receipt(Gateway(), _body(form), _csrf_token(form))
