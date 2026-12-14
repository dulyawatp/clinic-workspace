"""Enrolled access to native practitioner drafts."""

from uuid import uuid4

from clinic_ui.core import owner_doctor_profile
from clinic_ui.core.text import is_valid_identifier
from clinic_ui.endpoints import owner_doctor_access, production_read
from clinic_ui.runtime import staff_access
from clinic_ui.runtime.staff_creation_freshness import practitioner_creation_current


def _readable_names(frappe, doctype, filters=None):
    start = 0
    while True:
        rows = frappe.get_list(doctype, filters=filters, fields=["name"],
                               start=start, page_length=100, order_by="name asc")
        yield from rows
        if len(rows) < 100:
            return
        start += len(rows)


def _readable_docs(frappe, doctype, actor, filters=None):
    for row in _readable_names(frappe, doctype, filters):
        doc = frappe.get_doc(doctype, row.name)
        if doc.name == row.name and frappe.has_permission(
            doctype, "read", doc=doc, user=actor,
        ) is True:
            yield doc


def _readable_departments(frappe, actor):
    for doc in _readable_docs(frappe, "Medical Department", actor):
        if is_valid_identifier(doc.name) and doc.name == doc.name.strip():
            yield doc


def _draft_values(first, last, department):
    return {
        "doctype": "Healthcare Practitioner", "first_name": first, "last_name": last,
        "practitioner_name": f"{first} {last}" if last else first, "department": department,
        "status": "Disabled", "user_id": "", "show_in_portal": 0, "practitioner_schedules": [],
    }


def _native_draft_create_allowed(gateway, actor, values):
    def probe():
        frappe = gateway.frappe
        # Match native insert's in-memory defaults before Create, without naming or saving.
        draft = frappe.get_doc({**values, "owner": actor, "__islocal": True})
        draft._set_defaults()
        return (
            getattr(draft, "name", None) is None
            and draft.owner == actor
            and all(getattr(draft, key, None) == value for key, value in values.items())
            and frappe.has_permission(
                "Healthcare Practitioner", "create", doc=draft, user=actor,
            ) is True
        )

    return staff_access.safe_discovery_probe(gateway, probe)


def _any_draft_create_allowed(gateway, actor, departments):
    return any(_native_draft_create_allowed(
        gateway, actor, _draft_values("Clinic practitioner draft", "", department),
    ) for department in departments)


def practitioner_available(gateway, view):
    """Bootstrap preflight only; never return native rows or authorize a write."""
    production_read.require_browser_session(gateway, view)
    return (
        owner_doctor_access.practitioner_session_matches(gateway, view)
        and staff_access.staff_allowed(gateway, "practitioner")
        and staff_access.directory_company_scoped(gateway)
        and _any_draft_create_allowed(
            gateway, view.user, (doc.name for doc in _readable_departments(gateway.frappe, view.user)),
        )
    )


def lookup(gateway):
    view = owner_doctor_access.practitioner_context(gateway)
    frappe = gateway.frappe
    try:
        owner_doctor_profile.check_draft_read_field_authority(frappe)
        if not all(frappe.has_permission(doctype, "read", user=view.user) is True
                   for doctype in ("Healthcare Practitioner", "Medical Department")):
            gateway.deny()
        departments = [
            {"name": doc.name, "displayName": doc.department}
            for doc in _readable_departments(frappe, view.user)
        ]
        department_ids = {department["name"] for department in departments}
        practitioners = []
        if department_ids:
            for doc in _readable_docs(
                frappe, "Healthcare Practitioner", view.user, {"status": "Disabled"},
            ):
                # This link ignores native User Permissions; require separate department read.
                department = getattr(doc, "department", None)
                if (isinstance(department, str) and department in department_ids
                        and owner_doctor_profile.eligible_practitioner(doc)):
                    practitioners.append(owner_doctor_profile.present(doc))
    except Exception:
        gateway.deny()
    gateway.strip_message_channels()
    return {"departments": departments, "practitioners": practitioners,
            "canCreate": bool(departments) and staff_access.safe_discovery_probe(
                gateway, lambda: staff_access.staff_allowed(gateway, "practitioner")
                and _any_draft_create_allowed(
                    gateway, view.user, (department["name"] for department in departments),
                ),
            )}


def create(gateway, body, csrf):
    view = owner_doctor_access.practitioner_context(gateway, csrf, write=True)
    if not staff_access.staff_allowed(gateway, "practitioner"):
        gateway.deny()
    frappe = gateway.frappe
    try:
        first, last, department = owner_doctor_profile.validate_input(body)
    except ValueError:
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        values = _draft_values(first, last, department)
        native_name = f"clinic-ui-draft-{uuid4()}"
        if frappe.db.exists("Healthcare Practitioner", native_name):
            return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
        connection = getattr(frappe.db, "_conn", None)
        if not practitioner_creation_current(gateway, connection, view.user):
            gateway.deny()
        current = owner_doctor_access.practitioner_context(gateway, csrf, write=True)
        if (
            (current.user, current.sid) != (view.user, view.sid)
            or not staff_access.staff_allowed(gateway, "practitioner", target=department)
            or not _native_draft_create_allowed(gateway, view.user, values)
            or frappe.db._conn is not connection
        ):
            gateway.deny()
        doc = gateway.owner_doctor_create_draft(values, native_name)
        saved = frappe.get_doc("Healthcare Practitioner", doc.name)
        saved.check_permission("read")
        if (saved.name != native_name or not owner_doctor_profile.eligible_practitioner(saved)
                or saved.practitioner_schedules or saved.first_name != first
                or (saved.last_name or "") != last or saved.department != department
                or saved.practitioner_name != values["practitioner_name"]):
            raise ValueError("Native readback mismatch")
        return owner_doctor_profile.present(saved)
    except Exception as exc:
        gateway.rollback()
        gateway.strip_message_channels()
        if isinstance(exc, frappe.PermissionError):
            gateway.deny()
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
