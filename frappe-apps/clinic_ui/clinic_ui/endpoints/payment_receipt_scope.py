"""Shared authority and settlement proof for one exact patient receipt."""

import re

from clinic_ui.core import finance_contract as finance
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.core.write_fence import LATCH_ACTOR
from clinic_ui.endpoints import production_read
from clinic_ui.runtime import sit_payment_slot, visit_settlement
from clinic_ui.runtime.visit_settlement import _money


PAYMENT_FIELDS = (
    "company", "party", "party_type", "payment_type", "mode_of_payment", "posting_date",
    "paid_from_account_currency", "paid_to_account_currency", "paid_amount", "received_amount",
    "difference_amount", "unallocated_amount", "references",
)
REFERENCE_FIELDS = ("reference_doctype", "reference_name", "allocated_amount", "outstanding_amount")
INVOICE_FIELDS = (
    "company", "customer", "patient", "currency", "party_account_currency", "is_return",
    "return_against", "status", "outstanding_amount", "disable_rounded_total", "grand_total",
    "rounded_total", "items",
)


def _identifier(value):
    return is_wire_safe_text(value) and value not in (".", "..") and not any(
        char in value for char in "/\\%"
    )


def require_receipt_actor(gateway, view, role, roles):
    production_read.require_browser_session(gateway, view)
    frappe = gateway.frappe
    session = frappe.session
    if (
        role != "CAS" or view.user == LATCH_ACTOR or view.user != session.user
        or view.sid != session.sid or session.data.get("impersonated_by")
        or session.data.get("audit_user") or set(roles) != set(
            frappe.permissions.get_roles(view.user, with_standard=False)
        )
    ):
        gateway.deny()
    return session.user


def _exact_readable(gateway, doctype, name, actor, *, lock=False, write=False):
    frappe = gateway.frappe
    try:
        doc = frappe.get_doc(doctype, name, for_update=True) if lock else frappe.get_doc(doctype, name)
    except frappe.DoesNotExistError:
        gateway.deny()
    if doc.doctype != doctype or doc.name != name:
        gateway.deny()
    for permission in ("read", "write") if write else ("read",):
        if frappe.has_permission(
            doctype, ptype=permission, doc=doc, user=actor, ignore_share_permissions=True
        ) is not True:
            gateway.deny()
    return doc


def settled_receipt(gateway, actor, payment, invoice=None, *, for_attachment=False, search_query=""):
    """Return trusted PE and SI, or None for an authorized text nonmatch."""
    frappe = gateway.frappe
    if (
        actor != frappe.session.user or not _identifier(payment) or not isinstance(search_query, str)
        or ((invoice is not None or for_attachment) and not _identifier(invoice))
    ):
        gateway.deny()
    pe = _exact_readable(gateway, finance.PAYMENT_DOCTYPE, payment, actor,
                         lock=for_attachment, write=for_attachment)
    gateway._linked_fields(finance.PAYMENT_DOCTYPE, PAYMENT_FIELDS)
    modes = finance.ACCEPTED_PAYMENT_MODES
    if gateway.site == sit_payment_slot.SITE:
        if for_attachment and pe.owner != actor:
            gateway.deny()
    else:
        modes += (finance.WIRE_TRANSFER_MODE,)
    amount = _money(pe.paid_amount)
    currency = pe.paid_from_account_currency
    if (
        pe.docstatus != 1 or pe.payment_type != "Receive" or pe.party_type != "Customer"
        or pe.mode_of_payment not in modes or not pe.posting_date
        or not _identifier(pe.party) or not _identifier(pe.company)
        or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
        or pe.paid_to_account_currency != currency
        or amount is None or amount <= 0 or _money(pe.received_amount) != amount
        or _money(pe.unallocated_amount) != 0 or _money(pe.difference_amount) != 0
        or frappe.db.get_value("Currency", currency, "enabled") != 1
    ):
        gateway.deny()
    try:
        rows = visit_settlement._children(
            gateway, pe, "references", finance.PAYMENT_REFERENCE_DOCTYPE, REFERENCE_FIELDS,
        )
    except finance.FinanceTargetNotEligible:
        gateway.deny()
    if len(rows) != 1:
        gateway.deny()
    ref, = rows
    if (
        ref.reference_doctype != finance.INVOICE_DOCTYPE or not _identifier(ref.reference_name)
        or (invoice is not None and ref.reference_name != invoice)
        or _money(ref.allocated_amount) != amount or _money(ref.outstanding_amount) != 0
    ):
        gateway.deny()
    si = _exact_readable(gateway, finance.INVOICE_DOCTYPE, ref.reference_name, actor, lock=for_attachment)
    fields = INVOICE_FIELDS + (("customer_name",) if search_query else ())
    gateway._linked_fields(finance.INVOICE_DOCTYPE, fields)
    # ERPNext chooses rounded_total unless rounding is disabled. The receipt may
    # be the final payment after earlier partials, so equality is not required.
    payable = _money(si.grand_total if si.disable_rounded_total == 1 else si.rounded_total)
    if (
        si.docstatus != 1 or si.is_return != 0 or si.return_against not in (None, "")
        or si.status != finance.INVOICE_PAID_STATUS or _money(si.outstanding_amount) != 0
        or si.company != pe.company or si.customer != pe.party
        or si.currency != currency or si.party_account_currency != currency
        or si.disable_rounded_total not in (0, 1) or payable is None or amount > payable
    ):
        gateway.deny()
    if search_query:
        query = search_query.casefold()
        if not any(isinstance(value, str) and query in value.casefold()
                   for value in (pe.name, si.name, si.customer, si.customer_name)):
            return None
    _exact_readable(gateway, finance.CUSTOMER_DOCTYPE, pe.party, actor)
    _exact_readable(gateway, finance.COMPANY_DOCTYPE, pe.company, actor)
    try:
        visit_settlement._visit_link(gateway, si, pe.company)
    except finance.FinanceTargetNotEligible:
        gateway.deny()
    return pe, si
