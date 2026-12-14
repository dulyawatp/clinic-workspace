"""Appointment-linked encounter workflow."""

from clinic_ui.core.text import is_valid_identifier
from clinic_ui.endpoints import production_read


class LinkedEncounterError(ValueError):
    """Invalid input or an invalid native linked-workflow state."""


def _set_issue_capability(gateway, projection, context, encounter_doc):
    from clinic_ui.runtime.production_linked_issue import issue_capability
    projection["can_issue"] = issue_capability(
        gateway, encounter_doc, context, projection.get("encounter"),
    )


def _ref(value):
    if not isinstance(value, str) or not is_valid_identifier(value):
        raise LinkedEncounterError("invalid appointment reference")
    return value


def _context(gateway, ref):
    return gateway.linked_context(gateway.linked_resolve(_ref(ref)))


def _deny_production_until_linked_read_is_ready(gateway):
    if production_read.authorize_if_selected(gateway, frozenset({"DOC"})) is not None:
        gateway.deny()


def _validate_medication_operations(clinical):
    if "medications" not in clinical:
        return
    operations = clinical["medications"]
    if not isinstance(operations, dict) or set(operations) != {"add", "edit"}:
        raise LinkedEncounterError("invalid medication operations")
    for action, keys in (
        ("add", {"medication", "drug_code", "dosage", "period", "dosage_form"}),
        ("edit", {"id", "dosage", "period", "dosage_form"}),
    ):
        rows = operations[action]
        if not isinstance(rows, list) or len(rows) > 100:
            raise LinkedEncounterError("invalid medication operations")
        for row in rows:
            if not isinstance(row, dict) or set(row) != keys or any(
                not is_valid_identifier(value) or value != value.strip()
                for value in row.values()
            ):
                raise LinkedEncounterError("invalid medication row")
    ids = [row["id"] for row in operations["edit"]]
    if len(ids) != len(set(ids)):
        raise LinkedEncounterError("repeated medication edit")


def _validate_procedures(clinical):
    if "procedures" not in clinical:
        return
    values = clinical["procedures"]
    if (not isinstance(values, list) or len(values) > 100
            or any(not isinstance(value, str) or not is_valid_identifier(value)
                   or value != value.strip() for value in values)):
        raise LinkedEncounterError("invalid procedures")


def _validate_lab_tests(clinical):
    if "lab_tests" not in clinical:
        return
    values = clinical["lab_tests"]
    if (not isinstance(values, list) or len(values) > 100
            or any(not isinstance(value, str) or not is_valid_identifier(value)
                   or value != value.strip() for value in values)):
        raise LinkedEncounterError("invalid lab tests")


def _validate_note_operation(clinical):
    if "note" not in clinical:
        return
    note = clinical["note"]
    if (not isinstance(note, dict) or set(note) != {"id", "modified", "text"}
            or not isinstance(note["text"], str) or not note["text"].strip()):
        raise LinkedEncounterError("invalid note")
    if (note["id"] is None) != (note["modified"] is None):
        raise LinkedEncounterError("invalid note version")
    if note["id"] is not None and (
        not is_valid_identifier(note["id"])
        or not isinstance(note["modified"], str) or not note["modified"].strip()
    ):
        raise LinkedEncounterError("invalid note version")


def procedure_choices(gateway, appointment_ref, search=""):
    if not isinstance(search, str) or len(search) > 100 or search != search.strip():
        raise LinkedEncounterError("invalid procedure search")
    production = production_read.authorize_if_selected(gateway, frozenset({"DOC"}))
    if production is None:
        context = _context(gateway, appointment_ref)
    else:
        from clinic_ui.runtime.production_linked import read_context
        appointment_ref = _ref(appointment_ref)
        if appointment_ref != appointment_ref.strip():
            raise LinkedEncounterError("invalid appointment reference")
        context, _patient_ref = read_context(gateway, appointment_ref, production[1].user)
    return gateway.procedure_choices(context, search)


def lab_choices(gateway, appointment_ref, search=""):
    if not isinstance(search, str) or len(search) > 100 or search != search.strip():
        raise LinkedEncounterError("invalid lab search")
    production = production_read.authorize_if_selected(
        gateway, frozenset({"DOC"}), strict_selection=True
    )
    if production is None:
        gateway.deny()
    from clinic_ui.runtime.production_linked import read_context
    appointment_ref = _ref(appointment_ref)
    if appointment_ref != appointment_ref.strip():
        raise LinkedEncounterError("invalid appointment reference")
    context, _patient_ref = read_context(gateway, appointment_ref, production[1].user)
    return gateway.lab_choices(context, search)


def open_for_appointment(gateway, appointment_ref, note_offset=0):
    production = production_read.authorize_if_selected(gateway, frozenset({"DOC"}))
    if isinstance(note_offset, bool) or not isinstance(note_offset, (int, str)):
        raise LinkedEncounterError("invalid note offset")
    if isinstance(note_offset, str):
        if len(note_offset) > 18 or not note_offset.isascii() or not note_offset.isdecimal():
            raise LinkedEncounterError("invalid note offset")
        note_offset = int(note_offset)
    if note_offset < 0:
        raise LinkedEncounterError("invalid note offset")
    if production is None:
        context = _context(gateway, appointment_ref)
        return gateway.linked_project(context, gateway.linked_find(context), note_offset)
    from clinic_ui.runtime.production_linked import read_context

    context, patient_ref = read_context(gateway, appointment_ref, production[1].user)
    encounter = gateway.linked_find(context)
    if context["status"] == "Closed" and (
        not isinstance(encounter, dict) or encounter.get("docstatus") not in (0, 1)
    ):
        raise LinkedEncounterError("linked visit unavailable")
    result = gateway.linked_project(context, encounter, note_offset, include_labs=True)
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("context"), dict)
        or result["context"].get("patient") != context["patient"]
    ):
        raise LinkedEncounterError("linked visit unavailable")
    current_doc = None
    if isinstance(encounter, dict) and encounter.get("docstatus") == 0:
        try:
            current_doc = gateway.frappe.get_doc(
                "Patient Encounter", encounter["id"]
            )
            current_doc.check_permission("read")
        except Exception:
            current_doc = None
    _set_issue_capability(gateway, result, context, current_doc)
    result["context"]["patient"] = patient_ref
    return result


def prescription_choices(gateway, appointment_ref, search="", medication=None):
    if not isinstance(search, str) or len(search) > 100 or search != search.strip():
        raise LinkedEncounterError("invalid prescription search")
    if medication is not None and (
        not isinstance(medication, str) or not is_valid_identifier(medication)
        or medication != medication.strip()
    ):
        raise LinkedEncounterError("invalid medication reference")
    production = production_read.authorize_if_selected(gateway, frozenset({"DOC"}))
    if production is None:
        context = _context(gateway, appointment_ref)
    else:
        from clinic_ui.runtime.production_linked import read_context
        appointment_ref = _ref(appointment_ref)
        if appointment_ref != appointment_ref.strip():
            raise LinkedEncounterError("invalid appointment reference")
        context, _patient_ref = read_context(
            gateway, appointment_ref, production[1].user
        )
    return gateway.prescription_choices(context, search, medication)


def open_billing_for_appointment(gateway, appointment_ref):
    """Billing entry for an enrolled DOC session; returns only the verified native appointment id.

    The legacy lane has no equivalent authorization and is denied here; the
    existing legacy billing path is unaffected.
    """
    ref = _ref(appointment_ref)
    if ref != ref.strip():
        raise LinkedEncounterError("invalid appointment reference")
    production = production_read.authorize_if_selected(
        gateway, frozenset({"DOC"}), strict_selection=True
    )
    if production is None:
        gateway.deny()
    from clinic_ui.runtime.production_linked import billing_appointment

    return {"appointment": billing_appointment(gateway, ref, production[1].user)}


def billing_preview_for_appointment(gateway, appointment_ref):
    production = production_read.authorize_if_selected(
        gateway, frozenset({"DOC"}), strict_selection=True
    )
    if production is None:
        gateway.deny()
    from clinic_ui.runtime.production_linked import billing_appointment
    try:
        ref = _ref(appointment_ref)
        if ref != ref.strip() or billing_appointment(gateway, ref, production[1].user) != ref:
            raise LinkedEncounterError("invalid appointment")
    except LinkedEncounterError:
        gateway.deny()
    from clinic_ui.runtime.doctor_charge_review import preview
    return preview(gateway, ref)


def charge_detail_for_appointment(gateway, appointment_ref):
    production = production_read.authorize_if_selected(
        gateway, frozenset({"DOC"}), strict_selection=True
    )
    if production is None:
        gateway.deny()
    ref = _ref(appointment_ref)
    if ref != ref.strip():
        raise LinkedEncounterError("invalid appointment reference")
    from clinic_ui.runtime.production_linked import read_context
    context, _patient_ref = read_context(gateway, ref, production[1].user)
    encounter = gateway.linked_find(context)
    if encounter is None:
        projection = {
            "medications": {"state": "available", "complete": True, "items": []},
            "procedures": {"state": "available", "complete": True, "items": []},
        }
    else:
        doc = gateway._linked_doc(context, encounter["id"])
        if doc.name != encounter["id"] or doc.docstatus not in (0, 1):
            raise LinkedEncounterError("linked visit unavailable")
        projection = {
            "medications": gateway._linked_medications(doc, display_identity=True),
            "procedures": gateway._linked_procedures(doc),
        }

    def rows(section, fields):
        source = projection[section]
        unavailable = {"state": "unavailable", "complete": False, "items": []}
        restricted = (section == "medications" and source["state"] == "unavailable"
                      and isinstance(source.get("display_items"), list)
                      and bool(source["display_items"]))
        if source["state"] != "available":
            if not restricted:
                return unavailable
        items = []
        seen = set()
        for row in source["display_items"] if restricted else source["items"]:
            row_id = row.get("id")
            if not isinstance(row_id, str) or not is_valid_identifier(row_id) or row_id in seen:
                return unavailable
            seen.add(row_id)
            item = {"id": row_id}
            for output, key in fields:
                value = row.get(key)
                if value is not None and (not isinstance(value, str) or not value.strip()):
                    return unavailable
                item[output] = value
            item["state"] = "unsupported" if not restricted and section == "medications" and not row.get("supported") else "unpriced"
            items.append(item)
        if restricted:
            return {"state": "available", "complete": False, "source": "restricted_identity", "items": items}
        return {"state": "available", "complete": source["complete"], "items": items}

    return {
        "appointment": ref,
        "encounter": encounter["id"] if encounter else None,
        "medications": rows("medications", (("medication", "medication"), ("item", "drug_code"))),
        "procedures": rows("procedures", (("procedure", "procedure"),)),
        "posted_details": {"state": "unavailable"},
    }


def save_linked(gateway, payload):
    clinical_payload = payload.get("clinical") if isinstance(payload, dict) else None
    strict_lab_selection = (
        isinstance(clinical_payload, dict) and "lab_tests" in clinical_payload
    )
    production = production_read.authorize_if_selected(
        gateway, frozenset({"DOC"}), strict_selection=strict_lab_selection
    )
    if production is not None and gateway.setting("clinic_ui_production_linked_draft_enabled") is not True:
        gateway.deny()
    if not isinstance(payload, dict) or set(payload) != {"appointment_ref", "expected_version", "clinical"}:
        raise LinkedEncounterError("invalid request")
    clinical = payload["clinical"]
    if production is not None:
        appointment_ref = _ref(payload["appointment_ref"])
        if appointment_ref != appointment_ref.strip():
            raise LinkedEncounterError("invalid appointment reference")
        if not isinstance(clinical, dict) or not set(clinical) <= {"symptoms", "diagnoses", "note", "medications", "procedures", "lab_tests"}:
            raise LinkedEncounterError("invalid clinical payload")
        _validate_medication_operations(clinical)
        _validate_procedures(clinical)
        _validate_lab_tests(clinical)
        _validate_note_operation(clinical)
        for key, values in clinical.items():
            if key in ("medications", "procedures", "lab_tests", "note"):
                continue
            if not isinstance(values, list) or any(
                not isinstance(value, str) or not is_valid_identifier(value) for value in values
            ):
                raise LinkedEncounterError("invalid clinical rows")
        profile = gateway.frappe.db.sql(
            "SELECT @@session.tx_isolation AS isolation, "
            "@@innodb_snapshot_isolation AS snapshot",
            as_dict=True,
        )
        if (
            not isinstance(profile, (list, tuple)) or len(profile) != 1
            or not isinstance(profile[0], dict)
            or profile[0].get("isolation") != "REPEATABLE-READ"
            or type(profile[0].get("snapshot")) not in (int, float)
            or profile[0]["snapshot"] != 0
        ):
            raise LinkedEncounterError("unsupported transaction profile")
        from clinic_ui.runtime.production_linked import lock_current_linked, project_saved_draft, read_context
        from clinic_ui.runtime.production_linked_save import save_locked_draft

        appointment, encounter = lock_current_linked(gateway, appointment_ref)
        context, patient_ref = read_context(
            gateway, appointment_ref, production[1].user, locked_appointment=appointment
        )
        saved = save_locked_draft(
            gateway, appointment, encounter, context, payload["expected_version"], clinical
        )
        current = gateway.frappe.get_doc("Patient Appointment", appointment_ref, for_update=True)
        current_context, current_patient_ref = read_context(
            gateway, appointment_ref, production[1].user, locked_appointment=current
        )
        if (
            (context.get("status"), current_context.get("status")) not in (
                ("Checked In", "Checked In"), ("Checked In", "Closed"), ("Closed", "Closed")
            )
            or {key: value for key, value in current_context.items() if key != "status"}
            != {key: value for key, value in context.items() if key != "status"}
            or current_patient_ref != patient_ref
        ):
            raise LinkedEncounterError("linked visit unavailable")
        result = project_saved_draft(
            gateway, current_context, current_patient_ref, saved
        )
        _set_issue_capability(gateway, result, current_context, saved)
        return result
    if not isinstance(clinical, dict) or not set(clinical) <= {"symptoms", "diagnoses", "note", "medications", "procedures"}:
        raise LinkedEncounterError("invalid clinical payload")
    _validate_medication_operations(clinical)
    _validate_procedures(clinical)
    for field in ("symptoms", "diagnoses"):
        if field in clinical and (not isinstance(clinical[field], list) or any(not isinstance(v, str) or not is_valid_identifier(v) for v in clinical[field])):
            raise LinkedEncounterError("invalid clinical rows")
    _validate_note_operation(clinical)
    context = _context(gateway, payload["appointment_ref"])
    encounter = gateway.linked_find(context)
    version = payload["expected_version"]
    if encounter is None:
        if version is not None:
            raise LinkedEncounterError("stale encounter")
    elif encounter["docstatus"] != 0 or not isinstance(version, str) or version != encounter["modified"]:
        raise LinkedEncounterError("stale encounter")
    encounter = gateway.linked_save(context, encounter, clinical)
    return gateway.linked_project(gateway.linked_context(context["appointment"]), encounter)


def linked_status(gateway, appointment_ref, encounter_id):
    production = production_read.authorize_if_selected(
        gateway, frozenset({"DOC"}), strict_selection=True
    )
    if production is None:
        gateway.deny()
    appointment_ref = _ref(appointment_ref)
    encounter_id = _ref(encounter_id)
    if appointment_ref != appointment_ref.strip() or encounter_id != encounter_id.strip():
        raise LinkedEncounterError("invalid encounter identity")
    from clinic_ui.runtime.production_linked import _appointment_identity
    from clinic_ui.runtime.production_linked_issue import issue_capability

    try:
        context, _ = _appointment_identity(
            gateway, appointment_ref, production[1].user, need_patient_ref=False,
        )
    except ValueError:
        raise LinkedEncounterError("linked visit unavailable") from None
    summary = gateway.linked_find(context)
    if not isinstance(summary, dict) or summary.get("id") != encounter_id:
        raise LinkedEncounterError("linked visit unavailable")
    encounter = gateway._linked_doc(context, encounter_id)
    if (
        encounter.name != encounter_id or not encounter.creation
        or encounter.docstatus not in (0, 1) or not encounter.modified
    ):
        raise LinkedEncounterError("linked visit unavailable")
    return {
        "appointment": appointment_ref, "encounter": encounter_id,
        "docstatus": int(encounter.docstatus), "modified": str(encounter.modified),
        "can_issue": issue_capability(gateway, encounter, context, summary),
    }


def complete_linked(gateway, payload):
    production = production_read.authorize_if_selected(
        gateway, frozenset({"DOC"}), strict_selection=True
    )
    if production is not None:
        from clinic_ui.runtime.production_linked_issue import ISSUE_ENABLED_KEY
        if gateway.setting(ISSUE_ENABLED_KEY) is not True:
            gateway.deny()
    if not isinstance(payload, dict) or set(payload) != {"appointment_ref", "encounter_id", "expected_version"}:
        raise LinkedEncounterError("invalid request")
    if (not isinstance(payload["encounter_id"], str)
            or not is_valid_identifier(payload["encounter_id"])
            or not isinstance(payload["expected_version"], str)
            or not payload["expected_version"].strip()):
        raise LinkedEncounterError("invalid encounter identity")
    if production is not None:
        appointment_ref = _ref(payload["appointment_ref"])
        if appointment_ref != appointment_ref.strip():
            raise LinkedEncounterError("invalid appointment reference")
        from clinic_ui.runtime.production_linked import lock_current_linked, _appointment_identity
        from clinic_ui.runtime.production_linked_issue import submit_locked_encounter

        try:
            # Check assignment before looking up any linked encounter.
            _appointment_identity(
                gateway, appointment_ref, production[1].user, need_patient_ref=False,
            )
            appointment, encounter = lock_current_linked(gateway, appointment_ref)
            context, _ = _appointment_identity(
                gateway, appointment_ref, production[1].user,
                locked_appointment=appointment, need_patient_ref=False,
            )
        except ValueError:
            raise LinkedEncounterError("linked visit unavailable") from None
        encounter_id = payload["encounter_id"]
        submit_locked_encounter(
            gateway, appointment, encounter, context,
            encounter_id, payload["expected_version"],
        )
        return {"appointment": appointment_ref, "encounter": encounter_id, "docstatus": 1}

    context = _context(gateway, payload["appointment_ref"])
    encounter = gateway.linked_find(context)
    if encounter is None or encounter["docstatus"] != 0 or encounter["id"] != payload["encounter_id"] or encounter["modified"] != payload["expected_version"]:
        raise LinkedEncounterError("stale encounter")
    encounter = gateway.linked_complete(context, encounter)
    return gateway.linked_project(gateway.linked_context(context["appointment"]), encounter)
