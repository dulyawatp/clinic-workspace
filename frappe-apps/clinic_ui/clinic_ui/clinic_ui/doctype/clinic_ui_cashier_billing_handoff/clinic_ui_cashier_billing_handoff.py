"""Private, immutable server-owned Cashier billing handoff record."""

import frappe
from frappe.model.document import Document


class ClinicUICashierBillingHandoff(Document):
    """No generic ORM insertion, mutation or deletion is supported.

    The DocType has no role permissions. Its storage adapter writes the native
    DocType table on the caller-owned transaction and exact-authorized readers
    receive only the sanitized projection.
    """

    def validate(self):
        frappe.throw(
            "Cashier billing handoffs are server-owned.",
            frappe.PermissionError,
        )

    def on_trash(self):
        frappe.throw(
            "Cashier billing handoffs cannot be deleted in-app.",
            frappe.PermissionError,
        )
