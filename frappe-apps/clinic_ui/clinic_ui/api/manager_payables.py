"""Native manager supplier invoice register."""
import frappe

from clinic_ui.endpoints import manager_payables
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["GET"])
def report(**kwargs):
    return manager_payables.report(Gateway())
