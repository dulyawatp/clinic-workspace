"""Read-only Cashier queue and source validation for appointment charges.

The Cashier queue names candidate appointments only. Exact appointment
resolution is live; charge selection and projection helpers are kept separate
from the endpoint and tested with supplied candidates and in-memory fixtures.
Native pricing is disabled because an unsaved invoice can still write Item Price.

Ownership rules (spec 2026-12-08):

* the consultation candidate must reference this exact ``Patient Appointment``;
* labs are a patient-wide candidate set, so each candidate must resolve to the
  exact submitted ``Patient Encounter`` linked by ``Patient Encounter.appointment``,
  the encounter's exact ``Lab Prescription`` child, and that child's own
  ``service_request`` whose ``source_doc``/``order_group`` point back at the
  encounter;
* other-visit rows are excluded, in-scope rows with a broken link are refused.

"""

import datetime
import math
import re
from decimal import Decimal

from clinic_ui.core import appointment_write
from clinic_ui.core.text import is_valid_text, is_wire_safe_text
from clinic_ui.endpoints import aliases
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError

APPOINTMENT_DOCTYPE = "Patient Appointment"
ENCOUNTER_DOCTYPE = "Patient Encounter"
LAB_PRESCRIPTION_DOCTYPE = "Lab Prescription"
LAB_TEMPLATE_DOCTYPE = "Lab Test Template"
SERVICE_REQUEST_DOCTYPE = "Service Request"
INVOICE_DOCTYPE = "Sales Invoice"

CONSULT_REFERENCE = "Patient Appointment"
LAB_REFERENCE = SERVICE_REQUEST_DOCTYPE
BILLABLE_STATUSES = ("Checked In", "Closed")
QUEUE_PAGE_SIZE = 25
MAX_QUEUE_OFFSET = 1_000_000
MAX_IDENTIFIER_LENGTH = 140

LINE_KINDS = {
    CONSULT_REFERENCE: "consultation",
    LAB_REFERENCE: "lab",
}
LINE_LABELS = {
    "consultation": "Consultation",
    "lab": "Laboratory",
}
LINE_ORDER = {"consultation": 0, "lab": 1}

# Native healthcare service fields the reviewed mapping needs. They are copied
# from the native candidate row, never accepted from the browser.
NATIVE_SERVICE_FIELDS = (
    "rate",
    "income_account",
    "qty",
    "description",
    "discount_percentage",
    "coverage_rate",
    "coverage_qty",
    "insurance_payor",
    "patient_insurance_policy",
    "coverage_percentage",
    "insurance_coverage",
)

# Appointment fields that select a billing branch this tranche does not cover.
UNSUPPORTED_APPOINTMENT_FIELDS = (
    "insurance_coverage",
    "insurance_policy",
    "insurance_payor",
    "template_dt",
    "template_dn",
    "procedure_template",
    "therapy_type",
    "inpatient_record",
    "ref_sales_invoice",
)

UNSUPPORTED_SERVICE_FIELDS = (
    "insurance_payor",
    "patient_insurance_policy",
    "insurance_coverage",
    "coverage_rate",
    "coverage_qty",
    "coverage_percentage",
)

CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")
CLOCK_PATTERN = re.compile(r"(\d{2}):(\d{2})(?::(\d{2}))?")


def _identifier(value):
    return (
        isinstance(value, str)
        and is_valid_text(value, MAX_IDENTIFIER_LENGTH)
        and value == value.strip()
    )


def _number(value):
    """Return a finite float, or ``None`` for a non-numeric value."""

    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _positive_number(value):
    number = _number(value)
    return number if number is not None and number > 0 else None


def _non_negative_number(value):
    number = _number(value)
    return number if number is not None and number >= 0 else None


def _zero_flag(value):
    if isinstance(value, bool):
        return value is False
    return isinstance(value, int) and value == 0


def _one_flag(value):
    if isinstance(value, bool):
        return value is True
    return isinstance(value, int) and value == 1


def _zero_amount(value):
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    return _number(value) == 0.0


def _row_name(row):
    name = row.get("name") if hasattr(row, "get") else getattr(row, "name", None)
    return name if _identifier(name) else None


def _iso_date(value):
    if isinstance(value, datetime.datetime):
        return None
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            parsed = datetime.date.fromisoformat(value)
        except ValueError:
            return None
        return parsed.isoformat() if parsed.isoformat() == value else None
    return None


def _clock(value):
    if isinstance(value, datetime.time):
        return f"{value.hour:02d}:{value.minute:02d}"
    total_seconds = getattr(value, "total_seconds", None)
    if callable(total_seconds):
        try:
            seconds = int(total_seconds())
        except Exception:
            return None
        if seconds < 0 or seconds >= 24 * 60 * 60:
            return None
        hours, remainder = divmod(seconds, 3600)
        minutes = remainder // 60
        return f"{hours:02d}:{minutes:02d}"
    if isinstance(value, str):
        match = CLOCK_PATTERN.fullmatch(value.strip())
        if match is None:
            return None
        hours, minutes = int(match.group(1)), int(match.group(2))
        if hours > 23 or minutes > 59:
            return None
        return f"{hours:02d}:{minutes:02d}"
    return None


def _patient_label(gateway, name):
    """The nullable label, only after the native field read permission."""

    try:
        readable = gateway._queue_fields_readable(("patient_name",))
    except Exception:
        raise LinkedEncounterError("billing queue unavailable") from None
    if readable is not True:
        return None
    try:
        value = gateway.frappe.db.get_value(APPOINTMENT_DOCTYPE, name, "patient_name")
    except Exception:
        raise LinkedEncounterError("billing queue unavailable") from None
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    return value if is_wire_safe_text(value, MAX_IDENTIFIER_LENGTH) else None


def queue_page(gateway, offset):
    """Return one deterministic, permission-filtered candidate page.

    Raises ``LinkedEncounterError`` when discovery itself is unreadable or
    ambiguous; the endpoint denies without naming anything. Rows whose date or
    time cannot be read are filtered out, so an empty page can still carry a
    ``next_offset``.
    """

    if isinstance(offset, bool) or not isinstance(offset, int):
        raise LinkedEncounterError("billing queue unavailable")
    if offset < 0 or offset > MAX_QUEUE_OFFSET:
        raise LinkedEncounterError("billing queue unavailable")
    try:
        rows = gateway.frappe.get_list(
            APPOINTMENT_DOCTYPE,
            fields=["name", "appointment_date", "appointment_time"],
            order_by="appointment_date asc, appointment_time asc, name asc",
            limit_start=offset,
            limit_page_length=QUEUE_PAGE_SIZE + 1,
        )
    except Exception:
        raise LinkedEncounterError("billing queue unavailable") from None
    if not isinstance(rows, (list, tuple)) or len(rows) > QUEUE_PAGE_SIZE + 1:
        raise LinkedEncounterError("billing queue unavailable")

    items = []
    seen = set()
    for row in rows[:QUEUE_PAGE_SIZE]:
        if not isinstance(row, dict):
            raise LinkedEncounterError("billing queue unavailable")
        name = _row_name(row)
        if name is None:
            raise LinkedEncounterError("billing queue unavailable")
        if name in seen:
            raise LinkedEncounterError("billing queue unavailable")
        seen.add(name)
        date = _iso_date(row.get("appointment_date"))
        time = _clock(row.get("appointment_time"))
        if date is None or time is None:
            continue
        items.append(
            {
                "appointment_ref": name,
                "appointment_date": date,
                "appointment_time": time,
                "patient_label": _patient_label(gateway, name),
            }
        )
    items.sort(
        key=lambda item: (
            item["appointment_date"],
            item["appointment_time"],
            item["appointment_ref"],
        )
    )
    next_offset = offset + QUEUE_PAGE_SIZE if len(rows) > QUEUE_PAGE_SIZE else None
    if next_offset is not None and next_offset > MAX_QUEUE_OFFSET:
        next_offset = None
    return items, next_offset


def resolve_visit(gateway, settings, actor, appointment_ref):
    """Resolve one readable appointment without any write authority.

    ``LinkedEncounterError`` covers a malformed, unknown or unreadable
    reference: the caller denies and does not learn whether a visit exists.
    A readable appointment with restricted fields keeps ``fields_ok`` false so
    the review can say unavailable without a denial.
    """

    if not _identifier(appointment_ref):
        raise LinkedEncounterError("billing visit unavailable")
    if not _identifier(actor):
        raise LinkedEncounterError("billing visit unavailable")
    try:
        from clinic_ui.endpoints import appointments

        resolved = appointments.resolve_read(
            gateway, settings, actor, appointment_ref
        )
    except LinkedEncounterError:
        raise
    except Exception:
        raise LinkedEncounterError("billing visit unavailable") from None
    if resolved is None or not _identifier(resolved.native_appointment_id):
        raise LinkedEncounterError("billing visit unavailable")
    native = resolved.native_appointment_id
    try:
        doc = gateway.frappe.get_doc(APPOINTMENT_DOCTYPE, native)
        doc.check_permission("read")
    except Exception:
        raise LinkedEncounterError("billing visit unavailable") from None
    if getattr(doc, "name", None) != native:
        raise LinkedEncounterError("billing visit unavailable")
    fields_ok = _projected_fields_readable(
        gateway,
        APPOINTMENT_DOCTYPE,
        ("patient", "practitioner", "company", "status", "invoiced"),
    )
    return {
        "ref": appointment_ref,
        "appointment": native,
        "doc": doc,
        "fields_ok": fields_ok,
    }


def _source_status(lifecycle_status, billing_status, qty, qty_invoiced):
    """Classify stored billing facts only; Pending is not proof of collectibility."""
    quantity = _positive_number(qty)
    invoiced = _non_negative_number(qty_invoiced)
    if (
        not isinstance(lifecycle_status, str)
        or not lifecycle_status.strip()
        or billing_status not in ("Pending", "Partly Invoiced", "Invoiced")
        or quantity is None
        or invoiced is None
        or invoiced > quantity
    ):
        return "unknown", None
    if isinstance(lifecycle_status, str) and "revok" in lifecycle_status.casefold():
        return "unknown", quantity
    if billing_status == "Invoiced" and invoiced == quantity:
        return "fully_billed", quantity
    return "unknown", quantity


def resolve_native_source_visit(gateway, appointment_number):
    """Load only the supplied native appointment number under native read ACL."""
    if (
        not _identifier(appointment_number)
        or appointment_write.is_alias_shaped(appointment_number)
        or not aliases.native_read_scope_enabled(gateway)
    ):
        raise LinkedEncounterError("billing visit unavailable")
    try:
        doc = gateway.frappe.get_doc(APPOINTMENT_DOCTYPE, appointment_number)
        doc.check_permission("read")
    except Exception:
        raise LinkedEncounterError("billing visit unavailable") from None
    if (
        getattr(doc, "doctype", None) != APPOINTMENT_DOCTYPE
        or getattr(doc, "name", None) != appointment_number
    ):
        raise LinkedEncounterError("billing visit unavailable")
    fields = ("patient", "practitioner", "company", "status", "invoiced")
    return {
        "ref": appointment_number,
        "appointment": appointment_number,
        "doc": doc,
        "fields_ok": _projected_fields_readable(
            gateway, APPOINTMENT_DOCTYPE, fields
        ),
    }


def _source_encounter(gateway, appointment, patient, practitioner, company):
    """Load one exact submitted Encounter using only source-review fields."""
    fields = ("appointment", "patient", "practitioner", "company", "lab_test_prescription")
    if not _projected_fields_readable(gateway, ENCOUNTER_DOCTYPE, fields):
        return None
    try:
        rows = gateway.frappe.get_list(
            ENCOUNTER_DOCTYPE,
            filters={"appointment": appointment, "docstatus": 1},
            fields=["name"],
            order_by="name asc",
            limit_page_length=2,
        )
    except Exception:
        return None
    if not isinstance(rows, (list, tuple)) or len(rows) != 1:
        return None
    name = _row_name(rows[0])
    if name is None:
        return None
    try:
        doc = gateway.frappe.get_doc(ENCOUNTER_DOCTYPE, name)
        doc.check_permission("read")
    except Exception:
        return None
    if (
        getattr(doc, "doctype", None) != ENCOUNTER_DOCTYPE
        or getattr(doc, "name", None) != name
        or getattr(doc, "docstatus", None) != 1
        or getattr(doc, "appointment", None) != appointment
        or getattr(doc, "patient", None) != patient
        or getattr(doc, "practitioner", None) != practitioner
        or getattr(doc, "company", None) != company
    ):
        return None
    return doc


def read_source_review(gateway, appointment_number):
    """Read only the selected visit's native consultation and encounter lab sources.

    This deliberately does not call pricing, service enumeration, or invoice
    projection helpers. Any ambiguity or unsupported native status fails closed.
    """
    visit = resolve_native_source_visit(gateway, appointment_number)
    doc = visit["doc"]
    base = {
        "appointment_number": appointment_number,
        "state": "unknown",
        "completeness": "unknown",
        "scope": ["consultation", "linked_encounter_labs"],
        "sources": [],
    }
    if (
        visit["fields_ok"] is not True
        or getattr(doc, "name", None) != visit["appointment"]
        or getattr(doc, "status", None) not in BILLABLE_STATUSES
        or any(
            getattr(doc, field, None) not in (None, "")
            for field in UNSUPPORTED_APPOINTMENT_FIELDS
        )
        or not all(_identifier(getattr(doc, field, None)) for field in (
            "patient", "practitioner", "company",
        ))
    ):
        return base
    patient = doc.patient
    practitioner = doc.practitioner
    company = doc.company
    appointment_fields = ("patient", "practitioner", "company", "status", "invoiced")
    if not _projected_fields_readable(gateway, APPOINTMENT_DOCTYPE, appointment_fields):
        return base

    # A visit's consultation source is the exact appointment itself; no item,
    # rate, or amount is resolved here.
    invoiced = getattr(doc, "invoiced", None)
    if not (_zero_flag(invoiced) or _one_flag(invoiced)):
        return base
    sources = [{
        "kind": "consultation",
        "reference_type": APPOINTMENT_DOCTYPE,
        "reference": visit["appointment"],
        "qty": 1,
        "status": "fully_billed" if _one_flag(invoiced) else "unknown",
    }]

    encounter = _source_encounter(
        gateway, visit["appointment"], patient, practitioner, company
    )
    if encounter is None:
        return base
    missing = object()
    labs = getattr(encounter, "lab_test_prescription", missing)
    if labs is missing or labs is None:
        return base
    if not isinstance(labs, (list, tuple)):
        return base
    if not _child_fields_readable(
        gateway, LAB_PRESCRIPTION_DOCTYPE, ENCOUNTER_DOCTYPE,
        ("name", "service_request", "lab_test_code", "parent", "parenttype", "parentfield"),
    ) or not _projected_fields_readable(
        gateway, SERVICE_REQUEST_DOCTYPE,
        ("patient", "company", "source_doc", "order_group", "template_dt",
         "template_dn", "quantity", "qty_invoiced", "billing_status", "status",
         "practitioner", "item_code", "insurance_coverage"),
    ):
        return base
    seen = set()
    seen_requests = set()
    for child in labs:
        try:
            if not gateway.frappe.has_permission(
                LAB_PRESCRIPTION_DOCTYPE, ptype="read", doc=child,
                user=gateway.frappe.session.user,
            ):
                return base
        except Exception:
            return base
        child_ref = getattr(child, "name", None)
        request_ref = getattr(child, "service_request", None)
        template = getattr(child, "lab_test_code", None)
        if (
            not _identifier(child_ref) or not _identifier(request_ref)
            or not _identifier(template) or child_ref in seen
            or request_ref in seen_requests
            or getattr(child, "parent", None) != encounter.name
            or getattr(child, "parenttype", None) != ENCOUNTER_DOCTYPE
            or getattr(child, "parentfield", None) != "lab_test_prescription"
            or getattr(child, "observation_template", None) not in (None, "")
        ):
            return base
        seen.add(child_ref)
        seen_requests.add(request_ref)
        request = _load_service_request(gateway, request_ref, patient, company)
        if (
            request is None
            or getattr(request, "doctype", None) != SERVICE_REQUEST_DOCTYPE
            or getattr(request, "order_group", None) != encounter.name
            or getattr(request, "template_dt", None) != LAB_TEMPLATE_DOCTYPE
            or getattr(request, "template_dn", None) != template
            or getattr(request, "insurance_coverage", None) not in (None, "")
            or getattr(request, "practitioner", None) != practitioner
            or not _identifier(getattr(request, "item_code", None))
        ):
            return base
        status, qty = _source_status(
            getattr(request, "status", None),
            getattr(request, "billing_status", None),
            getattr(request, "quantity", None),
            getattr(request, "qty_invoiced", None),
        )
        sources.append({
            "kind": "lab",
            "reference_type": SERVICE_REQUEST_DOCTYPE,
            "reference": request_ref,
            "qty": qty,
            "qty_invoiced": getattr(request, "qty_invoiced", None),
            "lifecycle_status": getattr(request, "status", None),
            "billing_status": getattr(request, "billing_status", None),
            "practitioner_ref": getattr(request, "practitioner", None),
            "item_ref": getattr(request, "item_code", None),
            "template_ref": template,
            "status": status,
        })
    if any(row["status"] == "unknown" for row in sources):
        return {
            **base,
            "completeness": "complete_within_scope",
            "sources": sources,
        }
    state = (
        "none" if not sources
        else "explicitly_nonbillable"
        if all(row["status"] == "explicitly_nonbillable" for row in sources)
        else "fully_billed"
        if all(row["status"] == "fully_billed" for row in sources)
        else "source_only"
    )
    return {
        "appointment_number": appointment_number,
        "state": state,
        "completeness": "complete_within_scope",
        "scope": ["consultation", "linked_encounter_labs"],
        "sources": sources,
    }


def _projected_fields_readable(gateway, doctype, fields):
    from clinic_ui.runtime.production_read_gateway import _projected_fields_readable as check

    return check(gateway, doctype, fields)


def _child_fields_readable(gateway, doctype, parenttype, fields):
    """Field-level read check for a child table under its parent's permlevels."""

    try:
        meta = gateway.frappe.get_meta(doctype)
        masked = meta.get_masked_fields(parenttype=parenttype)
        if not isinstance(masked, (list, tuple)) or any(
            not isinstance(getattr(item, "fieldname", None), str)
            or not item.fieldname.strip()
            for item in masked
        ):
            return False
        return gateway._fields_readable(meta, fields, parenttype=parenttype) is True
    except Exception:
        return False


def _billable_appointment(doc, appointment):
    return (
        getattr(doc, "name", None) == appointment
        and getattr(doc, "status", None) in BILLABLE_STATUSES
        and _zero_flag(getattr(doc, "invoiced", None))
        and _zero_amount(getattr(doc, "paid_amount", 0))
        and _identifier(getattr(doc, "patient", None))
        and _identifier(getattr(doc, "practitioner", None))
        and _identifier(getattr(doc, "company", None))
        and not any(
            getattr(doc, field, None) not in (None, "")
            for field in UNSUPPORTED_APPOINTMENT_FIELDS
        )
    )


def _customer(gateway, patient):
    try:
        customer = gateway.frappe.db.get_value("Patient", patient, "customer")
    except Exception:
        return None
    return customer if _identifier(customer) else None


def _submitted_encounter(gateway, appointment, patient, practitioner, company):
    """The unique submitted encounter linked by ``appointment``, or ``None``."""

    try:
        rows = gateway.frappe.get_list(
            ENCOUNTER_DOCTYPE,
            filters={"appointment": appointment, "docstatus": ["!=", 2]},
            fields=["name"],
            order_by="name asc",
            limit_page_length=2,
        )
    except Exception:
        return None
    if not isinstance(rows, (list, tuple)) or len(rows) != 1:
        return None
    name = _row_name(rows[0])
    if name is None:
        return None
    try:
        doc = gateway.frappe.get_doc(ENCOUNTER_DOCTYPE, name)
        doc.check_permission("read")
    except Exception:
        return None
    if (
        getattr(doc, "name", None) != name
        or getattr(doc, "docstatus", None) != 1
        or getattr(doc, "appointment", None) != appointment
        or getattr(doc, "patient", None) != patient
        or getattr(doc, "practitioner", None) != practitioner
    ):
        return None
    encounter_company = getattr(doc, "company", None)
    if encounter_company not in (None, "") and encounter_company != company:
        return None
    if not _projected_fields_readable(
        gateway, ENCOUNTER_DOCTYPE,
        ("appointment", "patient", "practitioner", "company", "lab_test_prescription",
         "procedure_prescription", "therapies"),
    ):
        return None
    return doc


def _load_service_request(gateway, name, patient, company):
    """Read an exact submitted Service Request with encounter provenance."""

    if not _projected_fields_readable(
        gateway,
        SERVICE_REQUEST_DOCTYPE,
        ("patient", "company", "source_doc", "order_group"),
    ):
        return None
    try:
        doc = gateway.frappe.get_doc(SERVICE_REQUEST_DOCTYPE, name)
        doc.check_permission("read")
    except Exception:
        return None
    if (
        getattr(doc, "name", None) != name
        or getattr(doc, "docstatus", None) != 1
        or getattr(doc, "patient", None) != patient
        or getattr(doc, "company", None) != company
        or getattr(doc, "source_doc", None) != ENCOUNTER_DOCTYPE
        or not _identifier(getattr(doc, "order_group", None))
    ):
        return None
    return doc


def _prescription_links(gateway, encounter, patient, company):
    """Validate every encounter charge child's own exact service request.

    Only pending billable labs with a proven child -> request chain appear.
    ``None`` means an unsupported, ambiguous or unreadable in-scope charge.
    """

    labs = getattr(encounter, "lab_test_prescription", None)
    labs = [] if labs is None else labs
    if not isinstance(labs, (list, tuple)):
        return None
    for field in ("procedure_prescription", "therapies"):
        if getattr(encounter, field, None) not in (None, [], ()):
            # These orders alone cannot prove the native billable total.
            return None
    if labs and not _child_fields_readable(
        gateway, LAB_PRESCRIPTION_DOCTYPE, ENCOUNTER_DOCTYPE,
        ("service_request", "lab_test_code", "observation_template"),
    ):
        return None
    if labs and not _projected_fields_readable(
        gateway, SERVICE_REQUEST_DOCTYPE,
        ("template_dt", "template_dn", "quantity", "qty_invoiced", "billing_status",
         "insurance_coverage"),
    ):
        return None
    if labs and not _projected_fields_readable(
        gateway, LAB_TEMPLATE_DOCTYPE, ("item", "is_billable"),
    ):
        return None

    links = {}
    children = set()
    requests = set()

    for row in labs:
        name = getattr(row, "name", None)
        service_request = getattr(row, "service_request", None)
        template = getattr(row, "lab_test_code", None)
        if (
            not _identifier(name)
            or not _identifier(service_request)
            or not _identifier(template)
            or getattr(row, "observation_template", None) not in (None, "")
            or getattr(row, "parent", None) != encounter.name
            or getattr(row, "parenttype", None) != ENCOUNTER_DOCTYPE
            or name in children
            or service_request in requests
        ):
            return None
        request = _load_service_request(gateway, service_request, patient, company)
        if (
            request is None
            or getattr(request, "order_group", None) != encounter.name
            or getattr(request, "template_dt", None) != LAB_TEMPLATE_DOCTYPE
            or getattr(request, "template_dn", None) != template
        ):
            return None
        children.add(name)
        requests.add(service_request)

        qty = _positive_number(getattr(request, "quantity", None))
        qty_invoiced = _non_negative_number(getattr(request, "qty_invoiced", None))
        billing_status = getattr(request, "billing_status", None)
        if qty is None or qty_invoiced is None:
            return None
        if billing_status == "Invoiced" and qty_invoiced == qty:
            continue
        if (
            billing_status != "Pending"
            or qty_invoiced != 0
            or getattr(request, "insurance_coverage", None) not in (None, "")
        ):
            return None
        try:
            template_doc = gateway.frappe.get_doc(LAB_TEMPLATE_DOCTYPE, template)
            template_doc.check_permission("read")
        except Exception:
            return None
        if getattr(template_doc, "name", None) != template:
            return None
        billable = getattr(template_doc, "is_billable", None)
        if _zero_flag(billable):
            continue
        item = getattr(template_doc, "item", None)
        if billable != 1 or not _identifier(item):
            return None
        links[service_request] = (item, qty)

    return links


def _unsupported_service(row):
    for field in UNSUPPORTED_SERVICE_FIELDS:
        if row.get(field) not in (None, "", False):
            return True
    for field in ("discount_percentage", "discount_amount"):
        value = row.get(field)
        if value in (None, "", False):
            continue
        number = _number(value)
        if number is None or number != 0:
            return True
    return False


def _select_lines(
    gateway, candidates, appointment, consult_service, consult_rate,
    encounter_name, patient, company, links,
):
    """Classify every native candidate; never silently drop a charge class."""

    consult = []
    labs = []
    seen_labs = set()
    for row in candidates:
        if not isinstance(row, dict):
            return None
        reference_type = row.get("reference_type")
        reference_name = row.get("reference_name")
        if not _identifier(reference_name):
            return None
        if reference_type == CONSULT_REFERENCE:
            if reference_name == appointment:
                if (
                    row.get("service") != consult_service
                    or _number(row.get("rate")) != _number(consult_rate)
                    or ("qty" in row and _positive_number(row["qty"]) != 1)
                    or _unsupported_service(row)
                ):
                    return None
                consult.append(row)
            continue
        if reference_type == LAB_REFERENCE:
            if reference_name in links:
                item, qty = links[reference_name]
                if (
                    reference_name in seen_labs
                    or row.get("service") != item
                    or _positive_number(row.get("qty")) != qty
                    or _unsupported_service(row)
                ):
                    return None
                labs.append(row)
                seen_labs.add(reference_name)
                continue
            request = _load_service_request(gateway, reference_name, patient, company)
            if request is not None and request.order_group != encounter_name:
                continue
            # Missing proof of a sibling, or an unexpected in-scope request.
        # An unclassified native charge class cannot be priced reliably here.
        return None
    if len(consult) != 1 or seen_labs != set(links):
        return None
    return {
        "consult": consult[0],
        "labs": labs,
    }


def _ordered_rows(selected):
    rows = []
    if selected["consult"] is not None:
        rows.append(selected["consult"])
    rows.extend(selected["labs"])
    return rows


def _checked_value(row):
    values = {
        "dt": row["reference_type"],
        "dn": row["reference_name"],
        "item": row["service"],
    }
    for field in NATIVE_SERVICE_FIELDS:
        value = row.get(field)
        values[field] = False if value is None else value
    return values


def _verify_invoice(invoice, patient, customer, company, currency, selected):
    if (
        getattr(invoice, "doctype", None) != INVOICE_DOCTYPE
        or getattr(invoice, "docstatus", None) != 0
        or getattr(invoice, "patient", None) != patient
        or getattr(invoice, "customer", None) != customer
        or getattr(invoice, "company", None) != company
        or getattr(invoice, "currency", None) != currency
    ):
        return False
    items = getattr(invoice, "items", None)
    if not isinstance(items, (list, tuple)):
        return False
    expected = {
        (row["reference_type"], row["reference_name"], row["service"]): row.get("qty", 1)
        for row in _ordered_rows(selected)
    }
    if len(items) != len(expected):
        return False
    seen = set()
    for item in items:
        reference = (
            getattr(item, "reference_dt", None),
            getattr(item, "reference_dn", None),
            getattr(item, "item_code", None),
        )
        if reference not in expected or reference in seen:
            return False
        seen.add(reference)
        if (
            _positive_number(getattr(item, "qty", None)) != expected[reference]
            or _non_negative_number(getattr(item, "rate", None)) is None
            or _non_negative_number(getattr(item, "amount", None)) is None
        ):
            return False
    if seen != set(expected):
        return False
    for total in ("net_total", "total_taxes_and_charges", "grand_total"):
        if _non_negative_number(getattr(invoice, total, None)) is None:
            return False
    return True


def _project(invoice):
    lines = []
    for item in invoice.items:
        kind = LINE_KINDS.get(getattr(item, "reference_dt", None))
        if kind is None:
            return None
        lines.append(
            {
                "kind": kind,
                "label": LINE_LABELS[kind],
                "qty": _positive_number(getattr(item, "qty", None)),
                "rate": _non_negative_number(getattr(item, "rate", None)),
                "amount": _non_negative_number(getattr(item, "amount", None)),
            }
        )
        if any(lines[-1][field] is None for field in ("qty", "rate", "amount")):
            return None
    lines.sort(key=lambda line: LINE_ORDER[line["kind"]])
    return {
        "currency": invoice.currency,
        "lines": lines,
        "net_total": _non_negative_number(getattr(invoice, "net_total", None)),
        "taxes_and_charges": _non_negative_number(
            getattr(invoice, "total_taxes_and_charges", None)
        ),
        "grand_total": _non_negative_number(getattr(invoice, "grand_total", None)),
    }


def _select_visit_lines(gateway, visit, *, charge, candidates):
    """Validate supplied rows against exact visit sources; never price them."""

    if not isinstance(visit, dict) or visit.get("fields_ok") is not True:
        return None
    appointment = visit.get("appointment")
    doc = visit.get("doc")
    if not _identifier(appointment) or doc is None:
        return None
    try:
        if not _billable_appointment(doc, appointment):
            return None
        if not isinstance(charge, dict) or charge.get("state") != "billable":
            return None
        consult_service = charge.get("service")
        currency = charge.get("currency")
        if (
            not _identifier(consult_service)
            or not isinstance(currency, str)
            or CURRENCY_PATTERN.fullmatch(currency) is None
        ):
            return None
        patient = getattr(doc, "patient", None)
        practitioner = getattr(doc, "practitioner", None)
        company = getattr(doc, "company", None)
        customer = _customer(gateway, patient)
        if customer is None:
            return None
        encounter = _submitted_encounter(
            gateway, appointment, patient, practitioner, company
        )
        if encounter is None:
            return None
        links = _prescription_links(gateway, encounter, patient, company)
        if links is None:
            return None
        if not isinstance(candidates, (list, tuple)) or not candidates:
            return None
        selected = _select_lines(
            gateway, candidates, appointment, consult_service,
            charge.get("amount"), encounter.name, patient, company, links,
        )
        if selected is None:
            return None
        return patient, customer, company, currency, selected
    except Exception:
        return None
