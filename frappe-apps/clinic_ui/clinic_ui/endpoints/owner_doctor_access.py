"""Shared authorization and native company scope for Owner doctor workflows."""

from clinic_ui.core import doctor_hours
from clinic_ui.core.policy import SUPPORTED_ROLE_CODES
from clinic_ui.core.text import is_valid_identifier
from clinic_ui.endpoints import owner_staff, production_read
from clinic_ui.runtime import staff_access


def owner_context(gateway, csrf=None, write=False):
    """Return the enrolled Owner's verified production context."""
    settings, view, role_map, _ = owner_staff._assignment_gate(
        gateway, csrf, write=write,
    )
    return settings, view, role_map


def practitioner_session_matches(gateway, view):
    native = getattr(gateway.frappe, "session", None)
    return getattr(native, "user", None) == view.user and getattr(native, "sid", None) == view.sid


def practitioner_scope(gateway, csrf=None, *, write=False):
    production = production_read.authorize_if_selected(
        gateway, SUPPORTED_ROLE_CODES, strict_selection=True,
    )
    if production is None:
        gateway.deny()
    _, view, _ = production
    if (
        not practitioner_session_matches(gateway, view)
        or (write and not gateway.csrf_token_valid(csrf))
        or not gateway._staff_active_actor()
    ):
        gateway.deny()
    scoped_company = staff_access.single_company(gateway)
    if scoped_company is None:
        gateway.deny()
    return view, scoped_company


def practitioner_context(gateway, csrf=None, *, write=False):
    return practitioner_scope(gateway, csrf, write=write)[0]


def require_practitioner_department(frappe, practitioner, *, lock=False):
    """Native practitioner permission does not scope its department link."""
    doctor_hours._check_fields(
        frappe, "Healthcare Practitioner", doctor_hours._DEPARTMENT_LINK, "read", staging=True,
    )
    name = getattr(practitioner, "department", None)
    if not is_valid_identifier(name) or name != name.strip():
        raise frappe.PermissionError
    department = doctor_hours.exact_doc(frappe, "Medical Department", name, lock=lock)
    if not doctor_hours._native_allowed(frappe, "Medical Department", "read", department):
        raise frappe.PermissionError
    return name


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
