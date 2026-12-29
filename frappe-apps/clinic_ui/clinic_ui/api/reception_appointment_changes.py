"""Reception appointment change JSON POST methods.

All four methods accept a direct JSON object body, require the explicit
same-session CSRF check and bind ``appointment_id`` and ``base_modified``.
Frappe wraps a successful result as ``{"message": result}``; non-2xx errors use
the top-level ``{"code": ...}`` wire shape.
"""

import frappe

from clinic_ui.api.patients import _registration_header_csrf, _registration_json_body
from clinic_ui.endpoints import reception_appointment_changes as endpoint
from clinic_ui.endpoints.reception_appointment_changes import cancel as cancel_appointment
from clinic_ui.runtime.frappe_gateway import Gateway

@frappe.whitelist(methods=["POST"])
def options(**form):
    return endpoint.options(Gateway(), _registration_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def availability(**form):
    return endpoint.availability(Gateway(), _registration_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def reschedule(**form):
    return endpoint.reschedule(Gateway(), _registration_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def cancel(**form):
    return cancel_appointment(Gateway(), _registration_json_body(form), _registration_header_csrf())
