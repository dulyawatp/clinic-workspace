"""Clinic Admin native Clinical Note print layout RPCs."""

import frappe
from werkzeug.wrappers import Response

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
def load_applied_layout(**form):
    return endpoint.load_applied_layout(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def preview_pdf(**form):
    result = endpoint.preview_pdf(Gateway(), _body(form), _csrf_token(form))
    if not isinstance(result, bytes):
        return result
    return Response(result, content_type="application/pdf", headers={
        "Cache-Control": "no-store, private",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": 'inline; filename="clinical-note-preview.pdf"',
    })


@frappe.whitelist(methods=["POST"])
def create_layout(**form):
    return endpoint.create_layout(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def save_draft(**form):
    return endpoint.save_draft(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def apply_draft(**form):
    return endpoint.apply_draft(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def publish_layout(**form):
    return endpoint.publish_layout(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def disable_layout(**form):
    return endpoint.disable_layout(Gateway(), _body(form), _csrf_token(form))
