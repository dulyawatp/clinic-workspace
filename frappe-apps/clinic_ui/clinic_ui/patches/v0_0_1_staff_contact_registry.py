"""Unregistered, separately authorized operator DDL for Contact membership.

No rows or witness are initialized here. Each DDL statement can commit on
its own; if only one table is created, a later approved retry verifies both
tables rather than adopting or repairing an incompatible existing table.
"""


def execute():
    import frappe

    from clinic_ui.core.staff_contact_schema import apply_schema, verify_schema

    apply_schema(frappe.db)
    verify_schema(frappe.db)
