"""Narrow native receipt for an enrolled cashier."""

import re
from decimal import Decimal, InvalidOperation

from jinja2 import Environment, StrictUndefined

from clinic_ui.core import finance_contract
from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime import sit_payment_slot
TEMPLATE = """<h1>Payment receipt</h1>
<p>Payment: {{ payment }}</p>
<p>Invoice: {{ invoice }}</p>
<p>Date: {{ posting_date }}</p>
<p>Mode: {{ mode }}</p>
<p>Amount: {{ amount }} {{ currency }}</p>"""


def _identifier(value):
    return (isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip()
            and value not in (".", "..") and not re.search(r"[/\\%\x00-\x1f\x7f]", value))


def _amount(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result > 0 else None
    except (InvalidOperation, ValueError):
        return None


def render_receipt(gateway, payment, validate_print_permission, audit):
    common.begin(gateway)
    headers = gateway.frappe.local.request.headers
    has_workspace = headers.get("X-Clinic-Workspace") is not None
    has_epoch = headers.get("X-Clinic-Session-Epoch") is not None
    if has_workspace != has_epoch:
        gateway.deny()
    production = production_read.authorize_if_selected(
        gateway, ("CAS",), begun=True, strict_selection=has_workspace,
    )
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
    amount = _amount(doc.paid_amount)
    refs = doc.references
    party = doc.party
    modes = finance_contract.ACCEPTED_PAYMENT_MODES
    if gateway.site != sit_payment_slot.SITE:
        modes += (finance_contract.WIRE_TRANSFER_MODE,)
    if (doc.doctype != "Payment Entry" or doc.name != payment or doc.docstatus != 1
            or doc.payment_type != "Receive" or doc.mode_of_payment not in modes
            or doc.party_type != "Customer" or not isinstance(party, str) or not party.strip()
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
    validate_print_permission(doc)
    env = Environment(autoescape=True, undefined=StrictUndefined)
    env.globals.clear()
    html = env.from_string(TEMPLATE).render(
        payment=payment, invoice=ref.reference_name, posting_date=str(doc.posting_date),
        mode=doc.mode_of_payment, amount=str(amount), currency=doc.paid_from_account_currency,
    )
    if not isinstance(html, str) or not html:
        gateway.deny()
    audit(doctype="Payment Entry", document=payment, file_type="PDF", method="Print",
          page="Clinic Payment Receipt")
    return html
