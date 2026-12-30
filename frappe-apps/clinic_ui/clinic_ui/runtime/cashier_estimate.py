"""Read-only THB estimates for a server-authorized company handoff, never posting."""
from decimal import Decimal, Inexact, localcontext

from clinic_ui.runtime.cashier_posting_guard import _canonical_posting_date


def _sources(gateway, handoff):
    from clinic_ui.runtime.cashier_estimate_sources import resolve_sources
    return resolve_sources(gateway, handoff)


def _native_rate(context, item):
    from erpnext.stock.get_item_details import get_price_list_rate_for
    return get_price_list_rate_for(context, item)


def _calculate(doc):
    from erpnext.controllers.taxes_and_totals import calculate_taxes_and_totals
    calculate_taxes_and_totals(doc)


def _money(value):
    if type(value) not in (int, float, Decimal):
        return None
    amount = Decimal(str(value))
    if not amount.is_finite() or amount <= 0:
        return None
    wire = format(amount, ".2f")
    return wire if Decimal(wire) == amount else None


def _verified_free_item(item, *, mapped):
    flag = getattr(item, "is_free_item", None)
    rules = getattr(item, "pricing_rules", None)
    if (
        type(flag) is not int or flag != 1 or _quantity(item.conversion_factor) != 1
        or (rules and rules not in ("[]", "null", "None"))
    ):
        return False
    fields = ("price_list_rate", "rate", "amount")
    if mapped:
        fields += ("net_rate", "base_rate", "base_net_rate", "net_amount", "base_amount", "base_net_amount")
    for key in fields:
        value = getattr(item, key, None)
        if type(value) not in (int, float, Decimal) or value != 0:
            return False
    return not any(getattr(item, key, None) for key in (
        "discount_percentage", "discount_amount", "margin_rate_or_amount",
        "mapped_additional_discount_amount", "distributed_discount_amount",
    ))


def _price_filters(item_code, price_list, stock_uom, customer, today):
    return [
        ["item_code", "=", item_code], "and", ["price_list", "=", price_list],
        "and", ["selling", "=", 1], "and", ["currency", "=", "THB"],
        "and", [["uom", "is", "not set"], "or", ["uom", "=", stock_uom]],
        "and", ["batch_no", "is", "not set"],
        "and", [["customer", "is", "not set"], "or", ["customer", "=", customer]],
        "and", ["supplier", "is", "not set"],
        "and", [["valid_from", "is", "not set"], "or", ["valid_from", "<=", today]],
        "and", [["valid_upto", "is", "not set"], "or", ["valid_upto", ">=", today]],
    ]


def _price_line(frappe, row, customer, price_list, today, *, mixed):
    """Require one unambiguous selling price and agreement with native lookup."""
    references = {
        "consultation": "Patient Appointment", "lab": "Service Request",
        "medication": "Medication Request", "procedure": "Service Request",
    }
    quantity = _quantity(row.quantity)
    medication = row.kind == "medication"
    procedure = row.kind == "procedure"
    if (
        not quantity or not row.service_display or row.kind not in references
        or ((not mixed or row.kind == "consultation") and quantity != 1)
        or (medication and (not mixed or row.state not in ("snapshot", "no_charge")))
        or (procedure and (
            quantity != 1 or row.state != "snapshot" or row.billing_status_at_snapshot != "Pending"
        ))
    ):
        return None
    item = frappe.db.get_value(
        "Item", row.item_ref, ["name", "item_code", "disabled", "is_sales_item", "is_stock_item", "stock_uom"],
        as_dict=True, cache=False,
    )
    if (
        not item or item.disabled != 0 or item.is_sales_item != 1
        or item.is_stock_item != int(medication) or not item.stock_uom
    ):
        return None
    fractional = quantity != quantity.to_integral_value()
    if medication and (row.stock_uom != item.stock_uom or fractional):
        return None
    if mixed or procedure:
        if getattr(item, "name", None) != row.item_ref or getattr(item, "item_code", None) != row.item_ref:
            return None
    if mixed:
        uom = frappe.db.get_value(
            "UOM", item.stock_uom, ["name", "enabled", "must_be_whole_number"], as_dict=True, cache=False,
        )
        if getattr(uom, "name", None) != item.stock_uom:
            return None
        enabled = getattr(uom, "enabled", None)
        whole = getattr(uom, "must_be_whole_number", None)
        if type(enabled) is not int or enabled != 1 or type(whole) is not int or whole not in (0, 1):
            return None
        if fractional and whole:
            return None
    line = {
        "item_code": row.item_ref, "qty": row.quantity, "uom": item.stock_uom,
        "stock_uom": item.stock_uom, "conversion_factor": 1,
        "reference_dt": references[row.kind], "reference_dn": row.source_ref,
    }
    if medication and row.state == "no_charge":
        # The source resolver already matched the exact nonbillable link and Doctor revision.
        return dict(line, is_free_item=1, price_list_rate=0, rate=0)
    prices = frappe.db.get_values(
        "Item Price", _price_filters(row.item_ref, price_list.name, item.stock_uom, customer, today),
        ["item_code", "price_list", "currency", "customer", "batch_no", "supplier", "uom",
         "price_list_rate", "packing_unit"],
        as_dict=True, cache=False, order_by=None, limit=2,
    )
    if len(prices) != 1:
        return None
    price = prices[0]
    if getattr(price, "uom", None) != item.stock_uom or price.packing_unit not in (None, 0, 1):
        return None
    # SQL filters narrow the candidates, but collation can equate different identifiers.
    if (
        getattr(price, "item_code", None) != row.item_ref
        or getattr(price, "price_list", None) != price_list.name
        or getattr(price, "currency", None) != "THB"
        or getattr(price, "customer", _MISSING) not in (None, "", customer)
        or getattr(price, "batch_no", _MISSING) not in (None, "")
        or getattr(price, "supplier", _MISSING) not in (None, "")
    ):
        return None
    # Unlike get_item_details this path does not auto-insert/update an Item Price.
    rate = _native_rate(frappe._dict(
        customer=customer, price_list=price_list.name, qty=row.quantity, transaction_date=today,
        uom=item.stock_uom, stock_uom=item.stock_uom, batch_no="", conversion_factor=1,
        price_list_uom_dependant=not price_list.price_not_uom_dependent,
    ), row.item_ref)
    if not _money(rate) or _money(rate) != _money(price.price_list_rate):
        return None
    return dict(line, price_list_rate=rate, rate=rate)


def _priced_visit(gateway, handoff, *, estimate=False):
    frappe = gateway.frappe
    db = frappe.db
    mixed = any(row.kind == "medication" for row in handoff.rows)
    if mixed:
        if not estimate:
            return None
        from clinic_ui.runtime.cashier_estimate_sources import resolve_estimate_sources
        sources = resolve_estimate_sources(gateway, handoff)
    else:
        sources = _sources(gateway, handoff)
    if not sources or not handoff.rows:
        return None
    patient, customer, charge, practitioner = sources
    if not patient or not practitioner or not customer or db.get_value("Company", handoff.company, "default_currency") != "THB":
        return None
    party = frappe.get_doc("Customer", customer)
    ptype = "select" if frappe.only_has_select_perm("Customer") else "read"
    if party.name != customer or not frappe.has_permission("Customer", ptype=ptype, doc=party):
        return None
    from erpnext.accounts.party import set_price_list

    given_price_list = gateway.cashier_default_selling_price_list()
    party_details = frappe._dict()
    set_price_list(party_details, party, "Customer", given_price_list, pos=None, doctype="Sales Invoice")
    selected = party_details.get("selling_price_list")
    if not selected:
        return None
    price_list = db.get_value(
        "Price List", selected, ["name", "enabled", "selling", "currency", "price_not_uom_dependent"],
        as_dict=True, cache=False,
    )
    if (
        not price_list or price_list.name != selected or price_list.enabled != 1
        or price_list.selling != 1 or price_list.currency != "THB"
        or type(price_list.price_not_uom_dependent) is not int
        or price_list.price_not_uom_dependent not in (0, 1)
    ):
        return None
    today = frappe.utils.nowdate()
    lines = []
    for row in handoff.rows:
        line = _price_line(frappe, row, customer, price_list, today, mixed=mixed)
        if not line or (row.kind == "consultation" and _money(line["rate"]) != _money(charge)):
            return None
        line["practitioner"] = practitioner
        lines.append(line)
    return {
        "company": handoff.company, "patient": patient, "customer": customer, "today": today,
        "price_list": price_list.name, "lines": lines,
    }


def _review(gateway, handoff):
    visit = _priced_visit(gateway, handoff, estimate=True)
    if visit is None:
        return None
    lines = visit.pop("lines")

    # Catalogue estimate only, before tax and discounts. No invoice mapping,
    # set_missing_values, save or submit; this is not admission to posting.
    doc = gateway.new_cashier_estimate(**visit, lines=[line.copy() for line in lines])
    if doc is None or not doc.is_new() or doc.name:
        return None
    _calculate(doc)
    if not doc.is_new() or doc.name or doc.taxes or len(doc.items) != len(lines):
        return None
    try:
        with localcontext() as context:
            # Validation arithmetic must not silently round either.
            context.traps[Inexact] = True
            result = []
            for item, line in zip(doc.items, lines):
                if any(getattr(item, key, None) != line[key] for key in (
                    "reference_dt", "reference_dn", "item_code", "uom", "stock_uom", "conversion_factor",
                )):
                    return None
                quantity = _quantity(getattr(item, "qty", None))
                if not quantity or quantity != _quantity(line["qty"]):
                    return None
                if line.get("is_free_item"):
                    if not _verified_free_item(item, mapped=False):
                        return None
                    result.append(("0.00", "0.00"))
                    continue
                rate = _money(getattr(item, "rate", None))
                amount = _money(getattr(item, "amount", None))
                if (
                    getattr(item, "is_free_item", None)
                    or not rate or rate != _money(line["rate"])
                    or not amount or Decimal(amount) != Decimal(rate) * quantity
                ):
                    return None
                result.append((rate, amount))
            total = _money(doc.grand_total)
            if (
                not total or Decimal(total) != sum(Decimal(amount) for _, amount in result)
                or any(_money(value) != total for value in (doc.total, doc.net_total, doc.base_grand_total))
            ):
                return None
    except Inexact:
        return None
    return tuple(result), total


def estimate_rows(gateway, handoff):
    """Discard even accidental SQL effects without committing the caller's transaction."""
    db = gateway.frappe.db
    before = db.transaction_writes
    point = "clinic_cashier_estimate"
    db.savepoint(point)
    try:
        result = _review(gateway, handoff)
        return result if db.transaction_writes == before else None
    finally:
        db.rollback(save_point=point)
        db.release_savepoint(point)


def _mapped_invoice(gateway, handoff, *, mixed=False, prepare_issue=False):
    """One validated service-only or mixed native draft for review or internal evidence."""
    return _map_priced_invoice(
        gateway, _priced_visit(gateway, handoff, estimate=mixed), mixed=mixed, prepare_issue=prepare_issue,
    )


def _issue_accounts(doc):
    return (
        getattr(doc, "debit_to", _MISSING), getattr(doc, "cost_center", _MISSING),
        tuple((getattr(row, "income_account", _MISSING), getattr(row, "cost_center", _MISSING))
              for row in doc.items),
    )


def _map_priced_invoice(gateway, visit, *, mixed=False, prepare_issue=False):
    if visit is None:
        return None
    lines = visit.pop("lines")
    doc = gateway.map_cashier_invoice(**visit, lines=[line.copy() for line in lines])
    mapped = _validate_native_draft(doc, visit, lines, mixed=mixed)
    if not mapped or not (mixed and prepare_issue):
        return mapped
    # Marley rounds unset numeric fields before ERPNext fills missing values.
    # Only a uniform pair of native zero defaults is eligible for preparation.
    if not all(type(value) in (int, float) and value == 0 for row in doc.items
               for value in (getattr(row, "stock_qty", None), getattr(row, "price_list_rate", None))):
        return mapped
    if gateway.frappe.db.transaction_writes:
        return None
    accounts = _issue_accounts(doc)
    if gateway.prepare_cashier_issue_defaults(doc) is not doc or _issue_accounts(doc) != accounts:
        return None
    return _validate_native_draft(doc, visit, lines, mixed=mixed)


def _validate_native_draft(doc, visit, lines, *, mixed):
    if doc is None or doc.doctype != "Sales Invoice" or not doc.is_new() or doc.name or doc.docstatus != 0:
        return None
    posting_date = _canonical_posting_date(getattr(doc, "posting_date", None))
    if (
        any(getattr(doc, key) != visit[key] for key in ("company", "patient", "customer"))
        or posting_date is None or posting_date != visit["today"]
        or doc.selling_price_list != visit["price_list"]
        or doc.currency != "THB" or doc.price_list_currency != "THB"
        or doc.conversion_rate != 1 or doc.plc_conversion_rate != 1
        or len(doc.items) != len(lines)
    ):
        return None
    if mixed and any(_quantity(rate) != 1 for rate in (doc.conversion_rate, doc.plc_conversion_rate)):
        return None
    update_stock = getattr(doc, "update_stock", None)
    if update_stock or (mixed and type(update_stock) is not int):
        return None
    if any(getattr(doc, key, None) for key in (
        "taxes", "advances", "payments", "is_return", "is_pos", "redeem_loyalty_points",
        "discount_amount", "base_discount_amount", "additional_discount_percentage", "write_off_amount",
        "base_write_off_amount", "total_taxes_and_charges", "base_total_taxes_and_charges",
        "rounding_adjustment", "base_rounding_adjustment",
    )):
        return None

    result = []
    for item, line in zip(doc.items, lines):
        if any(getattr(item, key) != line[key] for key in (
            "reference_dt", "reference_dn", "item_code", "uom", "stock_uom", "conversion_factor",
        )):
            return None
        if mixed:
            quantity = _quantity(getattr(item, "qty", None))
            if (
                not quantity or quantity != _quantity(line["qty"])
                or _quantity(item.conversion_factor) != 1
                or getattr(item, "mapped_additional_discount_amount", 0)
                or getattr(item, "distributed_discount_amount", 0)
            ):
                return None
        elif item.qty != line["qty"]:
            return None
        rules = getattr(item, "pricing_rules", None)
        if line.get("is_free_item"):
            if not _verified_free_item(item, mapped=True):
                return None
            result.append(("0.00", "0.00"))
            continue
        if (rules and rules not in ("[]", "null", "None")) or any(getattr(item, key, None) for key in (
            "discount_percentage", "discount_amount", "margin_rate_or_amount", "is_free_item",
        )):
            return None
        rate, amount = _money(item.rate), _money(item.amount)
        if not rate or rate != _money(line["rate"]) or not amount or (not mixed and amount != rate):
            return None
        if any(_money(getattr(item, key)) != amount for key in ("net_amount", "base_amount", "base_net_amount")):
            return None
        result.append((rate, amount))

    total = _money(doc.grand_total)
    if not total or any(_money(getattr(doc, key)) != total for key in (
        "total", "net_total", "base_total", "base_net_total", "base_grand_total",
    )):
        return None
    for key in ("rounded_total", "base_rounded_total"):
        value = getattr(doc, key, None)
        if value and _money(value) != total:
            return None
    if mixed:
        try:
            with localcontext() as context:
                context.traps[Inexact] = True
                if any(
                    Decimal(amount) != Decimal(rate) * _quantity(line["qty"])
                    for (rate, amount), line in zip(result, lines)
                ) or Decimal(total) != sum(Decimal(amount) for _, amount in result):
                    return None
        except Inexact:
            return None
    return doc, posting_date, tuple(result), total


def _read_mapping(gateway, point, read):
    db = gateway.frappe.db
    before = db.transaction_writes
    db.savepoint(point)
    try:
        result = read()
        return result if db.transaction_writes == before else None
    finally:
        db.rollback(save_point=point)
        db.release_savepoint(point)


def review_invoice_rows(gateway, handoff):
    """Keep the native list identity internal for comparison with issue review."""
    mixed = any(row.kind == "medication" for row in handoff.rows)
    # Savepoint rollback can reset the write counter for preexisting writes.
    if mixed and gateway.frappe.db.transaction_writes != 0:
        return None

    def read():
        return _mapped_invoice(gateway, handoff, mixed=mixed)

    mapped = _read_mapping(gateway, "clinic_cashier_invoice_review", read)
    if mapped is None:
        return None
    doc, _, prices, total = mapped
    return prices, total, doc.selling_price_list


_MISSING = object()


def _quantity(value):
    if type(value) not in (int, float, Decimal):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() and number > 0 else None


def _decimal(value):
    wire = _money(value)
    return Decimal(wire) if wire else None


def _exact_cost_center(value):
    if value is _MISSING:
        return _MISSING
    if value is None or value == "":
        return value
    if isinstance(value, str) and value.strip():
        return value
    return _MISSING


def _build_issue_pair(gateway, handoff, scope):
    from clinic_ui.runtime.cashier_posting_guard import ReviewScope
    if (
        not isinstance(scope, ReviewScope) or scope.gateway is not gateway
        or scope.site != handoff.site or scope.company != handoff.company
    ):
        return None
    if any(row.kind == "medication" and row.state == "no_charge" for row in handoff.rows):
        return None
    mixed = any(row.kind == "medication" for row in handoff.rows)
    mapped = _mapped_invoice(gateway, handoff, mixed=mixed, prepare_issue=True)
    if mapped is None:
        return None
    doc, posting_date, _, total = mapped
    return _invoice_evidence_pair(doc, posting_date, total, mixed, scope)


def _invoice_evidence_pair(doc, posting_date, total, mixed, scope):
    from clinic_ui.runtime.cashier_posting_guard import ReviewedLine, ReviewedPosting

    debit_to = getattr(doc, "debit_to", _MISSING)
    selling_price_list = getattr(doc, "selling_price_list", None)
    if not isinstance(selling_price_list, str) or not selling_price_list.strip():
        return None
    cost_center = _exact_cost_center(getattr(doc, "cost_center", _MISSING))
    grand_total = Decimal(total)
    if not isinstance(debit_to, str) or not debit_to.strip() or cost_center is _MISSING:
        return None
    lines, appointments = [], []
    for item in doc.items:
        income = getattr(item, "income_account", _MISSING)
        center = getattr(item, "cost_center", _MISSING)
        qty, rate, amount = _quantity(item.qty), _decimal(item.rate), _decimal(item.amount)
        if (
            not isinstance(income, str) or not income.strip()
            or not isinstance(center, str) or not center.strip()
            or not qty or not rate or not amount
        ):
            return None
        stock_uom = item.stock_uom if mixed else None
        if mixed and (
            not isinstance(stock_uom, str) or not stock_uom.strip()
            or _quantity(getattr(item, "stock_qty", None)) != qty
            or _quantity(getattr(item, "price_list_rate", None)) != rate
        ):
            return None
        if item.reference_dt == "Patient Appointment":
            appointments.append(item.reference_dn)
        lines.append(ReviewedLine(
            item.item_code, item.reference_dt, item.reference_dn, qty, rate, amount, income, center,
            stock_uom=stock_uom,
        ))
    if len(appointments) != 1:
        return None
    evidence = ReviewedPosting(
        appointment=appointments[0], customer=doc.customer, patient=doc.patient, company=doc.company,
        currency=doc.currency, grand_total=grand_total, debit_to=debit_to, cost_center=cost_center,
        posting_date=posting_date, invoice_lines=tuple(lines), scope=scope,
        selling_price_list=selling_price_list,
    )
    return evidence, doc


def _mapped_issue_pair(gateway, handoff, *, scope):
    """Pair mapped evidence with its exact unsaved draft, not a current-snapshot proof."""
    # Native savepoint rollback resets the write counter even for earlier writes.
    if gateway.frappe.db.transaction_writes != 0:
        return None
    return _read_mapping(
        gateway, "clinic_cashier_invoice_evidence", lambda: _build_issue_pair(gateway, handoff, scope),
    )


def mapped_evidence(gateway, handoff, *, scope):
    """Server-only native evidence; not admission to posting or read-only proof."""
    pair = _mapped_issue_pair(gateway, handoff, scope=scope)
    return None if pair is None else pair[0]
