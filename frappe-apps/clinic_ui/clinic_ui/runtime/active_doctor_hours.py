"""Native read and in-place append for active practitioner weekly hours.

Caller owns session, selected workspace, CSRF and single-company authorization.
This module uses native document/list permissions and aggregate safety checks;
no raw SQL, custom locks or Patient reads. Every projection checks document and
field authority before projecting values; every append rechecks the opaque
all-attachment revision, uniqueness, enabled/mode-preserving state, overlap
across all attachments, native permissions and the single-company scope, saves
the schedule in place and verifies exact native readback.
"""

from collections.abc import Mapping
from decimal import Decimal
import hashlib
import json
import math
import re

from clinic_ui.core import doctor_hours
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import staff_access


PRACTITIONER = "Healthcare Practitioner"
ATTACHMENT = "Practitioner Service Unit Schedule"
SCHEDULE = "Practitioner Schedule"
SLOT = "Healthcare Schedule Time Slot"
UNIT = "Healthcare Service Unit"
COMPANY = "Company"

PAGE_SIZE = 20
MAX_PAGE = 50
SCAN_BATCH = 100
MAX_SCAN = 2000
MAX_ATTACHMENTS = 32

_DAYS = doctor_hours._DAYS
_TIME = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")

_PRACTITIONER_READ = {
    "practitioner_name": ("Data", None),
    "status": ("Select", None),
    "practitioner_schedules": ("Table", ATTACHMENT),
}
_PRACTITIONER_SEARCH = {
    "practitioner_name": ("Data", None),
    "status": ("Select", None),
}


class StaleRevision(Exception):
    pass


class IneligibleSchedule(Exception):
    pass


class InvalidSlot(Exception):
    pass


class SearchUnavailable(Exception):
    pass


class ReadbackMismatch(Exception):
    pass


def _value(value, key, default=None):
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _flag(value):
    if value is True or value is False:
        return int(value)
    if type(value) is int and value in (0, 1):
        return value
    raise ValueError("Invalid native flag")


def _minute_text(value):
    try:
        seconds = doctor_hours._seconds(value)
    except Exception as exc:
        raise ValueError("Unsupported time") from exc
    if seconds != seconds.to_integral_value():
        raise ValueError("Unsupported time")
    total = int(seconds)
    if total % 60 or not 0 <= total < 86400:
        raise ValueError("Unsupported time")
    hours, minutes = divmod(total // 60, 60)
    return f"{hours:02d}:{minutes:02d}"


def _duration(value, *, allow_absent=False):
    if value is None:
        if allow_absent:
            return 0.0
        raise ValueError("Invalid duration")
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        or Decimal(str(value)).as_tuple().exponent < -9
    ):
        raise ValueError("Invalid duration")
    return float(value)


def _maximum(value, *, allow_absent=False):
    if value is None:
        if allow_absent:
            return 0
        raise ValueError("Invalid maximum appointments")
    if isinstance(value, bool) or type(value) is not int or value < 0:
        raise ValueError("Invalid maximum appointments")
    return value


def _minutes(text):
    if not isinstance(text, str) or not _TIME.fullmatch(text):
        raise ValueError("Invalid time")
    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)


def _slot_view(row):
    day = _value(row, "day")
    if not isinstance(day, str) or day not in _DAYS:
        raise ValueError("Invalid weekday")
    from_time = _minute_text(_value(row, "from_time"))
    to_time = _minute_text(_value(row, "to_time"))
    start, end = _minutes(from_time), _minutes(to_time)
    duration = _duration(
        _value(row, "duration"), allow_absent=True
    )
    maximum = _maximum(
        _value(row, "maximum_appointments"), allow_absent=True
    )
    if start >= end:
        raise ValueError("Invalid slot interval")
    if maximum > 0 and (duration <= 0 or maximum * duration > end - start):
        raise ValueError("Invalid slot capacity")
    return {
        "day": day,
        "from_time": from_time,
        "to_time": to_time,
        "duration": duration,
        "maximum_appointments": maximum,
    }


def _new_slots(slots, *, legacy=False):
    if not isinstance(slots, list) or not slots:
        raise InvalidSlot("Invalid slots")
    normalized = []
    modes = set()
    intervals = []
    for slot in slots:
        if not isinstance(slot, dict) or set(slot) != set(doctor_hours._FIELDS):
            raise InvalidSlot("Invalid slot fields")
        try:
            day = slot["day"]
            if not isinstance(day, str) or day not in _DAYS:
                raise ValueError("Invalid weekday")
            from_time = slot["from_time"]
            to_time = slot["to_time"]
            start = _minutes(from_time)
            end = _minutes(to_time)
            if start >= end:
                raise ValueError("Invalid slot interval")
            duration = _duration(slot["duration"])
            maximum = _maximum(slot["maximum_appointments"])
            if duration == 0 and maximum == 0:
                mode = "timed"
            elif duration > 0 and maximum > 0 and maximum * duration <= end - start:
                mode = "queue"
            else:
                raise ValueError("Invalid slot interval or capacity")
        except (ValueError, OverflowError, TypeError) as exc:
            raise InvalidSlot("Invalid slot") from exc
        if legacy and mode != "queue":
            raise InvalidSlot("Legacy slot must be a queue slot")
        modes.add(mode)
        normalized.append({
            "day": day,
            "from_time": from_time,
            "to_time": to_time,
            "duration": duration,
            "maximum_appointments": maximum,
        })
        intervals.append((_DAYS.index(day), start, end))
    if len(modes) != 1:
        raise InvalidSlot("Slots must use one mode")
    intervals.sort()
    previous_day = previous_end = None
    for day_index, start, end in intervals:
        if day_index == previous_day:
            if start < previous_end:
                raise InvalidSlot("Overlapping slots")
            previous_end = end
        else:
            previous_day, previous_end = day_index, end
    return normalized


def _native_slot(slot):
    if slot["duration"] == 0 and slot["maximum_appointments"] == 0:
        return {
            "day": slot["day"],
            "from_time": slot["from_time"],
            "to_time": slot["to_time"],
        }
    return dict(slot)


def _slots_from_schedule(schedule):
    rows = getattr(schedule, "time_slots", None)
    if not isinstance(rows, (list, tuple)):
        raise ValueError("Invalid time slots")
    return [_slot_view(row) for row in rows]


def _row_names(schedule):
    names = [_value(row, "name") for row in schedule.time_slots]
    if any(not is_wire_safe_text(name, 140) for name in names) or len(names) != len(set(names)):
        raise ValueError("Invalid time slot identity")
    return names


def _require_permission(frappe, actor, doctype, ptype, *, parent_doctype=None, doc=None):
    if frappe.has_permission(
        doctype, ptype, doc=doc, user=actor, parent_doctype=parent_doctype
    ) is not True:
        raise frappe.PermissionError("Not permitted")


def _check_search_fields(frappe):
    try:
        doctor_hours._check_fields(
            frappe, PRACTITIONER, _PRACTITIONER_SEARCH, "read"
        )
    except frappe.PermissionError:
        raise
    except Exception as exc:
        raise frappe.PermissionError("Field authority unavailable") from exc


def _check_active_fields(frappe, *, write=False):
    try:
        if (frappe.get_meta(ATTACHMENT).istable != 1
                or frappe.get_meta(SLOT).istable != 1):
            raise ValueError("Invalid child table")
        doctor_hours._check_fields(
            frappe, PRACTITIONER, _PRACTITIONER_READ, "read"
        )
        doctor_hours._check_fields(
            frappe, ATTACHMENT, doctor_hours._ATTACHMENT, "read", PRACTITIONER
        )
        doctor_hours._check_fields(
            frappe, SCHEDULE, doctor_hours._SCHEDULE, "read"
        )
        doctor_hours._check_fields(
            frappe, SLOT, doctor_hours._SLOT, "read", SCHEDULE
        )
        doctor_hours._check_fields(
            frappe, UNIT, doctor_hours._UNIT, "read"
        )
        if write:
            doctor_hours._check_fields(
                frappe, SCHEDULE, doctor_hours._SCHEDULE, "write"
            )
            doctor_hours._check_fields(
                frappe, SLOT, doctor_hours._SLOT, "write", SCHEDULE
            )
    except frappe.PermissionError:
        raise
    except Exception as exc:
        raise frappe.PermissionError("Field authority unavailable") from exc


def _require_authority(frappe, actor, *, write=False, search_only=False):
    if not isinstance(actor, str) or not actor or frappe.session.user != actor:
        raise frappe.PermissionError("Not permitted")
    if search_only:
        _require_permission(frappe, actor, PRACTITIONER, "read")
        _check_search_fields(frappe)
        return
    for doctype, ptype, parent in (
        (PRACTITIONER, "read", None),
        (UNIT, "read", None),
        (SCHEDULE, "read", None),
        (COMPANY, "read", None),
        (ATTACHMENT, "read", PRACTITIONER),
        (SLOT, "read", SCHEDULE),
    ):
        _require_permission(
            frappe, actor, doctype, ptype, parent_doctype=parent
        )
    if write:
        _require_permission(frappe, actor, SCHEDULE, "write")
        _require_permission(
            frappe, actor, SLOT, "write", parent_doctype=SCHEDULE
        )
    _check_active_fields(frappe, write=write)


def available(gateway, actor):
    """Bootstrap/session preflight: selected role and native rights, no rows."""
    frappe = gateway.frappe
    _require_authority(frappe, actor, write=True)
    return True


def check_search_authority(gateway):
    frappe = gateway.frappe
    _require_authority(frappe, frappe.session.user, search_only=True)


def _read_doc(frappe, actor, doctype, name, permission="read"):
    if not is_wire_safe_text(name, 140):
        raise frappe.PermissionError("Not permitted")
    try:
        doc = frappe.get_doc(doctype, name)
    except frappe.DoesNotExistError as exc:
        raise frappe.PermissionError("Not permitted") from exc
    if getattr(doc, "name", None) != name:
        raise frappe.PermissionError("Not permitted")
    if frappe.has_permission(
        doctype, permission, doc=doc, user=actor
    ) is not True:
        raise frappe.PermissionError("Not permitted")
    doc.check_permission(permission)
    return doc


def _attachments(practitioner):
    rows = getattr(practitioner, "practitioner_schedules", None)
    if not isinstance(rows, (list, tuple)) or len(rows) > MAX_ATTACHMENTS:
        raise ValueError("Invalid attachments")
    result = []
    names = set()
    previous_idx = 0
    for row in rows:
        schedule = _value(row, "schedule")
        unit = _value(row, "service_unit")
        if not is_wire_safe_text(schedule, 140) or not is_wire_safe_text(unit, 140):
            raise ValueError("Invalid attachment")
        name = _value(row, "name")
        idx = _value(row, "idx")
        if not is_wire_safe_text(name, 140) or name in names:
            raise ValueError("Invalid attachment")
        names.add(name)
        if type(idx) is not int or idx <= previous_idx:
            raise ValueError("Invalid attachment")
        parent = _value(row, "parent")
        parenttype = _value(row, "parenttype")
        parentfield = _value(row, "parentfield")
        if parent != practitioner.name:
            raise ValueError("Invalid attachment")
        if parenttype != PRACTITIONER:
            raise ValueError("Invalid attachment")
        if parentfield != "practitioner_schedules":
            raise ValueError("Invalid attachment")
        result.append({
            "name": name,
            "idx": idx,
            "schedule": schedule,
            "unit": unit,
        })
        previous_idx = idx
    return result


def _uniquely_attached(frappe, attachment):
    # Like the single-company guard: compare opaque counts, never retrieve
    # other parents' rows. A permission-filtered list alone can't prove this.
    filters = {"schedule": attachment["schedule"]}
    count = frappe.db.count(ATTACHMENT, filters)
    return type(count) is int and count == 1 and frappe.db.count(
        ATTACHMENT, {**filters, "name": attachment["name"]}
    ) == 1


def _unit_eligible(unit, company):
    try:
        return (
            getattr(unit, "company", None) == company
            and _flag(getattr(unit, "is_group", None)) == 0
            and _flag(getattr(unit, "allow_appointments", None)) == 1
        )
    except ValueError:
        return False


def _canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    )


def _revision(company, practitioner, raw_attachments, entries):
    payload = {
        "company": company,
        "practitioner": {
            "name": getattr(practitioner, "name", None),
            "modified": str(getattr(practitioner, "modified", None)),
            "status": getattr(practitioner, "status", None),
            "practitioner_name": getattr(practitioner, "practitioner_name", None),
        },
        "attachments": [],
    }
    for raw, entry in zip(raw_attachments, entries, strict=True):
        payload["attachments"].append({
            "attachment": raw,
            "schedule_readable": entry["schedule_readable"],
            "unit_readable": entry["unit_readable"],
            "schedule_modified": entry["schedule_modified"],
            "schedule_label": entry["schedule_label"],
            "disabled": entry["disabled"],
            "allow_video": entry["allow_video"],
            "unique": entry["unique"],
            "unit_eligible": entry["unit_eligible"],
            "row_names": entry["row_names"],
            "slots": entry["slots"] if entry["slots_valid"] else "invalid",
        })
    digest = hashlib.sha256(_canonical(payload).encode("ascii")).hexdigest()
    return digest


def _inspect(gateway, company, practitioner_name, *, write=False):
    frappe = gateway.frappe
    actor = frappe.session.user
    if not isinstance(company, str) or not company:
        raise frappe.PermissionError("Not permitted")
    if staff_access.single_company(gateway) != company:
        raise frappe.PermissionError("Not permitted")
    _require_authority(frappe, actor, write=write)
    practitioner = _read_doc(frappe, actor, PRACTITIONER, practitioner_name, "read")
    if getattr(practitioner, "status", None) != "Active":
        raise frappe.PermissionError("Not permitted")
    display = getattr(practitioner, "practitioner_name", None)
    if not is_wire_safe_text(display, 140):
        raise frappe.PermissionError("Not permitted")
    try:
        raw_attachments = _attachments(practitioner)
    except ValueError as exc:
        raise frappe.PermissionError("Not permitted") from exc
    entries = []
    for raw in raw_attachments:
        entry = {
            "schedule_name": raw["schedule"],
            "unit_name": raw["unit"],
            "schedule_readable": False,
            "unit_readable": False,
            "schedule_modified": None,
            "schedule_label": None,
            "disabled": None,
            "allow_video": None,
            "slots": None,
            "slots_valid": False,
            "row_names": [],
            "unique": False,
            "unit_eligible": False,
            "eligible": False,
        }
        try:
            schedule = _read_doc(
                frappe, actor, SCHEDULE, raw["schedule"], "read"
            )
            entry["schedule_readable"] = True
            entry["schedule_modified"] = str(
                getattr(schedule, "modified", None)
            )
            entry["schedule_label"] = schedule.schedule_name
            if not is_wire_safe_text(entry["schedule_label"], 140):
                raise ValueError("Invalid schedule label")
            entry["disabled"] = _flag(getattr(schedule, "disabled", None))
            entry["allow_video"] = _flag(
                getattr(schedule, "allow_video_conferencing", None)
            )
            slots = _slots_from_schedule(schedule)
            entry["slots"] = slots
            entry["row_names"] = _row_names(schedule)
            entry["slots_valid"] = True
        except frappe.PermissionError:
            entry["schedule_readable"] = False
        except ValueError:
            entry["slots_valid"] = False
        try:
            unit_doc = _read_doc(frappe, actor, UNIT, raw["unit"], "read")
            entry["unit_readable"] = True
            entry["unit_eligible"] = _unit_eligible(unit_doc, company)
        except frappe.PermissionError:
            entry["unit_readable"] = False
        if entry["schedule_readable"]:
            entry["unique"] = _uniquely_attached(frappe, raw)
        entry["eligible"] = (
            entry["schedule_readable"]
            and entry["slots_valid"]
            and entry["unit_readable"]
            and entry["disabled"] == 0
            and entry["unique"]
            and entry["unit_eligible"]
            and bool(entry["slots"])
        )
        entries.append(entry)
    version = _revision(company, practitioner, raw_attachments, entries)
    return {
        "practitioner_name": practitioner_name,
        "display_name": display,
        "attachments": raw_attachments,
        "entries": entries,
        "revision": version,
    }


def _detail_result(snapshot):
    schedules = []
    for entry in snapshot["entries"]:
        if not entry["eligible"]:
            continue
        schedules.append({
            "schedule": entry["schedule_name"],
            "unit": entry["unit_name"],
            "version": snapshot["revision"],
            "slots": [dict(slot) for slot in entry["slots"]],
        })
    return {
        "practitioner": snapshot["practitioner_name"],
        "name": snapshot["display_name"],
        "schedules": schedules,
    }


def search(gateway, query, page):
    frappe = gateway.frappe
    actor = frappe.session.user
    needle = query.casefold()
    start = (page - 1) * PAGE_SIZE
    end = start + PAGE_SIZE
    verified = []
    seen = set()
    offset = 0
    more_unknown = False
    while offset < MAX_SCAN and len(verified) <= end:
        limit = min(SCAN_BATCH, MAX_SCAN - offset)
        kwargs = {
            "filters": {"status": "Active"},
            "fields": ["name", "practitioner_name", "status"],
            "order_by": "practitioner_name asc, name asc",
            "limit_start": offset,
            "limit_page_length": limit,
        }
        if needle:
            literal = (
                query.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            kwargs["or_filters"] = [
                ["name", "like", f"%{literal}%"],
                ["practitioner_name", "like", f"%{literal}%"],
            ]
        rows = frappe.get_list(PRACTITIONER, **kwargs)
        if not isinstance(rows, (list, tuple)) or len(rows) > limit:
            raise SearchUnavailable()
        for row in rows:
            name = _value(row, "name")
            display = _value(row, "practitioner_name")
            if not is_wire_safe_text(name, 140):
                continue
            if name in seen:
                continue
            if needle and not (
                needle in name.casefold()
                or (isinstance(display, str) and needle in display.casefold())
            ):
                continue
            try:
                doc = frappe.get_doc(PRACTITIONER, name)
            except (frappe.DoesNotExistError, frappe.PermissionError):
                continue
            if getattr(doc, "name", None) != name:
                continue
            if getattr(doc, "status", None) != "Active":
                continue
            document_name = getattr(doc, "practitioner_name", None)
            if not is_wire_safe_text(document_name, 140):
                continue
            if needle and not (
                needle in name.casefold()
                or needle in document_name.casefold()
            ):
                continue
            if frappe.has_permission(
                PRACTITIONER, "read", doc=doc, user=actor
            ) is not True:
                continue
            try:
                doc.check_permission("read")
            except frappe.PermissionError:
                continue
            seen.add(name)
            verified.append({"id": name, "name": document_name})
        offset += len(rows)
        if len(rows) < limit:
            more_unknown = False
            break
        more_unknown = True
    if more_unknown and len(verified) <= end:
        raise SearchUnavailable()
    return {
        "page": page,
        "items": verified[start:end],
        "hasNext": len(verified) > end,
    }


def detail(gateway, company, practitioner_name):
    snapshot = _inspect(gateway, company, practitioner_name, write=False)
    return _detail_result(snapshot)


def _slot_intervals(slots):
    return [
        (
            _DAYS.index(slot["day"]),
            _minutes(slot["from_time"]),
            _minutes(slot["to_time"]),
        )
        for slot in slots
    ]


def _check_conflicts(frappe, snapshot, additions):
    existing = []
    for entry in snapshot["entries"]:
        if not entry["schedule_readable"] or not entry["slots_valid"]:
            if not entry["schedule_readable"]:
                raise frappe.PermissionError("Not permitted")
            raise InvalidSlot("Invalid existing schedule")
        existing.extend(entry["slots"])
    existing_by_day = {}
    for day_index, start, end in _slot_intervals(existing):
        existing_by_day.setdefault(day_index, []).append((start, end))
    additions_by_day = {}
    for day_index, start, end in _slot_intervals(additions):
        additions_by_day.setdefault(day_index, []).append((start, end))
    for day_index, new_intervals in additions_by_day.items():
        old_intervals = existing_by_day.get(day_index)
        if not old_intervals:
            continue
        old_intervals.sort()
        new_intervals.sort()
        pointer = 0
        for start, end in new_intervals:
            while (
                pointer < len(old_intervals)
                and old_intervals[pointer][1] <= start
            ):
                pointer += 1
            if (pointer < len(old_intervals)
                    and old_intervals[pointer][0] < end):
                raise InvalidSlot("Overlapping slot")


def _target(frappe, snapshot, schedule_name, unit_name):
    matches = [
        entry for entry in snapshot["entries"]
        if entry["schedule_name"] == schedule_name
        and entry["unit_name"] == unit_name
    ]
    if not matches:
        raise IneligibleSchedule("Schedule is not an attached unit")
    if len(matches) != 1:
        raise IneligibleSchedule("Ambiguous schedule attachment")
    entry = matches[0]
    if not entry["schedule_readable"]:
        raise frappe.PermissionError("Not permitted")
    if not entry["eligible"]:
        raise IneligibleSchedule("Schedule is not editable")
    return entry


def add_slot(
    gateway, company, practitioner_name, schedule_name, unit_name, version,
    slots, *, recheck, legacy=False,
):
    if isinstance(slots, dict):
        slots = [slots]
        legacy = True
    frappe = gateway.frappe
    normalized = _new_slots(slots, legacy=legacy)
    initial = _inspect(gateway, company, practitioner_name, write=True)
    if initial["revision"] != version:
        raise StaleRevision()
    _target(frappe, initial, schedule_name, unit_name)
    _check_conflicts(frappe, initial, normalized)

    recheck()
    fresh = _inspect(gateway, company, practitioner_name, write=True)
    if fresh["revision"] != initial["revision"]:
        raise StaleRevision()
    fresh_target = _target(frappe, fresh, schedule_name, unit_name)
    _check_conflicts(frappe, fresh, normalized)

    schedule = _read_doc(frappe, frappe.session.user, SCHEDULE, schedule_name, "write")
    if (
        getattr(schedule, "name", None) != schedule_name
        or str(getattr(schedule, "modified", None))
        != fresh_target["schedule_modified"]
        or schedule.schedule_name != fresh_target["schedule_label"]
        or _flag(getattr(schedule, "disabled", None)) != 0
        or _flag(getattr(schedule, "allow_video_conferencing", None))
        != fresh_target["allow_video"]
        or _row_names(schedule) != fresh_target["row_names"]
        or _slots_from_schedule(schedule) != fresh_target["slots"]
    ):
        raise StaleRevision()
    for slot in normalized:
        schedule.append("time_slots", _native_slot(slot))
    try:
        schedule.save()
    except frappe.TimestampMismatchError as exc:
        raise StaleRevision() from exc
    try:
        readback = _inspect(gateway, company, practitioner_name)
        readback_target = _target(frappe, readback, schedule_name, unit_name)
        prior_names = fresh_target["row_names"]
        readback_names = readback_target["row_names"]
        if (
            readback["attachments"] != fresh["attachments"]
            or readback_target["slots"] != [*fresh_target["slots"], *normalized]
            or len(readback_names) != len(prior_names) + len(normalized)
            or readback_names[:len(prior_names)] != prior_names
            or readback_target["schedule_label"] != fresh_target["schedule_label"]
            or readback_target["allow_video"] != fresh_target["allow_video"]
            or [entry for entry in fresh["entries"] if entry is not fresh_target]
            != [entry for entry in readback["entries"] if entry is not readback_target]
        ):
            raise ValueError("Saved schedule differs from requested append")
    except Exception as exc:
        raise ReadbackMismatch() from exc
    return _detail_result(readback)
