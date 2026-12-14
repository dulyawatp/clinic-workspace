"""Read-only, actor-scoped resolution for a restricted Practitioner booking.

The native Healthcare availability function is broader than this contract:
it returns appointment rows used for capacity calculations and does not
scope its response by Company. This adapter checks access before calling it,
uses only the selected service unit's data internally, and returns no booking
rows. Its Patient Appointment conflict query uses actor-scoped ``get_list``
and can miss User-Permission-hidden rows; no privileged lookup is attempted.
This is a preflight, not a reservation or write authorization.

Pinned UAT source (Healthcare v16.6.1, commit
``dda107b26e3a0fe1dbd65c7257371235de054a04``): ordinary Patient Appointment
occupancy is selected with an exact ``appointment_date`` predicate and returns
that field; unavailable rows instead alias ``Practitioner Availability.start_date``
to ``appointment_date`` while the query separately proves its range covers the
requested date. The alias is not itself proof that the row starts on the
requested day.
"""

from datetime import date, datetime, time, timedelta
import re

from clinic_ui.runtime import production_site
from clinic_ui.runtime.restricted_practitioner_booking import (
    BookingContractError,
    normalize_practitioner_booking,
    validate_practitioner_booking_request,
    validate_restricted_timed_booking_candidate,
)


_TIME = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$")
_BOOKING_LINKS = (
    ("Patient", "patient"),
    ("Company", "company"),
    ("Medical Department", "department"),
    ("Healthcare Practitioner", "practitioner"),
)
_PATIENT_APPOINTMENT_READ_LIMIT = 500


def _native_availability(appointment_date, practitioner, appointment):
    """Invoke Healthcare's installed, read-only availability function."""
    from healthcare.healthcare.doctype.patient_appointment.patient_appointment import (
        get_availability_data,
    )

    return get_availability_data(appointment_date, practitioner, appointment)


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _seconds(value):
    if isinstance(value, time):
        parsed = value
    elif isinstance(value, timedelta):
        seconds = value.total_seconds()
        if seconds < 0 or seconds >= 24 * 60 * 60 or seconds != int(seconds):
            raise BookingContractError("malformed native slot time")
        return int(seconds)
    elif isinstance(value, str) and _TIME.fullmatch(value):
        parsed = datetime.strptime(value, "%H:%M:%S" if len(value) == 8 else "%H:%M")
    else:
        raise BookingContractError("malformed native slot time")
    return parsed.hour * 3600 + parsed.minute * 60 + parsed.second


def _date_text(value):
    if isinstance(value, datetime):
        raise BookingContractError("malformed native occupancy date")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            normalized = date.fromisoformat(value).isoformat()
        except ValueError:
            pass
        else:
            if normalized == value:
                return normalized
    raise BookingContractError("malformed native occupancy date")


def _time_text(value):
    seconds = _seconds(value)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _number(value, *, default=None):
    if value is None and default is not None:
        return default
    if type(value) is int and value >= 0:
        return value
    raise BookingContractError("malformed native availability count")


def _service_unit_context(gateway, service_unit, company):
    try:
        if gateway.native_doctype_can_read("Healthcare Service Unit", service_unit) is not True:
            raise BookingContractError("service unit is not readable")
        unit = gateway.frappe.get_doc("Healthcare Service Unit", service_unit)
    except BookingContractError:
        raise
    except Exception:
        raise BookingContractError("service unit context is unavailable") from None
    allow_appointments = getattr(unit, "allow_appointments", None)
    if (
        unit is None
        or getattr(unit, "name", None) != service_unit
        or getattr(unit, "company", None) != company
        or not (allow_appointments is True or type(allow_appointments) is int and allow_appointments == 1)
    ):
        raise BookingContractError("service unit is outside the requested booking scope")


def _bookable_candidate(group, slot, appointment_date, now):
    start = _seconds(slot.get("from_time"))
    end = _seconds(slot.get("to_time"))
    if end <= start:
        raise BookingContractError("invalid native slot range")

    maximum = _number(slot.get("maximum_appointments"), default=0)
    capacity = _number(group.get("service_unit_capacity"), default=0)
    overlap = group.get("allow_overlap")
    tele_conf = group.get("tele_conf")
    if type(overlap) is not int or overlap not in (0, 1):
        raise BookingContractError("malformed native overlap policy")
    if type(tele_conf) is not int or tele_conf not in (0, 1):
        raise BookingContractError("malformed native conferencing policy")

    slot_duration = slot.get("duration")
    if maximum:
        duration = _number(slot_duration)
        if duration <= 0:
            raise BookingContractError("missing native maximum-slot duration")
    else:
        span = end - start
        if span % 60:
            raise BookingContractError("native slot duration is not whole minutes")
        duration = span // 60
    if duration <= 0:
        raise BookingContractError("invalid native slot duration")

    disabled = appointment_date == now.date().isoformat() and start <= (
        now.hour * 3600 + now.minute * 60 + now.second
    )
    count = 0
    unavailable = False
    appointments = group.get("appointments")
    if not isinstance(appointments, (list, tuple)):
        raise BookingContractError("native appointment occupancy is unavailable")
    for booked in appointments:
        if not isinstance(booked, dict):
            raise BookingContractError("malformed native appointment occupancy")
        booked_date = _date_text(booked.get("appointment_date"))
        if booked.get("type") == "Unavailable":
            # The source aliases Practitioner Availability.start_date to this
            # field; its query, not the returned row, proves the range covers
            # appointment_date. A later start contradicts that query.
            if booked_date > appointment_date:
                raise BookingContractError("unavailability date conflicts with query")
        elif booked_date != appointment_date:
            # Ordinary appointments are selected by an exact date predicate.
            raise BookingContractError("appointment date conflicts with query")
        booked_start = _seconds(booked.get("appointment_time"))
        booked_duration = _number(booked.get("duration"), default=0)
        if maximum and booked_date == appointment_date:
            count += 1
        if start < end and booked_start >= start and booked_start < end and booked_duration == 0:
            disabled = True
        if start < booked_start + booked_duration * 60 and end > booked_start:
            if not overlap:
                disabled = True
            else:
                unavailable = unavailable or booked.get("type") == "Unavailable"
                count += 1
        if overlap and count >= capacity:
            disabled = True

    if unavailable and overlap and capacity > 1:
        disabled = True
    if maximum:
        disabled = disabled or count >= maximum or unavailable
    if disabled:
        return None

    service_unit = group.get("service_unit")
    if not _text(service_unit):
        raise BookingContractError("native availability omitted service unit")
    return {
        "appointment_time": _time_text(slot["from_time"]),
        "end_time": _time_text(slot["to_time"]),
        "duration": duration,
        "service_unit": service_unit,
        "appointment_based_on_check_in": 1 if maximum else 0,
        "add_video_conferencing": 1 if not maximum and tele_conf and not capacity else 0,
    }


def _patient_has_overlap(gateway, patient, appointment_date, candidate):
    """Preflight native patient overlap using actor-scoped ``get_list``.

    User Permission filtering may hide conflicting rows. Native insert
    validation remains final; this method does not use a privileged lookup.
    """
    start = _seconds(candidate["appointment_time"])
    end = start + candidate["duration"] * 60
    try:
        appointments = gateway.frappe.get_list(
            "Patient Appointment",
            filters={
                "patient": patient,
                "appointment_date": appointment_date,
                "status": ["not in", ["Closed", "Cancelled"]],
            },
            fields=["name", "appointment_time", "duration", "status"],
            limit_page_length=_PATIENT_APPOINTMENT_READ_LIMIT,
        )
    except Exception:
        raise BookingContractError("patient appointment scope is unavailable") from None
    if (
        not isinstance(appointments, (list, tuple))
        or len(appointments) >= _PATIENT_APPOINTMENT_READ_LIMIT
    ):
        raise BookingContractError("patient appointment scope is incomplete")
    for existing in appointments:
        if not isinstance(existing, dict):
            raise BookingContractError("patient appointment scope is malformed")
        existing_start = _seconds(existing.get("appointment_time"))
        duration = _number(existing.get("duration"), default=0)
        existing_end = existing_start + duration * 60
        if (
            existing_start == start
            or start < existing_end and existing_start < end
        ):
            return True
    return False


def _resolve_practitioner_booking_availability(
    gateway, request, *, expected_actor, expected_site
):
    """Resolve a native slot and its matching server-side policy evidence.

    ``expected_actor`` and ``expected_site`` must be bound by a future trusted
    authorization layer. This function checks them against the live request
    context, but does not itself grant the restricted role or authorize writes.
    The result is a point-in-time preflight, not a reservation.
    """
    client = validate_practitioner_booking_request(request)
    frappe = gateway.frappe
    actor = getattr(getattr(frappe, "session", None), "user", None)
    local = getattr(frappe, "local", None)
    site = getattr(local, "site", None)
    if (
        not _text(expected_actor)
        or actor != expected_actor
        or not _text(expected_site)
        or site != expected_site
    ):
        raise BookingContractError("actor or site context changed")
    try:
        if production_site.enrolled(frappe, expected_site, frappe.conf) is not True:
            raise BookingContractError("site is not enrolled")
    except BookingContractError:
        raise
    except Exception:
        raise BookingContractError("site enrollment is unavailable") from None

    try:
        today = gateway.site_today()
        if (
            not isinstance(today, str)
            or date.fromisoformat(today).isoformat() != today
            or client["appointment_date"] < today
        ):
            raise BookingContractError("appointment date is not current")
        for doctype, key in _BOOKING_LINKS:
            if gateway.native_doctype_can_read(doctype, client[key]) is not True:
                raise BookingContractError("booking link is not readable")
        if gateway.native_doctype_can_read("Patient Appointment", None) is not True:
            raise BookingContractError("native appointment read is not available")
        patient = frappe.get_doc("Patient", client["patient"])
        if (
            getattr(patient, "name", None) != client["patient"]
            or getattr(patient, "status", None) != "Active"
        ):
            raise BookingContractError("patient is not active")
        appointment_type = gateway.native_appointment_type_contract(
            client["appointment_type"]
        )
        if (
            not isinstance(appointment_type, dict)
            or appointment_type.get("appointment_type") != client["appointment_type"]
            or appointment_type.get("allow_booking_for") != "Practitioner"
            or type(appointment_type.get("default_duration")) is not int
            or appointment_type["default_duration"] <= 0
        ):
            raise BookingContractError("appointment type is not Practitioner-enabled")
        practitioner = frappe.get_doc(
            "Healthcare Practitioner", client["practitioner"]
        )
        if (
            getattr(practitioner, "name", None) != client["practitioner"]
            or getattr(practitioner, "department", None) != client["department"]
        ):
            raise BookingContractError("practitioner department does not match")
        requested_unit = client["slot"]["service_unit"]
        _service_unit_context(gateway, requested_unit, client["company"])
        now = frappe.utils.now_datetime()
        if not isinstance(now, datetime):
            raise BookingContractError("site clock is unavailable")
    except BookingContractError:
        raise
    except Exception:
        raise BookingContractError("native booking context is unavailable") from None

    if getattr(getattr(frappe, "session", None), "user", None) != expected_actor:
        raise BookingContractError("actor changed before availability query")
    appointment = {
        "doctype": "Patient Appointment",
        "__islocal": 1,
        "appointment_for": "Practitioner",
        "patient": client["patient"],
        "company": client["company"],
        "department": client["department"],
        "appointment_type": client["appointment_type"],
    }
    try:
        result = _native_availability(
            client["appointment_date"], client["practitioner"], appointment
        )
    except Exception:
        raise BookingContractError("native availability is unavailable") from None
    if getattr(getattr(frappe, "session", None), "user", None) != expected_actor:
        raise BookingContractError("actor changed during availability query")
    if not isinstance(result, dict) or not isinstance(result.get("slot_details"), (list, tuple)):
        raise BookingContractError("native availability response is malformed")

    matches = []
    for availability_group in result["slot_details"]:
        if not isinstance(availability_group, dict):
            raise BookingContractError("native availability group is malformed")
        if availability_group.get("service_unit") != requested_unit:
            continue
        slots = availability_group.get("avail_slot")
        if not isinstance(slots, (list, tuple)):
            raise BookingContractError("native slot list is malformed")
        for slot in slots:
            if not isinstance(slot, dict):
                raise BookingContractError("native slot is malformed")
            candidate = _bookable_candidate(
                availability_group, slot, client["appointment_date"], now
            )
            if candidate is not None and candidate == client["slot"]:
                matches.append((candidate, availability_group, slot))
    if len(matches) != 1:
        raise BookingContractError("requested slot is stale, unavailable, or ambiguous")
    candidate, group, source_slot = matches[0]
    normalized = normalize_practitioner_booking(
        request, authoritative_slot=candidate
    )
    if "maximum_appointments" in source_slot:
        maximum_appointments = source_slot["maximum_appointments"]
    elif group.get("slot_name") == "Practitioner Availability":
        # This native branch generates fixed-duration timed slots from
        # Appointment Type.default_duration and has no per-slot maximum field.
        maximum_appointments = 0
    else:
        maximum_appointments = None
    schedule_policy = {
        "maximum_appointments": maximum_appointments,
        "allow_overlap": group["allow_overlap"],
        "service_unit_capacity": group.get("service_unit_capacity"),
        "tele_conf": group["tele_conf"],
    }
    if getattr(getattr(frappe, "session", None), "user", None) != expected_actor:
        raise BookingContractError("actor changed before patient-conflict check")
    if _patient_has_overlap(
        gateway, client["patient"], client["appointment_date"], candidate
    ):
        raise BookingContractError("patient already has an overlapping appointment")
    if getattr(getattr(frappe, "session", None), "user", None) != expected_actor:
        raise BookingContractError("actor changed during patient-conflict check")
    return normalized, candidate, schedule_policy, appointment_type


def resolve_practitioner_booking_slot(
    gateway, request, *, expected_actor, expected_site
):
    """General availability preflight; not proof of restricted insert eligibility."""
    normalized, _, _, _ = _resolve_practitioner_booking_availability(
        gateway, request, expected_actor=expected_actor, expected_site=expected_site
    )
    return normalized


def resolve_restricted_timed_practitioner_booking_candidate(
    gateway, request, *, expected_actor, expected_site
):
    """Resolve the initial timed, non-overlap candidate mode only.

    Unsupported availability modes remain representable by the general
    preflight, but are not returned as restricted insert candidates.
    """
    _, authoritative_slot, schedule_policy, appointment_type = (
        _resolve_practitioner_booking_availability(
            gateway,
            request,
            expected_actor=expected_actor,
            expected_site=expected_site,
        )
    )
    return validate_restricted_timed_booking_candidate(
        request,
        authoritative_slot=authoritative_slot,
        appointment_type_contract=appointment_type,
        schedule_policy=schedule_policy,
    )
