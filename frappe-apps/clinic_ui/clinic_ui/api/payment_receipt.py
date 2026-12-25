"""Same-origin native receipt endpoint."""

import frappe
from frappe.core.doctype.access_log.access_log import make_access_log
from frappe.www.printview import validate_print_permission
from werkzeug.wrappers import Response

from clinic_ui.api.patients import _registration_header_csrf, _registration_json_body
from clinic_ui.endpoints import common, payment_history
from clinic_ui.endpoints.payment_receipt import render_receipt
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def history(**form):
    gateway = Gateway()
    common.begin(gateway)
    return payment_history.history(gateway, _registration_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["GET"])
def print_receipt(payment=None):
    html = render_receipt(Gateway(), payment, validate_print_permission, make_access_log)
    return Response(html, content_type="text/html; charset=utf-8", headers={
        "Cache-Control": "no-store, private",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
    })
