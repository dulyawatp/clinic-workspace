"""Read-only Doctor preview of an outpatient dispensing release candidate."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import dispensing
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def review_release(**form):
    return dispensing.review_release(Gateway(), _body(form), _csrf_token(form))
