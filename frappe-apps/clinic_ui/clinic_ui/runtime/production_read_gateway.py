"""Permission-filtered exact membership for production read endpoints."""

from datetime import datetime
from hmac import digest


MEDICAL_CERTIFICATE_NOTE_TYPE = "Medical Certificate"


def is_ordinary_note_type(value):
    return value is None or (
        isinstance(value, str) and value not in (MEDICAL_CERTIFICATE_NOTE_TYPE, "XXXXXXXX")
    )


def patient_creation(gateway, name):
    """Read creation only after caller checked current Patient authority."""
    try:
        row = gateway.frappe.db.get_value(
            "Patient", {"name": name}, ["name", "creation"],
            as_dict=True, cache=False, order_by=None,
        )
        if not isinstance(row, dict) or row.get("name") != name:
            return None
        value = row.get("creation")
        return value if isinstance(value, datetime) and value.tzinfo is None else None
    except Exception:
        return None


def exact_readable(gateway, doctype, name):
    """Fail closed unless one permission-filtered row exactly matches."""
    try:
        rows = gateway.frappe.get_list(
            doctype,
            filters={"name": name},
            fields=["name"],
            limit_page_length=2,
        )
        return (
            isinstance(rows, (list, tuple))
            and len(rows) == 1
            and isinstance(rows[0], dict)
            and set(rows[0]) == {"name"}
            and rows[0]["name"] == name
        )
    except Exception:
        return False


def _projected_fields_readable(gateway, doctype, fields):
    try:
        meta = gateway.frappe.get_meta(doctype)
        masked = meta.get_masked_fields()
        if not isinstance(masked, (list, tuple)) or any(
            not isinstance(getattr(item, "fieldname", None), str)
            or not item.fieldname.strip() for item in masked
        ):
            return False
        return gateway._fields_readable(meta, fields)
    except Exception:
        return False


def _history_encounter(gateway, encounter_id, patient_ref, fields):
    from clinic_ui.core import production_patient_ref
    from clinic_ui.core.policy import PATIENT_VIEW_ROLE_CODES
    from clinic_ui.core.text import is_valid_text
    from clinic_ui.endpoints import production_read

    gateway.mark_no_store()
    gateway.suppress_traceback()
    if production_read.authorize_if_selected(gateway, PATIENT_VIEW_ROLE_CODES) is None:
        gateway.deny()
    if not is_valid_text(encounter_id, 140) or encounter_id != encounter_id.strip():
        gateway.deny()
    key = production_read.patient_ref_key(gateway)
    decoded = production_patient_ref.decode(key, gateway.site, patient_ref)
    if decoded is None:
        gateway.deny()
    patient, _ = decoded
    if (
        gateway._production_encounter_patient_ref(patient) != patient_ref
        or not _projected_fields_readable(gateway, "Patient", ("patient_name",))
    ):
        gateway.deny()
    if not exact_readable(gateway, "Patient Encounter", encounter_id):
        gateway.deny()
    frappe = gateway.frappe
    doc = frappe.get_doc("Patient Encounter", encounter_id)
    if (
        not frappe.has_permission("Patient Encounter", ptype="read", doc=doc, user=frappe.session.user)
        or not _projected_fields_readable(gateway, "Patient Encounter", fields)
        or gateway._row_value(doc, "name") != encounter_id
        or gateway._row_value(doc, "patient") != patient
    ):
        gateway.deny()
    return patient, doc, key


def history_photo_appointment(gateway, encounter_id, patient_ref):
    """Project only a freshly authorized encounter's linked appointment."""
    from clinic_ui.core.text import is_valid_text

    patient, doc, _ = _history_encounter(
        gateway, encounter_id, patient_ref, ("patient", "appointment")
    )
    appointment = gateway._row_value(doc, "appointment")
    if appointment is None or appointment == "":
        return {"appointment": None}
    if (
        not is_valid_text(appointment, 140)
        or appointment != appointment.strip()
        or not exact_readable(gateway, "Patient Appointment", appointment)
        or not _projected_fields_readable(gateway, "Patient Appointment", ("patient",))
    ):
        gateway.deny()
    row = gateway.native_appointment_view(appointment)
    if not isinstance(row, dict) or row.get("patient") != patient:
        gateway.deny()
    return {"appointment": appointment}


def history_notes(gateway, encounter_id, patient_ref, offset):
    """Read up to ten native notes for an enrolled, exactly bound encounter."""
    from clinic_ui.core.text import is_valid_text

    frappe = gateway.frappe
    doctype = "Clinical Note"
    reference = "Patient Encounter"
    page_size = 10
    max_offset = 1000000
    try:
        patient, _, key = _history_encounter(gateway, encounter_id, patient_ref, ("patient",))
        if isinstance(offset, bool) or not (
            isinstance(offset, int) or
            isinstance(offset, str) and len(offset) <= 7 and offset.isascii() and offset.isdecimal()
        ):
            gateway.deny()
        offset = int(offset)
        if not 0 <= offset <= max_offset:
            gateway.deny()

        filters = {"reference_doc": reference, "reference_name": encounter_id, "patient": patient}
        if not _projected_fields_readable(gateway, doctype, (*filters, "note", "clinical_note_type")):
            gateway.deny()
        rows = frappe.get_list(
            doctype, filters={**filters, "clinical_note_type": ["!=", MEDICAL_CERTIFICATE_NOTE_TYPE]},
            fields=["name"], order_by="name asc",
            start=offset, page_length=page_size + 1,
        )
        user = frappe.session.user
        # An empty select-only list is not a successful read. For rows that
        # are listed, keep native document read (including shares) authoritative.
        if not rows and not frappe.has_permission(doctype, ptype="read", user=user):
            gateway.deny()
        if len(rows) > page_size + 1:
            gateway.deny()

        items = []
        seen = set()
        for row in rows:
            name = gateway._row_value(row, "name")
            if not is_valid_text(name, 140) or name == "XXXXXXXX" or name in seen:
                gateway.deny()
            seen.add(name)
            doc = frappe.get_doc(doctype, name)
            if not frappe.has_permission(doctype, ptype="read", doc=doc, user=user):
                gateway.deny()
            if not is_ordinary_note_type(getattr(doc, "clinical_note_type", ...)):
                gateway.deny()
            doc.apply_fieldlevel_read_permissions()
            text = gateway._row_value(doc, "note")
            if (
                gateway._row_value(doc, "doctype") != doctype
                or gateway._row_value(doc, "name") != name
                or any(gateway._row_value(doc, field) != value for field, value in filters.items())
                or not isinstance(text, str)
                or text == "XXXXXXXX"
            ):
                gateway.deny()
            if len(items) < page_size:
                # Native note names can include the raw patient identifier.
                payload = f"clinic_ui.history_note_id.v1\0{patient_ref}\0{encounter_id}\0{name}"
                note_id = "chn1_" + digest(key, payload.encode("utf-8"), "sha256")[:16].hex()
                items.append({"id": note_id, "text": text})
    except (frappe.PermissionError, frappe.DoesNotExistError):
        gateway.deny()
    next_offset = offset + page_size
    return {"items": items, "nextOffset": next_offset if len(rows) > page_size and next_offset <= max_offset else None}
