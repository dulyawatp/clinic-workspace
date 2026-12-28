"""Native certificate note issuance for one exact saved encounter."""

import re
from datetime import date, datetime
from hashlib import sha256
from html import escape

from clinic_ui.core import certificate_binding
from clinic_ui.core.certificate_fields import PREFIX as FIELD_PREFIX
from clinic_ui.core.certificate_format import validate_config
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import certificate_fields, certificate_recipients, doctor_certificates, production_linked

_NOTE = "Clinical Note"
_ENCOUNTER = "Patient Encounter"
_APPOINTMENT = "Patient Appointment"
_KEYS = {"appointment", "encounter", "format", "config", "license", "opinion", "leaveFrom", "leaveTo"}
_VISUAL_KEYS = frozenset({
    "appointment", "encounter", "format", "kind", "modified", "encounterModified",
    "reviewToken", "license", "opinion", "leaveFrom", "leaveTo",
})
_PREVIEW_KEYS = _VISUAL_KEYS - {"encounterModified", "reviewToken"}
_DATE_VALUES = frozenset({
    FIELD_PREFIX + "issued_on", FIELD_PREFIX + "visit_on",
    FIELD_PREFIX + "leave_from", FIELD_PREFIX + "leave_to",
})
_DISPLAY_FIELDS = ("patient_name", "practitioner_name", "encounter_date", "company")
_MISSING = object()


class InvalidInput(ValueError):
    pass


class OperationConflict(Exception):
    pass


class PreviewUnavailable(Exception):
    pass


def _iso_date(value):
    return type(value) is str and len(value) == 10 and date.fromisoformat(value).isoformat() == value


def _valid_clinical_text(payload, *, visual=False):
    # Visual names are already checked against the canonical publication title rule.
    identifiers = ("appointment", "encounter") if visual else ("appointment", "encounter", "format")
    return (
        all(is_wire_safe_text(payload[key], 140) for key in identifiers)
        and not any(
            value != "" and (not is_wire_safe_text(value, limit) or len(value.splitlines()) != 1)
            for value, limit in ((payload["license"], 80), (payload["opinion"], 500))
        )
    )


def _valid_visual_leave(start, end):
    return (start == end == "") or (_iso_date(start) and _iso_date(end) and start <= end)


def _validate_visual_common(payload, keys):
    from clinic_ui.runtime.certificate_publication import check_name

    if (
        not isinstance(payload, dict) or payload.keys() != keys
        or any(type(payload[key]) is not str for key in keys)
        or payload["kind"] != "layout"
    ):
        raise InvalidInput
    try:
        check_name(payload["format"])
    except ValueError:
        raise InvalidInput from None
    if not is_wire_safe_text(payload["modified"], 80) or not _valid_clinical_text(payload, visual=True):
        raise InvalidInput
    try:
        leave_valid = _valid_visual_leave(payload["leaveFrom"], payload["leaveTo"])
    except ValueError:
        raise InvalidInput from None
    if not leave_valid:
        raise InvalidInput


def validate_preview(payload):
    _validate_visual_common(payload, _PREVIEW_KEYS)


def validate(payload):
    if not isinstance(payload, dict):
        raise InvalidInput
    if "kind" in payload:
        _validate_visual_common(payload, _VISUAL_KEYS)
        if (
            not is_wire_safe_text(payload["encounterModified"], 80)
            or re.fullmatch(r"[0-9a-f]{64}", payload["reviewToken"]) is None
        ):
            raise InvalidInput
        return
    if payload.keys() != _KEYS or any(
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
        or not _valid_clinical_text(payload)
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


def _readback_date(value):
    if value in (None, ""):
        return ""
    if type(value) is date:
        return value.isoformat()
    if isinstance(value, str) and len(value) == 10:
        try:
            if date.fromisoformat(value).isoformat() == value:
                return value
        except ValueError:
            return None
    return None


def _require_zero_writes(gateway):
    if getattr(gateway.frappe.db, "transaction_writes", None) != 0:
        raise PreviewUnavailable


def _linked_names(gateway, note):
    from clinic_ui.runtime import certificate_layout_render

    names = certificate_layout_render.linked_names(gateway, note)
    if (
        not isinstance(names, tuple) or len(names) != 2
        or any(not is_wire_safe_text(name, 140) for name in names)
    ):
        raise gateway.frappe.PermissionError
    f = gateway.frappe
    fresh = []
    for link_field, doctype, field in (
        ("patient", "Patient", "patient_name"),
        ("practitioner", "Healthcare Practitioner", "practitioner_name"),
    ):
        target = note.get(link_field)
        if not is_wire_safe_text(target, 140):
            raise f.PermissionError
        try:
            # Locked linked scope and renderer checked the exact master and field authority.
            value = f.db.get_value(
                doctype, target, field, cache=False, for_update=True, wait=False,
            )
        except Exception:
            raise f.PermissionError from None
        if not is_wire_safe_text(value, 140):
            raise f.PermissionError
        fresh.append(value)
    return tuple(fresh)


def _visual_scope(gateway, actor, context, current, payload, expected_encounter_modified=None):
    f = gateway.frappe
    name = payload["encounter"]
    try:
        encounter = f.get_doc(_ENCOUNTER, name, for_update=True)
        encounter.check_permission("read")
        gateway._linked_fields(_ENCOUNTER, ("appointment", "patient", "practitioner"))
    except f.DoesNotExistError:
        raise f.PermissionError from None
    if encounter.name != name or not encounter.creation or f.session.user != actor:
        raise f.PermissionError
    if (
        encounter.appointment != context.get("appointment")
        or encounter.patient != context.get("patient")
        or encounter.practitioner != context.get("practitioner")
    ):
        raise OperationConflict
    if encounter.docstatus != current["docstatus"]:
        raise OperationConflict
    if not encounter.modified or not current.get("modified"):
        raise OperationConflict
    encounter_modified = str(encounter.modified)
    if encounter_modified != current["modified"]:
        raise OperationConflict
    if (
        expected_encounter_modified is not None
        and expected_encounter_modified != encounter_modified
    ):
        raise OperationConflict
    if not is_wire_safe_text(encounter_modified, 80):
        raise OperationConflict
    encounter_meta = gateway._linked_fields(_ENCOUNTER, ("encounter_date", "company"))
    try:
        appointment = f.get_doc(_APPOINTMENT, encounter.appointment, for_update=True)
    except f.DoesNotExistError:
        raise f.PermissionError from None
    appointment.check_permission("read")
    appointment_meta = gateway._linked_fields(_APPOINTMENT, ("patient", "practitioner", "company"))
    for meta in (encounter_meta, appointment_meta):
        field = meta.get_field("company")
        if field is None or field.fieldtype != "Link" or field.options != "Company":
            raise f.PermissionError
    company = encounter.company
    if (
        appointment.doctype != _APPOINTMENT
        or not (appointment.name == encounter.appointment == context["appointment"])
        or appointment.patient != encounter.patient or appointment.practitioner != encounter.practitioner
        or not is_wire_safe_text(company, 140) or appointment.company != company
        or certificate_recipients.single_operating_company(f) is not True
    ):
        raise OperationConflict
    production_linked.read_context(gateway, context["appointment"], actor, locked_appointment=appointment)
    return encounter, company, encounter_modified


def _visual_custom_values(payload, number, issued, visit):
    return {
        FIELD_PREFIX + "number": number,
        FIELD_PREFIX + "license": payload["license"],
        FIELD_PREFIX + "opinion": payload["opinion"],
        FIELD_PREFIX + "issued_on": issued,
        FIELD_PREFIX + "visit_on": visit,
        FIELD_PREFIX + "leave_from": payload["leaveFrom"] or None,
        FIELD_PREFIX + "leave_to": payload["leaveTo"] or None,
    }


def _visual_binding(gateway, *, actor, company, context, payload, layout, encounter_modified,
                    number, names, issued, visit):
    return {
        "actor": actor, "site": gateway.site, "company": company,
        "appointment": context["appointment"], "encounter": payload["encounter"],
        "patient": context["patient"], "practitioner": context["practitioner"],
        "format": payload["format"], "layoutModified": payload["modified"],
        "encounterModified": encounter_modified, "layout": layout,
        "license": payload["license"], "opinion": payload["opinion"],
        "leaveFrom": payload["leaveFrom"], "leaveTo": payload["leaveTo"],
        "number": number, "patientName": names[0], "doctorName": names[1],
        "issuedDate": issued, "visitDate": visit,
    }


def _visual_state(gateway, actor, context, current, payload, *, expected_encounter_modified=None):
    f = gateway.frappe
    encounter, company, encounter_modified = _visual_scope(
        gateway, actor, context, current, payload,
        expected_encounter_modified=expected_encounter_modified,
    )
    try:
        layout = doctor_certificates.read_layout(
            gateway, actor, payload["format"], payload["modified"], current=True,
        )
    except f.DoesNotExistError:
        raise f.PermissionError from None
    except doctor_certificates.LayoutConflict:
        raise OperationConflict from None
    if not certificate_fields.certificate_fields_ready(f):
        raise f.PermissionError
    name = payload["encounter"]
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
        "note": f.utils.sanitize_html(_note_text(payload, number), linkify=True),
        **_visual_custom_values(payload, number, issued, visit),
    }
    for permission in ("read", "create", "write"):
        gateway._linked_fields(_NOTE, tuple(values), permission)
    doc = f.get_doc({"doctype": _NOTE, **values})
    doc.check_permission("create")
    if f.get_list(_NOTE, filters=parent, fields=["name"], limit_page_length=1):
        raise OperationConflict
    names = _linked_names(gateway, doc)
    binding = _visual_binding(
        gateway, actor=actor, company=company, context=context, payload=payload,
        layout=layout, encounter_modified=encounter_modified, number=number,
        names=names, issued=issued, visit=visit,
    )
    return {
        "company": company, "encounter_modified": encounter_modified, "layout": layout,
        "doc": doc, "names": names, "number": number, "posted": posted, "issued": issued,
        "visit": visit, "values": values, "binding": binding,
    }


def preview_prepare(gateway, actor, context, current, payload):
    _require_zero_writes(gateway)
    state = _visual_state(gateway, actor, context, current, payload)
    _require_zero_writes(gateway)
    state["review"] = certificate_binding.review_token(
        gateway.setting("clinic_ui_certificate_signing"), binding=state["binding"],
    )
    _require_zero_writes(gateway)
    return state


def preview_render(gateway, state):
    from clinic_ui.runtime import certificate_layout_render

    _require_zero_writes(gateway)
    pdf = certificate_layout_render.render_layout(
        gateway, state["doc"], state["layout"], state["names"], preview=True,
    )
    _require_zero_writes(gateway)
    if not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF-"):
        raise PreviewUnavailable
    return pdf


def preview_confirm(gateway, actor, context, current, payload, state):
    _require_zero_writes(gateway)
    fresh = _visual_state(gateway, actor, context, current, payload)
    _require_zero_writes(gateway)
    if not certificate_binding.verify_review_token(
        gateway.setting("clinic_ui_certificate_signing"), state["review"],
        binding=fresh["binding"],
    ):
        raise OperationConflict
    _require_zero_writes(gateway)
    return state["review"]


def _issue_visual(gateway, actor, context, current, payload):
    from clinic_ui.runtime.certificate_release import release_pdf

    f = gateway.frappe
    state = _visual_state(
        gateway, actor, context, current, payload,
        expected_encounter_modified=payload["encounterModified"],
    )
    if not certificate_binding.verify_review_token(
        gateway.setting("clinic_ui_certificate_signing"), payload["reviewToken"],
        binding=state["binding"],
    ):
        raise OperationConflict
    number, values = state["number"], state["values"]
    doc = state["doc"]
    doc.insert(set_name=number)
    saved = f.get_doc(_NOTE, number)
    saved.check_permission("read")
    saved.check_permission("write")
    if (
        saved.doctype != _NOTE or doc.name != number or saved.name != number
        or saved.docstatus != 0 or saved.owner != actor
    ):
        raise OperationConflict
    for key, value in values.items():
        if key == "posting_date":
            continue
        actual = getattr(saved, key, _MISSING)
        if key in _DATE_VALUES:
            if _readback_date(actual) != _readback_date(value):
                raise OperationConflict
        elif actual != value:
            raise OperationConflict
    if _native_datetime(saved.posting_date) != state["posted"]:
        raise OperationConflict
    release_pdf(
        gateway, note=saved, company=state["company"], format_name=payload["format"],
        config=None,
        values={
            "number": number, "issuedDate": state["issued"],
            "patientName": state["names"][0], "doctorName": state["names"][1],
            "visitDate": state["visit"],
            **{key: payload[key] for key in ("license", "opinion", "leaveFrom", "leaveTo")},
        },
        layout=state["layout"], names=state["names"],
    )
    return number


def issue(gateway, actor, context, current, payload):
    if isinstance(payload, dict) and "kind" in payload:
        return _issue_visual(gateway, actor, context, current, payload)
    return _issue_legacy(gateway, actor, context, current, payload)


def _issue_legacy(gateway, actor, context, current, payload):
    from clinic_ui.runtime.certificate_release import release_pdf

    f = gateway.frappe
    name, format_name = payload["encounter"], payload["format"]
    try:
        encounter = f.get_doc(_ENCOUNTER, name, for_update=True)
        encounter.check_permission("read")
        gateway._linked_fields(_ENCOUNTER, ("appointment", "patient", "practitioner"))
    except f.DoesNotExistError:
        raise f.PermissionError from None
    if (
        encounter.name != name or encounter.docstatus != current["docstatus"]
        or not encounter.creation or not encounter.modified
        or str(encounter.modified) != current["modified"] or f.session.user != actor
        or encounter.appointment != context["appointment"]
        or encounter.patient != context["patient"]
        or encounter.practitioner != context["practitioner"]
    ):
        raise f.PermissionError
    encounter_meta = gateway._linked_fields(_ENCOUNTER, _DISPLAY_FIELDS)
    try:
        appointment = f.get_doc(_APPOINTMENT, encounter.appointment, for_update=True)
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
    production_linked.read_context(gateway, context["appointment"], actor, locked_appointment=appointment)

    try:
        item = doctor_certificates.read_format(gateway, actor, format_name, current=True)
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
