"""Actor-scoped readback of one explicitly selected, already-issued invoice."""

import math
import re
from decimal import Decimal

from clinic_ui.core.text import is_valid_identifier


INVOICE = "Sales Invoice"
INVOICE_ITEM = "Sales Invoice Item"
APPOINTMENT = "Patient Appointment"
ENCOUNTER = "Patient Encounter"
SERVICE_REQUEST = "Service Request"
MEDICATION_REQUEST = "Medication Request"
DRUG_PRESCRIPTION = "Drug Prescription"
LAB_TEMPLATE = "Lab Test Template"
PROCEDURE_TEMPLATE = "Clinical Procedure Template"
PROCEDURE_PRESCRIPTION = "Procedure Prescription"

SUBMITTED_STATUSES = (
    "Submitted", "Paid", "Partly Paid", "Unpaid", "Overdue",
    "Unpaid and Discounted", "Partly Paid and Discounted", "Overdue and Discounted",
)
LINE_VALUES = ("qty", "rate", "amount", "discount_percentage", "discount_amount")
TOTAL_FIELDS = {
    "net_total": "net_total",
    "taxes_and_charges": "total_taxes_and_charges",
    "grand_total": "grand_total",
    "outstanding_amount": "outstanding_amount",
}
POSTED_FIELDS = ("items", "is_return", "return_against", "status")
INVOICE_FIELDS = (*POSTED_FIELDS, "patient", "customer", "company", "currency", *TOTAL_FIELDS.values())


def _identifier(value):
    return is_valid_identifier(value) and value == value.strip()


def _submitted(doc):
    value = getattr(doc, "docstatus", None)
    return isinstance(value, int) and not isinstance(value, bool) and value == 1


def _fields_readable(gateway, meta, fields, parenttype=None):
    if not fields:
        return True
    masked = meta.get_masked_fields(parenttype=parenttype)
    return (
        isinstance(masked, (list, tuple))
        and all(isinstance(getattr(field, "fieldname", None), str) for field in masked)
        and gateway._fields_readable(meta, fields, parenttype=parenttype) is True
    )


def _field_is(meta, field, kind, options):
    definition = meta.get_field(field)
    return (
        getattr(definition, "fieldtype", None) == kind
        and getattr(definition, "options", None) == options
    )


def _read_exact(gateway, doctype, name, fields=()):
    if not _identifier(name):
        return None
    frappe = gateway.frappe
    doc = frappe.get_doc(doctype, name)
    if (
        getattr(doc, "doctype", None) != doctype
        or getattr(doc, "name", None) != name
        or not frappe.has_permission(doctype, ptype="read", doc=doc, user=frappe.session.user)
        or not _fields_readable(gateway, frappe.get_meta(doctype), fields)
    ):
        return None
    return doc


def _read_children(gateway, parent, table, child_type, fields):
    frappe = gateway.frappe
    rows = getattr(parent, table, None)
    if not isinstance(rows, (list, tuple)) or not _fields_readable(
        gateway, frappe.get_meta(child_type), fields, parenttype=parent.doctype,
    ):
        return None
    seen = set()
    for row in rows:
        name = getattr(row, "name", None)
        if (
            not _identifier(name) or name in seen
            or getattr(row, "doctype", None) != child_type
            or getattr(row, "parent", None) != parent.name
            or getattr(row, "parenttype", None) != parent.doctype
            or getattr(row, "parentfield", None) != table
            or not frappe.has_permission(
                child_type, ptype="read", doc=row, user=frappe.session.user,
            )
        ):
            return None
        seen.add(name)
    return rows


def _read_posted_invoice(gateway, invoice_id, fields):
    invoice = _read_exact(gateway, INVOICE, invoice_id, fields)
    if (
        not _submitted(invoice)
        or invoice.status not in SUBMITTED_STATUSES
        or not isinstance(invoice.is_return, int)
        or invoice.is_return != 0
        or invoice.return_against not in (None, "")
    ):
        return None
    return invoice


def _invoice_items(gateway, invoice, extra_fields=()):
    frappe = gateway.frappe
    meta = frappe.get_meta(INVOICE_ITEM)
    if (
        not _field_is(frappe.get_meta(INVOICE), "items", "Table", INVOICE_ITEM)
        or not _field_is(meta, "reference_dt", "Link", "DocType")
        or not _field_is(meta, "reference_dn", "Dynamic Link", "reference_dt")
    ):
        return None
    return _read_children(
        gateway, invoice, "items", INVOICE_ITEM, ("reference_dt", "reference_dn", *extra_fields),
    )


def _direct_appointment(rows):
    if not rows:
        return None
    refs = [row.reference_dn for row in rows if row.reference_dt == APPOINTMENT]
    return refs[0] if len(refs) == 1 and _identifier(refs[0]) else None


def posted_invoice_appointment(gateway, invoice_id):
    """Return the single readable direct appointment anchor, not a projection."""
    try:
        invoice = _read_posted_invoice(gateway, invoice_id, POSTED_FIELDS)
        return None if invoice is None else _direct_appointment(_invoice_items(gateway, invoice))
    except Exception:
        return None


def _submitted_encounter(gateway, appointment, patient, company):
    frappe = gateway.frappe
    if not _fields_readable(
        gateway, frappe.get_meta(ENCOUNTER), ("appointment", "patient", "company"),
    ):
        return None
    rows = frappe.get_list(
        ENCOUNTER, filters={"appointment": appointment, "docstatus": 1},
        fields=["name"], limit_page_length=2,
    )
    if not isinstance(rows, (list, tuple)) or len(rows) != 1:
        return None
    encounter = _read_exact(gateway, ENCOUNTER, rows[0].get("name"))
    if (
        not _submitted(encounter)
        or encounter.appointment != appointment
        or encounter.patient != patient
        or encounter.company != company
    ):
        return None
    return encounter


def _encounter_request(gateway, reference, encounter):
    request = _read_exact(
        gateway, SERVICE_REQUEST, reference,
        ("patient", "company", "source_doc", "order_group", "template_dt", "template_dn"),
    )
    if (
        not _submitted(request)
        or request.patient != encounter.patient
        or request.company != encounter.company
        or request.source_doc != ENCOUNTER
        or request.order_group != encounter.name
        or not _identifier(request.template_dn)
    ):
        return None
    return request


def _prescription(gateway, encounter, request, table, child_type, fields, *, link="service_request"):
    if not _fields_readable(gateway, gateway.frappe.get_meta(ENCOUNTER), (table,)):
        return None
    children = _read_children(gateway, encounter, table, child_type, (link, *fields))
    matched = [child for child in (children or ()) if getattr(child, link) == request.name]
    return matched[0] if len(matched) == 1 else None


def _lab_matches(gateway, row, encounter, request):
    child = _prescription(
        gateway, encounter, request, "lab_test_prescription", "Lab Prescription",
        ("lab_test_code", "observation_template"),
    )
    if (
        child is None
        or child.lab_test_code != request.template_dn
        or child.observation_template not in (None, "")
    ):
        return False
    template = _read_exact(gateway, LAB_TEMPLATE, request.template_dn, ("item",))
    return template is not None and template.item == row.item_code


def _procedure_matches(gateway, row, encounter, request):
    frappe = gateway.frappe
    if (
        not _field_is(frappe.get_meta(ENCOUNTER), "procedure_prescription", "Table", PROCEDURE_PRESCRIPTION)
        or not _field_is(frappe.get_meta(PROCEDURE_PRESCRIPTION), "procedure", "Link", PROCEDURE_TEMPLATE)
        or not _fields_readable(gateway, frappe.get_meta(SERVICE_REQUEST), ("quantity",))
    ):
        return False
    child = _prescription(
        gateway, encounter, request, "procedure_prescription", PROCEDURE_PRESCRIPTION,
        ("procedure", "no_of_sessions"),
    )
    # Marley copies no_of_sessions into the Service Request's order quantity.
    # Use it only as a provenance bound, not as the invoice quantity or balance.
    ordered = _stored_number(request.quantity)
    billed = _stored_number(row.qty)
    if (
        child is None or child.procedure != request.template_dn
        or ordered is None or not ordered.is_integer()
        or ordered != _stored_number(child.no_of_sessions)
        or billed is None or not billed.is_integer() or not 0 < billed <= ordered
    ):
        return False
    template = _read_exact(gateway, PROCEDURE_TEMPLATE, request.template_dn, ("item", "consume_stock"))
    return (
        template is not None
        and template.item == row.item_code
        and isinstance(template.consume_stock, int)
        and template.consume_stock == 0
    )


def _medication_matches(gateway, row, encounter):
    frappe = gateway.frappe
    meta = frappe.get_meta(MEDICATION_REQUEST)
    if (
        not _field_is(meta, "order_group", "Link", ENCOUNTER)
        or not _field_is(meta, "medication_item", "Link", "Item")
        or not _field_is(frappe.get_meta(ENCOUNTER), "drug_prescription", "Table", DRUG_PRESCRIPTION)
        or not _field_is(frappe.get_meta(DRUG_PRESCRIPTION), "drug_code", "Link", "Item")
    ):
        return False
    request = _read_exact(
        gateway, MEDICATION_REQUEST, row.reference_dn, ("patient", "company", "order_group", "medication_item"),
    )
    # Stock Medication Request has an Encounter Link, not Service Request.source_doc.
    if (
        not _submitted(request)
        or request.patient != encounter.patient
        or request.company != encounter.company
        or request.order_group != encounter.name
        or request.medication_item != row.item_code
    ):
        return False
    child = _prescription(
        gateway, encounter, request, "drug_prescription", DRUG_PRESCRIPTION,
        ("drug_code",), link="medication_request",
    )
    return child is not None and child.drug_code == request.medication_item


def _stored_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def read_posted_charges(gateway, visit, invoice_id):
    """Return stored facts for one invoice, or ``None`` if unreadable/unproved.

    Caller must supply a server-resolved visit and an explicit invoice choice.
    Outstanding is the stored invoice balance, not a payment amount, and
    neither the lines nor totals imply completeness for the visit.
    """

    if not isinstance(visit, dict) or not _identifier(invoice_id):
        return None
    try:
        invoice = _read_posted_invoice(gateway, invoice_id, INVOICE_FIELDS)
        if invoice is None:
            return None
        appointment = _read_exact(
            gateway, APPOINTMENT, visit.get("appointment"),
            ("patient", "company", "template_dt", "template_dn"),
        )
        if (
            appointment is None
            or not _identifier(appointment.patient)
            or not _identifier(appointment.company)
            or invoice.patient != appointment.patient
            or invoice.company != appointment.company
        ):
            return None
        # Native procedure/template services can also reference an appointment.
        if not (
            (appointment.template_dt in (None, "") and appointment.template_dn in (None, ""))
            or (appointment.template_dt == "Appointment Type" and _identifier(appointment.template_dn))
        ):
            return None
        patient = _read_exact(gateway, "Patient", appointment.patient, ("customer",))
        if (
            patient is None
            or invoice.customer != patient.customer
            or _read_exact(gateway, "Customer", patient.customer) is None
        ):
            return None

        meta = gateway.frappe.get_meta(INVOICE)
        if not _field_is(meta, "patient", "Link", "Patient"):
            return None
        appointment_links = [
            field.fieldname for field in meta.fields
            if field.fieldtype == "Link" and field.options == APPOINTMENT
        ]
        if not _fields_readable(gateway, meta, appointment_links) or any(
            getattr(invoice, field, None) != appointment.name for field in appointment_links
        ):
            return None
        rows = _invoice_items(gateway, invoice, ("item_code", *LINE_VALUES))
        if _direct_appointment(rows) != appointment.name:
            return None

        lines = []
        encounter = None
        seen_requests = set()
        for row in rows:
            if not _identifier(row.item_code):
                return None
            if row.reference_dt == APPOINTMENT and row.reference_dn == appointment.name:
                kind = "consultation"
            elif row.reference_dt in (SERVICE_REQUEST, MEDICATION_REQUEST):
                reference = (row.reference_dt, row.reference_dn)
                if not _identifier(row.reference_dn) or reference in seen_requests:
                    return None
                if encounter is None:
                    encounter = _submitted_encounter(
                        gateway, appointment.name, appointment.patient, appointment.company,
                    )
                if encounter is None:
                    return None
                if row.reference_dt == MEDICATION_REQUEST:
                    if not _medication_matches(gateway, row, encounter):
                        return None
                    kind = "medication"
                else:
                    request = _encounter_request(gateway, row.reference_dn, encounter)
                    if request is None:
                        return None
                    if request.template_dt == LAB_TEMPLATE and _lab_matches(gateway, row, encounter, request):
                        kind = "lab"
                    elif request.template_dt == PROCEDURE_TEMPLATE and _procedure_matches(
                        gateway, row, encounter, request,
                    ):
                        kind = "procedure"
                    else:
                        return None
                seen_requests.add(reference)
            else:
                # Clinical Procedure references do not distinguish ordinary
                # service from aggregate consumables. Current settings cannot
                # identify a historical aggregate invoice row.
                return None
            values = {field: _stored_number(getattr(row, field)) for field in LINE_VALUES}
            if any(value is None or value < 0 for value in values.values()) or values["qty"] == 0:
                return None
            lines.append({"kind": kind, "item_code": row.item_code, **values})

        currency = invoice.currency
        totals = {key: _stored_number(getattr(invoice, field)) for key, field in TOTAL_FIELDS.items()}
        if (
            not isinstance(currency, str)
            or re.fullmatch(r"[A-Z]{3}", currency) is None
            or any(value is None for value in totals.values())
        ):
            return None
        return {"scope": "single_invoice", "currency": currency, "lines": lines, **totals}
    except Exception:
        return None
