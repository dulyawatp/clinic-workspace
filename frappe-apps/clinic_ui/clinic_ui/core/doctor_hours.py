"""Native draft doctor hours; caller owns authorization and transaction."""

import math
import re
from datetime import time, timedelta
from decimal import Decimal


_DAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
_FIELDS = {"day", "from_time", "to_time", "duration", "maximum_appointments"}
_TIME = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")

# Field type and table/link targets are part of the authority boundary. A site
# customization that changes their meaning must not silently widen this lane.
_PRACTITIONER = {
    "status": ("Select", None), "user_id": ("Link", "User"),
    "practitioner_schedules": ("Table", "Practitioner Service Unit Schedule"),
}
_DEPARTMENT_LINK = {"department": ("Link", "Medical Department")}
_UNIT = {
    "company": ("Link", "Company"), "is_group": ("Check", None),
    "allow_appointments": ("Check", None),
}
_SCHEDULE = {
    "schedule_name": ("Data", None), "disabled": ("Check", None),
    "allow_video_conferencing": ("Check", None),
    "time_slots": ("Table", "Healthcare Schedule Time Slot"),
}
_ATTACHMENT = {"schedule": ("Link", "Practitioner Schedule"),
               "service_unit": ("Link", "Healthcare Service Unit")}
_SLOT = {
    "day": ("Select", None), "from_time": ("Time", None), "to_time": ("Time", None),
    "duration": ("Float", None), "maximum_appointments": ("Int", None),
}


def _check_fields(frappe, doctype, fields, access, parenttype=None, *, staging=False, insert=False):
    """Check actual DocFields using native Meta and child parent context."""
    try:
        meta = frappe.get_meta(doctype)
        context = {"parenttype": parenttype} if parenttype else {}
        levels = meta.get_permlevel_access(access, user=frappe.session.user, **context)
        masks = meta.get_masked_fields(**context)
        if staging and (
            not isinstance(levels, (list, tuple))
            or any(type(level) is not int or level < 0 for level in levels)
            or not isinstance(masks, list)
            or any(not isinstance(getattr(mask, "fieldname", None), str)
                   or meta.get_field(mask.fieldname) is None for mask in masks)
        ):
            raise ValueError("Invalid field permission metadata")
        levels = set(levels)
        if masks is None:
            raise ValueError("Missing field masks")
        masked = {getattr(field, "fieldname", None) for field in masks}
        for name, (fieldtype, options) in fields.items():
            field = meta.get_field(name)
            if (field is None or field.fieldtype != fieldtype
                    or (options is not None and field.options != options)
                    or (staging and (type(field.permlevel) is not int or field.permlevel < 0))
                    or (field.permlevel not in levels and not (insert and field.permlevel == 0))
                    or name in masked):
                raise ValueError("Field authority unavailable")
    except Exception as exc:
        raise frappe.PermissionError("Field authority unavailable") from exc


def _check_read_fields(frappe, *, staging=False):
    for doctype, fields, parent in (
        ("Healthcare Practitioner", _PRACTITIONER, None),
        ("Healthcare Service Unit", _UNIT, None),
        ("Practitioner Schedule", _SCHEDULE, None),
        ("Practitioner Service Unit Schedule", _ATTACHMENT, "Healthcare Practitioner"),
        ("Healthcare Schedule Time Slot", _SLOT, "Practitioner Schedule"),
    ):
        _check_fields(frappe, doctype, fields, "read", parent, staging=staging)


def check_field_authority(frappe, write=False):
    """Fail closed before querying or writing any scoped native fields."""
    _check_read_fields(frappe)
    if write:
        for doctype, fields, parent in (
            ("Healthcare Practitioner", {"practitioner_schedules": _PRACTITIONER["practitioner_schedules"]}, None),
            ("Practitioner Schedule", _SCHEDULE, None),
            ("Practitioner Service Unit Schedule", _ATTACHMENT, "Healthcare Practitioner"),
            ("Healthcare Schedule Time Slot", _SLOT, "Practitioner Schedule"),
        ):
            _check_fields(frappe, doctype, fields, "write", parent)


def check_staging_field_authority(frappe):
    """Require Write on the attachment; native insert covers new schedule level 0."""
    _check_read_fields(frappe, staging=True)
    _check_fields(frappe, "Healthcare Practitioner", _DEPARTMENT_LINK, "read", staging=True)
    for doctype, fields, parent, insert in (
        ("Healthcare Practitioner", {"practitioner_schedules": _PRACTITIONER["practitioner_schedules"]}, None, False),
        ("Practitioner Service Unit Schedule", _ATTACHMENT, "Healthcare Practitioner", False),
        ("Practitioner Schedule", _SCHEDULE, None, True),
        ("Healthcare Schedule Time Slot", _SLOT, "Practitioner Schedule", True),
    ):
        _check_fields(frappe, doctype, fields, "write", parent, staging=True, insert=insert)


def _seconds(value):
    if isinstance(value, timedelta):
        return Decimal(str(value.total_seconds()))
    if isinstance(value, time):
        return Decimal(value.hour * 3600 + value.minute * 60 + value.second) + Decimal(value.microsecond) / 1000000
    if isinstance(value, str):
        parts = value.split(":")
        if len(parts) in (2, 3):
            return Decimal(parts[0]) * 3600 + Decimal(parts[1]) * 60 + (Decimal(parts[2]) if len(parts) == 3 else 0)
    raise ValueError("Unexpected stored time")


def _assert_readback(frappe, practitioner_name, schedule_name, unit_name, slots, department):
    # get_doc reloads from the database; for_update avoids a stale snapshot.
    schedule = frappe.get_doc("Practitioner Schedule", schedule_name, for_update=True)
    practitioner = frappe.get_doc("Healthcare Practitioner", practitioner_name, for_update=True)
    schedule.check_permission("read")
    practitioner.check_permission("read")
    if (schedule.name != schedule_name or schedule.schedule_name != schedule_name
            or schedule.disabled != 1 or schedule.allow_video_conferencing != 0
            or practitioner.name != practitioner_name or practitioner.department != department
            or practitioner.status != "Disabled" or practitioner.user_id
            or len(practitioner.practitioner_schedules) != 1
            or practitioner.practitioner_schedules[0].schedule != schedule_name
            or practitioner.practitioner_schedules[0].service_unit != unit_name
            or len(schedule.time_slots) != len(slots)):
        raise ValueError("Native readback mismatch")
    for actual, expected in zip(schedule.time_slots, slots):
        if (actual.day != expected["day"]
                or _seconds(actual.from_time) != _seconds(expected["from_time"])
                or _seconds(actual.to_time) != _seconds(expected["to_time"])
                or Decimal(str(actual.duration)) != Decimal(str(expected["duration"]))
                or actual.maximum_appointments != expected["maximum_appointments"]):
            raise ValueError("Native slot readback mismatch")
    return practitioner


def _time(value):
    match = _TIME.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("Invalid time")
    return int(match[1]) * 60 + int(match[2])


def validate_slots(slots):
    """Validate bounded, weekday-ordered, nonoverlapping native slot inputs."""
    if not isinstance(slots, list) or not 1 <= len(slots) <= 56:
        raise ValueError("Invalid slots")
    previous_day, previous_end = -1, 0
    for slot in slots:
        if not isinstance(slot, dict) or set(slot) != _FIELDS:
            raise ValueError("Invalid slot fields")
        if not isinstance(slot["day"], str) or slot["day"] not in _DAYS:
            raise ValueError("Invalid weekday")
        day = _DAYS.index(slot["day"])
        start, end = _time(slot["from_time"]), _time(slot["to_time"])
        duration, maximum = slot["duration"], slot["maximum_appointments"]
        if (
            day < previous_day or (day == previous_day and start < previous_end)
            or start >= end
            or isinstance(duration, bool) or not isinstance(duration, (int, float))
            or not math.isfinite(duration) or duration <= 0
            or Decimal(str(duration)).as_tuple().exponent < -9
            or isinstance(maximum, bool) or not isinstance(maximum, int)
            or maximum <= 0 or maximum * duration > end - start
        ):
            raise ValueError("Invalid slot interval or capacity")
        previous_day, previous_end = day, end


def eligible_practitioner(doc):
    return doc.status == "Disabled" and not doc.user_id and not doc.practitioner_schedules


def eligible_unit(doc, company):
    return not doc.is_group and bool(doc.allow_appointments) and doc.company == company


def exact_doc(frappe, doctype, name, *, lock=False):
    try:
        doc = frappe.get_doc(doctype, name, for_update=lock)
    except frappe.DoesNotExistError as exc:
        raise frappe.PermissionError from exc
    if doc.name != name:
        raise frappe.PermissionError
    return doc


def _native_allowed(frappe, doctype, access, doc):
    # The public wrapper is silent by default (throw=False); it has no
    # print_logs keyword, which only the underlying permissions function takes.
    return frappe.has_permission(
        doctype, access, doc=doc, user=frappe.session.user,
    ) is True


def practitioner_stage_allowed(frappe, doc, *, lock=False):
    if not (_native_allowed(frappe, "Healthcare Practitioner", "read", doc)
            and _native_allowed(frappe, "Healthcare Practitioner", "write", doc)):
        return False
    department = getattr(doc, "department", None)
    if not isinstance(department, str) or not department or department != department.strip():
        return False
    # Native practitioner permission does not scope its department link.
    try:
        target = exact_doc(frappe, "Medical Department", department, lock=lock)
    except frappe.PermissionError:
        return False
    return _native_allowed(frappe, "Medical Department", "read", target)


def unit_read_allowed(frappe, unit):
    return _native_allowed(frappe, "Healthcare Service Unit", "read", unit)


def stage_hours(gateway, practitioner_name, expected_modified, service_unit_name, company, slots, *, recheck):
    """Insert disabled schedule and attach it; exceptions must cause rollback."""
    frappe = gateway.frappe
    validate_slots(slots)
    connection = frappe.db._conn
    actor = (frappe.session.user, frappe.session.sid)
    practitioner = exact_doc(frappe, "Healthcare Practitioner", practitioner_name, lock=True)
    unit = exact_doc(frappe, "Healthcare Service Unit", service_unit_name, lock=True)
    recheck(connection, practitioner, unit)
    if not practitioner_stage_allowed(frappe, practitioner, lock=True) or not unit_read_allowed(frappe, unit):
        raise frappe.PermissionError
    if str(practitioner.modified) != expected_modified or not eligible_practitioner(practitioner):
        raise StalePractitioner()
    if not eligible_unit(unit, company):
        raise IneligibleServiceUnit()
    if frappe.db._conn is not connection or (frappe.session.user, frappe.session.sid) != actor:
        raise frappe.PermissionError
    department = practitioner.department
    schedule = gateway.owner_doctor_stage_schedule(practitioner, unit, slots)
    practitioner = _assert_readback(frappe, practitioner_name, schedule.name, service_unit_name, slots, department)
    if frappe.db._conn is not connection:
        raise ValueError("Native write connection changed")
    return {"practitioner": practitioner.name, "version": str(practitioner.modified), "schedule": schedule.name}


class StalePractitioner(Exception):
    pass


class IneligibleServiceUnit(Exception):
    pass
