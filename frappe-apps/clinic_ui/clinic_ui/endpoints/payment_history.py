"""Discover settled patient receipts under the current cashier's native access."""

from datetime import date
from decimal import Decimal
from math import isfinite

from clinic_ui.core import finance_contract as finance
from clinic_ui.endpoints import common, payment_receipt_scope, production_read
from clinic_ui.runtime import sit_payment_slot
from clinic_ui.runtime.frappe_gateway import LinkedFieldAccessError


PAGE_SIZE = 20
CANDIDATE_PAGE_SIZE = 100
MODES = (*finance.ACCEPTED_PAYMENT_MODES, finance.WIRE_TRANSFER_MODE)


def _iso_date(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _authorize(gateway, csrf_token):
    if gateway.site == sit_payment_slot.SITE or not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    selected = production_read.authorize_if_selected(
        gateway, ("CAS",), begun=True, strict_selection=True, include_roles=True,
    )
    if selected is None:
        gateway.deny()
    _, view, role, roles = selected
    return payment_receipt_scope.require_receipt_actor(gateway, view, role, roles)


def _candidate_names(frappe, posting_date):
    filters = {"docstatus": 1, "payment_type": "Receive", "party_type": "Customer"}
    if posting_date:
        filters["posting_date"] = posting_date
    start = 0
    while True:
        names = frappe.get_list(
            finance.PAYMENT_DOCTYPE, filters=filters, pluck="name",
            order_by="posting_date desc, name desc",
            limit_start=start, limit_page_length=CANDIDATE_PAGE_SIZE,
        )
        yield from names
        if len(names) < CANDIDATE_PAGE_SIZE:
            return
        start += CANDIDATE_PAGE_SIZE


def _can_attach(frappe, actor, payment):
    return (
        frappe.has_permission(
            finance.PAYMENT_DOCTYPE, ptype="write", doc=payment, user=actor,
            ignore_share_permissions=True,
        ) is True
        and frappe.has_permission(
            "File", ptype="create", user=actor, ignore_share_permissions=True,
        ) is True
    )


def _search(gateway, actor, query, posting_date, offset):
    frappe = gateway.frappe
    try:
        gateway._linked_fields(finance.PAYMENT_DOCTYPE, (
            "posting_date", "mode_of_payment", "paid_amount", "paid_from_account_currency",
        ))
        gateway._linked_fields(finance.INVOICE_DOCTYPE, ("customer_name", "customer"))
    except LinkedFieldAccessError:
        gateway.deny()

    items = []
    for name in _candidate_names(frappe, posting_date):
        try:
            receipt = payment_receipt_scope.settled_receipt(gateway, actor, name, search_query=query)
        except (frappe.PermissionError, frappe.DoesNotExistError, LinkedFieldAccessError):
            continue
        if receipt is None:
            continue
        payment, invoice = receipt
        day = str(payment.posting_date)
        amount = payment.paid_amount
        if (
            not _iso_date(day) or (posting_date and day != posting_date)
            or payment.mode_of_payment not in MODES
            or isinstance(amount, bool) or not isinstance(amount, (int, float, Decimal))
            or not isfinite(amount) or amount <= 0
            or not isinstance(invoice.customer_name, str)
        ):
            continue
        if offset:
            offset -= 1
            continue
        if len(items) == PAGE_SIZE:
            return {"items": items, "has_more": True}
        items.append({
            "payment": payment.name, "invoice": invoice.name, "posting_date": day,
            "customer": invoice.customer_name, "mode": payment.mode_of_payment,
            "amount": float(amount), "currency": payment.paid_from_account_currency,
            "can_attach": _can_attach(frappe, actor, payment),
        })
    return {"items": items, "has_more": False}


def history(gateway, payload, csrf_token):
    common.begin(gateway)
    try:
        actor = _authorize(gateway, csrf_token)
        if not isinstance(payload, dict) or set(payload) != {"query", "date", "offset"}:
            gateway.deny()
        query, posting_date, offset = payload["query"], payload["date"], payload["offset"]
        if (
            not isinstance(query, str) or not isinstance(posting_date, str)
            or (posting_date and not _iso_date(posting_date))
            or isinstance(offset, bool) or not isinstance(offset, int) or offset < 0
        ):
            gateway.deny()
        return _search(gateway, actor, query, posting_date, offset)
    finally:
        # Frappe can enqueue details even for a candidate omitted from the result.
        gateway.strip_message_channels()
