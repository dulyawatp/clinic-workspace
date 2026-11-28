"""Narrow native receipt for an enrolled cashier."""

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from clinic_ui.endpoints import common, production_read

FORMAT = "Clinic Payment Receipt"
TEMPLATE = (Path(__file__).resolve().parents[1] / "clinic_ui" / "print_format"
            / "clinic_payment_receipt" / "clinic_payment_receipt.html")


def _identifier(value):
    return (isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip()
            and value not in (".", "..") and not re.search(r"[/\\%\x00-\x1f\x7f]", value))


def _amount(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result > 0 else None
    except (InvalidOperation, ValueError):
        return None


def render_receipt(gateway, payment, render, audit):
    common.begin(gateway)
    headers = gateway.frappe.local.request.headers
    if headers.get("X-Clinic-Workspace") is not None or headers.get("X-Clinic-Session-Epoch") is not None:
        gateway.deny()
    production = production_read.authorize_if_selected(gateway, ("CAS",), begun=True)
    if production is None:
        gateway.deny()
    production_read.require_browser_session(gateway, production[1])
    if not _identifier(payment) or getattr(gateway.frappe.flags, "ignore_print_permissions", False):
        gateway.deny()
    doc = gateway.frappe.get_doc("Payment Entry", payment)
    actor = production[1].user
    if (gateway.frappe.has_permission("Payment Entry", ptype="read", doc=doc, user=actor,
                                      ignore_share_permissions=True) is not True
            or gateway.frappe.has_permission("Payment Entry", ptype="print", doc=doc, user=actor,
                                             ignore_share_permissions=True) is not True):
        gateway.deny()
    fmt = gateway.frappe.get_doc("Print Format", FORMAT)
    if (fmt.name != FORMAT or fmt.disabled != 0 or fmt.module != "Clinic UI"
            or fmt.doc_type != "Payment Entry" or fmt.standard != "Yes"
            or fmt.raw_printing or fmt.html or fmt.custom_format != 1
            or fmt.print_format_type != "Jinja" or not TEMPLATE.is_file()):
        gateway.deny()
    amount = _amount(doc.paid_amount)
    refs = doc.references
    if (doc.doctype != "Payment Entry" or doc.name != payment or doc.docstatus != 1
            or doc.payment_type != "Receive" or doc.mode_of_payment not in ("Cash", "Credit Card")
            or not doc.posting_date or not re.fullmatch(r"[A-Z]{3}", doc.paid_from_account_currency or "")
            or doc.paid_from_account_currency != doc.paid_to_account_currency
            or amount is None or _amount(doc.received_amount) != amount
            or not isinstance(refs, (list, tuple)) or len(refs) != 1):
        gateway.deny()
    if gateway.frappe.db.get_value("Currency", doc.paid_from_account_currency, "enabled") != 1:
        gateway.deny()
    ref = refs[0]
    if (ref.reference_doctype != "Sales Invoice" or not _identifier(ref.reference_name)
            or _amount(ref.allocated_amount) != amount):
        gateway.deny()
    html = render(doc, print_format=fmt, no_letterhead=True, trigger_print=False)
    if not isinstance(html, str) or not html:
        gateway.deny()
    audit(doctype="Payment Entry", document=payment, file_type="PDF", method="Print",
          page=f"Print Format: {FORMAT}")
    return html
