"""Session and request boundary for active practitioner hours."""

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime import active_doctor_hours, staff_access


_ROLES = frozenset({"ADM", "MGR"})
_VALIDATION = {"code": "VALIDATION"}


def _active_actor(gateway, view, role):
    session = gateway.frappe.session
    return (role in _ROLES and (session.user, session.sid) == (view.user, view.sid)
            and gateway._staff_active_actor())


def schedule_available(gateway, view, role):
    def probe():
        production_read.require_browser_session(gateway, view)
        return (
            _active_actor(gateway, view, role)
            and staff_access.single_company(gateway) is not None
            and active_doctor_hours.available(gateway, view.user)
        )

    return staff_access.safe_discovery_probe(gateway, probe)


def _gate(gateway, csrf):
    common.begin(gateway)
    selected = production_read.authorize_if_selected(
        gateway, _ROLES, begun=True, strict_selection=True,
    )
    if selected is None:
        gateway.deny()
    _, view, role = selected
    if not _active_actor(gateway, view, role) or not gateway.csrf_token_valid(csrf):
        gateway.deny()
    return view, role


def _company(gateway):
    company = staff_access.single_company(gateway)
    if company is None:
        gateway.deny()
    return company


def search(gateway, body, csrf):
    _gate(gateway, csrf)
    if (not isinstance(body, dict) or set(body) - {"page", "query"}
            or type(body.get("page")) is not int or not 1 <= body["page"] <= active_doctor_hours.MAX_PAGE):
        return gateway.respond_write(422, _VALIDATION)
    query = body.get("query", "")
    if query != "" and not is_wire_safe_text(query, 140):
        return gateway.respond_write(422, _VALIDATION)
    try:
        active_doctor_hours.check_search_authority(gateway)
        _company(gateway)
        return active_doctor_hours.search(gateway, query.strip(), body["page"])
    except Exception:
        gateway.deny()
    finally:
        gateway.strip_message_channels()


def detail(gateway, body, csrf):
    _gate(gateway, csrf)
    if (not isinstance(body, dict) or set(body) != {"practitioner"}
            or not is_wire_safe_text(body["practitioner"], 140)):
        return gateway.respond_write(422, _VALIDATION)
    try:
        return active_doctor_hours.detail(gateway, _company(gateway), body["practitioner"])
    except Exception:
        gateway.deny()
    finally:
        gateway.strip_message_channels()


def add_slot(gateway, body, csrf):
    view, role = _gate(gateway, csrf)
    keys = ("practitioner", "schedule", "unit", "version")
    if not isinstance(body, dict):
        return gateway.respond_write(422, _VALIDATION)
    has_slot = "slot" in body
    has_slots = "slots" in body
    if has_slot == has_slots:
        return gateway.respond_write(422, _VALIDATION)
    expected = {*keys, "slot" if has_slot else "slots"}
    if (set(body) != expected
            or any(not is_wire_safe_text(body[key], 140) for key in keys)):
        return gateway.respond_write(422, _VALIDATION)
    if has_slot:
        if not isinstance(body["slot"], dict):
            return gateway.respond_write(422, _VALIDATION)
        slots = [body["slot"]]
    else:
        if (not isinstance(body["slots"], list) or not body["slots"]
                or any(not isinstance(slot, dict) for slot in body["slots"])):
            return gateway.respond_write(422, _VALIDATION)
        slots = body["slots"]

    def recheck():
        current, current_role = _gate(gateway, csrf)
        if (current.user, current.sid, current_role) != (view.user, view.sid, role):
            gateway.deny()

    try:
        return active_doctor_hours.add_slot(
            gateway, _company(gateway), *(body[key] for key in keys),
            slots, recheck=recheck, legacy=has_slot,
        )
    except Exception as exc:
        gateway.rollback()
        if isinstance(exc, active_doctor_hours.StaleRevision):
            return gateway.respond_write(409, {"code": "STALE_VERSION"})
        if isinstance(exc, (active_doctor_hours.IneligibleSchedule, active_doctor_hours.InvalidSlot)):
            return gateway.respond_write(422, _VALIDATION)
        if isinstance(exc, gateway.frappe.PermissionError):
            gateway.deny()
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    finally:
        gateway.strip_message_channels()
