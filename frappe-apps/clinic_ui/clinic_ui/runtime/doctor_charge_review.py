"""Narrow, read-only native consultation charge projection."""

import datetime
import math
import re
from decimal import Decimal

from clinic_ui.core.text import is_valid_identifier
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError


def preview(gateway, appointment_ref):
    try:
        from healthcare.healthcare.utils import get_appointment_billing_item_and_rate
        from healthcare.healthcare.doctype.fee_validity.fee_validity import is_free_follow_up_enabled

        frappe = gateway.frappe
        doc = frappe.get_doc("Patient Appointment", appointment_ref)
        doc.check_permission("read")
        gateway._linked_fields("Patient Appointment", ("appointment_date", "status"))
        if (
            doc.name != appointment_ref or doc.doctype != "Patient Appointment"
            or doc.status not in ("Checked In", "Closed")
            or not is_valid_identifier(doc.practitioner)
            or not is_valid_identifier(doc.company)
            or type(doc.invoiced) not in (int, bool) or doc.invoiced not in (0, 1)
        ):
            raise ValueError()
        value = doc.appointment_date
        if isinstance(value, datetime.datetime):
            raise ValueError()
        date = value if isinstance(value, datetime.date) else datetime.date.fromisoformat(value)
        if str(date) != str(value):
            raise ValueError()
        result = {
            "appointment": appointment_ref, "date": date.isoformat(), "status": doc.status,
            "state": "not_billable", "service": None, "amount": None, "currency": None,
        }
        if doc.invoiced:
            return result
        paid = doc.paid_amount
        if paid is not None and (
            isinstance(paid, bool) or not isinstance(paid, (int, float, Decimal))
            or not math.isfinite(paid) or paid != 0
        ):
            raise ValueError()
        for field in (
            "insurance_coverage", "insurance_policy", "insurance_payor", "template_dt",
            "template_dn", "procedure_template", "therapy_type", "inpatient_record", "ref_sales_invoice",
        ):
            if getattr(doc, field) not in (None, ""):
                raise ValueError()
        if is_free_follow_up_enabled(doc.practitioner) is not False:
            raise ValueError()
        config = frappe.db.get_value(
            "Healthcare Practitioner", doc.practitioner,
            ["op_consulting_charge_item", "op_consulting_charge"],
        )
        if not isinstance(config, (tuple, list)) or len(config) != 2:
            raise ValueError()
        service, amount = config
        if (
            not isinstance(service, str) or not is_valid_identifier(service) or service != service.strip()
            or isinstance(amount, bool) or not isinstance(amount, (int, float, Decimal))
            or not math.isfinite(amount) or not math.isfinite(float(amount))
            or float(amount) <= 0
        ):
            raise ValueError()
        details = get_appointment_billing_item_and_rate(doc)
        if (
            not isinstance(details, dict) or set(details) != {"service_item", "practitioner_charge"}
            or details["service_item"] != service or details["practitioner_charge"] != amount
        ):
            raise ValueError()
        currency = frappe.db.get_value("Company", doc.company, "default_currency")
        if (
            not isinstance(currency, str) or re.fullmatch(r"[A-Z]{3}", currency) is None
            or frappe.db.get_value("Currency", currency, "enabled") != 1
        ):
            raise ValueError()
        if not isinstance(doc.patient, str) or not is_valid_identifier(doc.patient):
            raise ValueError()
        customer = frappe.db.get_value("Patient", doc.patient, "customer")
        if not isinstance(customer, str) or not is_valid_identifier(customer) or customer != customer.strip():
            raise ValueError()
        customer_row = frappe.db.get_value("Customer", customer, ["name", "default_currency"])
        if (
            not isinstance(customer_row, (tuple, list)) or len(customer_row) != 2
            or customer_row[0] != customer or customer_row[1] not in (None, "", currency)
        ):
            raise ValueError()
        item = frappe.db.get_value(
            "Item", service, ["name", "disabled", "is_sales_item", "has_variants", "variant_of", "end_of_life"]
        )
        if (
            not isinstance(item, (tuple, list)) or len(item) != 6 or item[0] != service
            or any(type(item[index]) is not int for index in (1, 2, 3))
            or (item[1], item[2], item[3]) != (0, 1, 0) or item[4] not in (None, "")
        ):
            raise ValueError()
        today = gateway.site_today()
        if not isinstance(today, str) or datetime.date.fromisoformat(today).isoformat() != today:
            raise ValueError()
        expiry = item[5]
        if expiry not in (None, ""):
            if isinstance(expiry, datetime.datetime):
                raise ValueError()
            end = expiry if isinstance(expiry, datetime.date) else datetime.date.fromisoformat(expiry)
            if str(end) != str(expiry) or end <= datetime.date.fromisoformat(today):
                raise ValueError()
        result.update(state="billable", service=service, amount=float(amount), currency=currency)
        return result
    except Exception:
        gateway.suppress_traceback()
        raise LinkedEncounterError("charge review unavailable") from None
