"""Save a narrowly scoped clinical draft using already locked native documents."""

from clinic_ui.core.text import is_valid_identifier
from clinic_ui.endpoints.linked_encounter import (
    LinkedEncounterError, _validate_lab_tests, _validate_note_operation,
)


_MAPPING = (
    ("name", "appointment"),
    ("patient", "patient"),
    ("practitioner", "practitioner"),
    ("department", "medical_department"),
    ("patient_sex", "patient_sex"),
    ("invoiced", "invoiced"),
    ("company", "company"),
    ("appointment_type", "appointment_type"),
    ("insurance_policy", "insurance_policy"),
    ("insurance_coverage", "insurance_coverage"),
)
_SOURCE_FIELDS = tuple(source for source, _ in _MAPPING) + (
    "modified", "creation", "docstatus", "status", "procedure_template",
    "therapy_type", "template_dt",
)


def save_locked_draft(gateway, appointment_doc, encounter_doc, context,
                      expected_version, clinical):
    if (not isinstance(clinical, dict)
            or not set(clinical) <= {"symptoms", "diagnoses", "note", "medications", "procedures", "lab_tests"}):
        raise LinkedEncounterError("invalid clinical payload")
    _validate_note_operation(clinical)
    _validate_lab_tests(clinical)
    incoming_note = clinical.get("note")
    note_only = set(clinical) == {"note"}
    if incoming_note is not None and incoming_note["id"] is not None and encounter_doc is None:
        raise LinkedEncounterError("stale note")
    if note_only and encounter_doc is None:
        raise LinkedEncounterError("stale encounter")
    if "medications" in clinical:
        operations = clinical["medications"]
        if not isinstance(operations, dict) or set(operations) != {"add", "edit"}:
            raise LinkedEncounterError("invalid medication operations")
        for action, fields in (
            ("add", {"medication", "drug_code", "dosage", "period", "dosage_form"}),
            ("edit", {"id", "dosage", "period", "dosage_form"}),
        ):
            rows = operations[action]
            if (not isinstance(rows, list) or len(rows) > 100
                    or any(not isinstance(row, dict) or set(row) != fields
                           or any(not isinstance(value, str) or not is_valid_identifier(value)
                                  or value != value.strip() for value in row.values())
                           for row in rows)):
                raise LinkedEncounterError("invalid medication operations")
        ids = [row["id"] for row in operations["edit"]]
        if len(ids) != len(set(ids)):
            raise LinkedEncounterError("repeated medication edit")
    for key, values in clinical.items():
        if key in ("medications", "procedures", "lab_tests", "note"):
            continue
        if (not isinstance(values, list)
                or any(not isinstance(value, str) or not is_valid_identifier(value)
                       for value in values)):
            raise LinkedEncounterError("invalid clinical rows")
    if (not isinstance(context, dict)
            or context.get("_alternative") is not False
            or any(getattr(appointment_doc, field, None) != context.get(key)
                   for field, key in (("name", "appointment"), ("patient", "patient"),
                                      ("practitioner", "practitioner"), ("status", "status")))
            or not appointment_doc.creation or not appointment_doc.modified
            or appointment_doc.docstatus not in (0, 1)
            or getattr(appointment_doc, "procedure_template", None)
            or getattr(appointment_doc, "therapy_type", None)
            or getattr(appointment_doc, "template_dt", None) in
            ("Therapy Type", "Clinical Procedure Template", "Observation Template")):
        raise LinkedEncounterError("linked visit unavailable")
    appointment_doc.check_permission("read")
    gateway._linked_fields("Patient Appointment", (
        "patient", "practitioner", "department", "patient_sex", "invoiced",
        "company", "appointment_type", "insurance_policy", "insurance_coverage",
        "status", "procedure_template", "therapy_type", "template_dt",
    ), "read")
    if encounter_doc is None:
        if expected_version is not None or appointment_doc.status != "Checked In":
            raise LinkedEncounterError("stale encounter")
        snapshot = gateway.frappe.get_doc("Patient Appointment", appointment_doc.name)
        snapshot.check_permission("read")
        try:
            locked_preimage = appointment_doc.as_dict()
            snapshot_preimage = snapshot.as_dict()
            if (not isinstance(locked_preimage, dict) or not locked_preimage
                    or not isinstance(snapshot_preimage, dict)
                    or locked_preimage != snapshot_preimage):
                raise ValueError()
        except Exception:
            raise LinkedEncounterError("stale appointment") from None
        if any(getattr(snapshot, field, None) != getattr(appointment_doc, field, None)
               for field in _SOURCE_FIELDS):
            raise LinkedEncounterError("stale appointment")
        doc = gateway._linked_map(context)
        if (getattr(doc, "docstatus", None) != 0
                or any(getattr(doc, target, None) != getattr(appointment_doc, source, None)
                       for source, target in _MAPPING)):
            raise LinkedEncounterError("mapped identity mismatch")
        doc.check_permission("create")
    else:
        doc = encounter_doc
        if (appointment_doc.status not in ("Checked In", "Closed")
                or not doc.creation or not doc.name or doc.docstatus != 0
                or not isinstance(expected_version, str)
                or not expected_version or str(doc.modified) != expected_version
                or any(getattr(doc, field, None) != context[key]
                       for field, key in (("appointment", "appointment"), ("patient", "patient"),
                                          ("practitioner", "practitioner")))):
            raise LinkedEncounterError("stale encounter")
        doc.check_permission("read")
        doc.check_permission("write")
        if note_only:
            gateway._save_locked_linked_note(context, doc.name, incoming_note)
            return doc
    for key, table, child, field in (
        ("symptoms", "symptoms", "Patient Encounter Symptom", "complaint"),
        ("diagnoses", "diagnosis", "Patient Encounter Diagnosis", "diagnosis"),
    ):
        if key in clinical:
            read_meta = gateway._linked_fields("Patient Encounter", (table,), "read")
            gateway._linked_fields(child, (field,), "read", read_meta)
            meta = gateway._linked_fields("Patient Encounter", (table,), "write")
            gateway._linked_fields(child, (field,), "write", meta)
            doc.set(table, [])
            for value in clinical[key]:
                doc.append(table, {field: value})
    if "medications" in clinical:
        gateway._apply_linked_medications(
            doc, clinical["medications"], is_new=encounter_doc is None
        )
    if "procedures" in clinical:
        gateway._apply_linked_procedures(doc, clinical["procedures"])
    if "lab_tests" in clinical:
        gateway._apply_linked_labs(doc, clinical["lab_tests"])
    gateway._linked_fields("Patient Encounter", ("submit_orders_on_save",), "write")
    doc.submit_orders_on_save = 0
    old_name = doc.name
    gateway._persist_linked_draft(doc, encounter_doc is None)
    if (not doc.name or not doc.modified or doc.docstatus != 0
            or (encounter_doc is not None and
                (doc.name != old_name or str(doc.modified) == expected_version))
            or any(getattr(doc, field, None) != context[key]
                   for field, key in (("appointment", "appointment"), ("patient", "patient"),
                                      ("practitioner", "practitioner")))):
        raise LinkedEncounterError("invalid saved encounter")
    if incoming_note is not None:
        gateway._save_locked_linked_note(context, doc.name, incoming_note)
    return doc
