"""Clinic Admin medical certificate access RPCs."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import certificate_access as endpoint
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def share_format(**form):
    return endpoint.share_format(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_cashier_group(**form):
    return endpoint.create_cashier_group(Gateway(), _body(form), _csrf_token(form))
