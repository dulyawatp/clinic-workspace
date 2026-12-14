"""Pure input contract for a future restricted Practitioner booking lane.

This module does not authorize or perform native inserts. Trusted integrations
must independently establish actor, site, practitioner eligibility and safe
effects before using the normalized values.
"""

from datetime import date, datetime
import re


class BookingContractError(ValueError):
    """The request is not the reviewed Practitioner booking shape."""


_CONTEXT_FIELDS = frozenset(
    {"patient", "company", "department", "appointment_type"}
)
_REQUEST_FIELDS = _CONTEXT_FIELDS | frozenset(
    {"practitioner", "appointment_date", "slot", "duration"}
)
_SLOT_FIELDS = frozenset(
    {
        "appointment_time",
        "end_time",
        "duration",
        "service_unit",
        "appointment_based_on_check_in",
        "add_video_conferencing",
    }
)
_TIME = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$")


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _duration(value):
    return type(value) is int and 1 <= value <= 480


def _seconds(value):
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        raise BookingContractError("invalid slot time")
    parsed = datetime.strptime(value, "%H:%M:%S" if len(value) == 8 else "%H:%M")
    return parsed.hour * 3600 + parsed.minute * 60 + parsed.second


def _valid_slot(slot):
    return (
        isinstance(slot, dict)
        and set(slot) == _SLOT_FIELDS
        and isinstance(slot.get("appointment_time"), str)
        and _TIME.fullmatch(slot["appointment_time"])
        and isinstance(slot.get("end_time"), str)
        and _TIME.fullmatch(slot["end_time"])
        and _text(slot.get("service_unit"))
        and _duration(slot.get("duration"))
        and type(slot.get("appointment_based_on_check_in")) is int
        and slot["appointment_based_on_check_in"] in (0, 1)
        and type(slot.get("add_video_conferencing")) is int
        and slot["add_video_conferencing"] in (0, 1)
    )


def validate_practitioner_booking_request(request):
    """Validate the client request shape without trusting its selected slot."""
    if not isinstance(request, dict) or set(request) - _REQUEST_FIELDS:
        raise BookingContractError("unexpected request fields")
    required = _CONTEXT_FIELDS | {"practitioner", "appointment_date", "slot"}
    if not required.issubset(request) or not _CONTEXT_FIELDS.issubset(request):
        raise BookingContractError("missing request fields")
    if any(not _text(request.get(field)) for field in (
        *_CONTEXT_FIELDS, "practitioner"
    )):
        raise BookingContractError("invalid linked value")
    try:
        if not isinstance(request["appointment_date"], str):
            raise ValueError
        date.fromisoformat(request["appointment_date"])
        if date.fromisoformat(request["appointment_date"]).isoformat() != request["appointment_date"]:
            raise ValueError
    except (TypeError, ValueError):
        raise BookingContractError("invalid appointment date") from None

    slot = request["slot"]
    if not _valid_slot(slot):
        raise BookingContractError("invalid slot")
    duration = request["duration"] if "duration" in request else slot["duration"]
    if not _duration(duration):
        raise BookingContractError("invalid duration")
    return {
        "patient": request["patient"],
        "company": request["company"],
        "department": request["department"],
        "appointment_type": request["appointment_type"],
        "practitioner": request["practitioner"],
        "appointment_date": request["appointment_date"],
        "slot": dict(slot),
        "duration": duration,
    }


def normalize_practitioner_booking(request, *, authoritative_slot=None):
    """Normalize general preflight data without claiming insert eligibility."""
    validated = validate_practitioner_booking_request(request)
    slot = validated["slot"]
    if not _valid_slot(authoritative_slot):
        raise BookingContractError("invalid authoritative slot")
    if slot != authoritative_slot:
        raise BookingContractError("slot does not match authoritative availability")

    duration = validated["duration"]
    if duration != authoritative_slot["duration"]:
        raise BookingContractError("invalid duration")
    return {
        "patient": validated["patient"],
        "company": validated["company"],
        "department": validated["department"],
        "appointment_type": validated["appointment_type"],
        "practitioner": validated["practitioner"],
        "appointment_date": validated["appointment_date"],
        "appointment_for": "Practitioner",
        "appointment_time": slot["appointment_time"],
        "duration": duration,
        "service_unit": slot["service_unit"],
        "appointment_based_on_check_in": slot["appointment_based_on_check_in"],
        "add_video_conferencing": slot["add_video_conferencing"],
    }


def validate_restricted_timed_booking_candidate(
    request,
    *,
    authoritative_slot,
    appointment_type_contract,
    schedule_policy,
):
    """Validate only the initial timed, non-overlap insert-candidate mode.

    This is narrower than ``normalize_practitioner_booking``: it requires
    native schedule evidence and a reviewed Appointment Type default duration.
    The result is still only candidate input; native insert and its controller
    lifecycle are not performed here.
    """
    normalized = validate_practitioner_booking_request(request)
    if not _valid_slot(authoritative_slot) or normalized["slot"] != authoritative_slot:
        raise BookingContractError("slot does not match authoritative availability")

    if (
        not isinstance(appointment_type_contract, dict)
        or appointment_type_contract.get("appointment_type") != normalized["appointment_type"]
        or appointment_type_contract.get("allow_booking_for") != "Practitioner"
        or type(appointment_type_contract.get("default_duration")) is not int
        or appointment_type_contract["default_duration"] <= 0
    ):
        raise BookingContractError("appointment type is not eligible")
    default_duration = appointment_type_contract["default_duration"]

    expected_policy_fields = {
        "maximum_appointments",
        "allow_overlap",
        "service_unit_capacity",
        "tele_conf",
    }
    if not isinstance(schedule_policy, dict) or set(schedule_policy) != expected_policy_fields:
        raise BookingContractError("native schedule policy is incomplete")
    maximum = schedule_policy["maximum_appointments"]
    overlap = schedule_policy["allow_overlap"]
    capacity = schedule_policy["service_unit_capacity"]
    tele_conf = schedule_policy["tele_conf"]
    if (
        type(maximum) is not int
        or maximum != 0
        or type(overlap) is not int
        or overlap != 0
        or type(capacity) is not int
        or capacity != 0
        or type(tele_conf) is not int
        or tele_conf != 0
        or authoritative_slot["appointment_based_on_check_in"] != 0
        or authoritative_slot["add_video_conferencing"] != 0
    ):
        raise BookingContractError("schedule mode is not supported for restricted booking")

    start = _seconds(authoritative_slot["appointment_time"])
    end = _seconds(authoritative_slot["end_time"])
    duration = authoritative_slot["duration"]
    if (
        end <= start
        or end - start != duration * 60
        or duration != default_duration
        or normalized["duration"] != default_duration
    ):
        raise BookingContractError("slot duration does not match native defaults")

    return normalize_practitioner_booking(
        request, authoritative_slot=authoritative_slot
    )
