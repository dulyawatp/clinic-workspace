"""Authenticated JSON search for payable Sales Invoices."""

import frappe

from clinic_ui.endpoints import payable_invoice
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def search(**_form):
    # Frappe dispatch kwargs can combine body and URL parameters. Never use them.
    try:
        request = frappe.request
        if request.method == "POST" and request.is_json and not request.args and not request.form:
            body = request.get_json(silent=True)
            csrf = request.headers.get("X-Frappe-CSRF-Token")
        else:
            body, csrf = None, None
    except Exception:
        body, csrf = None, None
    return payable_invoice.search(Gateway(), body, csrf)
