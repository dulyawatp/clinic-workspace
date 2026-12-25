"""Internal and actor-scoped evidence for one ordinary visit payment."""

from decimal import Decimal

from clinic_ui.core import finance_contract as finance, patient_write
from clinic_ui.runtime.cashier_estimate_sources import _exists, _one
from clinic_ui.runtime.cashier_posted_charges import _direct_appointment, _fields_readable, _identifier


INVOICE = finance.INVOICE_DOCTYPE
PAYMENT = finance.PAYMENT_DOCTYPE
REFERENCE = finance.PAYMENT_REFERENCE_DOCTYPE
INVOICE_FIELDS = (
    "company", "patient", "customer", "currency", "party_account_currency", "conversion_rate",
    "debit_to", "update_stock", "is_return", "return_against", "is_pos", "write_off_amount",
    "outstanding_amount", "grand_total", "rounded_total", "status", "advances", "payments",
    "amended_from", "items",
)
PAYMENT_FIELDS = (
    "company", "party", "party_type", "payment_type", "mode_of_payment", "paid_from", "paid_to",
    "paid_from_account_currency", "paid_to_account_currency", "paid_amount", "received_amount",
    "source_exchange_rate", "target_exchange_rate", "difference_amount", "unallocated_amount",
    "posting_date", "reference_no", "reference_date", "references",
)
REFERENCE_FIELDS = ("reference_doctype", "reference_name", "allocated_amount", "outstanding_amount", "total_amount")
UNPAID_STATUSES = ("Submitted", "Unpaid", "Overdue")
MODE_TYPES = {"Cash": "Cash", "Credit Card": "Bank"}


def _money(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _matches(doc, fields):
    return all(getattr(doc, field, None) == value for field, value in fields.items())


def lock_invoice(gateway, name):
    if not _identifier(name):
        raise finance.FinanceTargetNotEligible()
    try:
        doc = gateway.frappe.get_doc(INVOICE, name, for_update=True)
    except gateway.frappe.DoesNotExistError:
        raise finance.FinanceTargetNotEligible() from None
    if not _matches(doc, {"doctype": INVOICE, "name": name}):
        raise finance.FinanceTargetNotEligible()
    return doc


def payment_authority(gateway):
    return (
        gateway.native_finance_payment_install_problem() is None
        and gateway.native_finance_can_write(PAYMENT) is True
        and gateway.native_finance_can_submit(PAYMENT) is True
        and gateway.native_doctype_can_read(PAYMENT) is True
    )


def _readable(gateway, doc, permission="read"):
    frappe = gateway.frappe
    return frappe.has_permission(
        doc.doctype, ptype=permission, doc=doc, user=frappe.session.user,
    ) is True


def _children(gateway, parent, table, doctype, fields):
    meta = gateway.frappe.get_meta(doctype)
    if not _fields_readable(gateway, meta, fields, parenttype=parent.doctype):
        raise finance.FinanceTargetNotEligible()
    rows = getattr(parent, table, None)
    if not isinstance(rows, (list, tuple)) or not rows or any(
        not _matches(row, {"doctype": doctype, "parent": parent.name, "docstatus": 1,
                           "parenttype": parent.doctype, "parentfield": table})
        or not _identifier(getattr(row, "name", None)) for row in rows
    ) or len({row.name for row in rows}) != len(rows):
        raise finance.FinanceTargetNotEligible()
    return rows


def _visit_link(gateway, invoice, company, *, before_payment=False):
    """Verify internal visit links after the caller authorizes the invoice fields."""
    if not _identifier(invoice.patient):
        raise finance.FinanceTargetNotEligible()
    rows = _children(gateway, invoice, "items", finance.INVOICE_ITEM_DOCTYPE,
                     ("reference_dt", "reference_dn"))
    appointment = _direct_appointment(rows)
    if appointment is None:
        raise finance.FinanceTargetNotEligible()
    # Read exact internal links only after native SI/PE authority. Cashiers do
    # not necessarily have clinical document Read; no clinical data is returned.
    db = gateway.frappe.db
    visit = _one(db, "Patient Appointment", appointment,
                 ("patient", "company", "ref_sales_invoice", "docstatus", "invoiced", "paid_amount"),
                 exact=True)
    patient = _one(db, "Patient", invoice.patient, ("customer",), exact=True)
    if (
        not visit or visit["patient"] != invoice.patient or visit["company"] != company
        or visit["docstatus"] != 0 or visit["invoiced"] != 1 or visit["ref_sales_invoice"] != invoice.name
        or (before_payment and _money(visit["paid_amount"]) != 0)
        or not patient or patient["customer"] != invoice.customer
    ):
        raise finance.FinanceTargetNotEligible()
    return appointment


def _visit_identity(gateway, invoice, company, *, before_payment=False):
    if not _readable(gateway, invoice):
        gateway.deny()
    gateway._linked_fields(INVOICE, INVOICE_FIELDS)
    if not _matches(invoice, {
        "docstatus": 1, "company": company, "currency": "THB", "party_account_currency": "THB",
        "update_stock": 0, "is_return": 0, "is_pos": 0,
    }) or (
        invoice.return_against not in (None, "") or invoice.amended_from not in (None, "")
        or _money(invoice.conversion_rate) != 1
        or _money(invoice.write_off_amount) != 0 or invoice.advances != [] or invoice.payments != []
        or not all(_identifier(value) for value in (invoice.patient, invoice.customer, invoice.debit_to))
    ):
        raise finance.FinanceTargetNotEligible()
    appointment = _visit_link(gateway, invoice, company, before_payment=before_payment)
    customer = gateway.frappe.get_doc("Customer", invoice.customer)
    if not _matches(customer, {"doctype": "Customer", "name": invoice.customer}) or not (
        _readable(gateway, customer, "select") or _readable(gateway, customer)
    ):
        gateway.deny()
    customer_facts = _one(gateway.frappe.db, "Customer", invoice.customer, ("disabled", "customer_type"), exact=True)
    if not customer_facts or customer_facts["disabled"] != 0 or customer_facts["customer_type"] != "Individual":
        raise finance.FinanceTargetNotEligible()
    return (appointment, invoice.patient, invoice.customer, invoice.debit_to,
            _money(invoice.grand_total), _money(invoice.rounded_total))


def _has_conflict(db, invoice):
    return (
        _exists(db, INVOICE, {"return_against": invoice})
        or _exists(db, REFERENCE, {
            "reference_doctype": INVOICE, "reference_name": invoice,
        })
        or _exists(db, "Journal Entry Account", {
            "parenttype": "Journal Entry", "parentfield": "accounts",
            "reference_type": INVOICE, "reference_name": invoice,
        })
    )


def _valid_account(db, account, company, kind):
    row = _one(db, "Account", account,
               ("company", "account_currency", "account_type", "is_group", "disabled", "freeze_account"),
               exact=True)
    return row and row.get("freeze_account") in (None, "", "No") and all(row.get(key) == value for key, value in {
        "company": company, "account_currency": "THB", "account_type": kind,
        "is_group": 0, "disabled": 0,
    }.items())


def payment_detail(gateway, invoice, company, payload):
    frappe = gateway.frappe
    native_company = frappe.get_doc("Company", company)
    if not _matches(native_company, {"doctype": "Company", "name": company}) or not _readable(
        gateway, native_company,
    ):
        gateway.deny()
    gateway._linked_fields("Company", ("default_currency",))
    if native_company.default_currency != "THB":
        raise finance.FinanceTargetNotEligible()
    identity = _visit_identity(gateway, invoice, company, before_payment=True)
    grand, rounded = identity[-2:]
    due = rounded or grand
    balance = _money(invoice.outstanding_amount)
    if (
        grand is None or grand <= 0 or due is None or due <= 0 or balance != due
        or balance != _money(payload["amount"])
        or invoice.status not in UNPAID_STATUSES or _has_conflict(frappe.db, invoice.name)
    ):
        raise finance.FinanceTargetNotEligible()
    name = payload["mode_of_payment"]
    if not _valid_account(frappe.db, invoice.debit_to, company, "Receivable"):
        raise finance.FinanceTargetNotEligible()
    mode = None
    if name != finance.WIRE_TRANSFER_MODE:
        mode = gateway._finance_mode_of_payment(name, company)
        account = mode.get("account")
        mappings = frappe.db.get_values("Mode of Payment Account", {
            "parent": name, "parenttype": "Mode of Payment", "parentfield": "accounts", "company": company,
        }, ["default_account"], as_dict=True, cache=False, order_by=None, limit=2)
        if (
            name not in MODE_TYPES or not mappings or len(mappings) != 1
            or mappings[0].get("default_account") != account
            or not _valid_account(frappe.db, account, company, MODE_TYPES[name])
        ):
            raise finance.FinanceTargetNotEligible()
    return {
        "today": gateway.site_today(), "company": company, "currency": "THB", "mode": mode,
        "receivable_account": invoice.debit_to,
        "invoice": {
            "exists": True, "docstatus": invoice.docstatus, "status": invoice.status,
            "customer": invoice.customer, "outstanding_amount": payload["amount"],
            "grand_total": payload["amount"],
        },
    }, identity


def verify_payment(gateway, reference, prepared, identity, actor):
    if not _identifier(reference):
        raise patient_write.WriteUncertain()
    payment = gateway.frappe.get_doc(PAYMENT, reference, for_update=True)
    if not _matches(payment, {
        "doctype": PAYMENT, "name": reference, "docstatus": 1, "owner": actor,
    }) or not _readable(gateway, payment):
        raise patient_write.WriteUncertain()
    text_fields = ("company", "party", "party_type", "payment_type", "mode_of_payment", "paid_from", "paid_to")
    fields = PAYMENT_FIELDS
    if "bank_account" in prepared:
        fields += ("bank_account",)
        text_fields += ("bank_account",)
    gateway._linked_fields(PAYMENT, fields)
    prepared_row, = prepared["references"]
    amount = _money(prepared["paid_amount"])
    if (
        not _matches(payment, {field: prepared[field] for field in text_fields})
        or not _matches(payment, {"paid_from_account_currency": "THB", "paid_to_account_currency": "THB"})
        or (payment.reference_no or "") != (prepared["reference_no"] or "")
        or str(payment.posting_date) != prepared["posting_date"]
        or str(payment.reference_date) != prepared["reference_date"]
        or any(_money(getattr(payment, field, None)) != expected for field, expected in (
            ("paid_amount", amount), ("received_amount", amount), ("source_exchange_rate", 1),
            ("target_exchange_rate", 1), ("difference_amount", 0), ("unallocated_amount", 0),
        ))
    ):
        raise patient_write.WriteUncertain()
    rows = _children(gateway, payment, "references", REFERENCE, REFERENCE_FIELDS)
    if len(rows) != 1 or not _matches(rows[0], {
        "reference_doctype": INVOICE, "reference_name": prepared_row["reference_name"],
    }) or (
        _money(rows[0].allocated_amount) != amount or _money(rows[0].total_amount) != amount
        or _money(rows[0].outstanding_amount) != 0
    ):
        raise patient_write.WriteUncertain()
    after = lock_invoice(gateway, prepared_row["reference_name"])
    if (
        _visit_identity(gateway, after, prepared["company"]) != identity
        or after.status != finance.INVOICE_PAID_STATUS or _money(after.outstanding_amount) != 0
    ):
        raise patient_write.WriteUncertain()
