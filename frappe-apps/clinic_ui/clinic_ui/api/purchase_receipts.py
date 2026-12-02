"""Enrolled pharmacy's narrow native Purchase Receipt API."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import delivery_receipts, purchase_receipt_browse, purchase_receipts, receipt_supplier
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def options(**form):
    return purchase_receipts.options(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def list_receipts(**form):
    return purchase_receipt_browse.list_receipts(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def receipt_detail(**form):
    return purchase_receipt_browse.receipt_detail(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_draft(**form):
    return purchase_receipts.create_draft(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_supplier(**form):
    return receipt_supplier.create_supplier(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def search_suppliers(**form):
    return receipt_supplier.search_suppliers(Gateway(), _body(form), _csrf_token(form))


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


@frappe.whitelist(methods=["POST"])
def lot_options(**form):
    return purchase_receipts.lot_options(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def save_lot_draft(**form):
    return purchase_receipts.save_lot_draft(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def lot_status(**form):
    result = purchase_receipts.lot_status(Gateway(), _body(form), _csrf_token(form))
    if result is None:
        frappe.local.response["message"] = None
    return result


@frappe.whitelist(methods=["POST"])
def submit_lot_draft(**form):
    return purchase_receipts.submit_lot_draft(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def save_delivery_draft(**form):
    return delivery_receipts._save_delivery_draft(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def delivery_status(**form):
    result = delivery_receipts._delivery_status(Gateway(), _body(form), _csrf_token(form))
    if result is None:
        frappe.local.response["message"] = None
    return result
@frappe.whitelist(methods=["POST"])
def submit_delivery_draft(**form):
    return delivery_receipts._submit_delivery_draft(Gateway(), _body(form), _csrf_token(form))
