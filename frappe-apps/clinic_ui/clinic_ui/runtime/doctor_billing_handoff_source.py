"""Native, read-only evidence adapter for a Doctor's completed visit handoff."""

from hashlib import sha256
import math
from datetime import datetime
from decimal import Decimal

from clinic_ui.core import config
from clinic_ui.core.cashier_billing_handoff import (
    CATALOGUE_SOURCE,
    _catalogue_display,
    produce_handoff,
)
from clinic_ui.core.text import is_procedure_template_name
from clinic_ui.endpoints import production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.production_linked import billing_appointment
from clinic_ui.runtime.production_read_gateway import _projected_fields_readable

APPOINTMENT_DOCTYPE = "Patient Appointment"
ENCOUNTER_DOCTYPE = "Patient Encounter"
PRACTITIONER_DOCTYPE = "Healthcare Practitioner"
LAB_CHILD_DOCTYPE = "Lab Prescription"
PROCEDURE_CHILD_DOCTYPE = "Procedure Prescription"
SERVICE_REQUEST_DOCTYPE = "Service Request"
LAB_TEMPLATE_DOCTYPE = "Lab Test Template"
PROCEDURE_TEMPLATE_DOCTYPE = "Clinical Procedure Template"
ITEM_DOCTYPE = "Item"
PATIENT_DOCTYPE = "Patient"
_APPOINTMENT_UNSUPPORTED_FIELDS = (
    "insurance_coverage", "insurance_policy", "insurance_payor",
    "template_dt", "template_dn", "procedure_template", "therapy_type",
    "inpatient_record", "ref_sales_invoice",
)
_RECOGNIZED_BILLING_STATUSES = frozenset(
    {"Pending", "Partly Invoiced", "Invoiced"}
)
_SYSTEM_COLUMNS = {
    APPOINTMENT_DOCTYPE: frozenset({"name", "modified"}),
    ENCOUNTER_DOCTYPE: frozenset({"name", "docstatus", "modified", "creation"}),
    PRACTITIONER_DOCTYPE: frozenset({"name", "modified"}),
    SERVICE_REQUEST_DOCTYPE: frozenset({"name", "docstatus", "modified"}),
    LAB_CHILD_DOCTYPE: frozenset({"name", "parent", "parenttype", "parentfield"}),
    PROCEDURE_CHILD_DOCTYPE: frozenset({"name", "parent", "parenttype", "parentfield"}),
    LAB_TEMPLATE_DOCTYPE: frozenset({"name", "modified"}),
    ITEM_DOCTYPE: frozenset({"name", "modified"}),
    PATIENT_DOCTYPE: frozenset({"name"}),
}


def _identifier(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 140
        and value == value.strip()
        and value not in (".", "..")
        and not any(char in value for char in "/\\%\x00")
        and all(ord(char) >= 32 and ord(char) != 127 for char in value)
    )


def _revision_timestamp(value):
    """Normalize a native datetime or supported ISO timestamp for revisioning."""
    if isinstance(value, datetime):
        parsed = value
    elif (
        isinstance(value, str)
        and _identifier(value)
        and ("T" in value or " " in value)
    ):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is not None:
        return None
    return parsed.isoformat(sep=" ")


def _source_fields_readable(gateway, doctype, fields):
    """Check business DocFields and allow only enumerated system columns."""
    system_columns = _SYSTEM_COLUMNS.get(doctype)
    if (
        system_columns is None
        or not isinstance(fields, (list, tuple))
        or any(not isinstance(field, str) or not field.strip() for field in fields)
    ):
        return False
    business_fields = tuple(field for field in fields if field not in system_columns)
    return _projected_fields_readable(
        gateway, doctype, business_fields
    ) is True


def _catalogue_entry(gateway, item_ref, *, stock_uom=None):
    """Return an exact Item catalogue label; never consult price fields."""
    fields = ("item_code", "item_name", "modified")
    if stock_uom is not None:
        fields += ("disabled", "is_stock_item", "is_sales_item", "stock_uom")
    if not _identifier(item_ref) or not _source_fields_readable(
        gateway, ITEM_DOCTYPE, fields,
    ):
        return None
    try:
        item = gateway.frappe.get_doc(ITEM_DOCTYPE, item_ref)
        item.check_permission("read")
    except Exception:
        return None
    label = getattr(item, "item_name", None)
    if (
        getattr(item, "doctype", None) != ITEM_DOCTYPE
        or getattr(item, "name", None) != item_ref
        or getattr(item, "item_code", None) != item_ref
        or not isinstance(label, str)
        or not label.strip()
        or len(label) > 80
    ):
        return None
    if stock_uom is not None and (
        not _catalogue_display(label.strip())
        or not _catalogue_display(stock_uom)
        or getattr(item, "stock_uom", None) != stock_uom
        or any(type(value) is not int or value != expected for value, expected in (
            (getattr(item, "disabled", None), 0),
            (getattr(item, "is_stock_item", None), 1),
            (getattr(item, "is_sales_item", None), 1),
        ))
    ):
        return None
    return {
        "item_ref": item_ref,
        "service_display": label.strip(),
        "source": CATALOGUE_SOURCE,
    }


def _child_fields_readable(gateway, doctype, parenttype, fields):
    try:
        system_columns = _SYSTEM_COLUMNS.get(doctype)
        if (
            system_columns is None
            or not isinstance(fields, (list, tuple))
            or any(
                not isinstance(field, str) or not field.strip()
                for field in fields
            )
        ):
            return False
        meta = gateway.frappe.get_meta(doctype)
        masked = meta.get_masked_fields(parenttype=parenttype)
        if not isinstance(masked, (list, tuple)) or any(
            not isinstance(getattr(item, "fieldname", None), str)
            or not item.fieldname.strip()
            for item in masked
        ):
            return False
        business_fields = tuple(
            field for field in fields if field not in system_columns
        )
        return gateway._fields_readable(
            meta, business_fields, parenttype=parenttype
        ) is True
    except Exception:
        return False


def _medication_request_exists(gateway, encounter_name):
    """Reject any Medication Request bound to the encounter via scoped EXISTS."""
    try:
        rows = gateway.frappe.db.sql(
            """SELECT EXISTS (
                   SELECT 1 FROM `tabMedication Request`
                   WHERE order_group = %s
               )""",
            (encounter_name,),
        )
    except Exception:
        return True
    if (
        not isinstance(rows, (list, tuple))
        or len(rows) != 1
        or not isinstance(rows[0], (list, tuple))
        or len(rows[0]) != 1
        or type(rows[0][0]) is not int
    ):
        return True
    return rows[0][0] != 0


def _submitted_encounter(gateway, appointment, patient, practitioner, company):
    """Resolve only encounters provably free of medications."""
    return _submitted_visit_encounter(gateway, appointment, patient, practitioner, company)


def _submitted_visit_encounter(
    gateway, appointment, patient, practitioner, company, *,
    allow_medications=False, allow_procedures=False,
):
    """Resolve one exact, permission-filtered submitted Encounter."""
    fields = (
        "appointment", "patient", "practitioner", "company", "modified",
        "creation", "drug_prescription", "lab_test_prescription",
        "procedure_prescription", "therapies",
    )
    if not _source_fields_readable(gateway, ENCOUNTER_DOCTYPE, fields):
        return None
    try:
        rows = gateway.frappe.get_list(
            ENCOUNTER_DOCTYPE,
            filters={"appointment": appointment, "docstatus": 1},
            fields=["name"],
            order_by="name asc",
            limit_page_length=2,
        )
        if (
            not isinstance(rows, (list, tuple))
            or len(rows) != 1
            or not isinstance(rows[0], dict)
            or set(rows[0]) != {"name"}
            or not _identifier(rows[0]["name"])
        ):
            return None
        name = rows[0]["name"]
        doc = gateway.frappe.get_doc(ENCOUNTER_DOCTYPE, name)
        doc.check_permission("read")
        procedures = getattr(doc, "procedure_prescription", None)
        if (
            getattr(doc, "doctype", None) != ENCOUNTER_DOCTYPE
            or getattr(doc, "name", None) != name
            or getattr(doc, "docstatus", None) != 1
            or getattr(doc, "appointment", None) != appointment
            or getattr(doc, "patient", None) != patient
            or getattr(doc, "practitioner", None) != practitioner
            or getattr(doc, "company", None) != company
            or _revision_timestamp(getattr(doc, "modified", None)) is None
            or _revision_timestamp(getattr(doc, "creation", None)) is None
            or (allow_procedures and not isinstance(procedures, (list, tuple)))
            or (not allow_procedures and procedures not in (None, [], ()))
            or getattr(doc, "therapies", None) not in (None, [], ())
        ):
            return None
        medications = getattr(doc, "drug_prescription", None)
        if (
            not isinstance(medications, (list, tuple))
            or (medications and not allow_medications)
            or (not medications and _medication_request_exists(gateway, name))
        ):
            return None
        return doc
    except Exception:
        return None


def _service_request(
    gateway, name, appointment, encounter, doctor, template_doctype=LAB_TEMPLATE_DOCTYPE,
):
    valid_template_name = (
        is_procedure_template_name if template_doctype == PROCEDURE_TEMPLATE_DOCTYPE else _identifier
    )
    fields = (
        "patient", "company", "source_doc", "order_group", "template_dt",
        "template_dn", "quantity", "qty_invoiced", "billing_status",
        "status", "practitioner", "item_code", "insurance_coverage", "modified",
    )
    if not _identifier(name) or not _source_fields_readable(
        gateway, SERVICE_REQUEST_DOCTYPE, fields
    ):
        return None
    try:
        request = gateway.frappe.get_doc(SERVICE_REQUEST_DOCTYPE, name)
        request.check_permission("read")
        if (
            getattr(request, "doctype", None) != SERVICE_REQUEST_DOCTYPE
            or getattr(request, "name", None) != name
            or getattr(request, "docstatus", None) != 1
            or getattr(request, "patient", None) != appointment.patient
            or getattr(request, "company", None) != appointment.company
            or getattr(request, "source_doc", None) != ENCOUNTER_DOCTYPE
            or getattr(request, "order_group", None) != encounter.name
            or getattr(request, "practitioner", None) != doctor
            or getattr(request, "template_dt", None) != template_doctype
            or not valid_template_name(getattr(request, "template_dn", None))
            or getattr(request, "insurance_coverage", None) not in (None, "")
            or not _identifier(getattr(request, "item_code", None))
            or _revision_timestamp(getattr(request, "modified", None)) is None
        ):
            return None
        return request
    except Exception:
        return None


def _positive_quantity(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return value if isinstance(value, int) else number


def _read_procedure_sources(gateway, appointment, encounter, children, seen_requests):
    if not _child_fields_readable(
        gateway, PROCEDURE_CHILD_DOCTYPE, ENCOUNTER_DOCTYPE,
        ("name", "parent", "parenttype", "parentfield", "procedure", "no_of_sessions", "service_request"),
    ):
        return None
    rows, revisions, entries = [], [], []
    seen_children = set()
    for child in children:
        child_name = getattr(child, "name", None)
        request_name = getattr(child, "service_request", None)
        template_name = getattr(child, "procedure", None)
        sessions = getattr(child, "no_of_sessions", None)
        if (
            getattr(child, "doctype", None) != PROCEDURE_CHILD_DOCTYPE
            or getattr(child, "parent", None) != encounter.name
            or getattr(child, "parenttype", None) != ENCOUNTER_DOCTYPE
            or getattr(child, "parentfield", None) != "procedure_prescription"
            or not _identifier(child_name)
            or not _identifier(request_name)
            or not is_procedure_template_name(template_name)
            or child_name in seen_children
            or request_name in seen_requests
            or type(sessions) is not int
            or sessions != 1
            or gateway.frappe.has_permission(
                PROCEDURE_CHILD_DOCTYPE, ptype="read", doc=child, user=gateway.frappe.session.user,
            ) is not True
        ):
            return None
        request = _service_request(
            gateway, request_name, appointment, encounter, appointment.practitioner,
            PROCEDURE_TEMPLATE_DOCTYPE,
        )
        if request is None:
            return None
        invoiced = getattr(request, "qty_invoiced", None)
        if (
            request.template_dn != template_name
            or _positive_quantity(getattr(request, "quantity", None)) != 1
            or isinstance(invoiced, bool)
            or not isinstance(invoiced, (int, float, Decimal))
            or invoiced != 0
            or getattr(request, "billing_status", None) != "Pending"
            or getattr(request, "status", None) != "active-Request Status"
        ):
            return None
        template, item = gateway.validate_procedure_template(template_name)
        template_revision = _revision_timestamp(getattr(template, "modified", None))
        if (
            getattr(template, "doctype", None) != PROCEDURE_TEMPLATE_DOCTYPE
            or getattr(template, "name", None) != template_name
            or getattr(template, "item", None) != request.item_code
            or template_revision is None
            or getattr(item, "doctype", None) != ITEM_DOCTYPE
            or getattr(item, "name", None) != request.item_code
        ):
            return None
        rows.append({
            "source_ref": request.name,
            "appointment_number": appointment.name,
            "kind": "procedure",
            "item_ref": request.item_code,
            "quantity": 1,
            "billing_status": "Pending",
            "state": "present",
        })
        revisions.extend((
            (SERVICE_REQUEST_DOCTYPE, request.name, _revision_timestamp(request.modified)),
            (PROCEDURE_TEMPLATE_DOCTYPE, template_name, template_revision),
        ))
        entries.append({
            "source_ref": request.name,
            "item_ref": request.item_code,
            "service_display": template_name,
            "source": CATALOGUE_SOURCE,
        })
        seen_requests.add(request_name)
        seen_children.add(child_name)
    # In mixed service visits, reject any additional visible native request
    # instead of publishing only the linked subset.
    requests = gateway.frappe.get_list(
        SERVICE_REQUEST_DOCTYPE, filters={"order_group": encounter.name}, fields=["name"],
        order_by="name asc", limit_page_length=len(seen_requests) + 1,
    )
    if (
        not isinstance(requests, (list, tuple))
        or len(requests) != len(seen_requests)
        or any(not _exact_request_name(row) for row in requests)
        or {row["name"] for row in requests} != seen_requests
    ):
        return None
    return rows, revisions, entries


def _exact_request_name(row):
    return isinstance(row, dict) and set(row) == {"name"} and _identifier(row["name"])


def _read_source_rows(gateway, appointment, encounter, doctor, *, shared=False):
    labs = getattr(encounter, "lab_test_prescription", None)
    procedures = getattr(encounter, "procedure_prescription", None)
    if (
        not isinstance(labs, (list, tuple))
        or (shared and not isinstance(procedures, (list, tuple)))
        or (not shared and procedures not in (None, [], ()))
    ):
        return None
    if labs and not _child_fields_readable(
        gateway,
        LAB_CHILD_DOCTYPE,
        ENCOUNTER_DOCTYPE,
        (
            "name", "service_request", "lab_test_code", "parent",
            "parenttype", "parentfield", "observation_template",
        ),
    ):
        return None
    template_fields = ("item", "is_billable", "modified")
    if shared:
        template_fields += ("lab_test_name",)
    if labs and not _source_fields_readable(
        gateway, LAB_TEMPLATE_DOCTYPE, template_fields
    ):
        return None
    consultation_item = getattr(doctor, "op_consulting_charge_item", None)
    if not _identifier(consultation_item):
        return None

    rows = [{
        "source_ref": appointment.name,
        "appointment_number": appointment.name,
        "kind": "consultation",
        "item_ref": consultation_item,
        "quantity": 1,
        "billing_status": None,
        "state": "unknown",
    }]
    item_refs = [consultation_item]
    shared_entries = {consultation_item: "Consultation"} if shared else None
    if shared and not _catalogue_display("Consultation"):
        return None
    revisions = []
    seen_children = set()
    seen_requests = set()
    for child in labs:
        try:
            if gateway.frappe.has_permission(
                LAB_CHILD_DOCTYPE,
                ptype="read",
                doc=child,
                user=gateway.frappe.session.user,
            ) is not True:
                return None
        except Exception:
            return None
        child_name = getattr(child, "name", None)
        request_name = getattr(child, "service_request", None)
        template_name = getattr(child, "lab_test_code", None)
        if (
            getattr(child, "doctype", None) != LAB_CHILD_DOCTYPE
            or not _identifier(child_name)
            or not _identifier(request_name)
            or not _identifier(template_name)
            or child_name in seen_children
            or request_name in seen_requests
            or getattr(child, "parent", None) != encounter.name
            or getattr(child, "parenttype", None) != ENCOUNTER_DOCTYPE
            or getattr(child, "parentfield", None) != "lab_test_prescription"
            or getattr(child, "observation_template", None) not in (None, "")
        ):
            return None
        request = _service_request(
            gateway, request_name, appointment, encounter,
            appointment.practitioner,
        )
        if request is None or request.template_dn != template_name:
            return None
        try:
            template = gateway.frappe.get_doc(
                LAB_TEMPLATE_DOCTYPE, template_name
            )
            template.check_permission("read")
        except Exception:
            return None
        if (
            getattr(template, "doctype", None) != LAB_TEMPLATE_DOCTYPE
            or getattr(template, "name", None) != template_name
            or getattr(template, "item", None) != request.item_code
            or type(getattr(template, "is_billable", None)) is not int
            or template.is_billable != 1
            or _revision_timestamp(getattr(template, "modified", None)) is None
        ):
            return None
        if shared:
            label = getattr(template, "lab_test_name", None)
            if (
                not _catalogue_display(label)
                or request.item_code in shared_entries
            ):
                return None
            shared_entries[request.item_code] = label.strip()
        quantity = _positive_quantity(getattr(request, "quantity", None))
        raw_invoiced = getattr(request, "qty_invoiced", None)
        valid_invoiced = (
            not isinstance(raw_invoiced, bool)
            and isinstance(raw_invoiced, (int, float, Decimal))
            and math.isfinite(float(raw_invoiced))
            and float(raw_invoiced) >= 0
            and quantity is not None
            and float(raw_invoiced) <= float(quantity)
        )
        billing_status = getattr(request, "billing_status", None)
        lifecycle = getattr(request, "status", None)
        known = (
            quantity is not None
            and valid_invoiced
            and billing_status in _RECOGNIZED_BILLING_STATUSES
            and isinstance(lifecycle, str)
            and bool(lifecycle.strip())
            and "revok" not in lifecycle.casefold()
        )
        rows.append({
            "source_ref": request.name,
            "appointment_number": appointment.name,
            "kind": "lab",
            "item_ref": request.item_code,
            "quantity": quantity,
            "billing_status": (
                billing_status
                if billing_status in _RECOGNIZED_BILLING_STATUSES
                else None
            ),
            "state": "present" if known else "unknown",
        })
        revisions.append((
            SERVICE_REQUEST_DOCTYPE, request.name,
            _revision_timestamp(request.modified),
        ))
        revisions.append((
            LAB_TEMPLATE_DOCTYPE, template.name,
            _revision_timestamp(template.modified),
        ))
        item_refs.append(request.item_code)
        seen_children.add(child_name)
        seen_requests.add(request_name)
    shared_catalogue = (
        tuple(
            {
                "item_ref": item_ref,
                "service_display": label,
                "source": CATALOGUE_SOURCE,
            }
            for item_ref, label in sorted(shared_entries.items())
        )
        if shared
        else None
    )
    if procedures:
        native = _read_procedure_sources(gateway, appointment, encounter, procedures, seen_requests)
        if native is None:
            return None
        procedure_rows, procedure_revisions, procedure_entries = native
        rows.extend(procedure_rows)
        revisions.extend(procedure_revisions)
        item_refs.extend(row["item_ref"] for row in procedure_rows)
        shared_catalogue += tuple(procedure_entries)
    return rows, tuple(item_refs), revisions, shared_catalogue


def _recipient_evidence(gateway, user, company):
    """Authorize one named CAS through native finance rights and company scope."""
    if not all(_identifier(value) for value in (user, company)):
        return None
    role_map = config._role_map(
        gateway.setting("clinic_ui_production_role_map")
    )
    if role_map is None:
        return None
    cashier_roles = dict(role_map).get("CAS")
    if not cashier_roles:
        return None
    try:
        account = gateway.frappe.db.get_value(
            "User", user, ["name", "enabled", "user_type"],
            as_dict=True, cache=False,
        )
        role_rows = gateway.frappe.db.get_values(
            "Has Role", {"parent": user, "parenttype": "User"}, "role",
            cache=False,
        )
        if (
            not account
            or account.get("name") != user
            or account.get("enabled") != 1
            or account.get("user_type") != "System User"
            or not isinstance(role_rows, (list, tuple))
            or any(
                not isinstance(row, (list, tuple))
                or len(row) != 1
                or not isinstance(row[0], str)
                for row in role_rows
            )
            or not set(cashier_roles).intersection(row[0] for row in role_rows)
            or any(
                row[0] in ("System Manager", "Administrator")
                for row in role_rows
            )
        ):
            return None
        if gateway.frappe.has_permission(
            "Sales Invoice",
            ptype="read",
            user=user,
            ignore_share_permissions=True,
        ) is not True:
            return None
        companies = gateway.frappe.get_all(
            "Company",
            filters={"is_group": 0},
            fields=["name", "is_group"],
            order_by="name asc",
            limit_page_length=3,
        )
        if (
            not isinstance(companies, (list, tuple))
            or not companies
            or any(
                not isinstance(row, dict)
                or not _identifier(row.get("name"))
                or type(row.get("is_group")) is not int
                or row.get("is_group") != 0
                for row in companies
            )
            or len({row["name"] for row in companies}) != len(companies)
        ):
            return None
        if company not in {row["name"] for row in companies}:
            return None

        scopes = gateway.frappe.get_all(
            "User Permission",
            filters={"user": user, "allow": "Company"},
            fields=[
                "name", "user", "allow", "for_value",
                "apply_to_all_doctypes", "applicable_for",
            ],
            order_by="name asc",
            limit_page_length=1001,
        )
        if not isinstance(scopes, (list, tuple)) or len(scopes) > 1000:
            return None
        invoice_scopes = []
        for scope in scopes:
            if (
                not isinstance(scope, dict)
                or not _identifier(scope.get("name"))
                or scope.get("user") != user
                or scope.get("allow") != "Company"
                or not _identifier(scope.get("for_value"))
                or type(scope.get("apply_to_all_doctypes")) is not int
                or scope["apply_to_all_doctypes"] not in (0, 1)
            ):
                return None
            all_doctypes = scope["apply_to_all_doctypes"] == 1
            applicable_for = scope.get("applicable_for")
            if all_doctypes:
                if applicable_for not in (None, ""):
                    return None
                invoice_scopes.append(scope)
            elif not _identifier(applicable_for):
                return None
            elif applicable_for == "Sales Invoice":
                invoice_scopes.append(scope)
        if invoice_scopes:
            if (
                len(invoice_scopes) != 1
                or invoice_scopes[0]["for_value"] != company
            ):
                return None
        elif len(companies) != 1:
            return None

        company_doc = gateway.frappe.get_doc("Company", company)
        if (
            getattr(company_doc, "name", None) != company
            or type(getattr(company_doc, "is_group", None)) is not int
            or company_doc.is_group != 0
            or gateway.frappe.has_permission(
                "Company",
                ptype="read",
                doc=company_doc,
                user=user,
                ignore_share_permissions=True,
            ) is not True
        ):
            return None
    except Exception:
        return None
    return {
        "user": user,
        "role_code": "CAS",
        "site": gateway.site,
        "company": company,
        "authorized": True,
    }


def authorize_handoff_recipient(gateway, expected_user, company):
    """Reauthorize the exact stored recipient in the current strict CAS session."""
    try:
        if not _identifier(expected_user):
            raise ValueError()
        selected = production_read.authorize_if_selected(
            gateway, frozenset({"CAS"}), strict_selection=True
        )
        if (
            not isinstance(selected, tuple)
            or len(selected) < 3
            or selected[2] != "CAS"
            or getattr(selected[1], "user", None) != expected_user
        ):
            raise ValueError()
        recipient = _recipient_evidence(gateway, expected_user, company)
        if recipient is None:
            raise ValueError()
        return recipient
    except Exception:
        raise LinkedEncounterError("billing handoff recipient unavailable") from None


def authorize_shared_handoff_scope(gateway, expected_user):
    """Resolve exactly one currently authorized company for the active CAS."""
    try:
        if not _identifier(expected_user):
            raise ValueError()
        selected = production_read.authorize_if_selected(
            gateway, frozenset({"CAS"}), strict_selection=True
        )
        if (
            not isinstance(selected, tuple)
            or len(selected) < 3
            or selected[2] != "CAS"
            or getattr(selected[1], "user", None) != expected_user
        ):
            raise ValueError()
        companies = gateway.frappe.get_all(
            "Company",
            filters={"is_group": 0},
            fields=["name", "is_group"],
            order_by="name asc",
            limit_page_length=2,
        )
        if (
            not isinstance(companies, (list, tuple))
            or not companies
            or len(companies) > 2
            or any(
                not isinstance(row, dict)
                or not _identifier(row.get("name"))
                or type(row.get("is_group")) is not int
                or row["is_group"] != 0
                for row in companies
            )
        ):
            raise ValueError()
        authorized = [
            scope for row in companies
            if (scope := _recipient_evidence(gateway, expected_user, row["name"]))
            is not None
        ]
        if len(authorized) != 1:
            raise ValueError()
        return authorized[0]
    except Exception:
        raise LinkedEncounterError("billing handoff scope unavailable") from None


def _reviewed_medication_sources(gateway, appointment, encounter, children):
    """Authorize the full native set before resolving any service-only rows."""
    from clinic_ui.runtime.doctor_medication_billing import reviewed_medications

    reviewed = reviewed_medications(gateway, appointment, encounter)
    if (
        type(reviewed) is not tuple
        or len(reviewed) != len(children)
        or {row["request"] for row in reviewed} != {
            child.medication_request for child in children
        }
    ):
        raise ValueError()
    if not _source_fields_readable(gateway, PATIENT_DOCTYPE, ("status", "customer")):
        raise ValueError()
    patient = gateway.frappe.get_doc(PATIENT_DOCTYPE, appointment.patient)
    patient.check_permission("read")
    customer = getattr(patient, "customer", None)
    if (
        getattr(patient, "doctype", None) != PATIENT_DOCTYPE
        or getattr(patient, "name", None) != appointment.patient
        or getattr(patient, "status", None) != "Active"
        or not _identifier(customer)
    ):
        raise ValueError()
    entries = {}
    stock_uoms = {}
    for row in reviewed:
        ref, stock_uom = row["item_code"], row["stock_uom"]
        if ref in entries:
            if stock_uoms[ref] != stock_uom:
                raise ValueError()
            continue
        entry = _catalogue_entry(gateway, ref, stock_uom=stock_uom)
        if entry is None:
            raise ValueError()
        entries[ref] = entry
        stock_uoms[ref] = stock_uom
    return reviewed, tuple(entries.values()), customer


def _resolve_doctor_completed_source(
    gateway, appointment_number, doctor, *, shared=False
):
    """Resolve just the assigned Doctor's exact submitted visit billing sources."""
    try:
        if billing_appointment(
            gateway, appointment_number, doctor
        ) != appointment_number:
            return None
        appointment = gateway.frappe.get_doc(
            APPOINTMENT_DOCTYPE, appointment_number
        )
        appointment.check_permission("read")
        if (
            getattr(appointment, "doctype", None) != APPOINTMENT_DOCTYPE
            or appointment.name != appointment_number
            or appointment.status != "Closed"
            or not _identifier(appointment.patient)
            or not _identifier(appointment.practitioner)
            or not _identifier(appointment.company)
            or not _source_fields_readable(
                gateway,
                APPOINTMENT_DOCTYPE,
                (
                    "patient", "practitioner", "company", "status",
                    "invoiced", "modified", *_APPOINTMENT_UNSUPPORTED_FIELDS,
                ),
            )
            or any(
                getattr(appointment, field, None) not in (None, "")
                for field in _APPOINTMENT_UNSUPPORTED_FIELDS
            )
            or _revision_timestamp(getattr(appointment, "modified", None)) is None
        ):
            return None
        practitioner = gateway.frappe.get_doc(
            PRACTITIONER_DOCTYPE, appointment.practitioner
        )
        practitioner.check_permission("read")
        if (
            getattr(practitioner, "doctype", None) != PRACTITIONER_DOCTYPE
            or practitioner.name != appointment.practitioner
            or practitioner.user_id != doctor
            or practitioner.status != "Active"
            or _revision_timestamp(getattr(practitioner, "modified", None)) is None
            or not _source_fields_readable(
                gateway,
                PRACTITIONER_DOCTYPE,
                ("user_id", "status", "op_consulting_charge_item", "modified"),
            )
        ):
            return None
        visit = (
            gateway, appointment_number, appointment.patient,
            appointment.practitioner, appointment.company,
        )
        encounter = (
            _submitted_visit_encounter(*visit, allow_medications=True, allow_procedures=True)
            if shared else _submitted_encounter(*visit)
        )
        if encounter is None:
            return None
        # Both native resolvers already validated the table; resolved service-only
        # inputs do not need to supply it again.
        children = getattr(encounter, "drug_prescription", ())
        medication_sources = (
            _reviewed_medication_sources(gateway, appointment, encounter, children)
            if shared and children else None
        )
        source_rows = _read_source_rows(
            gateway, appointment, encounter, practitioner, shared=shared
        )
        if source_rows is None:
            return None
        rows, catalogue_refs, revisions, catalogue_entries = source_rows
        revisions.extend((
            (
                APPOINTMENT_DOCTYPE, appointment.name,
                _revision_timestamp(appointment.modified),
            ),
            (
                ENCOUNTER_DOCTYPE, encounter.name,
                _revision_timestamp(encounter.modified),
            ),
            (
                PRACTITIONER_DOCTYPE, practitioner.name,
                _revision_timestamp(practitioner.modified),
            ),
        ))
        return _source_snapshot(
            gateway, appointment, encounter, rows, catalogue_refs, revisions,
            catalogue_entries, medication_sources, shared=shared,
        )
    except Exception:
        return None


def _source_snapshot(
    gateway, appointment, encounter, rows, catalogue_refs, revisions,
    shared_entries, medication_sources, *, shared,
):
    if shared:
        if not shared_entries:
            return None
        entries = list(shared_entries)
    else:
        entries = []
        for item_ref in sorted(set(catalogue_refs)):
            entry = _catalogue_entry(gateway, item_ref)
            if entry is None:
                return None
            entries.append(entry)
            item = gateway.frappe.get_doc("Item", item_ref)
            item.check_permission("read")
            if (
                getattr(item, "doctype", None) != ITEM_DOCTYPE
                or getattr(item, "name", None) != item_ref
                or _revision_timestamp(getattr(item, "modified", None)) is None
            ):
                return None
            revisions.append((
                "Item", item_ref, _revision_timestamp(item.modified)
            ))
    revision = sha256(
        "\0".join("\0".join(part) for part in sorted(revisions)).encode()
    ).hexdigest()
    event_id = "reprojection-" + sha256(
        f"{appointment.name}\0{encounter.name}\0{revision}".encode()
    ).hexdigest()
    source = {
        "site": gateway.site,
        "company": appointment.company,
        "appointment_number": appointment.name,
        "source_revision": revision,
        "event_id": event_id,
        "event": "authorized_reprojection",
        "native_submit_succeeded": False,
        "reprojection_authorized": True,
        "sources": rows,
        "catalogue": {
            "site": gateway.site,
            "company": appointment.company,
            "authorized": True,
            "entries": entries,
        },
    }
    if medication_sources is not None:
        from clinic_ui.runtime.medication_billing_rows import with_medication_sources

        reviewed, medication_entries, customer = medication_sources
        source = with_medication_sources(
            source, reviewed, medication_entries, customer=customer,
        )
    return source


def _native_evidence(gateway, appointment_number, doctor, recipient_user):
    """Build a handoff from the deployed Doctor auth helpers and complete source."""
    source = _resolve_doctor_completed_source(
        gateway, appointment_number, doctor, shared=recipient_user is None
    )
    if source is None:
        return None
    try:
        company = source["company"]
        if recipient_user is None:
            recipient = {
                "user": company,
                "role_code": "CAS_SHARED",
                "site": gateway.site,
                "company": company,
                "authorized": True,
            }
        else:
            recipient = _recipient_evidence(
                gateway, recipient_user, company
            )
            if recipient is None:
                return None
        producer = {
            "user": doctor,
            "role_code": "DOC",
            "site": gateway.site,
            "company": company,
            "assigned_appointment_number": appointment_number,
            "authorized": True,
        }
        return source, producer, recipient, source["source_revision"]
    except Exception:
        return None


def reproject_completed_encounter(
    gateway, appointment_number, recipient_user, *, existing_handoffs=(),
    **untrusted_values,
):
    """Authorize a current DOC session and produce an immutable source snapshot.

    No client-supplied event flags are accepted. The reprojected event is derived
    only from the active assigned practitioner and exact submitted encounter.
    """
    try:
        if untrusted_values:
            raise ValueError()
        if not _identifier(appointment_number):
            raise ValueError()
        selected = production_read.authorize_if_selected(
            gateway, frozenset({"DOC"}), strict_selection=True
        )
        if (
            not isinstance(selected, tuple)
            or len(selected) < 3
            or selected[2] != "DOC"
            or not _identifier(getattr(selected[1], "user", None))
        ):
            raise ValueError()
        evidence = _native_evidence(
            gateway, appointment_number, selected[1].user, recipient_user
        )
        if evidence is None:
            raise ValueError()
        source, producer, recipient, revision = evidence
        return produce_handoff(
            source,
            producer,
            recipient,
            current_source_revision=revision,
            existing_handoffs=existing_handoffs,
        )
    except Exception:
        raise LinkedEncounterError("billing handoff source unavailable") from None


def publish_shared_completed_encounter(gateway, appointment_number):
    """Produce a company-bound shared snapshot from current DOC evidence."""
    return reproject_completed_encounter(gateway, appointment_number, None)
