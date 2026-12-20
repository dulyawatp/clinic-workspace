"""Private review and confirmation of an outpatient dispensing share."""

from clinic_ui.core import policy
from clinic_ui.endpoints import appointments, production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import production_linked
from clinic_ui.runtime.dispensing_recipients import pharmacy_recipients
from clinic_ui.runtime.dispensing_shares import add_reviewed_shares


def review_release(gateway, appointment_number, request_name):
    """Resolve one current request and its named recipients; do not release it."""
    try:
        return _reviewed_release(gateway, appointment_number, request_name)
    except Exception:
        raise LinkedEncounterError("dispensing release review unavailable") from None


def confirm_release(gateway, expected):
    """Compare preview evidence under current locks, then add the exact named shares."""
    try:
        if not isinstance(expected, dict):
            raise ValueError()
        recipients = expected["recipients"]
        if not isinstance(recipients, (list, tuple)):
            raise ValueError()
        evidence = {**expected, "recipients": tuple(recipients)}
        current = _reviewed_release(
            gateway, evidence["appointment_number"], evidence["request"], for_update=True,
        )
        # Compare every field, including recipient order. The native roster
        # has already rejected duplicates; client evidence cannot supply writes.
        if evidence != current:
            raise ValueError()
    except Exception:
        raise LinkedEncounterError("dispensing release confirmation unavailable") from None

    # Preserve the writer's manual-review error; the caller owns rollback.
    return add_reviewed_shares(gateway, current["request"], current["recipients"])


def _reviewed_release(gateway, appointment_number, request_name, *, for_update=False):
    if not all(production_linked._identity(value) for value in (appointment_number, request_name)):
        raise ValueError()
    selected = production_read.authorize_if_selected(
        gateway, frozenset({"DOC"}), strict_selection=True,
    )
    if selected is None or selected[2] != "DOC":
        raise ValueError()
    actor = selected[1].user
    frappe = gateway.frappe
    has_permission = frappe.permissions.has_permission
    if actor != frappe.session.user:
        raise ValueError()

    if for_update:
        _, current_view, _, locked_roles = appointments.require_current_production_role(
            gateway, expected="DOC",
        )
        account = frappe.db.get_value(
            "User", actor, ["name", "enabled", "user_type"],
            as_dict=True, cache=False, for_update=True,
        )
        # Native document and field checks rely on the framework role cache.
        if (
            current_view.user != actor or not account or account.get("name") != actor
            or account.get("enabled") != 1 or account.get("user_type") != "System User"
            or set(current_view.roles).difference(policy.AUTOMATIC_FRAMEWORK_ROLES) != set(locked_roles)
        ):
            raise ValueError()
        appointment, encounter = production_linked.lock_current_linked(gateway, appointment_number)
        if encounter is None:
            raise ValueError()
        context, _ = production_linked.read_context(
            gateway, appointment_number, actor, locked_appointment=appointment,
        )
    else:
        context, _ = production_linked.read_context(gateway, appointment_number, actor)
        appointment = frappe.get_doc("Patient Appointment", appointment_number)

    if not has_permission("Patient Appointment", ptype="read", doc=appointment, user=actor, print_logs=False):
        raise ValueError()
    gateway._linked_fields("Patient Appointment", ("patient", "practitioner", "status", "company"))
    if (
        appointment.name != appointment_number or appointment.name != context["appointment"]
        or appointment.status != "Closed" or context["status"] != "Closed"
        or appointment.patient != context["patient"] or appointment.practitioner != context["practitioner"]
        or not production_linked._identity(appointment.company)
    ):
        raise ValueError()

    gateway._linked_fields(
        "Patient Encounter", ("appointment", "patient", "practitioner", "company", "drug_prescription"),
    )
    if not for_update:
        encounters = frappe.get_list(
            "Patient Encounter", filters={"appointment": appointment_number, "docstatus": 1},
            fields=["name"], limit_page_length=2,
        )
        if len(encounters) != 1:
            raise ValueError()
        encounter_name = encounters[0]["name"]
        encounter = frappe.get_doc("Patient Encounter", encounter_name)
        if encounter.name != encounter_name:
            raise ValueError()
    if (
        not has_permission("Patient Encounter", ptype="read", doc=encounter, user=actor, print_logs=False)
        or encounter.docstatus != 1
        or encounter.appointment != appointment_number or encounter.patient != appointment.patient
        or encounter.practitioner != appointment.practitioner or encounter.company != appointment.company
    ):
        raise ValueError()
    if not gateway._fields_readable(
        frappe.get_meta("Drug Prescription"), ("medication_request", "medication", "drug_code"),
        parenttype="Patient Encounter",
    ):
        raise ValueError()
    matches = [row for row in encounter.drug_prescription if row.medication_request == request_name]
    if len(matches) != 1:
        raise ValueError()
    row = matches[0]
    if (
        row.doctype != "Drug Prescription" or getattr(row, "docstatus", None) != 1
        or row.parent != encounter.name
        or row.parenttype != "Patient Encounter" or row.parentfield != "drug_prescription"
    ):
        raise ValueError()

    request = frappe.get_doc("Medication Request", request_name, for_update=for_update)
    if not all(
        has_permission("Medication Request", ptype=ptype, doc=request, user=actor, print_logs=False)
        for ptype in ("read", "share")
    ):
        raise ValueError()
    gateway._linked_fields(
        "Medication Request", ("status", "patient", "company", "order_group", "medication", "medication_item"),
    )
    if (
        request.name != request_name or request.docstatus != 1 or not request.modified
        or request.status != "active-Medication Request Status"
        or request.patient != encounter.patient or request.company != appointment.company
        or request.order_group != encounter.name or request.medication != row.medication
        or request.medication_item != row.drug_code
        or not all(production_linked._identity(value) for value in (row.medication, row.drug_code))
    ):
        raise ValueError()
    return {
        "appointment_number": appointment.name,
        "request": request.name,
        "version": str(request.modified),
        "medication": request.medication,
        "item_code": request.medication_item,
        "recipients": pharmacy_recipients(gateway, appointment.company, for_update=for_update),
    }
