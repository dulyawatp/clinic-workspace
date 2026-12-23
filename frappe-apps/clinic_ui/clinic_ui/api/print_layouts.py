"""Clinic Admin native Clinical Note print layout RPCs."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import print_layouts as endpoint
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def list_layouts(**form):
    return endpoint.list_layouts(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def load_layout(**form):
    return endpoint.load_layout(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_layout(**form):
    return endpoint.create_layout(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def save_draft(**form):
    return endpoint.save_draft(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def apply_draft(**form):
    return endpoint.apply_draft(Gateway(), _body(form), _csrf_token(form))
