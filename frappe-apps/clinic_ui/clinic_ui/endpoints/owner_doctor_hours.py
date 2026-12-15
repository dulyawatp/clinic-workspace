"""Enrolled native access to draft practitioner hours."""

from clinic_ui.core import doctor_hours
from clinic_ui.endpoints import owner_doctor_access, owner_doctor_profile, production_read
from clinic_ui.runtime import staff_access
from clinic_ui.runtime.staff_creation_freshness import schedule_staging_current


def _gate(gateway, csrf=None, write=False):
    scope = owner_doctor_access.practitioner_scope(gateway, csrf, write=write)
    if not staff_access.staff_allowed(gateway, "schedule"):
        gateway.deny()
    return scope


def schedule_available(gateway, view):
    """Silent, target-free capability preflight; never authorize a write."""
    production_read.require_browser_session(gateway, view)
    return (
        owner_doctor_access.practitioner_session_matches(gateway, view)
        and staff_access.single_company(gateway) is not None
        and staff_access.staff_allowed(gateway, "schedule")
    )


def lookup(gateway):
    view, company = _gate(gateway)
    frappe = gateway.frappe
    try:
        practitioners = [
            {"name": doc.name, "version": str(doc.modified)}
            for doc in owner_doctor_profile._readable_docs(
                frappe, "Healthcare Practitioner", view.user, {"status": "Disabled"},
            )
            if doctor_hours.practitioner_stage_allowed(frappe, doc)
            and doctor_hours.eligible_practitioner(doc)
        ]
        units = [
            {"name": doc.name}
            for doc in owner_doctor_profile._readable_docs(
                frappe, "Healthcare Service Unit", view.user,
                {"company": company, "is_group": 0, "allow_appointments": 1},
            )
            if doctor_hours.eligible_unit(doc, company)
        ]
    except Exception:
        gateway.deny()
    finally:
        gateway.strip_message_channels()
    return {"practitioners": practitioners, "serviceUnits": units}


def stage(gateway, body, csrf):
    view, company = _gate(gateway, csrf, write=True)
    keys = {"practitioner", "version", "serviceUnit", "slots"}
    if (not isinstance(body, dict) or set(body) != keys
            or any(not isinstance(body[key], str) or not body[key] or len(body[key]) > 140
                   for key in ("practitioner", "version", "serviceUnit"))):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        doctor_hours.validate_slots(body["slots"])
    except (ValueError, OverflowError):
        return gateway.respond_write(422, {"code": "VALIDATION"})

    def recheck(connection, practitioner, unit):
        department = practitioner.department
        if not schedule_staging_current(
            gateway, connection, view.user,
            practitioner=practitioner.name, department=department,
            service_unit=unit.name, company=company,
        ):
            gateway.deny()
        current, current_company = _gate(gateway, csrf, write=True)
        if (current.user, current.sid, current_company) != (view.user, view.sid, company):
            gateway.deny()

    try:
        return doctor_hours.stage_hours(
            gateway, body["practitioner"], body["version"],
            body["serviceUnit"], company, body["slots"], recheck=recheck,
        )
    except Exception as exc:
        # Required even when translating: the normal POST commit must not
        # persist a schedule whose practitioner save failed.
        gateway.rollback()
        if isinstance(exc, doctor_hours.StalePractitioner):
            return gateway.respond_write(409, {"code": "STALE_VERSION"})
        if isinstance(exc, doctor_hours.IneligibleServiceUnit):
            return gateway.respond_write(422, {"code": "VALIDATION"})
        if isinstance(exc, gateway.frappe.PermissionError):
            gateway.deny()
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    finally:
        gateway.strip_message_channels()
