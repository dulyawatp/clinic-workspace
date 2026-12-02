"""Private Purchase Receipt posting readback checks."""

from collections import Counter
from decimal import Context, Decimal, InvalidOperation
from types import MappingProxyType

from clinic_ui.runtime.delivery_receipt_history import StockPredecessorUnavailable, _queue


def _decimal(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def _minor_units(value, scale):
    amount = _decimal(value)
    if amount is None:
        return None
    numerator, denominator = amount.as_integer_ratio()
    units, remainder = divmod(numerator * scale, denominator)
    return units if remainder == 0 else None


def _positive_native_amount(value):
    amount = _decimal(value)
    return amount if amount is not None and 0 < amount < 10**12 else None


def _derive_posting_expectations(rows, *, voucher_no, company, warehouse, stock_account,
                                 received_account, cost_center, conversion_rate, svd_precision,
                                 base_net_precision, gl_precision, round_native):
    """Build immutable matcher input from locked native lines, or None for unsupported profiles.

    Caller verifies same-currency stock accounting, stock UOM and complete effective GL
    grouping (including defaults, allocations and hooks). Each row's ``merge_group``
    lists the populated native merge keys other than account and common voucher;
    only the known cost center is supported, for both accounts. ``round_native``
    adapts pinned native rounding to (Decimal, precision); supplied field precisions
    must be verified, not guessed. No posted ledger inputs.
    """
    def text(value):
        return isinstance(value, str) and bool(value.strip())

    if (not all(map(text, (voucher_no, company, warehouse, stock_account, received_account, cost_center)))
            or stock_account == received_account or _decimal(conversion_rate) != 1
            or not all(type(p) is int and 0 <= p <= 9 for p in
                       (svd_precision, base_net_precision, gl_precision))
            or not callable(round_native)):
        return None

    svd_scale, base_net_scale, gl_scale = (10**p for p in (svd_precision, base_net_precision, gl_precision))
    group = {"cost_center": cost_center}
    lines, bundles = {}, set()
    stock_total, received_total = 0, 0
    for row in rows:
        detail, item, uom = row.get("line_id"), row.get("item_code"), row.get("stock_uom")
        bundle = row.get("bundle")
        if (not all(map(text, (detail, item, uom))) or detail in lines
                or row.get("warehouse") != warehouse or row.get("merge_group") != group
                or _decimal(row.get("conversion_factor")) != 1 or "bundle" not in row
                or (bundle not in (None, "") and (not text(bundle) or bundle in bundles))):
            return None
        qty = _positive_native_amount(row.get("stock_qty"))
        rate = _positive_native_amount(row.get("valuation_rate"))
        base_net = _positive_native_amount(row.get("base_net_amount"))
        if qty is None or rate is None or base_net is None:
            return None
        base_net_units = _minor_units(base_net, base_net_scale)
        if base_net_units is None:
            return None

        # Exact product of the stored inputs before applying pinned SVD rounding.
        product = Context(prec=len(qty.as_tuple().digits) + len(rate.as_tuple().digits)).multiply(qty, rate)
        svd = _positive_native_amount(round_native(product, svd_precision))
        svd_units = _minor_units(svd, svd_scale)
        if svd_units is None:
            return None
        lines[detail] = (item, warehouse, uom, qty, rate, bundle, svd)
        if bundle:
            bundles.add(bundle)
        stock_total += svd_units
        received_total += base_net_units
    if not lines:
        return None

    debit = _positive_native_amount(round_native(Decimal(f"{stock_total}e-{svd_precision}"), gl_precision))
    credit = _positive_native_amount(round_native(Decimal(f"{received_total}e-{base_net_precision}"), gl_precision))
    debit_units, credit_units = _minor_units(debit, gl_scale), _minor_units(credit, gl_scale)
    if debit_units is None or debit_units != credit_units:
        return None  # No round-off account or zero/free posting in this profile.
    return MappingProxyType({
        "voucher_no": voucher_no, "company": company, "lines": MappingProxyType(lines),
        "gl_precision": gl_precision, "stock_debits": MappingProxyType({stock_account: (debit,)}),
        "received_account": received_account, "received_credits": (credit,),
    })


def _posting_matches(sle_rows, gl_rows, *, voucher_no, company, lines, gl_precision,
                     stock_debits, received_account, received_credits, cost_center=None,
                     stock_transitions=None):
    """Check complete active voucher rows, not samples or results filtered by child/account.

    Trusted ``lines`` maps signed native child names to (item_code, warehouse,
    stock_uom, stock_qty, valuation_rate, bundle, stock_value_difference).
    Expected SLE incoming_rate is native valuation_rate, not the typed or
    base rate. Derive the expected stock_value_difference before submit from
    native stock_qty * valuation_rate at pinned stored precision. Include
    stock_value_difference and both legacy batch_no/serial_no fields in readback.

    ``stock_debits`` maps approved stock accounts to expected native GL row
    amounts; ``received_credits`` lists those for Stock Received But Not Billed.
    Derive both before submit from expected stock_value_difference and
    base_net_amount respectively, using native merge and precision rules;
    never derive either from posted rows. No I/O here.
    """
    def on_voucher(row):
        return (row.get("voucher_type") == "Purchase Receipt"
                and row.get("voucher_no") == voucher_no and row.get("company") == company
                and row.get("is_cancelled") == 0)

    if (not voucher_no or not company or not lines
            or (stock_transitions is not None
                and (not stock_transitions or stock_transitions.keys() - lines.keys()))):
        return False

    unseen = set(lines)
    bundles = set()
    for row in sle_rows:
        detail = row.get("voucher_detail_no")
        if not on_voucher(row) or not detail or detail not in unseen:
            return False
        item, warehouse, uom, qty, valuation_rate, bundle, value_difference = lines[detail]
        actual_qty, incoming_rate = _decimal(row.get("actual_qty")), _decimal(row.get("incoming_rate"))
        actual_value = _decimal(row.get("stock_value_difference"))
        actual_bundle = row.get("serial_and_batch_bundle")
        if (row.get("item_code") != item or row.get("warehouse") != warehouse
                or row.get("stock_uom") != uom or actual_qty is None or actual_qty <= 0
                or actual_qty != _decimal(qty) or incoming_rate is None or incoming_rate <= 0
                or incoming_rate != _decimal(valuation_rate)
                or actual_value is None or actual_value <= 0 or actual_value != _decimal(value_difference)
                or any(field not in row or row[field] not in (None, "")
                       for field in ("batch_no", "serial_no"))):
            return False
        if bundle in (None, ""):
            if actual_bundle not in (None, ""):
                return False
        elif actual_bundle != bundle or bundle in bundles:
            return False
        else:
            bundles.add(bundle)
        if stock_transitions is not None and detail in stock_transitions:
            if "stock_queue" not in row:
                return False
            try:
                queue = _queue(row["stock_queue"])
            except StockPredecessorUnavailable:
                return False
            if stock_transitions[detail] != (
                item, warehouse, actual_qty, incoming_rate, actual_value,
                _decimal(row.get("qty_after_transaction")), _decimal(row.get("stock_value")), queue,
            ):
                return False
        unseen.remove(detail)
    if unseen or not stock_debits or received_account in stock_debits:
        return False

    scale = 10 ** gl_precision
    expected = Counter()
    for account, amounts in (stock_debits | {received_account: received_credits}).items():
        if not account or not amounts:
            return False
        for amount in amounts:
            units = _minor_units(amount, scale)
            if units is None or units <= 0:
                return False
            expected[account, -units if account == received_account else units] += 1
    if sum(units * count for (_, units), count in expected.items()) != 0:
        return False

    seen = set()
    for row in gl_rows:
        name = row.get("name")
        if (not on_voucher(row) or not name or name in seen
                or (cost_center is not None and row.get("cost_center") != cost_center)
                or "voucher_detail_no" not in row or row["voucher_detail_no"] not in (None, "")):
            return False
        debit = _minor_units(row.get("debit"), scale)
        credit = _minor_units(row.get("credit"), scale)
        if debit is None or credit is None or debit < 0 or credit < 0 or bool(debit) == bool(credit):
            return False
        key = (row.get("account"), debit - credit)
        if not expected[key]:
            return False
        expected[key] -= 1
        seen.add(name)
    return not any(expected.values())
