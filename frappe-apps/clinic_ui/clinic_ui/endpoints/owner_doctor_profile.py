"""Enrolled Owner access to native practitioner drafts."""

from uuid import uuid4

from clinic_ui.core import owner_doctor_profile
from clinic_ui.endpoints import owner_doctor_access


def _gate(gateway, csrf=None, write=False):
    owner_doctor_access.owner_context(gateway, csrf, write)


def _authority(gateway, write=False):
    frappe = gateway.frappe
    try:
        owner_doctor_profile.check_field_authority(frappe, write)
    except frappe.PermissionError:
        gateway.deny()
    if (not frappe.has_permission("Healthcare Practitioner", "read")
            or not frappe.has_permission("Medical Department", "read")
            or (write and not frappe.has_permission("Healthcare Practitioner", "create"))):
        gateway.deny()


def _can_create(frappe):
    if not frappe.has_permission("Healthcare Practitioner", "create"):
        return False
    try:
        owner_doctor_profile.check_field_authority(frappe, write=True)
    except frappe.PermissionError:
        return False
    return True


def _readable_names(frappe, doctype, filters=None):
    start = 0
    while True:
        rows = frappe.get_list(doctype, filters=filters, fields=["name"],
                               start=start, page_length=100, order_by="name asc")
        yield from rows
        if len(rows) < 100:
            return
        start += len(rows)


def lookup(gateway):
    _gate(gateway)
    _authority(gateway)
    frappe = gateway.frappe
    departments = []
    for row in _readable_names(frappe, "Medical Department"):
        doc = frappe.get_doc("Medical Department", row.name)
        if frappe.has_permission("Medical Department", "read", doc=doc):
            departments.append({"name": doc.name, "displayName": doc.department})
    practitioners = []
    for row in _readable_names(frappe, "Healthcare Practitioner", {"status": "Disabled"}):
        doc = frappe.get_doc("Healthcare Practitioner", row.name)
        if (frappe.has_permission("Healthcare Practitioner", "read", doc=doc)
                and owner_doctor_profile.eligible_practitioner(doc)):
            practitioners.append(owner_doctor_profile.present(doc))
    return {"departments": departments, "practitioners": practitioners,
            "canCreate": _can_create(frappe)}


def create(gateway, body, csrf):
    _gate(gateway, csrf, write=True)
    _authority(gateway, write=True)
    frappe = gateway.frappe
    try:
        first, last, department = owner_doctor_profile.validate_input(body)
    except ValueError:
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        dept = frappe.get_doc("Medical Department", department)
        if not frappe.has_permission("Medical Department", "read", doc=dept):
            gateway.deny()
        display_name = f"{first} {last}" if last else first
        native_name = f"clinic-ui-draft-{uuid4()}"
        if frappe.db.exists("Healthcare Practitioner", native_name):
            return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
        doc = gateway.owner_doctor_create_draft({
            "doctype": "Healthcare Practitioner", "first_name": first, "last_name": last,
            "practitioner_name": display_name, "department": department,
            "status": "Disabled", "user_id": "", "show_in_portal": 0,
            "practitioner_schedules": [],
        }, native_name)
        saved = frappe.get_doc("Healthcare Practitioner", doc.name)
        saved.check_permission("read")
        if (saved.name != native_name or not owner_doctor_profile.eligible_practitioner(saved)
                or saved.practitioner_schedules or saved.first_name != first
                or (saved.last_name or "") != last or saved.department != department
                or saved.practitioner_name != display_name):
            raise ValueError("Native readback mismatch")
        return owner_doctor_profile.present(saved)
    except Exception as exc:
        gateway.rollback()
        gateway.strip_message_channels()
        if isinstance(exc, frappe.PermissionError):
            gateway.deny()
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
