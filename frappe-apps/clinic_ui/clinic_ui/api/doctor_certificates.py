"""Doctor certificate RPCs."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import doctor_certificates as endpoint
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def options(**form):
    return endpoint.options(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def issue(**form):
    return endpoint.issue(Gateway(), _body(form), _csrf_token(form))
