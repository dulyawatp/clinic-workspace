"""Company payment settings for the signed-in management or admin workspace."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import payment_settings
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def options(**form):
    return payment_settings.options(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def save(**form):
    return payment_settings.save_settings(Gateway(), _body(form), _csrf_token(form))
