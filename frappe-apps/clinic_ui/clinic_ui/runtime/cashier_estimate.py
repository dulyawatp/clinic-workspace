"""Read-only THB estimates for a server-authorized company handoff, never posting."""
from decimal import Decimal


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


def _price_line(frappe, row, customer, price_list, today):
    """Require one unambiguous selling price and agreement with native lookup."""
    if row.quantity != 1 or not row.service_display or row.kind not in ("consultation", "lab"):
        return None
    item = frappe.db.get_value(
        "Item", row.item_ref, ["disabled", "is_sales_item", "is_stock_item", "stock_uom"],
        as_dict=True, cache=False,
    )
    if not item or item.disabled != 0 or item.is_sales_item != 1 or item.is_stock_item != 0 or not item.stock_uom:
        return None
    prices = frappe.db.sql(
        """SELECT uom, price_list_rate, packing_unit
           FROM `tabItem Price` WHERE item_code = %s AND price_list = %s
             AND selling = 1 AND currency = 'THB'
             AND COALESCE(uom, '') IN ('', %s) AND COALESCE(batch_no, '') = ''
             AND COALESCE(customer, '') IN ('', %s) AND COALESCE(supplier, '') = ''
             AND (valid_from IS NULL OR valid_from <= %s)
             AND (valid_upto IS NULL OR valid_upto >= %s)
           LIMIT 2""",
        (row.item_ref, price_list.name, item.stock_uom, customer, today, today), as_dict=True,
    )
    if len(prices) != 1 or prices[0].uom != item.stock_uom or prices[0].packing_unit not in (None, 0, 1):
        return None
    # Unlike get_item_details this path does not auto-insert/update an Item Price.
    rate = _native_rate(frappe._dict(
        customer=customer, price_list=price_list.name, qty=row.quantity, transaction_date=today,
        uom=item.stock_uom, stock_uom=item.stock_uom, batch_no="", conversion_factor=1,
        price_list_uom_dependant=not price_list.price_not_uom_dependent,
    ), row.item_ref)
    if not _money(rate) or _money(rate) != _money(prices[0].price_list_rate):
        return None
    return {
        "item_code": row.item_ref, "qty": row.quantity, "uom": item.stock_uom,
        "stock_uom": item.stock_uom, "conversion_factor": 1, "price_list_rate": rate, "rate": rate,
        "reference_dt": "Patient Appointment" if row.kind == "consultation" else "Service Request",
        "reference_dn": row.source_ref,
    }


def _review(gateway, handoff):
    frappe = gateway.frappe
    db = frappe.db
    sources = _sources(gateway, handoff)
    if not sources or not handoff.rows:
        return None
    patient, customer, charge, practitioner = sources
    if not patient or not practitioner or not customer or db.get_value("Company", handoff.company, "default_currency") != "THB":
        return None
    price_lists = db.sql(
        """SELECT name, price_not_uom_dependent FROM `tabPrice List`
           WHERE enabled = 1 AND selling = 1 AND currency = 'THB' LIMIT 2""",
        as_dict=True,
    )
    if len(price_lists) != 1:
        return None
    today = frappe.utils.nowdate()
    lines = []
    for row in handoff.rows:
        line = _price_line(frappe, row, customer, price_lists[0], today)
        if not line or (row.kind == "consultation" and _money(line["rate"]) != _money(charge)):
            return None
        line["practitioner"] = practitioner
        lines.append(line)

    # Catalogue estimate only, before tax and discounts. No invoice mapping,
    # set_missing_values, save or submit; this is not admission to posting.
    doc = gateway.new_cashier_estimate(
        company=handoff.company, patient=patient, customer=customer, today=today, price_list=price_lists[0].name, lines=lines,
    )
    if doc is None or not doc.is_new() or doc.name:
        return None
    _calculate(doc)
    if not doc.is_new() or doc.name or doc.taxes or len(doc.items) != len(lines):
        return None
    result = []
    for item, line in zip(doc.items, lines):
        if any(getattr(item, key) != line[key] for key in ("reference_dt", "reference_dn", "item_code", "qty", "rate")):
            return None
        rate, amount = _money(item.rate), _money(item.amount)
        if not rate or amount != rate:
            return None
        result.append((rate, amount))
    total = _money(doc.grand_total)
    if not total or any(_money(value) != total for value in (doc.total, doc.net_total, doc.base_grand_total)):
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
