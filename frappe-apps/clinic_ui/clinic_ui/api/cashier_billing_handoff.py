"""Narrow ordinary-session billing handoff RPCs."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import cashier_billing_handoff as endpoint
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def publish(**form):
    return endpoint.publish(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def read(**form):
    return endpoint.read(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def estimate(**form):
    return endpoint.estimate(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def queue(**form):
    return endpoint.queue(Gateway(), _body(form), _csrf_token(form))
