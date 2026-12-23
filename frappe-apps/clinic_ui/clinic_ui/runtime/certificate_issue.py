"""Native certificate note issuance for one exact saved encounter."""

from datetime import date, datetime
from hashlib import sha256
from html import escape

from clinic_ui.core.certificate_format import validate_config
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import certificate_recipients, doctor_certificates

_NOTE = "Clinical Note"
_ENCOUNTER = "Patient Encounter"
_APPOINTMENT = "Patient Appointment"
_KEYS = {"appointment", "encounter", "format", "config", "license", "opinion", "leaveFrom", "leaveTo"}
_DISPLAY_FIELDS = ("patient_name", "practitioner_name", "encounter_date", "company")


class InvalidInput(ValueError):
    pass


class OperationConflict(Exception):
    pass


def _iso_date(value):
    return type(value) is str and len(value) == 10 and date.fromisoformat(value).isoformat() == value


def validate(payload):
    if not isinstance(payload, dict) or payload.keys() != _KEYS or any(
        type(payload[key]) is not str for key in _KEYS - {"config"}
    ):
        raise InvalidInput
    try:
        config = validate_config(payload["config"])
        start, end = payload["leaveFrom"], payload["leaveTo"]
        leave_valid = (
            _iso_date(start) and _iso_date(end) and start <= end
            if config["kind"] == "leave" else start == end == ""
        )
    except ValueError:
        raise InvalidInput from None
    if (
        config != payload["config"] or not leave_valid
        or any(not is_wire_safe_text(payload[key], 140) for key in ("appointment", "encounter", "format"))
        or any(
            value != "" and (not is_wire_safe_text(value, limit) or len(value.splitlines()) != 1)
            for value, limit in ((payload["license"], 80), (payload["opinion"], 500))
        )
    ):
        raise InvalidInput


def _native_datetime(value):
    raw = str(value)
    try:
        normalized = datetime.fromisoformat(raw)
    except ValueError:
        raise OperationConflict from None
    if normalized.tzinfo is not None or len(raw) <= 10:
        raise OperationConflict
    return normalized


def _number(name, creation):
    created = _native_datetime(creation)
    witness = f"clinic-ui-medical-certificate-issue:v1\0{name}\0{created.isoformat(timespec='microseconds')}"
    return sha256(witness.encode("utf-8")).hexdigest()[:32]


def _note_text(payload, number):
    rows = (
        ("Medical certificate", number),
        ("Print format", payload["format"]),
        ("Medical license", payload["license"]),
        ("Medical opinion", payload["opinion"]),
        ("Leave from", payload["leaveFrom"]),
        ("Leave to", payload["leaveTo"]),
    )
    return "".join(f"<p>{label}: {escape(value, quote=False)}</p>" for label, value in rows if value)


def issue(gateway, actor, context, current, payload):
    from clinic_ui.runtime.certificate_release import release_pdf

    f = gateway.frappe
    name, format_name = payload["encounter"], payload["format"]
    try:
        encounter = gateway._linked_doc(context, name)
    except f.DoesNotExistError:
        raise f.PermissionError from None
    if (
        encounter.name != name or encounter.docstatus != current["docstatus"]
        or not encounter.creation or not encounter.modified
        or str(encounter.modified) != current["modified"] or f.session.user != actor
    ):
        raise f.PermissionError
    encounter_meta = gateway._linked_fields(_ENCOUNTER, _DISPLAY_FIELDS)
    try:
        appointment = f.get_doc(_APPOINTMENT, encounter.appointment)
    except f.DoesNotExistError:
        raise f.PermissionError from None
    appointment.check_permission("read")
    appointment_meta = gateway._linked_fields(_APPOINTMENT, ("patient", "practitioner", "company"))
    for meta in (encounter_meta, appointment_meta):
        field = meta.get_field("company")
        if field is None or field.fieldtype != "Link" or field.options != "Company":
            raise f.PermissionError
    company = encounter.company
    patient, practitioner = encounter.patient_name, encounter.practitioner_name
    if (
        appointment.doctype != _APPOINTMENT
        or not (appointment.name == encounter.appointment == context["appointment"])
        or appointment.patient != encounter.patient or appointment.practitioner != encounter.practitioner
        or not is_wire_safe_text(company, 140) or appointment.company != company
        or not is_wire_safe_text(patient, 140) or not is_wire_safe_text(practitioner, 140)
        or certificate_recipients.single_operating_company(f) is not True
    ):
        raise f.PermissionError

    try:
        item = doctor_certificates.read_format(gateway, actor, format_name)
    except f.DoesNotExistError:
        raise f.PermissionError from None
    if item != {"name": format_name, "config": payload["config"]}:
        raise OperationConflict
    number = _number(name, encounter.creation)
    posted = _native_datetime(f.utils.now_datetime())
    issued, visit = posted.date().isoformat(), str(encounter.encounter_date)
    if not _iso_date(visit):
        raise OperationConflict
    parent = {
        "reference_doc": _ENCOUNTER, "reference_name": name,
        "clinical_note_type": doctor_certificates.CERTIFICATE_TYPE,
    }
    values = {
        **parent, "patient": context["patient"], "practitioner": context["practitioner"],
        "user": actor, "posting_date": posted,
        # Predict only native Text Editor normalization of our authored HTML.
        "note": f.utils.sanitize_html(_note_text(payload, number), linkify=True),
    }
    for permission in ("read", "create", "write"):
        gateway._linked_fields(_NOTE, tuple(values), permission)
    doc = f.get_doc({"doctype": _NOTE, **values})
    doc.check_permission("create")
    # Unreadable legacy names are intentionally outside this lookup; the native PK
    # still guards every issue from this RPC, even if an earlier note isn't readable.
    if f.get_list(_NOTE, filters=parent, fields=["name"], limit_page_length=1):
        raise OperationConflict
    doc.insert(set_name=number)
    saved = f.get_doc(_NOTE, number)
    saved.check_permission("read")
    saved.check_permission("write")
    if (
        saved.doctype != _NOTE or doc.name != number or saved.name != number
        or saved.docstatus != 0 or saved.owner != actor
        or any(getattr(saved, key) != value for key, value in values.items() if key != "posting_date")
        or _native_datetime(saved.posting_date) != posted
    ):
        raise OperationConflict

    release_pdf(
        gateway, note=saved, company=company, format_name=format_name, config=item["config"],
        values={
            "number": number, "issuedDate": issued, "patientName": patient,
            "doctorName": practitioner, "visitDate": visit,
            **{key: payload[key] for key in ("license", "opinion", "leaveFrom", "leaveTo")},
        },
    )
    return number
