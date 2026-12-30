"""Native encounter draft write and permission-respecting read methods.

Frappe wraps successful results in ``{"message": ...}``. ``list_for_patient``
returns ``{"items": [summary, ...], "nextOffset": int | null}``; ``view``
returns a summary plus ``symptoms`` and ``diagnoses`` (lists of strings or
null when field access/schema cannot be established). A summary contains
``id``, ``patientId`` and ``patientName`` strings, ``practitioner`` and
``encounterDate`` strings or null, and integer ``docstatus``. The offset is
bounded to 0..1000000 and pages contain at most 20 rows. At that offset
bound ``nextOffset`` is null even if further rows exist. Invalid or
unauthorized reads raise Frappe's permission error (403); a missing detail
uses Frappe's native not-found response (normally 404), and unexpected
framework errors retain their native status (normally 500).

Patient Encounter and related Patient document read authority and displayed
field permlevels/masks are checked using Frappe. Child field projection uses
the parent document's permlevels; verifying that this matches the installed
Frappe's child read and masking semantics is a release prerequisite.
The native detail document check matches the framework document check, while
the additional related-Patient check and fail-closed projected-field checks
are narrower than a generic Frappe resource read.
"""

import frappe

from clinic_ui.api.patients import _body
from clinic_ui.endpoints import linked_encounter
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime.traceback import PROCEDURE_ERROR_FLAG, PROCEDURE_ERRORS


def _linked_call(method, *args, procedure_errors=False):
    try:
        return method(Gateway(), *args)
    except linked_encounter.LinkedEncounterError as exc:
        if procedure_errors and type(exc) is linked_encounter.LinkedEncounterError:
            code = PROCEDURE_ERRORS.get(str(exc))
            if code is not None:
                try:
                    setattr(frappe.local.flags, PROCEDURE_ERROR_FLAG, code)
                except Exception:
                    pass
        frappe.throw(str(exc), frappe.ValidationError)


@frappe.whitelist(methods=["GET"])
def open_for_appointment(appointment_ref=None, note_offset=0):
    return _linked_call(linked_encounter.open_for_appointment, appointment_ref, note_offset)


@frappe.whitelist(methods=["GET"])
def prescription_choices(appointment_ref=None, search="", medication=None):
    return _linked_call(
        linked_encounter.prescription_choices, appointment_ref, search, medication
    )


@frappe.whitelist(methods=["GET"])
def procedure_choices(appointment_ref=None, search=""):
    return _linked_call(
        linked_encounter.procedure_choices, appointment_ref, search
    )


@frappe.whitelist(methods=["GET"])
def lab_choices(appointment_ref=None, search=""):
    return _linked_call(linked_encounter.lab_choices, appointment_ref, search)


@frappe.whitelist(methods=["GET"])
def open_billing_for_appointment(appointment_ref=None):
    return _linked_call(linked_encounter.open_billing_for_appointment, appointment_ref)


@frappe.whitelist(methods=["GET"])
def billing_preview_for_appointment(appointment_ref=None):
    return _linked_call(linked_encounter.billing_preview_for_appointment, appointment_ref)


@frappe.whitelist(methods=["GET"])
def charge_detail_for_appointment(appointment_ref=None):
    return _linked_call(linked_encounter.charge_detail_for_appointment, appointment_ref)


@frappe.whitelist(methods=["POST"])
def save_linked(**form):
    return _linked_call(linked_encounter.save_linked, _body(form), procedure_errors=True)


@frappe.whitelist(methods=["POST"])
def complete_linked(**form):
    return _linked_call(linked_encounter.complete_linked, _body(form), procedure_errors=True)


@frappe.whitelist(methods=["GET"])
def linked_status(appointment_ref=None, encounter_id=None):
    return _linked_call(linked_encounter.linked_status, appointment_ref, encounter_id)


@frappe.whitelist(methods=["POST"])
def create_draft(**form):
    return Gateway().create_unlinked_encounter_draft(_body(form))


@frappe.whitelist(methods=["GET"])
def list_for_patient(patient_ref=None, offset=0):
    return Gateway().list_patient_encounters(patient_ref, offset)


@frappe.whitelist(methods=["GET"])
def view(encounter_id=None):
    return Gateway().view_patient_encounter(encounter_id)


@frappe.whitelist(methods=["POST"])
def history_photo_appointment(encounter_id=None, patient_ref=None):
    from clinic_ui.runtime.production_read_gateway import history_photo_appointment as project

    return project(Gateway(), encounter_id, patient_ref)


@frappe.whitelist(methods=["POST"])
def history_notes(encounter_id=None, patient_ref=None, offset=0):
    from clinic_ui.runtime.production_read_gateway import history_notes as project

    return project(Gateway(), encounter_id, patient_ref, offset)
