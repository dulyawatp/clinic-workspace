"""Fresh, visit-bound billing reads for an already-authorized shared estimate."""

from decimal import Decimal
from hashlib import sha256

from clinic_ui.core.cashier_billing_handoff import MAX_ROWS, _MAX_SAFE_QUANTITY
from clinic_ui.runtime.cashier_medication_sources import medication_sources
from clinic_ui.runtime.doctor_billing_handoff_source import _identifier, _positive_quantity, _revision_timestamp
from clinic_ui.runtime.medication_billing_rows import _mixed_source_ids


_INSURANCE_FIELDS = ("insurance_policy", "insurance_payor", "insurance_coverage")


def _one(db, doctype, name, fields, *, exact=False):
    if not _identifier(name):
        return None
    projection = ["name", *fields] if exact else list(fields)
    row = db.get_value(doctype, name, projection, as_dict=True, cache=False)
    if row and exact and row["name"] != name:
        return None
    return row


def _has_competing_invoice(db, appointment, encounter, labs, medications):
    params = (appointment, encounter)
    sql = """SELECT 1 FROM `tabSales Invoice Item`
             WHERE (reference_dt = 'Patient Appointment' AND reference_dn = %s)
                OR (reference_dt = 'Patient Encounter' AND reference_dn = %s)"""
    for doctype, refs in (("Service Request", labs), ("Medication Request", medications)):
        if refs:
            placeholders = ", ".join(["%s"] * len(refs))
            sql += f"\nOR (reference_dt = %s AND reference_dn IN ({placeholders}))"
            params += (doctype, *sorted(refs))
    return bool(db.sql(sql + "\nLIMIT 1", params))


def _has_unsupported_sources(db, encounter, *, mixed):
    sql = """SELECT 1 FROM `tabProcedure Prescription`
             WHERE parent = %s AND parenttype = 'Patient Encounter' AND parentfield = 'procedure_prescription'
             UNION ALL
             SELECT 1 FROM `tabTherapy Plan Detail`
             WHERE parent = %s AND parenttype = 'Patient Encounter' AND parentfield = 'therapies'"""
    params = (encounter,) * 2
    if not mixed:
        sql += """
             UNION ALL
             SELECT 1 FROM `tabDrug Prescription`
             WHERE parent = %s AND parenttype = 'Patient Encounter' AND parentfield = 'drug_prescription'
             UNION ALL
             SELECT 1 FROM `tabMedication Request`
             WHERE order_group = %s"""
        params += (encounter,) * 2
    return bool(db.sql(sql + "\nLIMIT 1", params))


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
    medications = {}
    if estimate_only:
        medications = {row.source_ref: row for row in handoff.rows if row.kind == "medication"}
    mixed = bool(medications)
    if (
        len(consultation) != 1
        or len(handoff.rows) != 1 + len(labs) + len(medications)
        or appointment_name in labs
        or appointment_name in medications
        or labs.keys() & medications.keys()
        or not all(_identifier(row.source_ref) and _identifier(row.item_ref) for row in handoff.rows)
    ):
        return None

    appointment = _one(db, "Patient Appointment", appointment_name, (
        "company", "patient", "practitioner", "docstatus", "status", "invoiced",
        "paid_amount", "ref_sales_invoice", "modified", *_INSURANCE_FIELDS,
    ), exact=mixed)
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
    # SQL collation can match nonidentical strings. Recheck mixed visit links exactly.
    encounters = db.sql(
        f"""SELECT name{', appointment' if mixed else ''}, patient, practitioner, company, docstatus, invoiced,
                  insurance_policy, insurance_payor, insurance_coverage, modified
           FROM `tabPatient Encounter` WHERE appointment = %s LIMIT 2""",
        (appointment_name,), as_dict=True,
    )
    if len(encounters) != 1:
        return None
    encounter = encounters[0]
    encounter_name = encounter["name"]
    if (
        not _identifier(encounter_name)
        or (mixed and encounter["appointment"] != appointment_name)
        or encounter["docstatus"] != 1
        or encounter["invoiced"] != 0
        or encounter["company"] != company
        or encounter["patient"] != appointment["patient"]
        or encounter["practitioner"] != appointment["practitioner"]
        or any(row[field] for row in (appointment, encounter) for field in _INSURANCE_FIELDS)
        or _has_unsupported_sources(db, encounter_name, mixed=mixed)
    ):
        return None
    practitioner_name = appointment["practitioner"]
    practitioner = _one(db, "Healthcare Practitioner", practitioner_name, (
        "status", "user_id", "op_consulting_charge_item", "op_consulting_charge",
        "enable_free_follow_ups", "modified",
    ), exact=mixed)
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
        or db.sql(
            """SELECT 1 FROM (
                   SELECT reference_dt, reference_dn FROM `tabFee Validity`
                   WHERE (reference_dt, reference_dn) IN (('Patient Appointment', %s), ('Patient Encounter', %s))
                   UNION ALL
                   SELECT reference_dt, reference_dn FROM `tabFee Validity Reference`
                   WHERE (reference_dt, reference_dn) IN (('Patient Appointment', %s), ('Patient Encounter', %s))
               ) AS linked_validity LIMIT 1""",
            (appointment_name, encounter_name) * 2,
        )
    ):
        return None

    # Read one beyond expected size so an extra source cannot disappear.
    limit = len(labs) + 1
    requests = db.sql(
        f"""SELECT name{', order_group' if mixed else ''}, docstatus, patient, company,
                  source_doc, practitioner, template_dt, template_dn,
                  quantity, qty_invoiced, billing_status, status, item_code, insurance_coverage, modified
           FROM `tabService Request` WHERE order_group = %s LIMIT %s""",
        (encounter_name, limit), as_dict=True,
    )
    children = db.sql(
        f"""SELECT service_request, lab_test_code, observation_template, invoiced
                  {', parent, parenttype, parentfield' if mixed else ''}
           FROM `tabLab Prescription`
           WHERE parent = %s AND parenttype = 'Patient Encounter' AND parentfield = 'lab_test_prescription'
           LIMIT %s""",
        (encounter_name, limit), as_dict=True,
    )
    children_by_ref = {child["service_request"]: child for child in children}
    if (
        not len(requests) == len(children) == len(labs)
        or not set(children_by_ref) == set(labs) == {request["name"] for request in requests}
        or _has_competing_invoice(db, appointment_name, encounter_name, labs, medications)
    ):
        return None

    revisions = [
        ("Patient Appointment", appointment_name, appointment["modified"]),
        ("Patient Encounter", encounter_name, encounter["modified"]),
        ("Healthcare Practitioner", practitioner_name, practitioner["modified"]),
    ]
    for request in requests:
        name = request["name"]
        row, child = labs[name], children_by_ref[name]
        template_name = request["template_dn"]
        if (
            request["docstatus"] != 1
            or (mixed and (
                request["order_group"] != encounter_name
                or child["parent"] != encounter_name
                or child["parenttype"] != "Patient Encounter"
                or child["parentfield"] != "lab_test_prescription"
            ))
            or request["status"] != "active-Request Status"
            or not request["billing_status"] == row.billing_status_at_snapshot == "Pending"
            or row.state != "snapshot"
            or not _same_lab_quantity(request["quantity"], row.quantity, mixed=mixed)
            or request["qty_invoiced"] != 0
            or request["insurance_coverage"]
            or request["source_doc"] != "Patient Encounter"
            or request["company"] != company
            or request["patient"] != appointment["patient"]
            or request["practitioner"] != practitioner_name
            or request["template_dt"] != "Lab Test Template"
            or template_name != child["lab_test_code"]
            or request["item_code"] != row.item_ref
            or child["observation_template"]
            or type(child["invoiced"]) is not int
            or child["invoiced"] != 0
        ):
            return None
        template = _one(
            db, "Lab Test Template", template_name, ("disabled", "is_billable", "item", "modified"), exact=mixed,
        )
        if not template or template["disabled"] != 0 or template["is_billable"] != 1 or template["item"] != row.item_ref:
            return None
        revisions.extend((
            ("Service Request", name, request["modified"]),
            ("Lab Test Template", template_name, template["modified"]),
        ))

    parts = [(doctype, name, _revision_timestamp(modified)) for doctype, name, modified in revisions]
    if not all(stamp for _, _, stamp in parts):
        return None
    revision = sha256("\0".join("\0".join(part) for part in sorted(parts)).encode()).hexdigest()
    event_id = "reprojection-" + sha256(f"{appointment_name}\0{encounter_name}\0{revision}".encode()).hexdigest()
    if not mixed and (handoff.source_revision != revision or handoff.event_id != event_id):
        return None

    patient = _one(db, "Patient", appointment["patient"], ("status", "customer"), exact=mixed)
    if not patient or patient["status"] != "Active":
        return None
    customer_name = patient["customer"]
    customer = _one(db, "Customer", customer_name, ("disabled", "customer_type"), exact=mixed)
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
    """Resolve fresh sources for private estimates, not invoice preview or posting."""
    try:
        return _resolve_sources(gateway.frappe.db, handoff, estimate_only=True)
    except Exception:
        return None
