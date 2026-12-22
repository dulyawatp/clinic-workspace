"""Append-only aggregate, created only by the authorized publication path."""

import frappe
from frappe.model.document import Document

from clinic_ui.runtime.finance_publication import require_publication_insert


class ClinicFinancialSummary(Document):
    def before_insert(self):
        require_publication_insert(self, frappe)

    def before_save(self):
        require_publication_insert(self, frappe)

    def on_trash(self):
        raise frappe.PermissionError("Financial summaries are append-only")

    def before_rename(self, *_args, **_kwargs):
        raise frappe.PermissionError("Financial summaries are append-only")
