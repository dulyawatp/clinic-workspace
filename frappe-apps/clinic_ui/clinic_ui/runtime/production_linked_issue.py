"""Submit a reviewed set of linked medication and procedure orders."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError

ISSUE_ENABLED_KEY = "clinic_ui_production_linked_issue_enabled"


_FRAMEWORK_FIELDS = {
    "doctype", "name", "owner", "creation", "modified", "modified_by",
    "docstatus", "idx", "parent", "parentfield", "parenttype",
}
_EMPTY = (None, "", 0, 0.0, False)

_PROCEDURE_ROW_FIELDS = frozenset({
    "name", "procedure", "procedure_name", "no_of_sessions",
    "service_request", "patient_care_type", "intent", "priority",
    "practitioner",
})


def _value(row, key):
    if isinstance(row, dict):
        return row.get(key)
    return getattr(row, key, None)


def _empty(value):
    return value in _EMPTY


def _native_date(value):
    if isinstance(value, datetime):
        raise LinkedEncounterError("invalid native order date")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            result = date.fromisoformat(value)
        except ValueError:
            raise LinkedEncounterError("invalid native order date") from None
        if result.isoformat() == value:
            return result
    raise LinkedEncounterError("invalid native order date")


def _native_time(value):
    if isinstance(value, timedelta):
        micros = (value.days * 86400 + value.seconds) * 1_000_000 + value.microseconds
        if micros < 0 or micros >= 24 * 60 * 60 * 1_000_000:
            raise LinkedEncounterError("invalid native order time")
        seconds, microseconds = divmod(micros, 1_000_000)
        hours, seconds = divmod(seconds, 3600)
        minutes, seconds = divmod(seconds, 60)
        return time(hours, minutes, seconds, microseconds)
    if isinstance(value, time):
        if value.tzinfo is not None:
            raise LinkedEncounterError("invalid native order time")
        return value
    if isinstance(value, str):
        try:
            result = time.fromisoformat(value)
        except ValueError:
            raise LinkedEncounterError("invalid native order time") from None
        if result.tzinfo is None:
            return result
    raise LinkedEncounterError("invalid native order time")


def _requested_metadata(gateway, row, references, child_doctype, parent_table,
                        expected_types):
    expected = {}
    fields = []
    for source_field, order_field, doctype in references:
        value = _value(row, source_field)
        if _empty(value):
            continue
        if not isinstance(value, str) or not value or value != value.strip():
            raise LinkedEncounterError("invalid requested order metadata")
        fields.append(source_field)
        expected[order_field] = value
        gateway.frappe.get_doc(doctype, value).check_permission("read")
    if fields:
        parent = gateway._linked_fields(
            "Patient Encounter", (parent_table,), "read"
        )
        meta = gateway._linked_fields(
            child_doctype, tuple(fields), "read", parent_meta=parent,
        )
        for field in fields:
            definition = meta.get_field(field)
            if (
                definition is None or definition.fieldtype != "Link"
                or definition.options != expected_types[field]
            ):
                raise LinkedEncounterError(
                    "requested order metadata schema unavailable"
                )
    return expected


def _group_requests(gateway, doctype, encounter_name):
    if doctype not in ("Medication Request", "Service Request"):
        raise LinkedEncounterError("linked orders unavailable")
    rows = gateway.frappe.db.sql(
        f"select name from `tab{doctype}` where order_group = %s "
        "order by name for update",
        (encounter_name,),
    )
    if not isinstance(rows, (list, tuple)) or any(
        not isinstance(row, (list, tuple)) or len(row) != 1
        or not isinstance(row[0], str)
        for row in rows
    ):
        raise LinkedEncounterError("linked orders unavailable")
    return [row[0] for row in rows]


def _reject_extra_values(row, allowed):
    values = row.as_dict() if hasattr(row, "as_dict") else (
        row if isinstance(row, dict) else vars(row)
    )
    if not isinstance(values, dict):
        raise LinkedEncounterError("unsupported order row")
    for key, value in values.items():
        if key not in allowed | _FRAMEWORK_FIELDS and not _empty(value):
            raise LinkedEncounterError("unsupported order row")


def _procedure_plan(gateway, encounter, rows, *, lock=False):
    if not isinstance(rows, (list, tuple)):
        raise LinkedEncounterError("procedure rows unavailable")
    if rows or lock:
        gateway._linked_procedure_schema("read")
    if not rows:
        return {}
    parent = gateway._linked_fields("Patient Encounter", ("procedure_prescription",), "read")
    child = gateway._linked_fields(
        "Procedure Prescription", ("procedure_name", "practitioner"), "read",
        parent_meta=parent,
    )
    source = gateway._linked_fields("Clinical Procedure Template", ("template", "disabled"), "read")
    target = gateway._linked_fields("Service Request", ("referred_to_practitioner",), "read")
    name_field = child.get_field("procedure_name")
    if (
        name_field.fieldtype != "Data" or name_field.fetch_from != "procedure.template"
        or source.get_field("template").fieldtype != "Data"
        or source.get_field("disabled").fieldtype != "Check"
        or any(field.fieldtype != "Link" or field.options != "Healthcare Practitioner"
               for field in (child.get_field("practitioner"),
                             target.get_field("referred_to_practitioner")))
    ):
        raise LinkedEncounterError("procedure order schema unavailable")

    procedures = {}
    for row in rows:
        row_id = _value(row, "name")
        template_name = _value(row, "procedure")
        sessions = _value(row, "no_of_sessions")
        referral = _value(row, "practitioner")
        procedure_name = _value(row, "procedure_name")
        if (
            not isinstance(row_id, str) or not row_id or row_id in procedures
            or not isinstance(template_name, str) or not template_name
            or type(sessions) is not int or sessions != 1
            or not _empty(_value(row, "service_request"))
            or (procedure_name is not None and not isinstance(procedure_name, str))
            or (referral not in (None, "") and (
                not isinstance(referral, str) or referral != encounter.practitioner
            ))
        ):
            raise LinkedEncounterError("unsupported procedure row")
        _reject_extra_values(row, _PROCEDURE_ROW_FIELDS)
        metadata = _requested_metadata(
            gateway, row,
            (("patient_care_type", "patient_care_type", "Patient Care Type"),
             ("intent", "intent", "Code Value"), ("priority", "priority", "Code Value")),
            "Procedure Prescription", "procedure_prescription",
            {"patient_care_type": "Patient Care Type", "intent": "Code Value", "priority": "Code Value"},
        )
        procedures[row_id] = {
            "template": template_name, "referral": referral or None, "metadata": metadata,
            "snapshot": {field: _value(row, field) for field in _PROCEDURE_ROW_FIELDS
                         if field not in ("name", "service_request")},
        }

    if any(plan["referral"] for plan in procedures.values()):
        gateway.frappe.get_doc("Healthcare Practitioner", encounter.practitioner).check_permission("read")

    labels = {}
    for name in sorted({plan["template"] for plan in procedures.values()}):
        template = gateway.frappe.get_doc(
            "Clinical Procedure Template", name, **({"for_update": True} if lock else {}),
        )
        template.check_permission("read")
        if (template.name != name or template.disabled
                or not isinstance(template.template, str) or not template.template):
            raise LinkedEncounterError("procedure template unavailable")
        if lock:
            # Native order creation uses a non-locking read under repeatable read.
            native_view = gateway.frappe.get_doc("Clinical Procedure Template", name)
            if any(getattr(native_view, field) != getattr(template, field)
                   for field in ("name", "modified", "template", "disabled")):
                raise LinkedEncounterError("procedure template changed")
        labels[name] = template.template
    for plan in procedures.values():
        procedure_name = plan["snapshot"]["procedure_name"]
        if procedure_name not in (None, "", labels[plan["template"]]):
            raise LinkedEncounterError("procedure name mismatch")
    return procedures



def _order_value_matches(actual, expected, field):
    if field == "order_date":
        return _native_date(actual) == expected
    if field == "order_time":
        return _native_time(actual) == expected
    if field == "referred_to_practitioner" and expected is None:
        return actual in (None, "")
    return actual == expected


def _check_order(gateway, doctype, name, expected):
    order = gateway.frappe.get_doc(doctype, name)
    order.check_permission("read")
    if (
        order.name != name or order.docstatus != 1
        or order.status != expected["status"]
        or any(
            not _order_value_matches(
                getattr(order, field, None), value, field,
            )
            for field, value in expected.items() if field != "status"
        )
    ):
        raise LinkedEncounterError("issued order readback mismatch")
    return order


def issue_capability(gateway, encounter, projection):
    try:
        if gateway.setting(ISSUE_ENABLED_KEY) is not True or encounter is None:
            return False
        summary = projection.get("encounter")
        medications = projection.get("medications")
        procedures = projection.get("procedures")
        if (
            not isinstance(summary, dict)
            or summary.get("id") != encounter.name
            or summary.get("modified") != str(encounter.modified)
            or summary.get("docstatus") != 0
            or encounter.docstatus != 0
            or not encounter.creation
            or not isinstance(medications, dict)
            or medications.get("state") != "available"
            or medications.get("complete") is not True
            or not isinstance(medications.get("items"), list)
            or not isinstance(procedures, dict)
            or procedures.get("state") != "available"
            or procedures.get("complete") is not True
            or not isinstance(procedures.get("items"), list)
        ):
            return False
        medication_rows = medications["items"]
        procedure_rows = procedures["items"]
        if not medication_rows and not procedure_rows:
            return False
        if any(
            not isinstance(row, dict) or row.get("supported") is not True
            or not _empty(row.get("medication_request"))
            for row in medication_rows
        ) or any(
            not isinstance(row, dict) or row.get("issued") is not False
            for row in procedure_rows
        ):
            return False
        encounter.check_permission("submit")
        plan = _procedure_plan(
            gateway, encounter, getattr(encounter, "procedure_prescription", ()),
        )
        if len(plan) != len(procedure_rows) or set(plan) != {
            row.get("id") for row in procedure_rows
        } or any(
            row.get("procedure") != plan[row["id"]]["template"]
            for row in procedure_rows
        ):
            return False
        return True
    except Exception:
        return False


def submit_locked_encounter(gateway, appointment, encounter, context,
                            encounter_id, expected_version):
    if (
        encounter is None or not isinstance(context, dict)
        or context.get("_alternative") is not False
        or appointment.name != context.get("appointment")
        or appointment.patient != context.get("patient")
        or appointment.practitioner != context.get("practitioner")
        or appointment.status not in ("Checked In", "Closed")
        or encounter.name != encounter_id
        or encounter.appointment != appointment.name
        or encounter.patient != appointment.patient
        or encounter.practitioner != appointment.practitioner
        or encounter.company != appointment.company
        or encounter.docstatus != 0
        or not encounter.creation
        or not isinstance(expected_version, str)
        or not expected_version
        or str(encounter.modified) != expected_version
    ):
        raise LinkedEncounterError("stale encounter")

    appointment.check_permission("read")
    encounter.check_permission("read")
    encounter.check_permission("write")
    expected_order_date = _native_date(
        getattr(encounter, "encounter_date", None)
    )
    expected_order_time = _native_time(
        getattr(encounter, "encounter_time", None)
    )
    if (
        getattr(encounter, "submit_orders_on_save", 0) not in (0, False, None)
        or not _empty(getattr(encounter, "insurance_policy", None))
        or not _empty(getattr(encounter, "insurance_coverage", None))
    ):
        raise LinkedEncounterError("unsupported encounter order effects")

    encounter_meta = gateway._linked_fields(
        "Patient Encounter",
        ("drug_prescription", "procedure_prescription", "lab_test_prescription",
         "therapies", "submit_orders_on_save", "insurance_policy",
         "insurance_coverage", "encounter_date", "encounter_time"),
        "read",
    )
    for field, fieldtype in (
        ("encounter_date", "Date"), ("encounter_time", "Time"),
    ):
        definition = encounter_meta.get_field(field)
        if definition is None or definition.fieldtype != fieldtype:
            raise LinkedEncounterError("encounter order time schema unavailable")
    gateway._linked_medication_schema("read")

    for field in (
        "lab_test_prescription", "therapies", "observations",
        "observation_prescription", "therapy_plan",
    ):
        rows = getattr(encounter, field, None)
        if rows:
            raise LinkedEncounterError("unsupported encounter order rows")

    medication_rows = getattr(encounter, "drug_prescription", None)
    procedure_rows = getattr(encounter, "procedure_prescription", None)
    if not isinstance(medication_rows, (list, tuple)) or not isinstance(
        procedure_rows, (list, tuple)
    ):
        raise LinkedEncounterError("order rows unavailable")

    strength_pairs = {}
    strength_rows = [row for row in medication_rows
                     if not _empty(_value(row, "strength"))
                     or not _empty(_value(row, "strength_uom"))
                     or not _empty(_value(row, "interval_uom"))]
    if any(not isinstance(_value(row, "medication"), str)
           or not _value(row, "medication") for row in strength_rows):
        raise LinkedEncounterError("unsupported medication row")
    for row in sorted(strength_rows, key=lambda row: _value(row, "medication")):
        pair = gateway._linked_medication_strength(row, lock=True)
        if pair is not None:
            strength_pairs[_value(row, "name")] = pair
        gateway._linked_medication_derived(row, lock=True)
    named_rows = [row for row in medication_rows if not _empty(_value(row, "drug_name"))]
    if any(not isinstance(_value(row, "drug_code"), str) or not _value(row, "drug_code")
           for row in named_rows):
        raise LinkedEncounterError("unsupported medication row")
    for row in sorted(named_rows, key=lambda row: _value(row, "drug_code")):
        gateway._linked_medication_derived(row, lock_item=True)

    medications = {}
    medication_snapshots = {}
    for row in medication_rows:
        row_id = _value(row, "name")
        medication = _value(row, "medication")
        item = _value(row, "drug_code")
        if (
            not isinstance(row_id, str) or not row_id
            or row_id in medications
            or not isinstance(medication, str) or not medication
            or not isinstance(item, str) or not item
            or not _empty(_value(row, "medication_request"))
            or not gateway._linked_medication_supported(
                row, gateway._linked_medication_schema("read")
            )
        ):
            raise LinkedEncounterError("unsupported medication row")
        _reject_extra_values(
            row,
            {"name", "medication", "drug_code", "drug_name", "dosage", "period",
             "dosage_form", "medication_request", "update_schedule",
             "intent", "priority", "strength", "strength_uom", "interval_uom"},
        )
        gateway._linked_medication_pair(medication, item)
        for field, doctype in (
            ("dosage", "Prescription Dosage"),
            ("period", "Prescription Duration"),
            ("dosage_form", "Dosage Form"),
        ):
            ref = _value(row, field)
            if not isinstance(ref, str) or not ref:
                raise LinkedEncounterError("malformed medication row")
            gateway.frappe.get_doc(doctype, ref).check_permission("read")
        metadata = _requested_metadata(
            gateway, row,
            (("intent", "intent", "Code Value"),
             ("priority", "priority", "Code Value")),
            "Drug Prescription", "drug_prescription",
            {"intent": "Code Value", "priority": "Code Value"},
        )
        medications[row_id] = (medication, item, metadata)
        medication_snapshots[row_id] = {
            field: _value(row, field) for field in
            ("medication", "drug_code", "drug_name", "dosage", "period", "dosage_form",
             "interval", "interval_uom", "strength_uom",
             "intent", "priority", "update_schedule")
        }

    procedures = _procedure_plan(gateway, encounter, procedure_rows, lock=True)

    if not medications and not procedures:
        raise LinkedEncounterError("no supported orders to issue")

    expected_medication_orders = len(medications)
    expected_service_orders = len(procedures)
    if (
        _group_requests(gateway, "Medication Request", encounter.name)
        or _group_requests(gateway, "Service Request", encounter.name)
    ):
        raise LinkedEncounterError("orders already exist")

    before_modified = str(encounter.modified)
    gateway._submit_linked_encounter_native(encounter)
    if (
        encounter.name != encounter_id or encounter.docstatus != 1
        or encounter.status != "Completed"
        or str(encounter.modified) == before_modified
        or encounter.appointment != appointment.name
        or encounter.patient != appointment.patient
        or encounter.practitioner != appointment.practitioner
        or encounter.company != appointment.company
    ):
        raise LinkedEncounterError("submitted encounter readback mismatch")

    persisted = gateway.frappe.get_doc("Patient Encounter", encounter_id)
    persisted.check_permission("read")
    if (persisted.name != encounter_id or persisted.docstatus != 1
            or persisted.status != "Completed"
            or persisted.appointment != appointment.name
            or persisted.patient != appointment.patient
            or persisted.practitioner != appointment.practitioner
            or persisted.company != appointment.company):
        raise LinkedEncounterError("submitted encounter readback mismatch")
    persisted_medication_rows = getattr(persisted, "drug_prescription", None)
    persisted_procedure_rows = getattr(
        persisted, "procedure_prescription", None
    )
    if (
        not isinstance(persisted_medication_rows, (list, tuple))
        or not isinstance(persisted_procedure_rows, (list, tuple))
    ):
        raise LinkedEncounterError("order link mismatch")
    if medications:
        if len(persisted_medication_rows) != len(medications):
            raise LinkedEncounterError("medication order link mismatch")
        seen = set()
        for row in persisted_medication_rows:
            row_id = _value(row, "name")
            if (row_id not in medications
                    or row_id in seen
                    or _value(row, "doctype") != "Drug Prescription"
                    or _value(row, "parent") != encounter_id
                    or _value(row, "parenttype") != "Patient Encounter"
                    or _value(row, "parentfield") != "drug_prescription"
                    or any(_value(row, field) != value for field, value
                           in medication_snapshots[row_id].items())):
                raise LinkedEncounterError("medication order link mismatch")
            _reject_extra_values(
                row, {"name", "medication", "drug_code", "drug_name", "dosage", "period",
                      "dosage_form", "medication_request", "update_schedule",
                      "intent", "priority", "strength", "strength_uom", "interval_uom"},
            )
            seen.add(row_id)
            if row_id in strength_pairs:
                expected_strength, expected_uom = strength_pairs[row_id]
                strength = _value(row, "strength")
                if (isinstance(strength, bool)
                        or not isinstance(strength, (int, float, Decimal))
                        or not Decimal(str(strength)).is_finite()
                        or Decimal(str(strength)) != expected_strength
                        or _value(row, "strength_uom") != expected_uom):
                    raise LinkedEncounterError("medication strength readback mismatch")
            elif not _empty(_value(row, "strength")):
                raise LinkedEncounterError("medication strength readback mismatch")
    elif persisted_medication_rows:
        raise LinkedEncounterError("medication order link mismatch")

    if len(persisted_procedure_rows) != len(procedures):
        raise LinkedEncounterError("procedure order link mismatch")
    procedure_links = {}
    for row in persisted_procedure_rows:
        row_id = _value(row, "name")
        plan = procedures.get(row_id)
        request = _value(row, "service_request")
        if (plan is None or row_id in procedure_links
                or _value(row, "doctype") != "Procedure Prescription"
                or _value(row, "parent") != encounter_id
                or _value(row, "parenttype") != "Patient Encounter"
                or _value(row, "parentfield") != "procedure_prescription"
                or not isinstance(request, str) or not request
                or any(_value(row, field) != value for field, value
                       in plan["snapshot"].items())):
            raise LinkedEncounterError("procedure order link mismatch")
        _reject_extra_values(row, _PROCEDURE_ROW_FIELDS)
        procedure_links[row_id] = request
    native_procedure_rows = getattr(encounter, "procedure_prescription", None)
    if (not isinstance(native_procedure_rows, (list, tuple))
            or len(native_procedure_rows) != len(procedure_links)
            or {_value(row, "name"): _value(row, "service_request")
                for row in native_procedure_rows} != procedure_links):
        raise LinkedEncounterError("procedure order link mismatch")

    medication_links = {}
    for row in persisted_medication_rows:
        row_id = _value(row, "name")
        request = _value(row, "medication_request")
        if row_id not in medications or not isinstance(request, str) or not request:
            raise LinkedEncounterError("medication order link mismatch")
        medication_links[row_id] = request
    if (
        len(medication_links) != expected_medication_orders
        or len(set(medication_links.values())) != expected_medication_orders
        or len(procedure_links) != expected_service_orders
        or len(set(procedure_links.values())) != expected_service_orders
    ):
        raise LinkedEncounterError("order link cardinality mismatch")

    medication_names = list(medication_links.values())
    service_names = list(procedure_links.values())
    if (
        sorted(_group_requests(gateway, "Medication Request", encounter.name))
        != sorted(medication_names)
        or sorted(_group_requests(gateway, "Service Request", encounter.name))
        != sorted(service_names)
    ):
        raise LinkedEncounterError("unexpected issued orders")
    for row_id, request_name in medication_links.items():
        medication, item, metadata = medications[row_id]
        row = next(row for row in persisted_medication_rows
                   if _value(row, "name") == row_id)
        _check_order(gateway, "Medication Request", request_name, {
            "status": "active-Medication Request Status",
            "order_group": encounter.name, "source_doc": "Patient Encounter",
            "patient": appointment.patient, "practitioner": appointment.practitioner,
            "company": appointment.company, "medication": medication,
            "medication_item": item,
            "dosage": _value(row, "dosage"),
            "dosage_form": _value(row, "dosage_form"),
            "period": _value(row, "period"),
            "order_date": expected_order_date,
            "order_time": expected_order_time,
            **metadata,
        })
    for row_id, request_name in procedure_links.items():
        _check_order(gateway, "Service Request", request_name, {
            "status": "active-Request Status",
            "order_group": encounter.name, "source_doc": "Patient Encounter",
            "patient": appointment.patient, "practitioner": appointment.practitioner,
            "company": appointment.company,
            "quantity": 1,
            "order_date": expected_order_date,
            "order_time": expected_order_time,
            "template_dt": "Clinical Procedure Template",
            "template_dn": procedures[row_id]["template"],
            "referred_to_practitioner": procedures[row_id]["referral"],
            **procedures[row_id]["metadata"],
        })
    return encounter
