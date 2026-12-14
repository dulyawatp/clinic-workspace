"""Shared authorization and native company scope for Owner doctor workflows."""

from clinic_ui.endpoints import owner_staff


def owner_context(gateway, csrf=None, write=False):
    """Return the enrolled Owner's verified production context."""
    settings, view, role_map, _ = owner_staff._assignment_gate(
        gateway, csrf, write=write,
    )
    return settings, view, role_map


def company(gateway):
    """Resolve only the unique Company visible to the enrolled Owner."""
    frappe = gateway.frappe
    try:
        meta = frappe.get_meta("Company")
        if not gateway._fields_readable(meta, ("is_group",)):
            raise ValueError("Company group field unavailable")
        rows = frappe.get_list(
            "Company", filters={"is_group": 0}, fields=["name"], page_length=2,
        )
        if (not isinstance(rows, (list, tuple)) or len(rows) != 1
                or not isinstance(rows[0].name, str) or not rows[0].name):
            raise ValueError("Company scope is ambiguous")
        doc = frappe.get_doc("Company", rows[0].name)
        doc.check_permission("read")
        if doc.name != rows[0].name or doc.is_group != 0:
            raise ValueError("Company scope changed")
        return doc.name
    except Exception:
        gateway.deny()
