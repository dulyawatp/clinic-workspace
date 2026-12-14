"""Read-only Cashier appointment billing queue and native review methods.

``GET /api/method/clinic_ui.api.cashier_appointment_billing.queue`` returns the
bounded, permission-filtered appointment candidates for a strictly enrolled
``CAS`` workspace. ``POST .../review`` resolves one exact appointment and
reports unavailable until native pricing can run without writes.
``POST .../source_review`` returns only native source facts for consultation and
linked encounter labs; completeness is limited to that scope and is not a
collectible-charge or whole-visit determination.
``GET .../posted`` reads stored charge facts for one selected invoice.

Frappe wraps every returned mapping as ``{"message": ...}``. The POST repeats
its own same-session CSRF check; nothing here inserts, saves or submits.
"""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import cashier_appointment_billing as endpoint
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["GET"])
def queue(offset=0):
    return endpoint.queue(Gateway(), offset)


@frappe.whitelist(methods=["POST"])
def review(**form):
    return endpoint.review(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def source_review(**form):
    return endpoint.source_review(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["GET"])
def posted(invoice_id=None):
    return endpoint.posted(Gateway(), invoice_id)
