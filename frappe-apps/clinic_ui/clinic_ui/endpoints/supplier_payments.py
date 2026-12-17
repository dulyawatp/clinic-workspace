"""Record and recover one native Payment Entry against a supplier invoice."""

from datetime import datetime
from decimal import Decimal

from clinic_ui.endpoints import po_receipts as po
from clinic_ui.endpoints import purchase_receipts as receipts
from clinic_ui.endpoints import supplier_invoices as invoices
from clinic_ui.endpoints.supplier_settlement import load_invoice as _load_invoice
from clinic_ui.runtime import supplier_payments as native

INVOICE_KEY = ("invoice",)
SNAPSHOT = ("modified", "outstanding")
DETAIL = ("method", "account", "amount", "date", "reference")
PAYMENT_FIELDS = (
    "company", "party", "party_type", "payment_type", "mode_of_payment", "paid_from",
    "paid_amount", "received_amount", "posting_date", "reference_date", "reference_no",
    "references", "unallocated_amount",
)
REFERENCE_FIELDS = ("reference_doctype", "reference_name", "allocated_amount")


def _invalid(frappe):
    frappe.throw("This supplier payment is invalid or outside the supported invoice workflow.",
                 frappe.ValidationError)


def _validate(frappe, payload, *, payment=False):
    fields = (*INVOICE_KEY, *SNAPSHOT, *DETAIL) if payment else INVOICE_KEY
    if not isinstance(payload, dict) or set(payload) != set(fields):
        _invalid(frappe)
    for field in fields:
        value = payload[field]
        if field in ("amount", "outstanding"):
            valid = type(value) in (int, float) and 0 < value < float("inf")
        elif field == "date":
            valid = invoices._bill_date(value)
        else:
            valid = receipts._text(value)
        if not valid:
            _invalid(frappe)


def _amount_eq(actual, expected):
    return (isinstance(actual, (int, float, Decimal)) and not isinstance(actual, bool)
            and Decimal(str(actual)) == Decimal(str(expected)))


def _timestamp(value):
    # Native site-local DATETIME values, without guessing a missing time or date.
    if isinstance(value, str) and len(value) >= 19 and value[10] in (" ", "T"):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value if isinstance(value, datetime) and value.tzinfo is None else None


def _creation_visible(frappe):
    permitted_fields = frappe.get_attr("frappe.model.get_permitted_fields")
    return ("creation" in permitted_fields(native.PAYMENT, permission_type="read")
            and "creation" not in receipts._masked_fields(frappe.get_meta(native.PAYMENT)))


def _reference(doc, invoice):
    rows = doc.get("references") or ()
    if len(rows) == 1:
        row, = rows
        if (row.get("reference_doctype") == invoices.INVOICE
                and row.get("reference_name") == invoice["invoice"]):
            return row
    return None


def _party_matches(doc, invoice):
    return (doc.get("payment_type") == "Pay" and doc.get("party_type") == "Supplier"
            and doc.get("company") == invoice["company"] and doc.get("party") == invoice["supplier"])


def _result(invoice, name, payload):
    return {**{key: invoice[key] for key in (*INVOICE_KEY, *SNAPSHOT)},
            "payment": name, **{key: payload[key] for key in DETAIL}}


def _read_payment(gateway, name, invoice, payload, *, lock=False):
    doc = invoices._named(gateway, native.PAYMENT, name, lock=lock)
    invoices._visible(gateway, doc, native.PAYMENT, PAYMENT_FIELDS, native.REFERENCE, REFERENCE_FIELDS)
    row = _reference(doc, invoice)
    if row is not None:
        receipts._require_doc_permission(gateway, native.REFERENCE, row, "read")
    if (po._docstatus(doc, 1) and _party_matches(doc, invoice) and row is not None
            and not doc.get("unallocated_amount")
            and doc.get("mode_of_payment") == payload["method"] and doc.get("paid_from") == payload["account"]
            and doc.get("reference_no") == payload["reference"]
            and str(doc.get("posting_date")) == str(doc.get("reference_date")) == payload["date"]
            and all(_amount_eq(amount, payload["amount"]) for amount in (
                doc.get("paid_amount"), doc.get("received_amount"), row.get("allocated_amount"),
            ))):
        return doc
    return None


def methods(gateway, payload, csrf_token):
    frappe = invoices._authorize(gateway, csrf_token)
    _validate(frappe, payload)
    _, invoice = _load_invoice(gateway, payload["invoice"])
    result = []
    if invoice["can_pay"]:
        for method in dict.fromkeys(native.method_names(frappe)):
            account = native.method_account(frappe, invoice["company"], method)
            if account:
                result.append({"method": method, "account": account})
    gateway.strip_message_channels()
    return result


def pay(gateway, payload, csrf_token):
    frappe = invoices._authorize(gateway, csrf_token)
    _validate(frappe, payload, payment=True)
    _, invoice = _load_invoice(gateway, payload["invoice"], lock=True)
    if invoice["docstatus"] != 1 or any(invoice[key] != payload[key] for key in SNAPSHOT):
        return po._stale(gateway)
    if not invoice["can_pay"]:
        gateway.deny()
    amount = payload["amount"]
    if amount > invoice["outstanding"]:
        _invalid(frappe)
    if next(native.reference_matches(frappe, invoice, payload["reference"], lock=True), None):
        return po._conflict(gateway)

    method = payload["method"]
    if not next(native.method_names(frappe, method), None):
        _invalid(frappe)
    account = native.method_account(frappe, invoice["company"], method)
    if account != payload["account"]:
        _invalid(frappe)
    doc = native.map_payment(frappe, invoice["invoice"], account, payload["date"])
    row = _reference(doc, invoice)
    if (not _party_matches(doc, invoice) or doc.get("paid_from") != account
            or any(doc.get(field) != invoice["currency"] for field in (
                "paid_from_account_currency", "paid_to_account_currency",
            ))
            or row is None or row.get("payment_term") or doc.get("deductions")
            or not all(_amount_eq(doc.get(field), invoice["outstanding"])
                       for field in ("paid_amount", "received_amount"))):
        _invalid(frappe)

    for field, value in {
        "paid_amount": amount, "received_amount": amount, "posting_date": payload["date"],
        "mode_of_payment": method, "reference_no": payload["reference"], "reference_date": payload["date"],
    }.items():
        doc.set(field, value)
    row.set("allocated_amount", amount)
    gateway.post_supplier_payment(doc)

    # Any failure after native dispatch escapes, leaving rollback to the request.
    name = doc.get("name")
    if not name or not _read_payment(gateway, name, invoice, payload, lock=True):
        _invalid(frappe)
    _, fresh = _load_invoice(gateway, payload["invoice"], lock=True)
    if fresh["docstatus"] != 1 or not 0 <= fresh["outstanding"] < invoice["outstanding"]:
        _invalid(frappe)
    gateway.strip_message_channels()
    return _result(fresh, name, payload)


def payment_status(gateway, payload, csrf_token):
    frappe = invoices._authorize(gateway, csrf_token)
    _validate(frappe, payload, payment=True)
    _, invoice = _load_invoice(gateway, payload["invoice"])
    matches = []
    reviewed = _timestamp(payload["modified"])
    if invoice["docstatus"] == 1 and reviewed is not None and _creation_visible(frappe):
        for name in native.reference_matches(frappe, invoice, payload["reference"]):
            try:
                doc = _read_payment(gateway, name, invoice, payload)
            except frappe.PermissionError:
                continue
            if doc is not None:
                created = _timestamp(doc.get("creation"))
                if created is not None and created > reviewed:
                    matches.append(name)
    gateway.strip_message_channels()
    return _result(invoice, matches[0], payload) if len(matches) == 1 else None
