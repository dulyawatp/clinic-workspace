"""Pharmacy actions on an existing supplier invoice."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import supplier_payments, supplier_settlement
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def detail(**form):
    return supplier_settlement.detail(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def submit_invoice(**form):
    return supplier_settlement.submit_invoice(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def methods(**form):
    return supplier_payments.methods(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def pay(**form):
    return supplier_payments.pay(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def payment_status(**form):
    result = supplier_payments.payment_status(Gateway(), _body(form), _csrf_token(form))
    if result is None:
        frappe.local.response["message"] = None
    return result
