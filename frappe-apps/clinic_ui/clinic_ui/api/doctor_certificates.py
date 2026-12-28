"""Doctor certificate RPCs."""

import frappe
from werkzeug.wrappers import Response

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import doctor_certificates as endpoint
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def options(**form):
    return endpoint.options(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def preview(**form):
    gateway = Gateway()
    result = endpoint.preview(gateway, _body(form), _csrf_token(form))
    if not (isinstance(result, dict) and isinstance(result.get("pdf"), bytes)):
        return result
    response = Response(result["pdf"], content_type="application/pdf", headers={
        "Cache-Control": "no-store, private",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": 'inline; filename="medical-certificate-preview.pdf"',
        "X-Clinic-Encounter-Modified": result["encounterModified"],
        "X-Clinic-Certificate-Review": result["review"],
    })
    # Frappe merges request-local response headers after this RPC returns.
    gateway.frappe.local.response_headers["Cache-Control"] = response.headers["Cache-Control"]
    return response


@frappe.whitelist(methods=["POST"])
def issue(**form):
    return endpoint.issue(Gateway(), _body(form), _csrf_token(form))
