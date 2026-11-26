"""Partial production check-in qualification; readiness remains closed."""

from clinic_ui.core import appointment_write
from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import appointments, production_read
from clinic_ui.runtime.production_read_gateway import exact_readable


def _authority(gateway, appointment_id):
    """Return private authorized context, or None; never grant eligibility."""
    try:
        if (
            not is_valid_text(appointment_id, appointment_write.MAX_APPOINTMENT_ID_LENGTH)
            or appointment_id != appointment_id.strip()
            or appointment_id.startswith(appointment_write.ALIAS_PREFIX)
            or gateway.setting("clinic_ui_production_checkin_enabled") is not True
        ):
            return None
        headers = gateway.frappe.local.request.headers
        if (
            headers.get("X-Clinic-Workspace") != "REC"
            or not isinstance(headers.get("X-Clinic-Session-Epoch"), str)
            or not headers.get("X-Clinic-Session-Epoch")
        ):
            return None
        production = production_read.authorize_if_selected(
            gateway, frozenset({"REC"}), include_roles=True
        )
        if production is None or production[2] != "REC":
            return None
        view = production[1]
        if view.user != gateway.frappe.session.user:
            return None
        production_read.require_browser_session(gateway, view)
        profile = appointments._reception_profile(gateway, production)
        if profile is None or not exact_readable(gateway, "Patient Appointment", appointment_id):
            return None
        appointment = appointments._production_appointment(
            gateway, appointment_id, detail=True, reception=True, profile=profile, strict=True
        )
        if appointment is None:
            return None
        permission = gateway.frappe.has_permission(
            "Patient Appointment", ptype="write", doc=appointment_id, user=view.user
        )
        if type(permission) not in (bool, int) or permission != 1:
            return None
        return {
            "actor": view.user,
            "profile": profile,
            "appointment": appointment,
            "role_map": production[0].as_role_map(),
            "fresh_roles": production[3],
        }
    except Exception:
        return None


def qualify(gateway, appointment_id, *, lock=False):
    """Return the minimal current, in-scope Appointment version for REC review."""
    authority = _authority(gateway, appointment_id)
    if not isinstance(authority, dict):
        return None
    try:
        actor = authority.get("actor")
        profile = authority.get("profile")
        projection = authority.get("appointment")
        if (
            not isinstance(actor, str)
            or actor != gateway.frappe.session.user
            or not isinstance(profile, dict)
            or not isinstance(projection, dict)
            or projection.get("appointment_id") != appointment_id
        ):
            return None
        expected_version = projection.get("modified")
        if not isinstance(expected_version, str) or not expected_version:
            return None

        frappe = gateway.frappe
        doc = (
            frappe.get_doc("Patient Appointment", appointment_id, for_update=True)
            if lock
            else frappe.get_doc("Patient Appointment", appointment_id)
        )
        read_permission = frappe.has_permission(
            "Patient Appointment", ptype="read", doc=doc, user=actor
        )
        write_permission = frappe.has_permission(
            "Patient Appointment", ptype="write", doc=doc, user=actor
        )
        native_version = gateway._text_value(getattr(doc, "modified", None))
        if (
            getattr(doc, "name", None) != appointment_id
            or not isinstance(native_version, str)
            or native_version != expected_version
            or type(read_permission) not in (bool, int)
            or read_permission != 1
            or type(write_permission) not in (bool, int)
            or write_permission != 1
            or getattr(doc, "company", None) != profile.get("company")
            or getattr(doc, "service_unit", None) not in profile.get("service_units", ())
        ):
            return None
        return {"appointment_id": appointment_id, "modified": expected_version}
    except Exception:
        return None


def perform(gateway, appointment_id):
    """Invoke the pinned Marley writer once and expose only its identity/state."""
    writer = gateway.frappe.get_attr(
        "healthcare.healthcare.doctype.patient_appointment."
        "patient_appointment.check_in_appointment"
    )
    result = writer(appointment_id)
    name = getattr(result, "name", None)
    status = getattr(result, "status", None)
    if name != appointment_id or not isinstance(status, str) or not status:
        raise RuntimeError("native check-in returned an invalid result")
    return {"appointment_id": name, "status": status}
