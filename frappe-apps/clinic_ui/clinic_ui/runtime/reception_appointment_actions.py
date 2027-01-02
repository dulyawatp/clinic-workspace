"""Native selections and writes for the enrolled Reception appointment detail."""

from datetime import datetime
from math import isfinite
import re
from types import SimpleNamespace

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import appointments, common, production_read
from clinic_ui.runtime import production_appointment_changes as detail
from clinic_ui.runtime import production_patient_edit
from clinic_ui.runtime.production_read_gateway import exact_readable
from clinic_ui.runtime.restricted_practitioner_availability import _date_text, _seconds

APPOINTMENT = detail.APPOINTMENT_DOCTYPE
MODULE = "healthcare.healthcare.doctype.patient_appointment.patient_appointment"
PRACTITIONER_QUERY = (
    "healthcare.healthcare.doctype.healthcare_practitioner.healthcare_practitioner.get_practitioner_list"
)
LINKS = {field: detail.APPOINTMENT_FIELDS[field][1]
         for field in ("practitioner", "department", "service_unit")}
READ_FIELDS = {
    **detail.APPOINTMENT_FIELDS,
    "appointment_type": ("Link", "Appointment Type"),
    "appointment_date": ("Date", None), "appointment_time": ("Time", None),
    "status": ("Select", None), "patient": ("Link", "Patient"),
    "patient_name": ("Data", None), "company": ("Link", "Company"),
}
WRITE_FIELDS = {
    **READ_FIELDS,
    "duration": ("Int", None),
    "appointment_based_on_check_in": ("Check", None),
    "add_video_conferencing": ("Check", None),
}
UNIT_TITLE = "healthcare_service_unit_name"
REVISION = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?")


class Refused(Exception):
    """Safe error classification before dispatch or after rollback."""


def authorize(gateway, csrf_token, *, current_actor=False):
    common.begin(gateway)
    production = production_read.authorize_if_selected(
        gateway, ("REC",), begun=True, include_roles=True, strict_selection=True,
        current_actor=current_actor,
    )
    if production is None or not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    _, view, role, roles = production
    try:
        matches = production_patient_edit.roles_match(gateway, view.user, roles)
    except Exception:
        matches = False
    if not matches:
        gateway.deny()
    profile = appointments._reception_profile_for_roles(gateway, role, roles)
    if profile is None:
        gateway.deny()
    return view.user, profile


def _allowed(gateway, actor, doc, permission):
    value = gateway.frappe.has_permission(APPOINTMENT, ptype=permission, doc=doc, user=actor)
    return type(value) in (bool, int) and value == 1


def _field(gateway, actor, name):
    return detail._field_readable(gateway, actor, APPOINTMENT, name, *WRITE_FIELDS[name])


def _require_write_fields(gateway, actor, fields):
    meta = gateway.frappe.get_meta(APPOINTMENT)
    levels = meta.get_permlevel_access("write", user=actor)
    for name in fields:
        field = _field(gateway, actor, name)
        if field is None or field.permlevel not in levels:
            gateway.deny()


def identifier(value):
    return is_wire_safe_text(value, 140) and value != "XXXXXXXX"


def parse_revision(value):
    if isinstance(value, str) and REVISION.fullmatch(value):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    return None


def target(gateway, context, appointment_id, base_modified=None, *, lock=False, write=True):
    actor, profile = context
    if not lock and not exact_readable(gateway, APPOINTMENT, appointment_id):
        gateway.deny()
    doc = gateway.frappe.get_doc(APPOINTMENT, appointment_id, for_update=lock)
    if (doc.name != appointment_id or (lock and not exact_readable(gateway, APPOINTMENT, appointment_id))
            or not _allowed(gateway, actor, doc, "read")
            or (write and not _allowed(gateway, actor, doc, "write"))
            or any(_field(gateway, actor, name) is None for name in READ_FIELDS)):
        gateway.deny()
    row = {name: detail._text_value(gateway, getattr(doc, name, None)) for name in
           ("patient", "patient_name", "company", "service_unit", "status", "appointment_date", "modified")}
    row["appointment_time"] = detail._time_value(gateway, doc.appointment_time)
    item, identity = appointments._reception_appointment(
        gateway, appointment_id, profile, detail=True, strict=True, reception_row=row,
    )
    if (item is None or not identifier(doc.patient)
            or not gateway.native_patient_can_read(doc.patient)):
        gateway.deny()
    if write:
        revision = parse_revision(row["modified"])
        if revision is None or revision != base_modified:
            raise Refused("STALE_VERSION")
        if (doc.status not in detail.ACTION_STATUSES or doc.appointment_for not in detail.APPOINTMENT_FOR_VALUES
                or not identifier(doc.appointment_type)):
            gateway.deny()
    return doc, item, identity


def _link_rows(gateway, field, txt, *, department=None, name=None, profile):
    filters = {}
    if field == "practitioner" and department is not None:
        filters["department"] = department
    if field == "service_unit":
        filters["name"] = ["in", profile["service_units"]]
        filters["company"] = profile["company"]
    if name is not None:
        filters["name"] = name
    return gateway.frappe.get_attr("frappe.desk.search.search_widget")(
        doctype=LINKS[field], txt=txt, filters=filters, reference_doctype=APPOINTMENT,
        link_fieldname=field,
    )


def _master(gateway, context, field, name):
    actor, profile = context
    if field == "service_unit" and name not in profile["service_units"]:
        return None
    return detail._read_document(gateway, actor, LINKS[field], name)


def _label(gateway, actor, field, doc):
    key = "department" if field == "department" else UNIT_TITLE
    if detail._field_readable(gateway, actor, LINKS[field], key, "Data", "") is not None:
        label = getattr(doc, key, None)
        if detail._safe_label(label) and label != "XXXXXXXX":
            return label
    return None


def options(gateway, context, field, txt, department):
    actor, profile = context
    _require_write_fields(gateway, actor, (field,))
    if department is not None and not _master(gateway, context, "department", department):
        gateway.deny()
    practitioner_label = False
    if field == "practitioner":
        queries = gateway.frappe.get_hooks("standard_queries", {}).get(LINKS[field])
        practitioner_label = bool(isinstance(queries, (list, tuple)) and queries
                                  and queries[-1] == PRACTITIONER_QUERY)
    result = {}
    for row in _link_rows(gateway, field, txt, department=department, profile=profile):
        if not isinstance(row, (tuple, list)) or not row or not identifier(row[0]):
            continue
        name = row[0]
        if field == "practitioner":
            # Only the reviewed hook guarantees column 1 isn't a phone or other field.
            label = (_practitioner_label(gateway, row) if practitioner_label else None) or name
        else:
            master = _master(gateway, context, field, name)
            if master is None:
                continue
            label = _label(gateway, actor, field, master) or name
        result[name] = {"id": name, "label": label}
    return {"options": list(result.values())}


def _practitioner_label(gateway, row):
    if len(row) != 3 or not detail._safe_label(row[1]) or row[1] == "XXXXXXXX":
        return None
    meta = gateway.frappe.get_meta(LINKS["practitioner"])
    field = meta.get_field("practitioner_name")
    masks = detail._masked_names(meta)
    if (field is not None and field.fieldtype == "Data" and field.permlevel == 0
            and not getattr(field, "mask", 0) and masks is not None and "practitioner_name" not in masks):
        return row[1]
    return None


def _selection(gateway, context, practitioner, department):
    if department is not None and _master(gateway, context, "department", department) is None:
        gateway.deny()
    rows = _link_rows(gateway, "practitioner", practitioner, name=practitioner,
                      department=department, profile=context[1])
    if not any(isinstance(row, (tuple, list)) and row and row[0] == practitioner for row in rows):
        gateway.deny()


def _count(value):
    if value is None:
        return 0
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise ValueError("invalid native slot data")
    return value


def _time(seconds):
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


VISIT_TIMING_HEADER = "X-Clinic-Visit-Timing"
_UNKNOWN_VISIT_END = object()


def _visit_timing_opt_in(gateway):
    try:
        get_header = getattr(gateway.frappe, "get_request_header", None)
        if not callable(get_header):
            return False
        return get_header(VISIT_TIMING_HEADER) == "1"
    except Exception:
        return False


def _timing_fields(gateway, actor):
    duration = _field(gateway, actor, "duration")
    check_in = _field(gateway, actor, "appointment_based_on_check_in")
    if duration is None or check_in is None:
        return None, None
    return duration, check_in


def _whole_positive_minutes(value):
    if type(value) is int:
        if value <= 0 or value >= 24 * 60:
            return None
        return value
    if type(value) is not float or not isfinite(value):
        return None
    if value <= 0 or value >= 24 * 60 or value != int(value):
        return None
    return int(value)


def _visit_end_time(start, duration, check_in):
    if type(check_in) is bool:
        queue = check_in
    elif type(check_in) is int and check_in in (0, 1):
        queue = bool(check_in)
    else:
        return _UNKNOWN_VISIT_END
    if queue:
        return None
    if callable(duration):
        try:
            duration = duration()
        except Exception:
            return _UNKNOWN_VISIT_END
    minutes = _whole_positive_minutes(duration)
    if minutes is None:
        return _UNKNOWN_VISIT_END
    try:
        start_seconds = _seconds(start)
    except Exception:
        return _UNKNOWN_VISIT_END
    if start_seconds % 60:
        return _UNKNOWN_VISIT_END
    end = start_seconds + minutes * 60
    if end >= 24 * 60 * 60:
        return _UNKNOWN_VISIT_END
    return f"{end // 3600:02d}:{end // 60 % 60:02d}"


def _duration_refetches(field):
    return (
        getattr(field, "fetch_from", None) == "appointment_type.default_duration"
        and not getattr(field, "fetch_if_empty", 0)
    )


def _appointment_type_duration(gateway, doc):
    """Native type duration for opt-in draft availability; None means unknown."""
    try:
        get_duration = getattr(gateway, "native_appointment_type_duration", None)
        if not callable(get_duration):
            return None
        duration = get_duration(getattr(doc, "appointment_type", None))
    except Exception:
        return None
    if type(duration) is not int or duration <= 0:
        return None
    return duration


def _bookable(start, end, maximum, overlap, capacity, booked, day, now):
    if not maximum and day == now.date().isoformat() and start < _seconds(now.time()):
        return False
    occupied, disabled = 0, False
    for booked_day, other, duration, blocked in booked:
        intersects = (not duration and start <= other < end) or (
            start < other + duration * 60 and other < end
        )
        if blocked and intersects:
            return False
        if maximum and booked_day == day:
            occupied += 1
        if intersects:
            if overlap and duration:
                # Desk also counts an overlapping timed booking in a maximum slot.
                occupied += 1
            else:
                disabled = True
    if maximum:
        return occupied < maximum
    return not disabled and (not overlap or occupied < capacity)


def _slots(gateway, context, doc, day, practitioner, department):
    _selection(gateway, context, practitioner, department)
    # Desk passes its persisted appointment, not a draft with proposed links.
    try:
        native = gateway.frappe.get_attr(f"{MODULE}.get_availability_data")(day, practitioner, doc)
    except Exception as exc:
        # Missing schedules, holidays and leave are ordinary native ValidationErrors.
        if type(exc) is getattr(gateway.frappe, "ValidationError", None):
            return {}
        raise

    now = gateway.frappe.utils.now_datetime()
    if not isinstance(now, datetime):
        raise ValueError("native site clock unavailable")
    slots = {}
    for group in native["slot_details"]:
        unit = group.get("service_unit") or None
        master = _master(gateway, context, "service_unit", unit or doc.service_unit)
        if master is None:
            continue
        label = _label(gateway, context[0], "service_unit", master) if unit is not None else None
        capacity = _count(group.get("service_unit_capacity"))
        overlap, tele_conf = group.get("allow_overlap"), group.get("tele_conf")
        booked = []
        for row in group["appointments"]:
            blocked = row.get("type") == "Unavailable"
            if not blocked and row.get("name") == doc.name:
                continue
            booked_day = _date_text(row.get("appointment_date"))
            if (blocked and booked_day > day) or (not blocked and booked_day != day):
                raise ValueError("invalid native occupancy date")
            booked.append((booked_day, _seconds(row.get("appointment_time")), _count(row.get("duration")), blocked))
        for slot in group["avail_slot"]:
            start, end = _seconds(slot.get("from_time")), _seconds(slot.get("to_time"))
            maximum = _count(slot.get("maximum_appointments"))
            if end <= start or not _bookable(start, end, maximum, overlap, capacity, booked, day, now):
                continue
            wire = {"appointment_time": _time(start), "end_time": _time(end),
                    "service_unit": unit, "service_unit_label": label}
            server = {"appointment_based_on_check_in": int(bool(maximum)),
                      "add_video_conferencing": int(bool(not maximum and tele_conf and not capacity)),
                      "duration": _count(slot.get("duration")) or (end - start) / 60}
            key = (wire["appointment_time"], unit)
            candidate = (wire, server)
            slots[key] = candidate if slots.get(key, candidate) == candidate else None
    return {key: slot for key, slot in slots.items() if slot is not None}


def availability(gateway, context, doc, day, practitioner, department):
    slots = _slots(gateway, context, doc, day, practitioner, department)
    if not _visit_timing_opt_in(gateway):
        return {"slots": [wire for wire, _ in slots.values()]}
    duration_field, check_in_field = _timing_fields(gateway, context[0])
    readable = duration_field is not None and check_in_field is not None
    # Installed draft saves refetch appointment_type.default_duration when the
    # duration field has that fetch_from and fetch_if_empty is false. Use the
    # same estimate source once, only after field permissions; denial omits the
    # timed estimate rather than falling back. Saved reschedule results remain
    # authoritative and never read the appointment type.
    refetch = (
        readable
        and _duration_refetches(duration_field)
        and getattr(doc, "docstatus", 0) == 0
    )
    type_duration = _UNKNOWN_VISIT_END

    def duration_for(server):
        nonlocal type_duration
        if refetch:
            if type_duration is _UNKNOWN_VISIT_END:
                type_duration = _appointment_type_duration(gateway, doc)
            return type_duration
        existing = getattr(doc, "duration", None)
        return existing if existing else server.get("duration")

    rows = []
    for wire, server in slots.values():
        row = dict(wire)
        if readable:
            end = _visit_end_time(
                wire["appointment_time"],
                lambda server=server: duration_for(server),
                server.get("appointment_based_on_check_in"),
            )
            if end is not _UNKNOWN_VISIT_END:
                row["visit_end_time"] = end
        rows.append(row)
    return {"slots": rows}


def move_fields(gateway, context, doc, selection):
    fields = dict(selection)
    day = fields["appointment_date"]
    if "practitioner" in fields:
        if _field(gateway, context[0], "duration") is None:
            gateway.deny()
        key = (fields["appointment_time"], fields["service_unit"])
        slot = _slots(gateway, context, doc, day, fields["practitioner"], fields["department"]).get(key)
        if slot is None:
            raise Refused("SLOT_UNAVAILABLE")
        fields.update(slot[1])
        if doc.duration:
            del fields["duration"]
        if fields["service_unit"] is None:
            del fields["service_unit"]
    else:
        field = "department" if "department" in fields else "service_unit"
        if _master(gateway, context, field, fields[field]) is None:
            gateway.deny()
    _require_write_fields(gateway, context[0], fields)
    return fields


def _save(doc, fields):
    for field, value in fields.items():
        setattr(doc, field, value)
    doc.save()


def _native_slot_error(gateway, exc):
    for name in ("OverlapError", "MaximumCapacityError"):
        try:
            if type(exc) is gateway.frappe.get_attr(f"{MODULE}.{name}"):
                return True
        except Exception:
            pass
    return False


def _require_current_patient(gateway, context, doc, identity):
    actor, profile = context
    if profile.get("patient_identity_mode") != "native":
        return
    frappe = gateway.frappe
    try:
        if (frappe.db.db_type == "mariadb" and isinstance(identity, appointments._ReceptionPatientIdentity)
                and identity.name == doc.patient):
            patient = frappe.get_doc("Patient", identity.name, for_update=True)
            if (getattr(patient, "name", None) == identity.name
                    and getattr(patient, "creation", None) == identity.creation):
                permission = frappe.has_permission("Patient", ptype="read", doc=patient, user=actor)
                if type(permission) in (bool, int) and permission == 1:
                    return
    except Exception:
        pass
    gateway.deny()


def _saved_visit_end_time(gateway, actor, saved):
    try:
        duration_field, check_in_field = _timing_fields(gateway, actor)
        if duration_field is None or check_in_field is None:
            return _UNKNOWN_VISIT_END
        return _visit_end_time(
            getattr(saved, "appointment_time", None),
            getattr(saved, "duration", None),
            getattr(saved, "appointment_based_on_check_in", None),
        )
    except Exception:
        return _UNKNOWN_VISIT_END


def write(gateway, context, doc, identity, fields=None):
    """Dispatch once. Verify the authorized postimage before HTTP commit."""
    name, patient, kind, appointment_type = doc.name, doc.patient, doc.appointment_for, doc.appointment_type
    failure = "WRITE_UNCERTAIN"
    if fields is None:
        _require_write_fields(gateway, context[0], ("status",))
    _require_current_patient(gateway, context, doc, identity)
    appointments._require_current_reception_unit(gateway, doc, context[1])
    if fields and "service_unit" in fields and fields["service_unit"] != doc.service_unit:
        destination = SimpleNamespace(service_unit=fields["service_unit"])
        appointments._require_current_reception_unit(gateway, destination, context[1])
    original_revision = parse_revision(detail._text_value(gateway, getattr(doc, "modified", None)))
    try:
        if fields is None:
            gateway.frappe.get_attr(f"{MODULE}.update_status")(name, "Cancelled")
        else:
            try:
                _save(doc, fields)
            except Exception as exc:
                if _native_slot_error(gateway, exc):
                    failure = "SLOT_UNAVAILABLE"
                raise
        saved, item, saved_identity = target(gateway, context, name, lock=True, write=False)
        if (saved.patient != patient or saved_identity != identity
                or saved.appointment_for != kind or saved.appointment_type != appointment_type):
            raise ValueError("native appointment identity changed")
        saved_revision = parse_revision(item["modified"])
        if saved_revision is None or saved_revision == original_revision:
            raise ValueError("native revision not advanced")
        if fields is None:
            if saved.status != "Cancelled":
                raise ValueError("native cancellation not observed")
        else:
            for field in fields.keys() & {"appointment_date", "appointment_time", *LINKS}:
                if field == "department" and fields[field] is None:
                    # Native fetch_if_empty may derive the department from the practitioner.
                    continue
                value = getattr(saved, field, None)
                if field == "appointment_date":
                    value = item[field]
                if field == "appointment_time":
                    value = _time(_seconds(value))
                if (value or None) != fields[field]:
                    raise ValueError("native reschedule not observed")
        result = {key: item[key] for key in ("appointment_id", "modified", "status", "appointment_date", "appointment_time")}
        result["appointment_time"] = _time(_seconds(result["appointment_time"]))
        if fields is not None and kind == "Practitioner" and _visit_timing_opt_in(gateway):
            visit_end = _saved_visit_end_time(gateway, context[0], saved)
            if visit_end is not _UNKNOWN_VISIT_END:
                result["visit_end_time"] = visit_end
        return result
    except Exception:
        # If rollback itself fails, let the request fail and let Frappe clean up.
        gateway.suppress_traceback()
        gateway.rollback()
        raise Refused(failure) from None
