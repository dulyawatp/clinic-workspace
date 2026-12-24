"""Collect one complete THB sales cohort as the current native publisher."""

from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal, DecimalException, localcontext

from clinic_ui.runtime.finance_publication import SUMMARY, TRANSFER_MODE, identifier, transfer_label


_SI = "Sales Invoice"
_PE = "Payment Entry"
_ITEM = "Sales Invoice Item"
_REF = "Payment Entry Reference"
_MARLEY_SI_EXTENSION = "healthcare.healthcare.custom_doctype.sales_invoice.SalesInvoiceMixin"
_PAGE_SIZE = 200
_ZERO = Decimal(0)
_INVOICE_FLAGS = ("is_pos", "is_created_using_pos", "is_consolidated", "is_return", "is_debit_note")
_INVOICE_OTHER_AMOUNTS = ("paid_amount", "total_advance", "write_off_amount", "loyalty_amount")
_INVOICE_OTHER_TABLES = ("payments", "advances", "tax_withholding_entries")
_INVOICE_FIELDS = (
    "company", "posting_date", "currency", "party_account_currency", "conversion_rate",
    "grand_total", "rounded_total", "outstanding_amount", "is_opening", "return_against",
    *_INVOICE_FLAGS, *_INVOICE_OTHER_AMOUNTS, *_INVOICE_OTHER_TABLES,
)
_PAYMENT_OTHER_AMOUNTS = ("unallocated_amount", "difference_amount", "total_taxes_and_charges")
_PAYMENT_OTHER_TABLES = ("deductions", "taxes", "tax_withholding_entries")
_PAYMENT_FIELDS = (
    "company", "posting_date", "party_type", "payment_type", "mode_of_payment", "is_opening",
    "paid_from_account_currency", "paid_to_account_currency", "source_exchange_rate", "target_exchange_rate",
    "paid_amount", "received_amount", "references", "book_advance_payments_in_separate_party_account",
    *_PAYMENT_OTHER_AMOUNTS, *_PAYMENT_OTHER_TABLES,
)
_REFERENCE_FIELDS = (
    "reference_doctype", "reference_name", "allocated_amount", "exchange_gain_loss",
    "advance_voucher_type", "advance_voucher_no",
)
_CATEGORY_INVOICE_AMOUNTS = ("total_taxes_and_charges", "discount_amount", "additional_discount_percentage")
_CATEGORY_LINE_AMOUNTS = (
    "discount_amount", "discount_percentage", "distributed_discount_amount", "mapped_additional_discount_amount",
)
_CATEGORY_INVOICE_FIELDS = ("items", "taxes", *_CATEGORY_INVOICE_AMOUNTS)
_CATEGORY_LINE_FIELDS = ("reference_dt", "reference_dn", "amount", *_CATEGORY_LINE_AMOUNTS)
_CATEGORY = {
    "Patient Appointment": "consultation",
    "Service Request": "service",
    "Medication Request": "medication",
}


class FinanceSummaryUnavailable(ValueError):
    """Source authority, completeness, or financial evidence was not established."""


def _require(condition):
    if not condition:
        raise FinanceSummaryUnavailable("Financial summary unavailable")


def _day(value):
    if type(value) is date:
        return value
    _require(isinstance(value, str))
    parsed = date.fromisoformat(value)
    _require(parsed.isoformat() == value)
    return parsed


def _identifier(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _amount(value, *, optional=False):
    if optional and value is None:
        return _ZERO
    _require(isinstance(value, (str, int, float, Decimal)) and not isinstance(value, bool))
    amount = Decimal(str(value))
    # Bound native currency precision and magnitude before adding. No rounding.
    _require(amount.is_finite() and amount.adjusted() < 21 and amount.as_tuple().exponent >= -9)
    return amount


def _zero_effects(doc, fields):
    return all(_amount(doc.get(field), optional=True) == 0 for field in fields)


def _fields(gateway, meta, fields, parent=None):
    # Even when a higher permlevel is readable for some documents, this collector
    # only accepts ordinary level-zero access across the entire cohort.
    return all(
        (definition := meta.get_field(field)) and definition.permlevel == 0
        and not definition.is_virtual
        for field in fields
    ) and gateway._fields_readable(meta, fields, parenttype=parent)


def _readable_table(meta, field, child):
    definition = meta.get_field(field)
    return definition and definition.fieldtype == "Table" and definition.options == child


def _prove_hooks(frappe, doctypes):
    for key in ("permission_query_conditions", "has_permission", "override_doctype_class"):
        hooks = frappe.get_hooks(key, default={})
        _require(isinstance(hooks, Mapping) and not any(hooks.get(target) for target in (*doctypes, "*")))
    extensions = frappe.get_hooks("extend_doctype_class", default={})
    _require(isinstance(extensions, Mapping))
    for target in (*doctypes, "*"):
        methods = extensions.get(target, [])
        # Pinned Marley 16.6.1 mixin only adds sales/insurance validation.
        _require(not methods or (target == _SI and methods == [_MARLEY_SI_EXTENSION]))
    # Core save/submit/delete events don't run on native list/doc reads.
    hooks = frappe.get_doc_hooks()
    _require(isinstance(hooks, Mapping))
    for target in (*doctypes, "*"):
        events = hooks.get(target, {})
        _require(isinstance(events, Mapping) and not any(
            events.get(event) for event in ("onload", "has_permission", "__setup__", "load_from_db")
        ))
    cached = frappe.client_cache.get_value("server_script_map")
    _require(cached is None or isinstance(cached, Mapping))
    queries = {} if cached is None else cached.get("permission_query", {})
    _require(isinstance(queries, Mapping))
    for target in (*doctypes, "*"):
        _require(not queries.get(target) and not frappe.db.exists("Server Script", {
            "script_type": "Permission Query", "reference_doctype": target, "disabled": 0,
        }))


def _prove_company_filter(frappe, meta, rules, company):
    # Frappe checks User Permission links in both parent and child docs. A
    # Company-only rule is neutral only when every effective source link is the
    # exact parent company already fixed by our query (or the rule doesn't apply).
    allowed = frappe.permissions.get_allowed_docs_for_doctype(rules, meta.name)
    if not allowed:
        return
    _require(company in allowed)
    for definition in meta.get_link_fields():
        if definition.options == "Company" and not definition.ignore_user_permissions:
            _require(definition.fieldname == "company")
    for table in meta.get_table_fields(include_computed=True):
        child = frappe.get_meta(table.options)
        _require(child.istable and not child.is_virtual)
        _require(not any(
            definition.options == "Company" and not definition.ignore_user_permissions
            for definition in child.get_link_fields()
        ))


def _prove_scope(gateway, actor, company):
    frappe = gateway.frappe
    _require(_identifier(actor) and actor not in ("Guest", "Administrator"))
    _prove_hooks(frappe, ("Company", _SI, _PE, _REF, _ITEM))
    rules = frappe.permissions.get_user_permissions(actor)
    _require(isinstance(rules, Mapping) and not (set(rules) - {"Company", "Bank Account"}))
    company_rules = rules.get("Company", [])
    _require(isinstance(company_rules, list) and all(
        isinstance(rule, Mapping) and identifier(rule.get("doc"))
        and ((target := rule.get("applicable_for")) in (None, "") or identifier(target))
        for rule in company_rules
    ))
    if "Bank Account" in rules:
        bank_rules = rules["Bank Account"]
        _require(isinstance(bank_rules, list) and bank_rules and all(
            isinstance(rule, Mapping) and identifier(rule.get("doc"))
            and rule.get("applicable_for") == "Bank Account"
            for rule in bank_rules
        ))
        # Native checks parent and child link fields. A Bank Account selection
        # must not restrict any source or hide the latest publication.
        _require(not any(
            frappe.permissions.get_allowed_docs_for_doctype(bank_rules, doctype)
            for doctype in ("Company", _SI, _PE, _REF, _ITEM, SUMMARY)
        ))
    metas = {}
    for doctype, fields in (("Company", ("is_group", "default_currency")), (_SI, _INVOICE_FIELDS), (_PE, _PAYMENT_FIELDS)):
        meta = frappe.get_meta(doctype)
        _require(not (meta.istable or meta.issingle or meta.is_virtual))
        role = frappe.permissions.get_role_permissions(meta, user=actor, is_owner=False)
        _require(role.get("read") and "read" not in role["if_owner"])
        _require(frappe.has_permission(doctype, ptype="read", user=actor, ignore_share_permissions=True))
        _require(_fields(gateway, meta, fields))
        if doctype in (_SI, _PE):
            link = meta.get_field("company")
            _require(link.fieldtype == "Link" and link.options == "Company")
            _prove_company_filter(frappe, meta, company_rules, company)
        if doctype == _PE:
            mode = meta.get_field("mode_of_payment")
            _require(mode.fieldtype == "Link" and mode.options == "Mode of Payment")
        metas[doctype] = meta
    ref = frappe.get_meta(_REF)
    _require(ref.istable and not ref.is_virtual and _readable_table(metas[_PE], "references", _REF)
             and _fields(gateway, ref, _REFERENCE_FIELDS, _PE))
    doc = _read_doc(frappe, actor, "Company", company)
    _require(doc.get("is_group") == 0 and doc.get("default_currency") == "THB")
    return metas[_SI]


def _read_doc(frappe, actor, doctype, name):
    _require(frappe.session.user == actor and _identifier(name))
    doc = frappe.get_doc(doctype, name)
    _require(doc.get("doctype") == doctype and doc.get("name") == name
             and frappe.has_permission(doctype, ptype="read", doc=doc, user=actor, ignore_share_permissions=True))
    return doc


def _finance_doc(doc, company):
    _require(doc.get("company") == company and doc.get("docstatus") == 1)
    return _day(doc.get("posting_date"))


def _listed_docs(frappe, actor, doctype, company, start, end):
    filters = {"company": company, "docstatus": 1, "posting_date": ["between", [start.isoformat(), end.isoformat()]]}
    if doctype == _PE:
        filters["party_type"] = "Customer"
    seen = set()
    while True:
        _require(frappe.session.user == actor)
        names = frappe.get_list(
            doctype, filters=filters.copy(), pluck="name", order_by="name asc", limit_page_length=_PAGE_SIZE,
        )
        _require(isinstance(names, list) and len(names) <= _PAGE_SIZE)
        for name in names:
            _require(_identifier(name) and name not in seen)
            seen.add(name)
            doc = _read_doc(frappe, actor, doctype, name)
            day = _finance_doc(doc, company)
            _require(start <= day <= end)
            yield day, doc
        if len(names) < _PAGE_SIZE:
            break
        filters["name"] = [">", names[-1]]


def _invoice_amounts(doc):
    _require(doc.get("is_opening") == "No" and doc.get("currency") == doc.get("party_account_currency") == "THB"
             and _amount(doc.get("conversion_rate")) == 1 and not doc.get("return_against")
             and not any(doc.get(field) for field in (*_INVOICE_FLAGS, *_INVOICE_OTHER_TABLES))
             and _zero_effects(doc, _INVOICE_OTHER_AMOUNTS))
    grand = _amount(doc.get("grand_total"))
    rounded = _amount(doc.get("rounded_total"), optional=True)
    posted = rounded or grand
    outstanding = _amount(doc.get("outstanding_amount"))
    _require(grand >= 0 and rounded >= 0 and 0 <= outstanding <= posted)
    return posted, outstanding


def _child_docs(doc, field, doctype):
    rows = doc.get(field)
    _require(isinstance(rows, (list, tuple)) and rows)
    for row in rows:
        _require(row.get("doctype") == doctype and row.get("parent") == doc.get("name")
                 and row.get("parenttype") == doc.get("doctype") and row.get("parentfield") == field
                 and row.get("docstatus") == 1)
        yield row


def _receipt(doc, resolve_invoice):
    _require(doc.get("party_type") == "Customer" and doc.get("payment_type") == "Receive"
             and doc.get("is_opening") == "No"
             and doc.get("paid_from_account_currency") == doc.get("paid_to_account_currency") == "THB"
             and _amount(doc.get("source_exchange_rate")) == _amount(doc.get("target_exchange_rate")) == 1
             and not doc.get("book_advance_payments_in_separate_party_account")
             and _zero_effects(doc, _PAYMENT_OTHER_AMOUNTS)
             and not any(doc.get(field) for field in _PAYMENT_OTHER_TABLES))
    mode = doc.get("mode_of_payment")
    received = _amount(doc.get("received_amount"))
    _require(_identifier(mode) and received > 0 and received == _amount(doc.get("paid_amount")))
    allocated = _ZERO
    for row in _child_docs(doc, "references", _REF):
        amount = _amount(row.get("allocated_amount"))
        _require(row.get("reference_doctype") == _SI and amount > 0
                 and not row.get("advance_voucher_type") and not row.get("advance_voucher_no")
                 and _zero_effects(row, ("exchange_gain_loss",)))
        resolve_invoice(row.get("reference_name"), amount)
        allocated += amount
    _require(allocated == received)
    return mode, received


def _category_fields(gateway, meta):
    frappe = gateway.frappe
    try:
        item = frappe.get_meta(_ITEM)
        return (item.istable and not item.is_virtual and _readable_table(meta, "items", _ITEM)
                and _fields(gateway, meta, _CATEGORY_INVOICE_FIELDS)
                and _fields(gateway, item, _CATEGORY_LINE_FIELDS, _SI))
    except (frappe.DoesNotExistError, frappe.PermissionError, AttributeError):
        return False


def _transfer_fields(gateway):
    frappe = gateway.frappe
    try:
        meta = frappe.get_meta(_PE)
        fields = {"paid_to": "Account", "bank_account": "Bank Account"}
        return _fields(gateway, meta, fields) and all(
            (definition := meta.get_field(field)).fieldtype == "Link" and definition.options == target
            for field, target in fields.items()
        )
    except (frappe.DoesNotExistError, frappe.PermissionError, AttributeError):
        return False


def _categories(doc, posted):
    try:
        _require(not doc.get("taxes") and _zero_effects(doc, _CATEGORY_INVOICE_AMOUNTS))
        lines = []
        for row in _child_docs(doc, "items", _ITEM):
            category = _CATEGORY.get(row.get("reference_dt"))
            amount = _amount(row.get("amount"))
            _require(category and _identifier(row.get("reference_dn")) and amount >= 0
                     and _zero_effects(row, _CATEGORY_LINE_AMOUNTS))
            lines.append((category, amount))
        _require(sum((amount for _, amount in lines), _ZERO) == posted)
        return lines
    except (ValueError, DecimalException, AttributeError, TypeError):
        return None


def _bucket(day, category_fields):
    return {
        "date": day.isoformat(), "invoiced": _ZERO, "invoiced_count": 0, "received": _ZERO, "received_count": 0,
        "outstanding": _ZERO, "outstanding_count": 0, "channels": {}, "categories": {} if category_fields else None,
        "transfer_accounts": {},
    }


def _increment(bucket, key, amount):
    total, count = bucket.get(key, (_ZERO, 0))
    bucket[key] = (total + amount, count + 1)


def _serialize(bucket):
    for metric in ("invoiced", "received", "outstanding"):
        bucket[metric] = format(bucket[metric], "f")
    for field, label in (("channels", "mode"), ("categories", "category"), ("transfer_accounts", "label")):
        if bucket[field] is not None:
            bucket[field] = [{label: key, "amount": format(amount, "f"), "count": count}
                             for key, (amount, count) in sorted(bucket[field].items())]
    return bucket


def _collect(gateway, company, start, end, label_secret):
    _require(_identifier(company))
    start, end = _day(start), _day(end)
    _require(start <= end)
    frappe = gateway.frappe
    actor = frappe.session.user
    invoice_meta = _prove_scope(gateway, actor, company)
    category_fields = _category_fields(gateway, invoice_meta)
    dates = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    days = {day: _bucket(day, category_fields) for day in dates}
    known_invoices = {}
    transfer_fields = None
    ledger_by_label = {}

    def resolve_invoice(name, amount, receipt_day):
        _require(_identifier(name))
        if name not in known_invoices:
            _require(frappe.session.user == actor)
            matches = frappe.get_list(
                _SI, filters={"company": company, "docstatus": 1, "name": name},
                pluck="name", order_by="name asc", limit_page_length=2,
            )
            _require(matches == [name])
            doc = _read_doc(frappe, actor, _SI, name)
            # A reference may be historical, never a second invoice in our total.
            day = _finance_doc(doc, company)
            _require(day < start)
            posted, _ = _invoice_amounts(doc)
            known_invoices[name] = (day, posted)
        day, remaining = known_invoices[name]
        _require(day <= receipt_day and amount <= remaining)
        known_invoices[name] = (day, remaining - amount)

    for day, doc in _listed_docs(frappe, actor, _SI, company, start, end):
        posted, outstanding = _invoice_amounts(doc)
        known_invoices[doc.get("name")] = (day, posted)
        bucket = days[day]
        bucket["invoiced"] += posted
        bucket["invoiced_count"] += 1
        if outstanding:
            bucket["outstanding"] += outstanding
            bucket["outstanding_count"] += 1
        if bucket["categories"] is not None:
            lines = _categories(doc, posted)
            if lines is None:
                bucket["categories"] = None
            else:
                for category, amount in lines:
                    _increment(bucket["categories"], category, amount)
    for day, doc in _listed_docs(frappe, actor, _PE, company, start, end):
        mode, received = _receipt(doc, lambda name, amount: resolve_invoice(name, amount, day))
        bucket = days[day]
        bucket["received"] += received
        bucket["received_count"] += 1
        _increment(bucket["channels"], mode, received)
        if mode == TRANSFER_MODE and bucket["transfer_accounts"] is not None:
            if transfer_fields is None:
                transfer_fields = _transfer_fields(gateway)
            # Use only the submitted receipt's destination links. Today's
            # mode default and bank account configuration are not evidence.
            ledger = doc.get("paid_to") if transfer_fields else None
            if not identifier(ledger) or not identifier(doc.get("bank_account")):
                bucket["transfer_accounts"] = None
                continue
            label = transfer_label(label_secret, company, ledger)
            _require(ledger_by_label.setdefault(label, ledger) == ledger)
            _increment(bucket["transfer_accounts"], label, received)

    _require(frappe.session.user == actor)
    return {
        "company": company, "start": start.isoformat(), "end": end.isoformat(), "currency": "THB",
        "days": [_serialize(bucket) for bucket in days.values()],
    }


def collect_summary(gateway, company, start, end, *, label_secret):
    """Return inclusive daily totals; caller owns admission and the native transaction."""
    frappe = gateway.frappe
    mute_messages = frappe.flags.mute_messages
    frappe.flags.mute_messages = True
    try:
        with localcontext() as context:
            context.prec = 50
            return _collect(gateway, company, start, end, label_secret)
    except FinanceSummaryUnavailable:
        raise
    except Exception:
        # Do not surface exceptions carrying source names or permission details.
        raise FinanceSummaryUnavailable("Financial summary unavailable") from None
    finally:
        frappe.flags.mute_messages = mute_messages
