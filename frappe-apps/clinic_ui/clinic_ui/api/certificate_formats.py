"""Clinic Admin medical certificate format RPCs."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import certificate_formats as endpoint
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def list_formats(**form):
    return endpoint.list_formats(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_format(**form):
    return endpoint.create_format(Gateway(), _body(form), _csrf_token(form))
