"""Private Doctor authorization on an already-shared Medication Request."""

import json
from hashlib import sha256

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing, production_linked
from clinic_ui.runtime.dispensing_docinfo import release_docinfo
from clinic_ui.runtime.dispensing_release_facts import (
    release_marker, require_blank_release_history, verify_release_marker,
)


_DOCTYPE = "Medication Request"
_FIELD = "custom_dispensing_release"
_DISPLAY = ("quantity", "dosage", "dosage_form", "period", "comment")
_EVIDENCE = ("appointment_number", "request", "version", "medication", "item_code", "recipients", "review_token")


def _review_request(gateway, appointment_number, request_name, *, for_update):
    frappe = gateway.frappe
    actor = frappe.session.user
    if frappe.session.data.get("impersonated_by"):
        raise ValueError()
    review = dispensing._reviewed_release(gateway, appointment_number, request_name, for_update=for_update)
    request = frappe.get_doc(_DOCTYPE, request_name, for_update=for_update)
    if (
        request.doctype != _DOCTYPE or request.name != review["request"] or request.owner != actor
        or not all(
            frappe.permissions.has_permission(_DOCTYPE, ptype=ptype, doc=request, user=actor, print_logs=False)
            for ptype in ("read", "write", "submit")
        )
    ):
        raise ValueError()
    gateway._linked_fields(_DOCTYPE, (*_DISPLAY, _FIELD, "practitioner", "qty_invoiced"))
    gateway._linked_fields(_DOCTYPE, (_FIELD,), ptype="write")
    appointment = frappe.get_doc("Patient Appointment", appointment_number, for_update=for_update)
    if (
        appointment.name != review["appointment_number"] or request.practitioner != appointment.practitioner
        or request.patient != appointment.patient or request.company != appointment.company
        or str(request.modified) != review["version"] or request.medication != review["medication"]
        or request.medication_item != review["item_code"]
    ):
        raise ValueError()
    return review, request


def _roster_marker(request, shares, recipients):
    marker = release_marker(request, shares, request.modified)
    if tuple(sorted(row["user"] for row in shares)) != recipients:
        raise ValueError()
    return marker


def _reviewed_shares(frappe, request, recipients, *, for_update):
    shares, versions = release_docinfo(frappe, request)
    marker = _roster_marker(request, shares, recipients)
    placeholders = ", ".join(["%s"] * len(recipients))
    # Find all collation-equivalent document rows first. An exact Python
    # match on the entire roster and row contents follows the native read.
    query = (
        f"SELECT *, (user IN ({placeholders})) AS reviewed_user FROM `tabDocShare` "
        "WHERE share_doctype = %s AND share_name = %s"
    )
    params = (*recipients, _DOCTYPE, request.name)
    reads = [frappe.db.sql(query, params, as_dict=True)]
    if for_update:
        reads.append(frappe.db.sql(query + " FOR UPDATE", params, as_dict=True))
    for rows in reads:
        if any(row["reviewed_user"] != 1 for row in rows):
            raise ValueError()
        exact_rows = [{key: value for key, value in row.items() if key != "reviewed_user"} for row in rows]
        if _roster_marker(request, exact_rows, recipients) != marker:
            raise ValueError()
    return marker, shares, versions


def _read_evidence(frappe, review, request, *, for_update):
    status = {key: review[key] for key in ("appointment_number", "request", "version")}
    try:
        if not all(production_linked._identity(getattr(request, field)) for field in ("dosage", "dosage_form", "period")):
            raise ValueError()
        marker, shares, versions = _reviewed_shares(frappe, request, review["recipients"], for_update=for_update)
        if request.custom_dispensing_release not in (None, ""):
            verify_release_marker(request, shares, versions)
            return {"state": "recorded", **status}, None
        require_blank_release_history(versions)
        token_payload = json.dumps(
            ["clinic-ui:dispensing-authorization:v1", review["appointment_number"], marker], separators=(",", ":"),
        )
        return {
            **review,
            **{field: getattr(request, field) for field in _DISPLAY},
            "recipients": list(review["recipients"]),
            "state": "ready", "review_token": sha256(token_payload.encode()).hexdigest(),
        }, marker
    except Exception:
        return {"state": "manual_review", **status}, None


def review_authorization(gateway, appointment_number, request_name):
    """Return fresh native evidence without acquiring write locks or saving."""
    try:
        review, request = _review_request(gateway, appointment_number, request_name, for_update=False)
        response, _ = _read_evidence(gateway.frappe, review, request, for_update=False)
        return response
    except Exception:
        raise LinkedEncounterError("dispensing authorization review unavailable") from None


def confirm_authorization(gateway, expected):
    """Compare the reviewed facts under locks; caller owns the transaction."""
    try:
        if not isinstance(expected, dict) or expected.keys() != set(_EVIDENCE):
            raise ValueError()
        review, request = _review_request(gateway, expected["appointment_number"], expected["request"], for_update=True)
        response, marker = _read_evidence(gateway.frappe, review, request, for_update=True)
        if response["state"] != "ready" or expected != {key: response[key] for key in _EVIDENCE}:
            raise ValueError()
        request.custom_dispensing_release = marker
        request.save()
    except Exception:
        raise LinkedEncounterError("dispensing authorization confirmation unavailable") from None
