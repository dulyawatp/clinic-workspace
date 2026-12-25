"""Unwired policy for narrowly reviewed native cashier documents.

The caller must supply trusted server review evidence and all live request
scope at every check. This module does not price, grant accounting accounts,
or install Frappe hooks. Native guards must be wired before activation. The
invoice creation lane assigns its name only after native insert begins, so
this policy's complete material recheck belongs after framework validation and
immediately before persistence; the native create-and-submit adapter must call
that check at that boundary.
"""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, DecimalException, Inexact, InvalidOperation, localcontext


class PostingDenied(PermissionError):
    """The document or active request is outside its reviewed scope."""


_CURRENT = ContextVar("cashier_posting_guard", default=None)
_MISSING = object()
_BYPASS_FLAGS = {
    "ignore_permissions", "ignore_validate", "ignore_mandatory", "ignore_links",
    "ignore_if_duplicate", "ignore_version", "ignore_children", "ignore_on_update",
    "ignore_docstatus", "ignore_user_permissions",
}


@dataclass(frozen=True)
class ReviewedLine:
    item_code: str
    reference_type: str
    reference: str
    qty: object
    rate: object
    amount: object
    income_account: str
    cost_center: str
    stock_uom: str | None = None


@dataclass(frozen=True)
class ReviewedPosting:
    """Trusted evidence for the separate, one-invoice issue operation."""

    appointment: str
    customer: str
    patient: str
    company: str
    currency: str
    grand_total: object
    debit_to: str
    cost_center: str | None
    posting_date: str
    invoice_lines: tuple
    scope: object
    selling_price_list: str


@dataclass(frozen=True)
class PostedInvoice:
    """Fresh trusted readback used only for a separate receive operation."""

    invoice_id: str
    customer: str
    currency: str
    outstanding: object
    company: str
    appointment: str
    paid_from: str
    paid_to: str
    mode_of_payment: str
    base_paid_amount: object
    base_received_amount: object
    grand_total: object
    base_grand_total: object
    debit_to: str
    cost_center: str
    posting_date: str
    receipt_posting_date: str
    invoice_lines: tuple
    scope: object


@dataclass(frozen=True)
class ReviewScope:
    gateway: object
    actor: str
    site: str
    company: str
    request: object
    transaction: object

    def matches(self, gateway, actor, site, company, request, transaction):
        return (
            self.gateway is gateway and self.actor == actor and self.site == site
            and self.company == company and self.request is request
            and self.transaction is transaction
        )


def review_scope(*, gateway, actor, site, company, request, transaction):
    if gateway is None or request is None or transaction is None or not actor or not site or not company:
        raise PostingDenied("incomplete live review scope")
    return ReviewScope(gateway, actor, site, company, request, transaction)


def _value(doc, key, default=_MISSING):
    return doc.get(key, default) if isinstance(doc, dict) else getattr(doc, key, default)


def _canonical_posting_date(value):
    if type(value) is date:
        return value.isoformat()
    if type(value) is not str:
        return None
    try:
        canonical = date.fromisoformat(value).isoformat()
    except ValueError:
        return None
    return canonical if canonical == value else None


def _amount(value):
    if isinstance(value, bool) or value is _MISSING:
        raise PostingDenied("missing monetary evidence")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise PostingDenied("invalid monetary evidence") from None
    if not number.is_finite():
        raise PostingDenied("invalid monetary evidence")
    return number


def _children(doc, field):
    value = _value(doc, field)
    if not isinstance(value, (list, tuple)):
        raise PostingDenied("missing document rows")
    return value


def _header_cost_center(value):
    if value is not None and (not isinstance(value, str) or (value and not value.strip())):
        raise PostingDenied("invalid reviewed cost center")


def _empty_rows(doc, field):
    if _children(doc, field):
        raise PostingDenied("unsupported document rows")


def _check_flags(doc):
    flags = _value(doc, "flags", {})
    for flag in _BYPASS_FLAGS:
        if bool(_value(flags, flag, False)):
            raise PostingDenied("unsafe document bypass flag")


def _request_marker(request):
    return request.get("_clinic_cashier_operation", False) if isinstance(request, dict) else getattr(
        request, "_clinic_cashier_operation", False
    )


def _mark_request_operation(request, operation):
    if isinstance(request, dict):
        request["_clinic_cashier_operation"] = operation
        return
    try:
        setattr(request, "_clinic_cashier_operation", operation)
    except (AttributeError, TypeError):
        raise PostingDenied("request cannot hold cashier operation state") from None


def _line_values(line):
    if not isinstance(line, ReviewedLine):
        raise PostingDenied("invalid reviewed line")
    return (line.item_code, line.reference_type, line.reference,
            line.qty, line.rate, line.amount, line.income_account, line.cost_center)


_CENT = Decimal("0.01")
_MAX_SAFE_QUANTITY = 2**53 - 1
_SERVICE_SOURCES = ("Patient Appointment", "Service Request")
_MIXED_SOURCES = _SERVICE_SOURCES + ("Medication Request",)


def _cent_amount(value):
    number = _mixed_number(value)
    if number <= 0 or number != number.quantize(_CENT):
        raise PostingDenied("mixed invoice money is not exact positive cents")
    return number


def _mixed_number(value):
    if type(value) not in (int, float, Decimal):
        raise PostingDenied("invalid mixed invoice number")
    return _amount(value)


def _exact_text(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def _check_mixed_issue(evidence, lines, stock_uoms):
    """Whole stock units and exact cent products, still without a write."""
    if evidence.currency != "THB":
        raise PostingDenied("mixed invoice currency must be THB")
    if not all(_exact_text(uom) for uom in stock_uoms):
        raise PostingDenied("mixed invoice requires an exact stock unit per line")
    if not _exact_text(evidence.debit_to):
        raise PostingDenied("invalid mixed invoice account")
    try:
        with localcontext() as context:
            context.traps[Inexact] = True
            total = Decimal(0)
            for item, kind, ref, qty, rate, amount, account, center in lines:
                if not all(_exact_text(value) for value in (item, ref, account, center)):
                    raise PostingDenied("invalid mixed invoice reference or account")
                quantity = _mixed_number(qty)
                if not 0 < quantity <= _MAX_SAFE_QUANTITY:
                    raise PostingDenied("unsafe mixed invoice quantity")
                if kind == "Medication Request" and quantity != quantity.to_integral_value():
                    raise PostingDenied("mixed invoice medication quantity is not whole")
                if kind == "Patient Appointment" and quantity != 1:
                    raise PostingDenied("mixed invoice consultation quantity is not one")
                line_amount = _cent_amount(amount)
                if _cent_amount(rate) * quantity != line_amount:
                    raise PostingDenied("mixed invoice line amount is not its exact product")
                total += line_amount
            if total != _cent_amount(evidence.grand_total):
                raise PostingDenied("mixed invoice total is not the exact line sum")
    except DecimalException:
        raise PostingDenied("inexact mixed invoice arithmetic") from None


def _check_mixed_header(doc, total):
    if type(_value(doc, "update_stock")) is not int:
        raise PostingDenied("mixed invoice stock flag must be integer zero")
    if _value(doc, "price_list_currency") != "THB" or any(
        _mixed_number(_value(doc, key)) != 1 for key in ("conversion_rate", "plc_conversion_rate")
    ):
        raise PostingDenied("mixed invoice conversion must be one")
    for key in ("total", "net_total", "base_total", "base_net_total", "grand_total", "base_grand_total"):
        if _mixed_number(_value(doc, key)) != total:
            raise PostingDenied("mixed invoice native totals differ from review")
    for key in ("rounded_total", "base_rounded_total"):
        value = _value(doc, key, None)
        if value and _mixed_number(value) != total:
            raise PostingDenied("mixed invoice rounding is unsupported")
    if any(_value(doc, key, None) for key in (
        "redeem_loyalty_points", "base_discount_amount", "base_write_off_amount",
        "total_taxes_and_charges", "base_total_taxes_and_charges",
        "rounding_adjustment", "base_rounding_adjustment",
    )):
        raise PostingDenied("mixed invoice adjustments are unsupported")


def _check_mixed_row(row, expected_line, stock_uom):
    if _value(row, "uom") != stock_uom or _value(row, "stock_uom") != stock_uom:
        raise PostingDenied("mixed invoice row stock unit differs from review")
    if _mixed_number(_value(row, "stock_qty")) != _mixed_number(expected_line[3]):
        raise PostingDenied("mixed invoice row stock quantity differs from review")
    for index, keys in (
        (4, ("price_list_rate", "net_rate", "base_net_rate")),
        (5, ("net_amount", "base_net_amount")),
    ):
        if any(_mixed_number(_value(row, key)) != _mixed_number(expected_line[index]) for key in keys):
            raise PostingDenied("mixed invoice row accounting differs from review")
    if any(_value(row, key, 0) for key in (
        "is_free_item", "margin_rate_or_amount",
        "mapped_additional_discount_amount", "distributed_discount_amount",
    )):
        raise PostingDenied("mixed invoice free or adjusted rows are unsupported")
    rules = _value(row, "pricing_rules", None)
    if rules and rules not in ("[]", "null", "None"):
        raise PostingDenied("mixed invoice pricing rules are unsupported")


def _invoice_signature(doc, **header_overrides):
    return (
        tuple(
            header_overrides[key] if key in header_overrides else _value(doc, key)
            for key in (
                "doctype", "customer", "company", "currency", "patient",
                "is_return", "return_against", "discount_amount",
                "apply_discount_on", "additional_discount_percentage",
                "update_stock", "is_pos", "outstanding_amount", "grand_total",
                "base_grand_total", "debit_to", "write_off_amount", "conversion_rate",
                "posting_date", "cost_center",
            )
        ),
        tuple(tuple(_value(row, key) for key in (
            "item_code", "reference_dt", "reference_dn", "qty", "rate",
            "amount", "discount_percentage", "discount_amount", "income_account",
            "cost_center", "conversion_factor", "price_list_rate", "base_rate", "base_amount",
        )) for row in _children(doc, "items")),
        tuple(_children(doc, "taxes")),
        tuple(_children(doc, "advances")),
        tuple(_children(doc, "payments")),
    )


def _payment_signature(doc):
    return (
        tuple(_value(doc, key) for key in (
            "doctype", "payment_type", "party_type", "party", "company",
            "paid_from", "paid_to", "paid_amount", "received_amount",
            "paid_from_account_currency", "paid_to_account_currency",
            "mode_of_payment", "source_exchange_rate", "target_exchange_rate",
            "base_paid_amount", "base_received_amount", "write_off_amount",
            "difference_amount", "unallocated_amount", "posting_date",
        )),
        tuple(tuple(_value(row, key) for key in (
            "reference_doctype", "reference_name", "allocated_amount",
        )) for row in _children(doc, "references")),
        tuple(_children(doc, "deductions")),
        tuple(_children(doc, "taxes")),
    )


class PostingContext:
    def __init__(self, *, operation, gateway, actor, site, company, request,
                 transaction, evidence):
        expected_type = ReviewedPosting if operation == "issue" else PostedInvoice
        if (
            operation not in ("issue", "receive")
            or gateway is None or not isinstance(actor, str) or not actor
            or not isinstance(site, str) or not site
            or not isinstance(company, str) or not company
            or request is None or transaction is None
            or not isinstance(evidence, expected_type)
            or evidence.company != company
            or not isinstance(evidence.scope, ReviewScope)
            or not evidence.scope.matches(gateway, actor, site, company, request, transaction)
        ):
            raise PostingDenied("incomplete operation or scope")
        self.operation = operation
        self.gateway, self.actor, self.site = gateway, actor, site
        self.company, self.request, self.transaction = company, request, transaction
        self.evidence = evidence
        self._token = None
        self._active = False
        self._entered = False
        self._doc = None
        self._invoice_doc = None
        self._posted_invoice_signature = None
        self._name = None
        self._signature = None
        if operation == "issue":
            if not evidence.appointment or not evidence.patient or not evidence.customer:
                raise PostingDenied("incomplete invoice review")
            if type(evidence.selling_price_list) is not str or not _exact_text(evidence.selling_price_list):
                raise PostingDenied("invalid reviewed selling price list")
            _header_cost_center(evidence.cost_center)
            if (
                _amount(evidence.grand_total) <= 0 or not evidence.currency
                or not evidence.debit_to or type(evidence.posting_date) is not str
                or _canonical_posting_date(evidence.posting_date) is None
            ):
                raise PostingDenied("incomplete reviewed invoice totals or accounts")
            reviewed = tuple(evidence.invoice_lines)
            self._lines = tuple(_line_values(line) for line in reviewed)
            self._mixed = any(kind == "Medication Request" for _, kind, *_ in self._lines)
            self._sources = _MIXED_SOURCES if self._mixed else _SERVICE_SOURCES
            seen = set()
            for item, kind, ref, qty, rate, amount, account, cost_center in self._lines:
                if (not item or not ref or kind not in self._sources
                        or (self._mixed and not _exact_text(ref))
                        or (kind, ref) in seen or _amount(qty) <= 0
                        or _amount(rate) < 0 or _amount(amount) < 0
                        or not account or not cost_center):
                    raise PostingDenied("invalid or duplicate invoice source")
                if kind == "Patient Appointment" and ref != evidence.appointment:
                    raise PostingDenied("wrong appointment source")
                seen.add((kind, ref))
            if sum(kind == "Patient Appointment" for _, kind, *_ in self._lines) != 1:
                raise PostingDenied("appointment source must be unique")
            if self._mixed:
                self._stock_uoms = tuple(line.stock_uom for line in reviewed)
                _check_mixed_issue(evidence, self._lines, self._stock_uoms)
        else:
            if (
                not evidence.invoice_id or not evidence.customer or not evidence.currency
                or not evidence.appointment or not evidence.paid_from
                or not evidence.paid_to or not evidence.mode_of_payment
                or not evidence.debit_to or not evidence.cost_center
                or not evidence.posting_date
                or not evidence.receipt_posting_date
                or not evidence.scope.matches(gateway, actor, site, company, request, transaction)
                or evidence.paid_from != evidence.debit_to
                or evidence.paid_to == evidence.debit_to
                or _amount(evidence.outstanding) <= 0
                or _amount(evidence.base_paid_amount) <= 0
                or _amount(evidence.base_received_amount) <= 0
            ):
                raise PostingDenied("incomplete posted invoice evidence")

    def __enter__(self):
        if self._entered or _CURRENT.get() is not None or _request_marker(self.request):
            raise PostingDenied("nested or replayed posting context")
        _mark_request_operation(self.request, self.operation)
        self._entered = True
        self._active = True
        self._token = _CURRENT.set(self)
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self._token is None or _CURRENT.get() is not self:
            self._active = False
            raise PostingDenied("posting context mismatch")
        self._active = False
        _CURRENT.reset(self._token)
        self._token = None
        return False

    def _scope(self, *, gateway, actor, site, company, request, transaction):
        if (
            not self._active or _CURRENT.get() is not self
            or gateway is not self.gateway or actor != self.actor or site != self.site
            or company != self.company or request is not self.request
            or transaction is not self.transaction
        ):
            raise PostingDenied("live request scope mismatch")

    def allow_invoice(self, doc, *, gateway, actor, site, company, request, transaction):
        self._scope(gateway=gateway, actor=actor, site=site, company=company,
                    request=request, transaction=transaction)
        if self.operation != "issue" or doc is None:
            raise PostingDenied("not an invoice issue operation")
        first = self._doc is None
        if not first and doc is not self._doc:
            raise PostingDenied("invoice document identity changed")
        _check_flags(doc)
        e = self.evidence
        selling_price_list = _value(doc, "selling_price_list")
        if type(selling_price_list) is not str or selling_price_list != e.selling_price_list:
            raise PostingDenied("invoice selling price list differs from review")
        posting_date = _canonical_posting_date(_value(doc, "posting_date"))
        if posting_date != e.posting_date or any(_value(doc, key) != value for key, value in {
            "doctype": "Sales Invoice", "customer": e.customer, "company": e.company,
            "currency": e.currency, "patient": e.patient,
            "is_return": 0, "return_against": None, "apply_discount_on": "Grand Total",
            "update_stock": 0, "is_pos": 0, "debit_to": e.debit_to,
            "conversion_rate": 1,
            "cost_center": e.cost_center,
        }.items()):
            raise PostingDenied("invoice scope, return, stock or POS mismatch")
        header_discounts = {"discount_amount": 0, "additional_discount_percentage": 0}
        for key in header_discounts:
            value = _value(doc, key)
            if value is not None and (not isinstance(value, (int, float, Decimal)) or _amount(value) != 0):
                raise PostingDenied("invoice discounts unsupported")
        if _value(doc, "docstatus") not in (0, 1):
            raise PostingDenied("invoice lifecycle mismatch")
        if first and _value(doc, "docstatus") != 0:
            raise PostingDenied("invoice must enter through draft lifecycle")
        if _value(doc, "docstatus") < getattr(self, "_invoice_docstatus", 0):
            raise PostingDenied("invoice lifecycle regressed")
        name = _value(doc, "name", None)
        if self._name is not None and name != self._name:
            raise PostingDenied("invoice name changed")
        if _value(doc, "docstatus") == 1 and not name:
            raise PostingDenied("submitted invoice must have its generated name")
        if _amount(e.grand_total) <= 0 or _amount(_value(doc, "grand_total")) != _amount(e.grand_total):
            raise PostingDenied("invoice grand total differs from review")
        if _amount(_value(doc, "base_grand_total")) != _amount(e.grand_total):
            raise PostingDenied("invoice base total is not same-currency reviewed total")
        if self._mixed:
            _check_mixed_header(doc, _amount(e.grand_total))
        _empty_rows(doc, "taxes")
        for field in ("advances", "payments"):
            _empty_rows(doc, field)
        if _amount(_value(doc, "write_off_amount", 0)) != 0:
            raise PostingDenied("invoice writeoff is unsupported")
        rows = _children(doc, "items")
        actual = []
        seen = set()
        for row in rows:
            kind, ref = _value(row, "reference_dt"), _value(row, "reference_dn")
            if (kind not in self._sources or not ref
                    or (self._mixed and not _exact_text(ref)) or (kind, ref) in seen):
                raise PostingDenied("duplicate or unsupported invoice source")
            seen.add((kind, ref))
            if any(_amount(_value(row, field, 0)) != 0 for field in ("discount_percentage", "discount_amount")):
                raise PostingDenied("invoice discounts unsupported")
            actual.append((_value(row, "item_code"), kind, ref,
                           _value(row, "qty"), _value(row, "rate"), _value(row, "amount"),
                           _value(row, "income_account"), _value(row, "cost_center")))
        if len(actual) != len(self._lines):
            raise PostingDenied("invoice lines differ from review")
        number = _mixed_number if self._mixed else _amount
        for index, (actual_line, expected_line) in enumerate(zip(actual, self._lines)):
            if (
                actual_line[:3] != expected_line[:3]
                or actual_line[6:] != expected_line[6:]
                or any(
                    number(a) != number(e)
                    for a, e in zip(actual_line[3:6], expected_line[3:6])
                )
            ):
                raise PostingDenied("invoice line differs from review")
            row = rows[index]
            if (
                number(_value(row, "conversion_factor")) != 1
                or number(_value(row, "base_rate")) != number(expected_line[4])
                or number(_value(row, "base_amount")) != number(expected_line[5])
            ):
                raise PostingDenied("invoice line is not same-currency reviewed amount")
            if self._mixed:
                _check_mixed_row(row, expected_line, self._stock_uoms[index])
        if sum(
            1 for _, kind, ref, *_ in actual
            if kind == "Patient Appointment" and ref == e.appointment
        ) != 1 or any(
            kind == "Patient Appointment" and ref != e.appointment
            for _, kind, ref, *_ in actual
        ):
            raise PostingDenied("invoice appointment source is not exact")
        signature = _invoice_signature(doc, posting_date=posting_date, **header_discounts)
        if self._signature is not None and signature != self._signature:
            raise PostingDenied("invoice changed during native lifecycle")
        self._signature = signature
        if first:
            self._doc = doc
        if self._name is None and name:
            self._name = name
        self._invoice_docstatus = _value(doc, "docstatus")

    def record_invoice(self, doc, name, *, gateway, actor, site, company, request, transaction):
        self._scope(gateway=gateway, actor=actor, site=site, company=company,
                    request=request, transaction=transaction)
        if (
            self.operation != "issue" or doc is not self._doc or not name
            or self._name not in (None, name)
            or _value(doc, "name", None) != name
        ):
            raise PostingDenied("invoice identity mismatch")
        self.allow_invoice(doc, gateway=gateway, actor=actor, site=site,
                           company=company, request=request, transaction=transaction)
        if self._name != name:
            raise PostingDenied("invoice generated name was not bound")

    def allow_payment(self, doc, invoice_doc, *, gateway, actor, site, company,
                      request, transaction):
        self._scope(gateway=gateway, actor=actor, site=site, company=company,
                    request=request, transaction=transaction)
        if self.operation != "receive" or doc is None or invoice_doc is None:
            raise PostingDenied("not a receive operation")
        _check_flags(doc)
        _check_flags(invoice_doc)
        e = self.evidence
        if (
            _value(invoice_doc, "doctype") != "Sales Invoice"
            or _value(invoice_doc, "name") != e.invoice_id
            or _value(invoice_doc, "docstatus") != 1
            or _value(invoice_doc, "customer") != e.customer
            or _value(invoice_doc, "currency") != e.currency
            or _value(invoice_doc, "company") != e.company
            or _value(invoice_doc, "is_return") != 0
            or _value(invoice_doc, "return_against") not in (None, "")
            or _amount(_value(invoice_doc, "outstanding_amount")) != _amount(e.outstanding)
            or _amount(_value(invoice_doc, "grand_total")) != _amount(e.grand_total)
            or _amount(_value(invoice_doc, "base_grand_total")) != _amount(e.base_grand_total)
            or _value(invoice_doc, "debit_to") != e.debit_to
            or _value(invoice_doc, "cost_center") != e.cost_center
            or _value(invoice_doc, "apply_discount_on") != "Grand Total"
            or _amount(_value(invoice_doc, "discount_amount")) != 0
            or _amount(_value(invoice_doc, "additional_discount_percentage")) != 0
            or _amount(_value(invoice_doc, "write_off_amount")) != 0
            or _value(invoice_doc, "posting_date") != e.posting_date
            or _amount(_value(invoice_doc, "conversion_rate")) != 1
            or _value(invoice_doc, "is_pos", 0) not in (0, False, None)
            or _value(invoice_doc, "update_stock", 0) not in (0, False, None)
        ):
            raise PostingDenied("posted invoice evidence mismatch")
        _empty_rows(invoice_doc, "taxes")
        for field in ("advances", "payments"):
            _empty_rows(invoice_doc, field)
        invoice_signature = _invoice_signature(invoice_doc)
        if (
            self._posted_invoice_signature is not None
            and invoice_signature != self._posted_invoice_signature
        ):
            raise PostingDenied("posted invoice changed during payment lifecycle")
        self._posted_invoice_signature = invoice_signature
        appointments = [
            row for row in _children(invoice_doc, "items")
            if _value(row, "reference_dt") == "Patient Appointment"
            and _value(row, "reference_dn") == e.appointment
        ]
        if len(appointments) != 1:
            raise PostingDenied("posted invoice appointment source mismatch")
        if any(
            _value(row, "reference_dt") == "Patient Appointment"
            and _value(row, "reference_dn") != e.appointment
            for row in _children(invoice_doc, "items")
        ):
            raise PostingDenied("posted invoice has another appointment source")
        expected_lines = tuple(_line_values(line) for line in e.invoice_lines)
        actual_lines = []
        for line in _children(invoice_doc, "items"):
            if any(_amount(_value(line, key, 0)) != 0 for key in ("discount_percentage", "discount_amount")):
                raise PostingDenied("posted invoice discount is unsupported")
            actual_lines.append((
                _value(line, "item_code"), _value(line, "reference_dt"),
                _value(line, "reference_dn"), _value(line, "qty"),
                _value(line, "rate"), _value(line, "amount"),
                _value(line, "income_account"), _value(line, "cost_center"),
            ))
            if (
                _amount(_value(line, "conversion_factor")) != 1
                or _amount(_value(line, "base_rate")) != _amount(_value(line, "rate"))
                or _amount(_value(line, "base_amount")) != _amount(_value(line, "amount"))
            ):
                raise PostingDenied("posted invoice line currency mismatch")
        if len(actual_lines) != len(expected_lines) or any(
            actual[:3] != expected[:3] or actual[6:] != expected[6:]
            or any(_amount(a) != _amount(b) for a, b in zip(actual[3:6], expected[3:6]))
            for actual, expected in zip(actual_lines, expected_lines)
        ):
            raise PostingDenied("posted invoice differs from trusted source evidence")
        first = self._doc is None
        if not first and doc is not self._doc:
            raise PostingDenied("payment document identity changed")
        if (
            _value(doc, "doctype") != "Payment Entry"
            or _value(doc, "payment_type") != "Receive"
            or _value(doc, "party_type") != "Customer"
            or _value(doc, "party") != e.customer
            or _value(doc, "company") != e.company
            or _value(doc, "paid_from") != e.paid_from
            or _value(doc, "paid_to") != e.paid_to
            or e.paid_from != e.debit_to
            or e.paid_to == e.debit_to
            or _value(doc, "mode_of_payment") != e.mode_of_payment
            or _value(doc, "paid_from_account_currency") != e.currency
            or _value(doc, "paid_to_account_currency") != e.currency
            or _value(doc, "posting_date") != e.receipt_posting_date
            or _value(doc, "docstatus") not in (0, 1)
            or (first and _value(doc, "docstatus") != 0)
            or _value(doc, "docstatus") < getattr(self, "_payment_docstatus", 0)
        ):
            raise PostingDenied("payment type, account or lifecycle mismatch")
        amount = _amount(e.outstanding)
        if _amount(_value(doc, "paid_amount")) != amount or _amount(_value(doc, "received_amount")) != amount:
            raise PostingDenied("payment must equal posted outstanding")
        if (
            _amount(_value(doc, "source_exchange_rate")) != 1
            or _amount(_value(doc, "target_exchange_rate")) != 1
            or _amount(_value(doc, "base_paid_amount")) != _amount(e.base_paid_amount)
            or _amount(_value(doc, "base_received_amount")) != _amount(e.base_received_amount)
            or _amount(e.base_paid_amount) != amount
            or _amount(e.base_received_amount) != amount
        ):
            raise PostingDenied("payment is not exact same-currency reviewed amount")
        for field in ("write_off_amount", "difference_amount", "unallocated_amount"):
            if _amount(_value(doc, field, 0)) != 0:
                raise PostingDenied("payment writeoff or advance unsupported")
        references = _children(doc, "references")
        if len(references) != 1:
            raise PostingDenied("payment must allocate exactly one invoice")
        ref = references[0]
        if (
            _value(ref, "reference_doctype") != "Sales Invoice"
            or _value(ref, "reference_name") != e.invoice_id
            or _amount(_value(ref, "allocated_amount")) != amount
        ):
            raise PostingDenied("payment allocation mismatch")
        _empty_rows(doc, "taxes")
        _empty_rows(doc, "deductions")
        name = _value(doc, "name", None)
        if self._name is not None and name != self._name:
            raise PostingDenied("payment name changed")
        if _value(doc, "docstatus") == 1 and not name:
            raise PostingDenied("submitted payment must have its generated name")
        signature = _payment_signature(doc)
        if self._signature is not None and signature != self._signature:
            raise PostingDenied("payment changed during native lifecycle")
        self._signature = signature
        if first:
            self._doc = doc
        if self._name is None and name:
            self._name = name
        self._payment_docstatus = _value(doc, "docstatus")


def posting_context(*, operation, gateway, actor, site, company, request,
                    transaction, evidence):
    """Create an issue or receive-only context with mandatory scope evidence."""
    return PostingContext(
        operation=operation, gateway=gateway, actor=actor, site=site,
        company=company, request=request, transaction=transaction, evidence=evidence,
    )


def current_context():
    context = _CURRENT.get()
    if context is None or not context._active:
        raise PostingDenied("no active cashier posting review")
    return context
