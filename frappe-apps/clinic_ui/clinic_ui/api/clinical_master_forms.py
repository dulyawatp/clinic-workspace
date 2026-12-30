"""Dedicated, native-permission-checked clinical master form RPCs."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import clinical_master_forms as endpoint
from clinic_ui.endpoints import clinical_note_types as note_types
from clinic_ui.endpoints import lab_catalogue as catalogue
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def practitioner(**form):
    return endpoint.practitioner(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def save_practitioner(**form):
    return endpoint.save_practitioner(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_lab(**form):
    return endpoint.create_lab(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def search_labs(**form):
    return catalogue.search_labs(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def lab_details(**form):
    return catalogue.lab_details(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def list_note_types(**form):
    return note_types.list_note_types(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_note_type(**form):
    return note_types.create_note_type(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def search_procedure_items(**form):
    return endpoint.search_procedure_items(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def search_procedure_groups(**form):
    return endpoint.search_procedure_groups(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_procedure_template(**form):
    return endpoint.create_procedure_template(Gateway(), _body(form), _csrf_token(form))
