"""Ordered, narrow SQL locks for the installed shared-publisher source lane."""

from decimal import Decimal, InvalidOperation
from hashlib import sha256

from clinic_ui.core.cashier_billing_handoff import (
    MAX_ROWS, BillingHandoffError, BillingHandoffRow, _validate_medication_row,
)
from clinic_ui.runtime import cashier_medication_sources, cashier_posting_guard as guard
from clinic_ui.runtime.doctor_billing_handoff_source import _identifier, _revision_timestamp
from clinic_ui.runtime.medication_billing_rows import _mixed_source_ids


def _get(value, key, default=None):
    return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)


def _deny():
    raise guard.PostingDenied("cashier source changed or is not eligible")


def _lock(cursor, doctype, name, fields):
    if not isinstance(name, str) or not name:
        _deny()
    selected = ("name", *fields)
    columns = ", ".join(f"`{field}`" for field in selected)
    cursor.execute(
        f"SELECT {columns} FROM `tab{doctype}` FORCE INDEX (`PRIMARY`) "
        "WHERE `name`=%s FOR UPDATE NOWAIT",
        (name,),
    )
    row = cursor.fetchone()
    if row is None or len(row) != len(selected) or row[0] != name:
        _deny()
    return dict(zip(fields, row[1:]))


def _quantity(value):
    if isinstance(value, bool):
        _deny()
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        _deny()
    if not result.is_finite() or result <= 0:
        _deny()
    return result


def _zero(value):
    return not isinstance(value, bool) and isinstance(value, (int, float, Decimal)) and value == 0


def _reviewed_lines(lines, consultation, labs, appointment_name, medications):
    expected = {
        ("Patient Appointment", appointment_name, _get(consultation, "item_ref")):
            _quantity(_get(consultation, "quantity"))
    }
    for row in labs:
        key = ("Service Request", _get(row, "source_ref"), _get(row, "item_ref"))
        if key in expected:
            _deny()
        expected[key] = _quantity(_get(row, "quantity"))
    for name, row in medications.items():
        expected[("Medication Request", name, row.item_ref)] = _quantity(row.quantity)

    actual = {}
    for line in lines:
        if not isinstance(line, guard.ReviewedLine):
            _deny()
        key = (line.reference_type, line.reference, line.item_code)
        if key in actual:
            _deny()
        if line.reference_type == "Medication Request" and (
            line.reference not in medications or line.stock_uom != medications[line.reference].stock_uom
        ):
            _deny()
        actual[key] = _quantity(line.qty)
    if actual != expected:
        _deny()


def lock_visit_sources(connection, handoff, evidence, encounter, lab_children) -> None:
    """Lock named sources only, not competing invoices or unlinked order-group members."""
    if (
        _get(handoff, "source_event") != "authorized_reprojection"
        or _get(handoff, "recipient_role_code") != "CAS_SHARED"
        or _get(handoff, "recipient_user") != _get(handoff, "company")
        or not isinstance(encounter, str)
        or not encounter
        or not isinstance(lab_children, dict)
    ):
        _deny()

    appointment_name = _get(handoff, "appointment_number")
    stored_revision = _get(handoff, "source_revision")
    expected_event = "reprojection-" + sha256(
        f"{appointment_name}\0{encounter}\0{stored_revision}".encode()
    ).hexdigest()
    rows = _get(handoff, "rows")
    scope = _get(evidence, "scope")
    lines = _get(evidence, "invoice_lines")
    if (
        not isinstance(rows, tuple)
        or len(rows) > MAX_ROWS
        or type(evidence) is not guard.ReviewedPosting
        or _get(evidence, "appointment") != appointment_name
        or _get(evidence, "company") != _get(handoff, "company")
        or _get(scope, "site") != _get(handoff, "site")
        or _get(scope, "company") != _get(evidence, "company")
        or not _get(evidence, "patient")
        or not _get(evidence, "customer")
        or not isinstance(lines, tuple)
    ):
        _deny()

    consultation_rows = [row for row in rows if _get(row, "kind") == "consultation"]
    labs = [row for row in rows if _get(row, "kind") == "lab"]
    medications = {}
    for row in rows:
        if _get(row, "kind") != "medication":
            continue
        if (
            not isinstance(row, BillingHandoffRow) or not _identifier(row.source_ref)
            or row.source_ref in medications or row.state != "snapshot"
        ):
            _deny()
        try:
            _validate_medication_row(row)
        except BillingHandoffError:
            _deny()
        medications[row.source_ref] = row
    if len(consultation_rows) != 1 or len(rows) != 1 + len(labs) + len(medications):
        _deny()
    if not medications and _get(handoff, "event_id") != expected_event:
        _deny()
    if medications and evidence.currency != "THB":
        _deny()
    consultation = consultation_rows[0]
    if (
        _get(consultation, "state") != "unknown"
        or _get(consultation, "billing_status_at_snapshot") is not None
        or _quantity(_get(consultation, "quantity")) != 1
    ):
        _deny()
    service_refs = [_get(row, "source_ref") for row in labs]
    if len(set(service_refs)) != len(service_refs) or set(service_refs) != set(lab_children):
        _deny()
    if any(
        _get(row, "state") != "snapshot"
        or _get(row, "billing_status_at_snapshot") != "Pending"
        for row in labs
    ):
        _deny()
    _reviewed_lines(lines, consultation, labs, appointment_name, medications)

    cursor = connection.cursor()
    try:
        appointment = _lock(cursor, "Patient Appointment", appointment_name, (
            "company", "patient", "practitioner", "docstatus", "status",
            "invoiced", "paid_amount", "ref_sales_invoice", "modified",
        ))
        if (
            appointment["docstatus"] != 0
            or appointment["status"] != "Closed"
            or not _zero(appointment["invoiced"])
            or not _zero(appointment["paid_amount"])
            or appointment["ref_sales_invoice"] not in (None, "")
            or appointment["company"] != _get(handoff, "company")
            or appointment["patient"] != _get(evidence, "patient")
        ):
            _deny()

        enc = _lock(cursor, "Patient Encounter", encounter, (
            "appointment", "patient", "practitioner", "company", "docstatus",
            "invoiced", "modified", "creation",
        ))
        if (
            enc["docstatus"] != 1
            or not _zero(enc["invoiced"])
            or enc["appointment"] != appointment_name
            or enc["patient"] != appointment["patient"]
            or enc["practitioner"] != appointment["practitioner"]
            or enc["company"] != appointment["company"]
        ):
            _deny()

        requests = {}
        for name in sorted(service_refs):
            requests[name] = _lock(cursor, "Service Request", name, (
                "docstatus", "patient", "company", "source_doc", "order_group",
                "practitioner", "template_dt", "template_dn", "quantity",
                "qty_invoiced", "billing_status", "status", "item_code",
                "insurance_coverage", "modified",
            ))
        reviewed_by_ref = {_get(row, "source_ref"): row for row in labs}
        for name, request in requests.items():
            reviewed = reviewed_by_ref[name]
            if (
                request["source_doc"] != "Patient Encounter"
                or request["order_group"] != encounter
                or request["practitioner"] != appointment["practitioner"]
                or request["company"] != appointment["company"]
                or request["patient"] != appointment["patient"]
                or request["template_dt"] != "Lab Test Template"
                or not _identifier(request["template_dn"])
                or not _identifier(request["item_code"])
                or request["item_code"] != _get(reviewed, "item_ref")
            ):
                _deny()

        child_order = sorted((lab_children[request], request) for request in service_refs)
        if len({child_name for child_name, _ in child_order}) != len(child_order):
            _deny()
        # Known child keys alone cannot detect new rows in the Encounter table field.
        cursor.execute(
            "SELECT `name`, `service_request` FROM `tabLab Prescription` FORCE INDEX (`parent`) "
            "WHERE `parent`=%s AND `parenttype`=%s AND `parentfield`=%s "
            "LIMIT %s FOR UPDATE NOWAIT",
            (encounter, "Patient Encounter", "lab_test_prescription", len(child_order) + 1),
        )
        current_children = cursor.fetchall()
        if len(current_children) != len(child_order) or set(current_children) != set(child_order):
            _deny()

        for child_name, request_name in child_order:
            child = _lock(cursor, "Lab Prescription", child_name, (
                "parent", "parenttype", "parentfield", "service_request",
                "lab_test_code", "observation_template", "invoiced",
            ))
            request = requests[request_name]
            if (
                child["parent"] != encounter
                or child["parenttype"] != "Patient Encounter"
                or child["parentfield"] != "lab_test_prescription"
                or child["service_request"] != request_name
                or child["lab_test_code"] != request["template_dn"]
                or child["observation_template"] not in (None, "")
                or type(child["invoiced"]) is not int
                or child["invoiced"] != 0
            ):
                _deny()

        practitioner = _lock(cursor, "Healthcare Practitioner", appointment["practitioner"], (
            "user_id", "status", "op_consulting_charge_item", "modified",
        ))
        templates = {}
        for name in sorted({request["template_dn"] for request in requests.values()}):
            templates[name] = _lock(cursor, "Lab Test Template", name, (
                "item", "is_billable", "disabled", "modified",
            ))
        patient = _lock(cursor, "Patient", appointment["patient"], ("customer", "status"))

        if (
            practitioner["user_id"] != _get(handoff, "producer_user")
            or practitioner["status"] != "Active"
            or patient["status"] != "Active"
            or patient["customer"] != _get(evidence, "customer")
        ):
            _deny()
        if (
            _get(consultation, "source_ref") != appointment_name
            or _get(consultation, "item_ref") != practitioner["op_consulting_charge_item"]
            or _quantity(_get(consultation, "quantity")) != 1
        ):
            _deny()

        revision_parts = []
        for doctype, name, modified in (
            ("Patient Appointment", appointment_name, appointment["modified"]),
            ("Patient Encounter", encounter, enc["modified"]),
            ("Healthcare Practitioner", appointment["practitioner"], practitioner["modified"]),
        ):
            stamp = _revision_timestamp(modified)
            if stamp is None:
                _deny()
            revision_parts.append((doctype, name, stamp))

        for source in labs:
            request_name = _get(source, "source_ref")
            request = requests[request_name]
            template = templates[request["template_dn"]]
            if (
                request["docstatus"] != 1
                or request["status"] != "active-Request Status"
                or request["billing_status"] != "Pending"
                or not _zero(request["qty_invoiced"])
                or request["insurance_coverage"] not in (None, "")
                or request["source_doc"] != "Patient Encounter"
                or request["order_group"] != encounter
                or request["template_dt"] != "Lab Test Template"
                or request["patient"] != appointment["patient"]
                or request["company"] != appointment["company"]
                or request["practitioner"] != appointment["practitioner"]
                or request["item_code"] != _get(source, "item_ref")
                or _quantity(request["quantity"]) != _quantity(_get(source, "quantity"))
                or template["item"] != request["item_code"]
                or type(template["is_billable"]) is not int
                or template["is_billable"] != 1
                or template["disabled"] not in (0, False)
            ):
                _deny()
            for source_doctype, modified in (
                ("Service Request", request["modified"]),
                ("Lab Test Template", template["modified"]),
            ):
                stamp = _revision_timestamp(modified)
                if stamp is None:
                    _deny()
                source_name = request_name if source_doctype == "Service Request" else request["template_dn"]
                revision_parts.append((source_doctype, source_name, stamp))

        revision = sha256(
            "\0".join("\0".join(part) for part in sorted(revision_parts)).encode()
        ).hexdigest()
        expected_event = "reprojection-" + sha256(
            f"{appointment_name}\0{encounter}\0{revision}".encode()
        ).hexdigest()
        if medications:
            customer = _lock(cursor, "Customer", patient["customer"], ("disabled", "customer_type"))
            if not _zero(customer["disabled"]) or customer["customer_type"] != "Individual":
                _deny()
            locked = cashier_medication_sources.locked_medication_sources(
                cursor, dict(enc, name=encounter), medications,
            )
            if locked is None:
                _deny()
            revision, expected_event = _mixed_source_ids(
                appointment_name, revision, expected_event, patient["customer"], *locked,
            )
        if revision != stored_revision or _get(handoff, "event_id") != expected_event:
            _deny()
    finally:
        cursor.close()
