"""Native manager appointment report."""
import frappe

from clinic_ui.endpoints import manager_appointments
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["GET"])
def report(**kwargs):
    return manager_appointments.report(Gateway())
