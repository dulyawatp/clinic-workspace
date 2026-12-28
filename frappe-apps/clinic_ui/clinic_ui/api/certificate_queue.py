"""Cashier certificate queue and private PDF RPCs."""

import frappe
from frappe.core.doctype.access_log.access_log import make_access_log
from werkzeug.wrappers import Response

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import certificate_queue as endpoint
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def list_queue(**form):
    return endpoint.list_queue(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def open_pdf(**form):
    gateway = Gateway()
    payload = _body(form)
    result = endpoint.open_pdf(gateway, payload, _csrf_token(form), make_access_log)
    if not isinstance(result, bytes):
        return result
    response = Response(result, content_type="application/pdf", headers={
        "Cache-Control": "no-store, private",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f'inline; filename="{payload["certificate"]}.pdf"',
    })
    # Frappe merges request-local response headers after this RPC returns.
    gateway.frappe.local.response_headers["Cache-Control"] = response.headers["Cache-Control"]
    return response
