"""JSON POST contract for enrolled Reception appointment changes."""

from datetime import date
import re

from clinic_ui.core import appointment_write
from clinic_ui.core.text import is_valid_text
from clinic_ui.runtime import reception_appointment_actions as actions

TARGET_KEYS = {"appointment_id", "base_modified"}
PRACTITIONER_KEYS = {"practitioner", "department"}
MOVE_KEYS = {
    "Practitioner": PRACTITIONER_KEYS | {"appointment_time", "service_unit"},
    "Department": {"department"},
    "Service Unit": {"service_unit"},
}
TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?")


def _check(condition):
    if not condition:
        raise actions.Refused("VALIDATION")


def _keys(body, keys):
    _check(body.keys() == TARGET_KEYS | keys)


def _destination_date(gateway, body):
    value = body.get("appointment_date")
    _check(isinstance(value, str))
    try:
        valid = date.fromisoformat(value).isoformat() == value
    except ValueError:
        valid = False
    _check(valid)
    today = gateway.site_today()
    if today is None:
        gateway.deny()
    _check(value >= today)
    return value


def _practitioner(body):
    practitioner, department = body["practitioner"], body["department"]
    _check(actions.identifier(practitioner))
    _check(department is None or actions.identifier(department))
    return practitioner, department


def _run(gateway, body, csrf_token, method):
    context = actions.authorize(gateway, csrf_token)
    try:
        _check(isinstance(body, dict) and TARGET_KEYS <= body.keys())
        name = body["appointment_id"]
        version = actions.parse_revision(body["base_modified"])
        _check(actions.identifier(name) and not name.startswith(appointment_write.ALIAS_PREFIX))
        _check(version is not None)
        if method == "cancel":
            _keys(body, set())
        elif method == "options":
            _keys(body, {"field", "txt"} | ({"department"} & body.keys()))
        elif method == "availability":
            _keys(body, PRACTITIONER_KEYS | {"appointment_date"})
        else:
            _check(any(body.keys() == TARGET_KEYS | keys | {"appointment_date"} for keys in MOVE_KEYS.values()))
        doc, _, identity = actions.target(gateway, context, name, version)
        if method == "options":
            field, txt, department = body["field"], body["txt"], body.get("department")
            _check(isinstance(field, str) and field in actions.LINKS)
            _check(txt == "" or is_valid_text(txt, actions.detail.MAX_LINK_LENGTH))
            _check(department is None or (field == "practitioner" and actions.identifier(department)))
            result = actions.options(gateway, context, field, txt, department)
        elif method == "availability":
            _check(doc.appointment_for == "Practitioner")
            day = _destination_date(gateway, body)
            result = actions.availability(gateway, context, doc, day, *_practitioner(body))
        else:
            original = _identity(doc)
            # Clear the preflight snapshot before native ORM for_update and
            # requalification. No mutation or queued work has run yet.
            gateway.reset_native_read_snapshot()
            if actions.authorize(gateway, csrf_token, current_actor=True) != context:
                gateway.deny()
            locked, _, locked_identity = actions.target(gateway, context, name, version, lock=True)
            if locked_identity != identity or original != _identity(locked):
                gateway.deny()
            fields = None
            if method == "reschedule":
                keys = MOVE_KEYS[locked.appointment_for]
                _keys(body, keys | {"appointment_date"})
                day = _destination_date(gateway, body)
                selection = {key: body[key] for key in keys}
                if locked.appointment_for == "Practitioner":
                    _practitioner(body)
                    _check(body["service_unit"] is None or actions.identifier(body["service_unit"]))
                    time = body["appointment_time"]
                    _check(isinstance(time, str) and TIME.fullmatch(time))
                    if len(time) == 5:
                        selection["appointment_time"] = f"{time}:00"
                else:
                    _check(actions.identifier(body[next(iter(keys))]))
                fields = actions.move_fields(gateway, context, locked, {**selection, "appointment_date": day})
            result = actions.write(gateway, context, locked, locked_identity, fields)
    except actions.Refused as exc:
        code = exc.args[0]
        gateway.strip_message_channels()
        return gateway.respond_write(422 if code == "VALIDATION" else 409, {"code": code})
    gateway.strip_message_channels()
    return gateway.respond_write(200, result)


def _identity(doc):
    return (doc.patient, doc.appointment_for, doc.appointment_type, doc.company,
            doc.service_unit, getattr(doc, "creation", None))


def options(gateway, body, csrf_token=None):
    return _run(gateway, body, csrf_token, "options")


def availability(gateway, body, csrf_token=None):
    return _run(gateway, body, csrf_token, "availability")


def reschedule(gateway, body, csrf_token=None):
    return _run(gateway, body, csrf_token, "reschedule")


def cancel(gateway, body, csrf_token=None):
    return _run(gateway, body, csrf_token, "cancel")
