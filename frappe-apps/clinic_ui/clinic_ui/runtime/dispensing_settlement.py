"""Internal paid-visit evidence for already-authorized Pharmacy handover."""

from clinic_ui.core import finance_contract as finance
from clinic_ui.runtime.cashier_estimate_sources import _exists
from clinic_ui.runtime.cashier_posted_charges import _identifier, _submitted
from clinic_ui.runtime.visit_settlement import (
    INVOICE, PAYMENT, REFERENCE, REFERENCE_FIELDS, _children, _matches, _money, _visit_identity,
)


_INVOICE_EXTRA_FIELDS = (
    "is_opening", "is_internal_customer", "inter_company_invoice_reference",
    "total_advance", "base_write_off_amount", "base_grand_total", "base_rounded_total",
)
_PAYMENT_FULL_AMOUNTS = (
    "paid_amount", "received_amount", "base_paid_amount", "base_received_amount",
    "total_allocated_amount", "base_total_allocated_amount",
)
_PAYMENT_EMPTY_TABLES = ("deductions", "taxes", "tax_withholding_entries")
_PAYMENT_FIELDS = (
    "company", "party", "party_type", "payment_type", "status", "is_opening", "amended_from",
    "paid_from", "paid_to", "paid_from_account_currency", "paid_to_account_currency",
    "source_exchange_rate", "target_exchange_rate", "difference_amount", "unallocated_amount",
    "book_advance_payments_in_separate_party_account", "references",
    *_PAYMENT_FULL_AMOUNTS, *_PAYMENT_EMPTY_TABLES,
)
_REFERENCE_FIELDS = (
    *REFERENCE_FIELDS, "exchange_rate", "exchange_gain_loss", "advance_voucher_type", "advance_voucher_no",
)


def _check_read(frappe, doc):
    if frappe.permissions.has_permission(
        doc.doctype, ptype="read", doc=doc, user=frappe.session.user, print_logs=False,
    ) is not True:
        raise ValueError()


def _exact_doc(frappe, doctype, name, *, for_update=False):
    if not _identifier(name):
        raise ValueError()
    doc = frappe.get_doc(doctype, name, for_update=for_update)
    if not _matches(doc, {"doctype": doctype, "name": name}):
        raise ValueError()
    _check_read(frappe, doc)
    return doc


def _invoice_due(gateway, invoice):
    frappe = gateway.frappe
    gateway._linked_fields(INVOICE, ("company", *_INVOICE_EXTRA_FIELDS))
    company = _exact_doc(frappe, "Company", invoice.company)
    gateway._linked_fields("Company", ("default_currency",))
    if company.default_currency != "THB" or not _submitted(invoice):
        raise ValueError()

    *_, grand, rounded = _visit_identity(gateway, invoice, company.name)
    due = rounded or grand
    if (
        grand is None or grand <= 0 or rounded is None or rounded < 0
        or invoice.status != finance.INVOICE_PAID_STATUS or _money(invoice.outstanding_amount) != 0
        or invoice.is_opening != "No" or _money(invoice.is_internal_customer) != 0
        or invoice.inter_company_invoice_reference not in (None, "")
        or _money(invoice.total_advance) != 0 or _money(invoice.base_write_off_amount) != 0
        or _money(invoice.base_grand_total) != grand or _money(invoice.base_rounded_total) != rounded
    ):
        raise ValueError()
    for item in invoice.items:
        _check_read(frappe, item)
    return due


def _payment_for_invoice(gateway, invoice, due, *, for_update):
    frappe = gateway.frappe
    # Internal discovery only. Include hidden and non-submitted rows so neither
    # document permissions nor cancellation can hide a competing reference.
    matches = frappe.db.get_values(
        REFERENCE, {"reference_doctype": INVOICE, "reference_name": invoice.name},
        ["name", "parent"], as_dict=True, cache=False, order_by=None, limit=2,
    )
    if not matches or len(matches) != 1:
        raise ValueError()
    hit, = matches
    payment = _exact_doc(frappe, PAYMENT, hit["parent"], for_update=for_update)
    if not _submitted(payment):
        raise ValueError()
    gateway._linked_fields(PAYMENT, _PAYMENT_FIELDS)
    if (
        not _matches(payment, {
            "company": invoice.company, "party": invoice.customer, "party_type": "Customer",
            "payment_type": "Receive", "status": "Submitted", "is_opening": "No",
            "paid_from": invoice.debit_to, "paid_from_account_currency": "THB",
            "paid_to_account_currency": "THB",
        })
        or not _identifier(payment.paid_to) or payment.paid_to == payment.paid_from
        or payment.amended_from not in (None, "")
        or any(getattr(payment, field) != [] for field in _PAYMENT_EMPTY_TABLES)
        or any(_money(getattr(payment, field)) != due for field in _PAYMENT_FULL_AMOUNTS)
        or any(_money(getattr(payment, field)) != 0 for field in (
            "difference_amount", "unallocated_amount", "book_advance_payments_in_separate_party_account",
        ))
        or _money(payment.source_exchange_rate) != 1 or _money(payment.target_exchange_rate) != 1
    ):
        raise ValueError()

    row, = _children(gateway, payment, "references", REFERENCE, _REFERENCE_FIELDS)
    _check_read(frappe, row)
    if (
        not _matches(row, {"name": hit["name"], "reference_doctype": INVOICE, "reference_name": invoice.name})
        or _money(row.allocated_amount) != due or _money(row.total_amount) != due
        or _money(row.outstanding_amount) != 0 or _money(row.exchange_gain_loss) != 0
        or _money(row.exchange_rate) != 1
        or row.advance_voucher_type not in (None, "") or row.advance_voucher_no not in (None, "")
    ):
        raise ValueError()
    return payment


def _has_conflict(db, invoice, payment):
    advance = {"advance_voucher_type": PAYMENT, "advance_voucher_no": payment}
    if (
        _exists(db, INVOICE, {"return_against": invoice})
        or _exists(db, INVOICE, {"amended_from": invoice})
        or _exists(db, PAYMENT, {"amended_from": payment})
        or _exists(db, REFERENCE, {"reference_doctype": PAYMENT, "reference_name": payment})
        or _exists(db, REFERENCE, advance)
        or _exists(db, "Journal Entry Account", {
            "parenttype": "Journal Entry", "parentfield": "accounts", **advance,
        })
        or _exists(db, "Sales Invoice Advance", {
            "parenttype": INVOICE, "parentfield": "advances",
            "reference_type": PAYMENT, "reference_name": payment,
        })
    ):
        return True
    return any(
        _exists(db, "Journal Entry Account", {
            "parenttype": "Journal Entry", "parentfield": "accounts",
            "reference_type": doctype, "reference_name": name,
        })
        or _exists(db, "Unreconcile Payment", {"voucher_type": doctype, "voucher_no": name})
        or _exists(db, "Unreconcile Payment Entries", {
            "parenttype": "Unreconcile Payment", "parentfield": "allocations",
            "reference_doctype": doctype, "reference_name": name,
        })
        for doctype, name in ((INVOICE, invoice), (PAYMENT, payment))
    )


def paid_visit(gateway, invoice_name, *, for_update=False):
    """Return exact native documents for internal use, never for serialization.

    Caller must already authorize the Pharmacy actor and establish a fresh
    transaction. Exact document locks do not establish cross-Desk race safety.
    """
    frappe = gateway.frappe
    try:
        invoice = _exact_doc(frappe, INVOICE, invoice_name, for_update=for_update)
        due = _invoice_due(gateway, invoice)
        payment = _payment_for_invoice(gateway, invoice, due, for_update=for_update)
        if _has_conflict(frappe.db, invoice.name, payment.name):
            raise ValueError()
        return invoice, payment
    except Exception:
        gateway.suppress_traceback()
        raise ValueError("Paid visit unavailable") from None
