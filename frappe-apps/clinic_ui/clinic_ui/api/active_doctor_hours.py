"""Explicit staff actions for active practitioner hours."""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import active_doctor_hours
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def search(**form):
    return active_doctor_hours.search(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def detail(**form):
    return active_doctor_hours.detail(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def add_slot(**form):
    return active_doctor_hours.add_slot(Gateway(), _body(form), _csrf_token(form))
