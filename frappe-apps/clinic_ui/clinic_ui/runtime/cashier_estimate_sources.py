"""Fresh, visit-bound billing reads for an already-authorized shared estimate."""

from decimal import Decimal
from hashlib import sha256

from clinic_ui.core.cashier_billing_handoff import MAX_ROWS, _MAX_SAFE_QUANTITY
from clinic_ui.core.text import is_procedure_template_name
from clinic_ui.runtime.cashier_medication_sources import medication_sources
from clinic_ui.runtime.doctor_billing_handoff_source import _identifier, _positive_quantity, _revision_timestamp
from clinic_ui.runtime.medication_billing_rows import _mixed_source_ids


_INSURANCE_FIELDS = ("insurance_policy", "insurance_payor", "insurance_coverage")
_PROCEDURE_TEMPLATE = "Clinical Procedure Template"


def _one(db, doctype, name, fields, *, exact=False):
    valid_name = is_procedure_template_name if doctype == _PROCEDURE_TEMPLATE else _identifier
    if not valid_name(name):
        return None
    projection = ["name", *fields] if exact else list(fields)
    row = db.get_value(doctype, name, projection, as_dict=True, cache=False)
    if row and exact and row["name"] != name:
        return None
    return row


def _exists(db, doctype, filters):
    # Internal evidence only: a list filtered to visible documents could hide a conflict.
    return bool(db.get_values(
        doctype, filters, ["name"], as_dict=True, cache=False, order_by=None, limit=1,
    ))


def _reference_filters(appointment, encounter, labs=(), medications=()):
    # Keep type/name pairs together in one Frappe query, not one scan per source.
    filters = []
    for doctype, refs in (
        ("Patient Appointment", [appointment]), ("Patient Encounter", [encounter]),
        ("Service Request", sorted(labs)), ("Medication Request", sorted(medications)),
    ):
        if not refs:
            continue
        if filters:
            filters.append("or")
        filters.append([["reference_dt", "=", doctype], "and", ["reference_dn", "in", refs]])
    return filters


def _has_unsupported_sources(db, encounter, *, mixed, procedures):
    children = [("Therapy Plan Detail", "therapies")]
    if not procedures:
        children.append(("Procedure Prescription", "procedure_prescription"))
    if not mixed:
        children.append(("Drug Prescription", "drug_prescription"))
    for doctype, field in children:
        if _exists(db, doctype, {
            "parent": encounter, "parenttype": "Patient Encounter", "parentfield": field,
        }):
            return True
    return not mixed and _exists(db, "Medication Request", {"order_group": encounter})


def _same_lab_quantity(native, snapshot, *, mixed):
    if not mixed:
        return native == snapshot == 1
    quantity = _positive_quantity(native)
    return (
        quantity is not None
        and native <= _MAX_SAFE_QUANTITY
        and quantity == snapshot
        and (not isinstance(native, Decimal) or native == Decimal(str(quantity)))
    )


def _procedure_template(db, request, child, row):
    template_name = request["template_dn"]
    if (
        not _identifier(child["name"])
        or not template_name == child["procedure"] == row.service_display
        or type(child["no_of_sessions"]) is not int
        or type(row.quantity) is not int
        or isinstance(request["quantity"], bool)
        or not child["no_of_sessions"] == request["quantity"] == row.quantity == 1
        or isinstance(request["qty_invoiced"], bool)
    ):
        return None
    template = _one(
        db, _PROCEDURE_TEMPLATE, template_name, ("disabled", "is_billable", "consume_stock", "item", "modified"),
        exact=True,
    )
    if (
        not template
        or template["disabled"] != 0
        or template["is_billable"] != 1
        or template["consume_stock"] != 0
        or template["item"] != row.item_ref
    ):
        return None
    item = _one(db, "Item", row.item_ref, ("disabled", "is_sales_item", "is_stock_item"), exact=True)
    if not item or item["disabled"] != 0 or item["is_sales_item"] != 1 or item["is_stock_item"] != 0:
        return None
    return template


def _resolve_sources(db, handoff, *, estimate_only=False):
    appointment_name, company = handoff.appointment_number, handoff.company
    if (
        handoff.source_event != "authorized_reprojection"
        or handoff.recipient_role_code != "CAS_SHARED"
        or handoff.recipient_user != company
        or not all(_identifier(key) for key in (appointment_name, company, handoff.producer_user))
        or not 1 <= len(handoff.rows) <= MAX_ROWS
    ):
        return None
    consultation = [row for row in handoff.rows if row.kind == "consultation"]
    labs = {row.source_ref: row for row in handoff.rows if row.kind == "lab"}
    procedures = {row.source_ref: row for row in handoff.rows if row.kind == "procedure"}
    service_orders = labs | procedures
    medications = {}
    if estimate_only:
        medications = {row.source_ref: row for row in handoff.rows if row.kind == "medication"}
    mixed = bool(medications)
    exact = mixed or bool(procedures)
    if (
        len(consultation) != 1
        or len(handoff.rows) != 1 + len(service_orders) + len(medications)
        or appointment_name in service_orders
        or appointment_name in medications
        or service_orders.keys() & medications.keys()
        or not all(_identifier(row.source_ref) and _identifier(row.item_ref) for row in handoff.rows)
    ):
        return None

    appointment = _one(db, "Patient Appointment", appointment_name, (
        "company", "patient", "practitioner", "docstatus", "status", "invoiced",
        "paid_amount", "ref_sales_invoice", "modified", *_INSURANCE_FIELDS,
    ), exact=exact)
    if (
        not appointment
        or appointment["company"] != company
        or appointment["docstatus"] != 0
        or appointment["status"] != "Closed"
        or not appointment["invoiced"] == appointment["paid_amount"] == 0
        or appointment["ref_sales_invoice"]
        or not _identifier(appointment["patient"])
        or not _identifier(appointment["practitioner"])
    ):
        return None
    # SQL collation can match nonidentical strings. Recheck exact visit links.
    encounters = db.get_values(
        "Patient Encounter", {"appointment": appointment_name},
        ["name", "appointment", "patient", "practitioner", "company", "docstatus", "invoiced",
         *_INSURANCE_FIELDS, "modified"],
        as_dict=True, cache=False, order_by=None, limit=2,
    )
    if len(encounters) != 1:
        return None
    encounter = encounters[0]
    encounter_name = encounter["name"]
    if (
        not _identifier(encounter_name)
        or (exact and encounter["appointment"] != appointment_name)
        or encounter["docstatus"] != 1
        or encounter["invoiced"] != 0
        or encounter["company"] != company
        or encounter["patient"] != appointment["patient"]
        or encounter["practitioner"] != appointment["practitioner"]
        or any(row[field] for row in (appointment, encounter) for field in _INSURANCE_FIELDS)
        or _has_unsupported_sources(db, encounter_name, mixed=mixed, procedures=procedures)
    ):
        return None
    practitioner_name = appointment["practitioner"]
    practitioner = _one(db, "Healthcare Practitioner", practitioner_name, (
        "status", "user_id", "op_consulting_charge_item", "op_consulting_charge",
        "enable_free_follow_ups", "modified",
    ), exact=exact)
    charge = consultation[0]
    if (
        not practitioner
        or practitioner["status"] != "Active"
        or practitioner["user_id"] != handoff.producer_user
        or charge.source_ref != appointment_name
        or charge.item_ref != practitioner["op_consulting_charge_item"]
        or charge.quantity != 1
        or charge.state != "unknown"
        or charge.billing_status_at_snapshot is not None
        or practitioner["enable_free_follow_ups"] != 0
        or any(
            db.get_single_value("Healthcare Settings", field, cache=False) != 0
            for field in ("enable_free_follow_ups", "apply_free_follow_ups_on_encounters")
        )
        or any(
            _exists(db, table, _reference_filters(appointment_name, encounter_name))
            for table in ("Fee Validity", "Fee Validity Reference")
        )
    ):
        return None

    # Read one beyond expected size so an extra source cannot disappear.
    requests = db.get_values(
        "Service Request", {"order_group": encounter_name},
        ["name", "order_group", "docstatus", "patient", "company", "source_doc", "practitioner",
         "template_dt", "template_dn", "quantity", "qty_invoiced", "billing_status", "status",
         "item_code", "insurance_coverage", "modified"],
        as_dict=True, cache=False, order_by=None, limit=len(service_orders) + 1,
    )
    lab_children = db.get_values(
        "Lab Prescription", {"parent": encounter_name, "parenttype": "Patient Encounter",
                             "parentfield": "lab_test_prescription"},
        ["service_request", "lab_test_code", "observation_template", "invoiced",
         "parent", "parenttype", "parentfield"],
        as_dict=True, cache=False, order_by=None, limit=len(labs) + 1,
    )
    procedure_children = db.get_values(
        "Procedure Prescription", {"parent": encounter_name, "parenttype": "Patient Encounter",
                                   "parentfield": "procedure_prescription"},
        ["name", "service_request", "procedure", "no_of_sessions", "parent", "parenttype", "parentfield"],
        as_dict=True, cache=False, order_by=None, limit=len(procedures) + 1,
    ) if procedures else ()
    labs_by_ref = {child["service_request"]: child for child in lab_children}
    procedures_by_ref = {child["service_request"]: child for child in procedure_children}
    if (
        len(requests) != len(service_orders)
        or service_orders.keys() != {request["name"] for request in requests}
        or len(lab_children) != len(labs)
        or labs_by_ref.keys() != labs.keys()
        or len(procedure_children) != len(procedures)
        or procedures_by_ref.keys() != procedures.keys()
        or _exists(db, "Sales Invoice Item", _reference_filters(
            appointment_name, encounter_name, service_orders, medications,
        ))
    ):
        return None

    revisions = [
        ("Patient Appointment", appointment_name, appointment["modified"]),
        ("Patient Encounter", encounter_name, encounter["modified"]),
        ("Healthcare Practitioner", practitioner_name, practitioner["modified"]),
    ]
    for request in requests:
        name = request["name"]
        row = service_orders[name]
        procedure = row.kind == "procedure"
        child = procedures_by_ref[name] if procedure else labs_by_ref[name]
        parentfield = "procedure_prescription" if procedure else "lab_test_prescription"
        template_type = _PROCEDURE_TEMPLATE if procedure else "Lab Test Template"
        template_name = request["template_dn"]
        if (
            request["docstatus"] != 1
            or (exact and (
                request["order_group"] != encounter_name
                or child["parent"] != encounter_name
                or child["parenttype"] != "Patient Encounter"
                or child["parentfield"] != parentfield
            ))
            or request["status"] != "active-Request Status"
            or not request["billing_status"] == row.billing_status_at_snapshot == "Pending"
            or row.state != "snapshot"
            or request["qty_invoiced"] != 0
            or request["insurance_coverage"]
            or request["source_doc"] != "Patient Encounter"
            or request["company"] != company
            or request["patient"] != appointment["patient"]
            or request["practitioner"] != practitioner_name
            or request["template_dt"] != template_type
            or request["item_code"] != row.item_ref
        ):
            return None
        if procedure:
            template = _procedure_template(db, request, child, row)
            if not template:
                return None
        else:
            if (
                not _same_lab_quantity(request["quantity"], row.quantity, mixed=mixed)
                or template_name != child["lab_test_code"]
                or child["observation_template"]
                or type(child["invoiced"]) is not int
                or child["invoiced"] != 0
            ):
                return None
            template = _one(
                db, template_type, template_name, ("disabled", "is_billable", "item", "modified"), exact=exact,
            )
            if (
                not template
                or template["disabled"] != 0
                or template["is_billable"] != 1
                or template["item"] != row.item_ref
            ):
                return None
        revisions.extend((
            ("Service Request", name, request["modified"]),
            (template_type, template_name, template["modified"]),
        ))

    parts = [(doctype, name, _revision_timestamp(modified)) for doctype, name, modified in revisions]
    if not all(stamp for _, _, stamp in parts):
        return None
    revision = sha256("\0".join("\0".join(part) for part in sorted(parts)).encode()).hexdigest()
    event_id = "reprojection-" + sha256(f"{appointment_name}\0{encounter_name}\0{revision}".encode()).hexdigest()
    if not mixed and (handoff.source_revision != revision or handoff.event_id != event_id):
        return None

    patient = _one(db, "Patient", appointment["patient"], ("status", "customer"), exact=exact)
    if not patient or patient["status"] != "Active":
        return None
    customer_name = patient["customer"]
    customer = _one(db, "Customer", customer_name, ("disabled", "customer_type"), exact=exact)
    if not customer or customer["disabled"] != 0 or customer["customer_type"] != "Individual":
        return None
    if mixed:
        evidence = medication_sources(db, encounter, medications)
        if evidence is None:
            return None
        revision, event_id = _mixed_source_ids(appointment_name, revision, event_id, customer_name, *evidence)
        if handoff.source_revision != revision or handoff.event_id != event_id:
            return None
    return appointment["patient"], customer_name, practitioner["op_consulting_charge"], practitioner_name


def resolve_sources(gateway, handoff):
    """Return internal (patient, customer, practitioner_charge, practitioner), or None."""
    try:
        return _resolve_sources(gateway.frappe.db, handoff)
    except Exception:
        return None


def resolve_estimate_sources(gateway, handoff):
    """Resolve fresh sources for estimates and mixed-visit invoice review and issue."""
    try:
        return _resolve_sources(gateway.frappe.db, handoff, estimate_only=True)
    except Exception:
        return None
