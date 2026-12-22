"""Narrow ordinary-session billing handoff RPCs."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import cashier_billing_handoff as endpoint
from clinic_ui.endpoints import common
from clinic_ui.runtime.cashier_review_transaction import invoice_review_transaction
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
def preview(**form):
    """Map an unsaved invoice without validating or posting it."""
    gateway = Gateway()
    common.begin(gateway)
    try:
        with invoice_review_transaction(frappe):
            return endpoint.preview(Gateway(), _body(form), _csrf_token(form))
    except Exception:
        gateway.deny()
    finally:
        gateway.strip_message_channels()


@frappe.whitelist(methods=["POST"])
def issue(**form):
    return endpoint.issue(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def issue_status(**form):
    return endpoint.issue_status(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def queue(**form):
    return endpoint.queue(Gateway(), _body(form), _csrf_token(form))
