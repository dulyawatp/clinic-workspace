"""Private reviewed medication billing sources for a submitted Doctor visit."""

from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_authorization
from clinic_ui.runtime.medication_billing_evidence import (
    _fields_readable,
    _revision_timestamp,
    medication_billing_evidence,
)


_APPOINTMENT = "Patient Appointment"
_ENCOUNTER = "Patient Encounter"
_REQUEST = "Medication Request"
_CHILD = "Drug Prescription"
_ACTIVE = "active-Medication Request Status"
_PENDING = "Pending"
_APPOINTMENT_FIELDS = ("patient", "practitioner", "company")
_ENCOUNTER_FIELDS = (
    "appointment", "patient", "practitioner", "company", "drug_prescription",
)
_CHILD_FIELDS = ("medication_request", "medication", "drug_code")
_REQUEST_FIELDS = (
    "patient", "company", "practitioner", "order_group", "status", "billing_status",
    "medication", "medication_item", "quantity", "qty_invoiced",
    "number_of_repeats_allowed", "total_dispensable_quantity",
)
_EVIDENCE_FIELDS = (
    "request", "medication", "item_code", "billable", "stock_uom",
    "medication_version",
)


def _identity(value):
    return is_valid_text(value, 140) and value == value.strip()


def _submitted(doc):
    status = getattr(doc, "docstatus", None)
    return isinstance(status, int) and not isinstance(status, bool) and status == 1


def _read_visit(gateway, appointment, encounter):
    """Recheck the already-authorized Doctor visit pair identity."""
    appointment.check_permission("read")
    encounter.check_permission("read")
    frappe = gateway.frappe
    if not (
        _fields_readable(gateway, frappe.get_meta(_APPOINTMENT), _APPOINTMENT_FIELDS)
        and _fields_readable(gateway, frappe.get_meta(_ENCOUNTER), _ENCOUNTER_FIELDS)
    ):
        raise ValueError()
    if (
        getattr(appointment, "doctype", None) != _APPOINTMENT
        or not _identity(getattr(appointment, "name", None))
        or not _identity(getattr(appointment, "patient", None))
        or not _identity(getattr(appointment, "practitioner", None))
        or not _identity(getattr(appointment, "company", None))
        or getattr(encounter, "doctype", None) != _ENCOUNTER
        or not _identity(getattr(encounter, "name", None))
        or not _submitted(encounter)
        or getattr(encounter, "appointment", None) != appointment.name
        or getattr(encounter, "patient", None) != appointment.patient
        or getattr(encounter, "practitioner", None) != appointment.practitioner
        or getattr(encounter, "company", None) != appointment.company
    ):
        raise ValueError()


def _read_children(gateway, encounter):
    """Validate exact native Drug Prescription child identity and order."""
    rows = getattr(encounter, "drug_prescription", None)
    if not isinstance(rows, (list, tuple)):
        raise ValueError()
    frappe = gateway.frappe
    if rows and not _fields_readable(
        gateway, frappe.get_meta(_CHILD), _CHILD_FIELDS, parenttype=_ENCOUNTER,
    ):
        raise ValueError()
    seen_children = set()
    seen_requests = set()
    for row in rows:
        if (
            getattr(row, "doctype", None) != _CHILD
            or not _submitted(row)
            or not _identity(getattr(row, "name", None))
            or row.name in seen_children
            or getattr(row, "parent", None) != encounter.name
            or getattr(row, "parenttype", None) != _ENCOUNTER
            or getattr(row, "parentfield", None) != "drug_prescription"
            or not _identity(getattr(row, "medication_request", None))
            or row.medication_request in seen_requests
            or not _identity(getattr(row, "medication", None))
            or not _identity(getattr(row, "drug_code", None))
        ):
            raise ValueError()
        if frappe.has_permission(
            _CHILD, ptype="read", doc=row, user=frappe.session.user,
        ) is not True:
            raise ValueError()
        seen_children.add(row.name)
        seen_requests.add(row.medication_request)
    return tuple(rows)


def _request_references(gateway, encounter, children):
    """Compare the complete child reference set with every native request."""
    frappe = gateway.frappe
    expected = {child.medication_request for child in children}
    rows = frappe.get_list(
        _REQUEST,
        filters={"order_group": encounter.name},
        fields=["name"],
        order_by="name asc",
        limit_page_length=len(children) + 1,
    )
    if not isinstance(rows, (list, tuple)) or len(rows) != len(children):
        raise ValueError()
    names = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"name"}
            or not _identity(row["name"])
        ):
            raise ValueError()
        names.add(row["name"])
    if names != expected:
        raise ValueError()
    # Native list rules can hide extra requests. Count only this order group;
    # do not retrieve hidden IDs, and do not restrict lifecycle or docstatus.
    count = frappe.db.count(
        _REQUEST, filters={"order_group": encounter.name},
    )
    if type(count) is not int or count != len(names):
        raise ValueError()


def _reviewed_request(gateway, appointment, encounter, child):
    """Authorize one recorded request and project only evidenced billing facts."""
    frappe = gateway.frappe
    review = dispensing_authorization.review_authorization(
        gateway, appointment.name, child.medication_request,
    )
    if not isinstance(review, dict):
        raise ValueError()
    if (
        review.get("state") != "recorded"
        or review.get("appointment_number") != appointment.name
        or review.get("request") != child.medication_request
        or not _identity(review.get("version"))
    ):
        raise ValueError()
    request = frappe.get_doc(_REQUEST, child.medication_request)
    request.check_permission("read")
    if not _fields_readable(gateway, frappe.get_meta(_REQUEST), _REQUEST_FIELDS):
        raise ValueError()
    if (
        getattr(request, "doctype", None) != _REQUEST
        or getattr(request, "name", None) != child.medication_request
        or not _submitted(request)
        or getattr(request, "status", None) != _ACTIVE
        or getattr(request, "billing_status", None) != _PENDING
        or getattr(request, "patient", None) != encounter.patient
        or getattr(request, "company", None) != encounter.company
        or getattr(request, "practitioner", None) != encounter.practitioner
        or getattr(request, "order_group", None) != encounter.name
        or getattr(request, "medication", None) != child.medication
        or getattr(request, "medication_item", None) != child.drug_code
    ):
        raise ValueError()
    modified = request.modified
    version = str(modified)
    quantity = request.quantity
    if (
        _revision_timestamp(modified) is None
        or version != review["version"]
        or type(quantity) is not int
        or quantity <= 0
        or type(request.qty_invoiced) not in (int, float)
        or request.qty_invoiced != 0
        or type(request.number_of_repeats_allowed) not in (int, float)
        or request.number_of_repeats_allowed != 0
        or type(request.total_dispensable_quantity) not in (int, float)
        or request.total_dispensable_quantity != quantity
    ):
        raise ValueError()
    evidence = medication_billing_evidence(gateway, request)
    if not isinstance(evidence, dict):
        raise ValueError()
    medication_version = evidence["medication_version"]
    if (
        evidence["request"] != request.name
        or evidence["medication"] != request.medication
        or evidence["item_code"] != request.medication_item
        or type(evidence["billable"]) is not bool
        or not _identity(evidence["stock_uom"])
        or not isinstance(medication_version, str)
        or _revision_timestamp(medication_version) != medication_version
    ):
        raise ValueError()
    return {
        **{field: evidence[field] for field in _EVIDENCE_FIELDS},
        "request_version": version,
        "quantity": quantity,
    }


def reviewed_medications(gateway, appointment, encounter):
    """Read an authorized visit; quantity proves neither conversion nor dispensing."""
    try:
        _read_visit(gateway, appointment, encounter)
        children = _read_children(gateway, encounter)
        _request_references(gateway, encounter, children)
        return tuple(
            _reviewed_request(gateway, appointment, encounter, child)
            for child in children
        )
    except Exception:
        raise LinkedEncounterError("reviewed medications unavailable") from None
