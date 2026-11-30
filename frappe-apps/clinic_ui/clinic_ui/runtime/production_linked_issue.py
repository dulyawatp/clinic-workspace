"""Submit the assigned native encounter in the request transaction."""

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError

ISSUE_ENABLED_KEY = "clinic_ui_production_linked_issue_enabled"


def _matches_encounter(encounter, context):
    return (
        encounter is not None
        and bool(encounter.creation)
        and encounter.appointment == context["appointment"]
        and encounter.patient == context["patient"]
        and encounter.practitioner == context["practitioner"]
    )


def issue_capability(gateway, encounter, context, summary):
    try:
        if (
            gateway.setting(ISSUE_ENABLED_KEY) is not True
            or not _matches_encounter(encounter, context)
            or encounter.docstatus != 0
            or not encounter.modified
            or not isinstance(summary, dict)
            or summary.get("id") != encounter.name
            or summary.get("docstatus") != 0
            or summary.get("modified") != str(encounter.modified)
        ):
            return False
        encounter.check_permission("submit")
        return True
    except Exception:
        return False


def submit_locked_encounter(gateway, appointment, encounter, context,
                            encounter_id, expected_version):
    if (
        not _matches_encounter(encounter, context)
        or appointment.name != context["appointment"]
        or appointment.patient != context["patient"]
        or appointment.practitioner != context["practitioner"]
        or encounter.company != appointment.company
        or encounter.name != encounter_id
        or encounter.docstatus != 0
        or not encounter.modified
        or str(encounter.modified) != expected_version
    ):
        raise LinkedEncounterError("stale encounter")
    gateway._submit_linked_encounter_native(encounter)
