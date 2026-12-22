"""Native manager finance RPCs; publication is an explicit JSON POST."""

import frappe

from clinic_ui.api.patients import _registration_header_csrf, _registration_json_body
from clinic_ui.endpoints import common, manager_finance
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["GET"])
def report(**kwargs):
    return manager_finance.report(Gateway())


@frappe.whitelist(methods=["GET"])
def preview(**kwargs):
    return manager_finance.preview(Gateway())


@frappe.whitelist(methods=["POST"])
def publish(**form):
    gateway = Gateway()
    common.begin(gateway)
    return manager_finance.publish(gateway, _registration_json_body(form), _registration_header_csrf())
