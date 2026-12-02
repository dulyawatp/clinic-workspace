"""Narrow production Reception check-in methods."""

import frappe

from clinic_ui.endpoints.reception_checkin import eligibility as check_eligibility
from clinic_ui.endpoints.reception_checkin import submit as submit_checkin
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["GET"])
def eligibility(appointment_id=None, base_modified=None):
    return check_eligibility(Gateway(), appointment_id, base_modified)


@frappe.whitelist(methods=["POST"])
def submit(**form):
    body = {key: value for key, value in form.items() if key != "cmd"}
    try:
        token = frappe.get_request_header("X-Frappe-CSRF-Token")
    except Exception:
        token = None
    return submit_checkin(Gateway(), body, token)
