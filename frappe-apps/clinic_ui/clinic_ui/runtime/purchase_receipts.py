"""Native Purchase Receipt and Supplier lifecycle calls; the request owns the transaction."""

import json
from decimal import Context, Decimal
from types import MappingProxyType

from clinic_ui.endpoints.delivery_receipt_posting import (
    _decimal,
    _derive_posting_expectations,
    _minor_units,
)
from clinic_ui.runtime.delivery_receipt_history import (
    StockPredecessorUnavailable, _stamp,
    read_stock_predecessor,
    stock_position_is_unique,
)


def insert_draft(doc):
    doc.insert()


def save_draft(doc):
    doc.save()


def post_receipt(doc):
    doc.submit()


def read_posting_ledger(frappe, name, line_count, *, for_update=False):
    """Read voucher rows for the authorized, two-account posting profile."""
    voucher = {"voucher_type": "Purchase Receipt", "voucher_no": name}
    scope = ("name", "voucher_type", "voucher_no", "voucher_detail_no", "company", "is_cancelled", "posting_date")
    # Read one beyond each expected count so extra rows cannot disappear.
    # Cancellation or an unexpected account is evidence, not a query filter.
    stock = frappe.db.get_values(
        "Stock Ledger Entry", voucher,
        (*scope, "posting_datetime", "creation", "item_code", "warehouse", "stock_uom", "actual_qty",
         "incoming_rate", "serial_and_batch_bundle", "batch_no", "serial_no", "stock_value_difference",
         "qty_after_transaction", "stock_value", "stock_queue"),
        as_dict=True, limit=line_count + 1, for_update=for_update,
    )
    accounting = frappe.db.get_values(
        "GL Entry", voucher, (*scope, "account", "cost_center", "debit", "credit"),
        as_dict=True, limit=3, for_update=for_update,
    )
    return stock, accounting


def _posting_precision(frappe, currency):
    from frappe.model.meta import get_field_precision
    from frappe.utils import rounded

    stock_meta = frappe.get_meta("Stock Ledger Entry")
    stock_value = stock_meta.get_field("stock_value")
    difference = stock_meta.get_field("stock_value_difference")
    incoming_rate = stock_meta.get_field("incoming_rate")
    debit = frappe.get_meta("GL Entry").get_field("debit")
    if not all((stock_value, difference, incoming_rate, debit)):
        return None
    stock_precision = get_field_precision(stock_value)
    if get_field_precision(difference) != stock_precision:
        return None
    return (stock_precision, get_field_precision(debit, currency=currency), get_field_precision(incoming_rate),
            lambda amount, precision: rounded(float(amount), precision))


_MEDICAL_RECORD_MODULE = (
    "healthcare.healthcare.doctype.patient_history_settings.patient_history_settings"
)
_MEDICAL_RECORD_SOURCE_SHA256 = "8e7014737bcc1ebe31565339fe8741d1e3ae77ce475d3511760a3dc9e225cac8"
# Frappe runs update/submit for draft -> submitted, not cancel/delete/rename
# or update-after-submit. First-inward PR also submits its Bundle/SLE/GL;
# changes to already-submitted balances use db_set, not a second save.
_NON_POSTING_WILDCARD_EVENTS = {
    "after_delete", "after_rename", "on_trash", "on_cancel", "on_update_after_submit",
}


def _posting_medical_record_source(frappe, doctypes):
    """Pin the wildcard's non-Healthcare early-return predicate."""
    from hashlib import sha256
    from importlib.util import find_spec
    from pathlib import Path

    try:
        if "healthcare" not in frappe.get_installed_apps():
            return None
        source = Path(frappe.get_app_path(
            "healthcare", "healthcare", "doctype", "patient_history_settings", "patient_history_settings.py",
        )).resolve(strict=False)
        spec = find_spec(_MEDICAL_RECORD_MODULE)
        if not spec or not spec.origin or Path(spec.origin).resolve(strict=False) != source:
            return None
        with open(source, "rb") as handle:
            digest = sha256(handle.read()).hexdigest()
        if digest != _MEDICAL_RECORD_SOURCE_SHA256:
            return None
        for doctype in doctypes:
            module = getattr(frappe.get_meta(doctype), "module", None)
            if not isinstance(module, str) or not module.strip() or module.strip() == "Healthcare":
                return None
        return digest
    except (ImportError, OSError, ValueError, TypeError, RuntimeError):
        return None


def _posting_boundary(frappe):
    from clinic_ui.core import purchase_contract
    from clinic_ui.runtime.frappe_gateway import Gateway

    hooks = frappe.get_hooks() or {}
    wildcard = (hooks.get("doc_events") or {}).get("*") or {}
    submit_handlers = tuple(wildcard.get("on_submit") or ())
    gateway = Gateway(frappe)
    problem = gateway.native_purchase_boundary_problem()
    versions = dict(purchase_contract.REVIEWED_VERSIONS)
    if problem is not None:
        if (problem != "versions drift for healthcare" or submit_handlers
                or "healthcare" in frappe.get_installed_apps()):
            return None
        # The shared pin assumes Healthcare is installed. Check every other
        # invariant using the same validator without attesting its version.
        try:
            snapshot = gateway._collect_purchase_boundary_snapshot()
            if snapshot["versions"]["healthcare"] is not None:
                return None
            compatible = {**snapshot, "versions": {**snapshot["versions"], "healthcare": versions["healthcare"]}}
            if purchase_contract.boundary_problem(compatible) is not None:
                return None
        except Exception:
            return None
        del versions["healthcare"]
    affected = ("Purchase Receipt Item", "Serial and Batch Bundle", "Serial and Batch Entry",
                "Stock Ledger Entry", "GL Entry", "Bin", "Repost Item Valuation")
    regional_gl = (
        "erpnext.stock.doctype.purchase_receipt.purchase_receipt.update_regional_gl_entries",
        "erpnext.controllers.accounts_controller.update_gl_dict_with_regional_fields",
    )
    if (hooks.get("update_gl_dict_with_app_based_fields")
            or any(any(path in overrides for path in regional_gl)
                   for overrides in (hooks.get("regional_overrides") or {}).values())
            or any((hooks.get(kind) or {}).get(doctype) for doctype in affected
                   for kind in ("doc_events", "override_doctype_class", "extend_doctype_class"))
            or any(handlers and event != "on_submit" and event not in _NON_POSTING_WILDCARD_EVENTS
                   and event not in purchase_contract.REVIEWED_WILDCARD_EVENTS
                   for event, handlers in wildcard.items())):
        return None
    sources = dict(purchase_contract.REVIEWED_SOURCE_SHA256)
    if submit_handlers:
        if submit_handlers != (f"{_MEDICAL_RECORD_MODULE}.create_medical_record",):
            return None
        digest = _posting_medical_record_source(frappe, ("Purchase Receipt", "Batch", *affected))
        if digest is None:
            return None
        sources["healthcare_medical_record"] = digest
    return (tuple(sorted(versions.items())), tuple(sorted(sources.items())))


def _posting_bundle(frappe, exact, bundle_name, *, company, warehouse, voucher, line_id, item,
                    posted, for_update, rate, qty_units, rate_units, scale, precisions, posting_date,
                    initial_queue=(), batchwise=None, strict_read=False, posting_datetime=None):
    """Validate a previously authorized native inward batch allocation; do not price from it."""
    try:
        bundle = frappe.get_doc("Serial and Batch Bundle", bundle_name, for_update=for_update)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        if strict_read:
            raise
        return None
    if (tuple(bundle.get(field) for field in (
        "name", "company", "warehouse", "voucher_type", "voucher_no", "voucher_detail_no",
        "item_code", "type_of_transaction", "docstatus", "is_cancelled",
    )) != (bundle_name, company, warehouse, "Purchase Receipt", voucher, line_id, item,
           "Inward", int(posted), 0) or bundle.get("is_rejected")):
        return None
    entries = bundle.get("entries")
    if not 1 <= len(entries or ()) <= 50:
        return None
    if posted:
        try:
            if (_stamp(bundle.get("posting_datetime")) != posting_datetime
                    or any(_stamp(entry.get("posting_datetime")) != posting_datetime for entry in entries)):
                return None
        except StockPredecessorUnavailable:
            return None
    bundle_fields = ("total_qty", "total_amount", "avg_rate")
    entry_fields = ("qty", "incoming_rate", "stock_value_difference")
    bundle_precisions = tuple(frappe.get_precision("Serial and Batch Bundle", field) for field in bundle_fields)
    entry_precisions = tuple(frappe.get_precision("Serial and Batch Entry", field) for field in entry_fields)
    if not all(type(p) is int and 0 <= p <= 9 for p in (*bundle_precisions, *entry_precisions)):
        return None

    def amounts_match(record, fields, field_precisions, values):
        for field, precision, (units, denominator) in zip(fields, field_precisions, values, strict=True):
            expected, remainder = divmod(units * 10**precision, denominator)
            if (remainder or expected <= 0
                    or (posted and _minor_units(record.get(field), 10**precision) != expected)):
                return False
        return True

    if not amounts_match(bundle, bundle_fields, bundle_precisions, (
        (qty_units, scale), (qty_units * rate_units, scale * scale), (rate_units, scale),
    )):
        return None
    parts, queue, batches, names, total = [], list(initial_queue), set(), set(), 0
    for idx, entry in enumerate(entries, 1):
        batch, entry_name = entry.get("batch_no"), entry.get("name")
        units = _minor_units(entry.get("qty"), scale)
        entry_rate = _decimal(entry.get("incoming_rate"))
        if (not isinstance(batch, str) or not batch or batch in batches
                or not isinstance(entry_name, str) or not entry_name or entry_name in names
                or entry.get("idx") != idx or entry.get("is_cancelled") != 0
                or entry.get("is_outward") or entry.get("serial_no")
                or (entry.get("warehouse"), entry.get("parent"), entry.get("parenttype"), entry.get("parentfield"))
                != (warehouse, bundle_name, "Serial and Batch Bundle", "entries")
                or not units or not 0 < units <= qty_units
                or (entry_rate != rate and (posted or entry_rate not in (None, 0)
                                             or entry.get("stock_value_difference")))
                or any(units * rate_units * 10**p % (scale * scale) for p in precisions)
                or not amounts_match(entry, entry_fields, entry_precisions, (
                    (units, scale), (rate_units, scale), (units * rate_units, scale * scale),
                ))):
            return None
        batch_row = exact("Batch", batch, ("item", "disabled", "use_batchwise_valuation", "expiry_date"))
        if (not batch_row or batch_row["item"] != item or batch_row["disabled"] != 0
                or batch_row["use_batchwise_valuation"] not in (0, 1)
                or (batch_row["expiry_date"] and str(batch_row["expiry_date"]) < posting_date)):
            return None
        if batchwise is not None and batch_row["use_batchwise_valuation"] != batchwise:
            return None
        if posted:
            queued = batch_row["use_batchwise_valuation"] == 0
            if queued:
                # Native inward bundle appends each non-batchwise entry, not FIFO merge.
                queue.append((Context(prec=32).divide(Decimal(units), Decimal(scale)), rate))
            if not _posting_queue_matches(entry.get("stock_queue"), queue if queued else ()):
                return None
        elif batchwise == 1 and entry.get("stock_queue") not in (None, ""):
            return None  # Batchwise inward need not overwrite a stale queue.
        parts.append((entry_name, batch, units, int(batch_row["use_batchwise_valuation"]),
                      str(batch_row["expiry_date"] or "")))
        batches.add(batch)
        names.add(entry_name)
        total += units
    return (tuple(parts), bundle_precisions, entry_precisions) if total == qty_units else None


def _posting_queue_matches(raw, expected):
    if not expected:
        return raw in (None, "")
    if type(raw) is not str or len(raw) > 50 * 128:
        return False
    try:
        pairs = json.loads(raw, parse_float=Decimal, parse_int=Decimal)
    except (ValueError, ArithmeticError, RecursionError):
        return False
    return (type(pairs) is list and len(pairs) == len(expected)
            and all(type(pair) is list and len(pair) == 2
                    and all(type(value) is Decimal for value in pair)
                    and tuple(pair) == wanted for pair, wanted in zip(pairs, expected, strict=True)))


def posting_cost_center(doc):
    """Return the common native line cost center, without rewriting Link names."""
    center = None
    for row in doc.get("items") or ():
        value = row.get("cost_center")
        if type(value) is not str or not value or value != value.strip():
            return None
        if center is not None and value != center:
            return None
        center = value
    return center if doc.get("cost_center") in (None, "", center) else None


def _native_fifo():
    """Return the pinned native FIFO engine and precision helpers, or None."""
    try:
        from erpnext.stock.valuation import FIFOValuation, round_off_if_near_zero
        from frappe.utils import flt
    except ImportError:
        return None
    return FIFOValuation, round_off_if_near_zero, flt


def _native_amount(value, precision, round_native):
    """Normalize a pinned native float computation to the stored amount."""
    return _decimal(str(round_native(value, precision)))


def _predecessor_baseline(snapshot, *, qty_precision, svd_precision, round_native):
    """Reconcile the native FIFO baseline of a verified predecessor, or None.

    Native keeps one aggregate queue per item and warehouse, keeps a
    zero-quantity sentinel bin after a full issue, and forces the stock value to
    zero at zero quantity. A queue that no longer reconciles with the stored
    quantity, value or valuation rate is not a proof, so it fails closed instead
    of being repaired.
    """
    engine = _native_fifo()
    if engine is None:
        return None
    fifo_class, _round_off_if_near_zero, _flt = engine
    queue = snapshot["stock_queue"]
    quantity = snapshot["qty_after_transaction"]
    value = snapshot["stock_value"]
    if (not 0 <= quantity < 10**6 or not 0 <= value < 10**6
            or (quantity == 0) != (value == 0)
            or _minor_units(quantity, 10**qty_precision) is None
            or _minor_units(value, 10**svd_precision) is None
            or any(not 0 <= q < 10**6 or not 0 <= r < 10**6
                   or _decimal(float(q)) != q or _decimal(float(r)) != r for q, r in queue)
            or (quantity and (not queue or any(q <= 0 or r <= 0 for q, r in queue)))
            or (not quantity and (len(queue) != 1 or queue[0][0] != 0))):
        return None
    fifo = fifo_class([[float(q), float(r)] for q, r in queue])
    total_qty, total_value = fifo.get_total_stock_and_value()
    if (_native_amount(_decimal(total_qty), qty_precision, round_native) != quantity
            or _native_amount(_decimal(total_value), svd_precision, round_native) != value
            or (quantity and snapshot["valuation_rate"] <= 0)):
        return None
    return quantity, value, queue


def _stock_transition(baseline, quantity, rate, *, qty_precision, svd_precision, round_native):
    """Apply the pinned native inbound transition to one reconciled baseline.

    Mirrors ``StockLedgerEntry.update_queue_values`` ordering: FIFO add, value
    delta, then the native precision clamps. Returns the expected voucher-row
    position and value difference, or None when native cannot be reproduced.
    """
    engine = _native_fifo()
    if engine is None:
        return None
    fifo_class, round_off_if_near_zero, flt = engine
    previous_qty, previous_value, queue = baseline
    qty_after = round_off_if_near_zero(float(previous_qty) + float(quantity))
    fifo = fifo_class([[float(bin_qty), float(bin_rate)] for bin_qty, bin_rate in queue])
    _previous_qty, previous_total = fifo.get_total_stock_and_value()
    fifo.add_stock(qty=float(quantity), rate=float(rate))
    _quantity, total = fifo.get_total_stock_and_value()
    value = round_off_if_near_zero(float(previous_value) + (total - previous_total))
    value = flt(value, svd_precision)
    if not flt(qty_after, qty_precision):
        return None  # an inbound line cannot leave the pair at zero quantity
    qty_after = flt(qty_after, qty_precision)
    difference = _native_amount(Decimal(repr(value - float(previous_value))), svd_precision,
                                round_native)
    total_qty = _native_amount(Decimal(repr(qty_after)), qty_precision, round_native)
    stock_value = _native_amount(Decimal(repr(value)), svd_precision, round_native)
    bins = tuple((Decimal(repr(float(bin_qty))), Decimal(repr(float(bin_rate))))
                 for bin_qty, bin_rate in fifo.state)
    if not difference or difference <= 0 or not 0 < stock_value < 10**6 or not 0 < total_qty < 10**6:
        return None
    return difference, total_qty, stock_value, bins


def _bundle_transition(baseline, qty, rate, parts, scale, batchwise, *, qty_precision, svd_precision, round_native):
    """Native inward bundle path: sum split amounts; optionally append split queues."""
    engine = _native_fifo()
    if engine is None:
        return None
    _, near_zero, flt = engine
    previous_qty, previous_value, queue = baseline
    layers = tuple((Decimal(part[2]) / scale, rate) for part in parts)
    # calculate_qty_and_amount accumulates in idx order, with ordinary float addition.
    amount = 0.0
    for layer_qty, layer_rate in layers:
        amount += float(layer_qty) * float(layer_rate)
    value = flt(near_zero(float(previous_value) + amount), svd_precision)
    qty_after = flt(float(previous_qty) + flt(float(qty), qty_precision), qty_precision)
    value, qty_after = _decimal(value), _decimal(qty_after)
    if not 0 < value < 10**6 or not 0 < qty_after < 10**6:
        return None
    difference = _native_amount(value - previous_value, svd_precision, round_native)
    return difference, qty_after, value, queue if batchwise else queue + layers


def _tracked_repeat_baseline(frappe, exact, previous, *, qty_precision, svd_precision, gl_precision,
                             rate_precision, round_native, for_update, strict_read):
    # Anchor only a clean, pure inward predecessor. Outward/mixed or legacy
    # bundle histories need separate proofs; an empty queue does not imply zero stock.
    if (previous["voucher_type"] != "Purchase Receipt" or not previous["serial_and_batch_bundle"]
            or previous["actual_qty"] <= 0 or previous["incoming_rate"] <= 0):
        return None
    item, warehouse, company = (previous[key] for key in ("item_code", "warehouse", "company"))
    from erpnext.stock.utils import is_serial_no_wise_valuation_disabled

    if is_serial_no_wise_valuation_disabled(item):
        return None  # Stock ledger would use a different valuation path.
    opening = read_stock_predecessor(
        frappe, item, warehouse, before=(previous["posting_datetime"], previous["creation"]), for_update=for_update,
    )
    batchwise = int(not previous["stock_queue"])
    if (batchwise and frappe.db.get_single_value("Stock Settings", "do_not_use_batchwise_valuation") not in (None, 0)):
        return None
    baseline = (Decimal(0), Decimal(0), ())
    if opening is not None:
        if ((opening["company"], opening["stock_uom"]) != (company, previous["stock_uom"])
                or opening["batch_no"] or opening["serial_no"] or not opening["serial_and_batch_bundle"]):
            return None
        if batchwise:
            qty, value = (opening[key] for key in ("qty_after_transaction", "stock_value"))
            if (opening["stock_queue"] or not 0 <= qty < 10**6 or not 0 <= value < 10**6
                    or (qty == 0) != (value == 0) or _minor_units(qty, 10**qty_precision) is None
                    or _minor_units(value, 10**svd_precision) is None):
                return None
            baseline = (qty, value, ())
        else:
            baseline = _predecessor_baseline(opening, qty_precision=qty_precision, svd_precision=svd_precision,
                                              round_native=round_native)
            if baseline is None:
                return None
    qty, rate = (previous[key] for key in ("actual_qty", "incoming_rate"))
    if max(qty, rate) >= 10**6 or _minor_units(qty, 10**qty_precision) is None or _minor_units(rate, 10**rate_precision) is None:
        return None
    scale = 10**max(qty_precision, rate_precision)
    verified = _posting_bundle(
        frappe, exact, previous["serial_and_batch_bundle"], company=company, warehouse=warehouse,
        voucher=previous["voucher_no"], line_id=previous["voucher_detail_no"], item=item,
        posted=True, for_update=for_update, rate=rate, qty_units=_minor_units(qty, scale),
        rate_units=_minor_units(rate, scale), scale=scale, precisions=(svd_precision, gl_precision),
        posting_date=previous["posting_datetime"][:10], initial_queue=baseline[2], batchwise=batchwise,
        strict_read=strict_read, posting_datetime=previous["posting_datetime"],
    )
    if verified is None:
        return None
    replay = _bundle_transition(baseline, qty, rate, verified[0], scale, batchwise,
                                qty_precision=qty_precision, svd_precision=svd_precision, round_native=round_native)
    if replay != tuple(previous[key] for key in
                       ("stock_value_difference", "qty_after_transaction", "stock_value", "stock_queue")):
        return None
    return replay[1:], batchwise, (opening, verified)


def _posted_positions(frappe, name, company, warehouse, rows, cutoff, *, for_update):
    """Read voucher identities/order only; no target valuation can seed a proof."""
    fields = ("name", "item_code", "warehouse", "company", "voucher_detail_no",
              "posting_datetime", "creation", "is_cancelled")
    stock = frappe.db.get_values(
        "Stock Ledger Entry", {"voucher_type": "Purchase Receipt", "voucher_no": name},
        fields, as_dict=True, limit=len(rows) + 1, for_update=for_update,
    )
    if len(stock) != len(rows):
        return None
    wanted = {row.get("name"): row.get("item_code") for row in rows}
    positions, seen_names, order_keys = {}, set(), set()
    for row in stock:
        detail, item, sle = (row.get(field) for field in ("voucher_detail_no", "item_code", "name"))
        if (detail not in wanted or wanted.pop(detail) != item
                or row.get("company") != company or row.get("warehouse") != warehouse
                or row.get("is_cancelled") != 0 or not isinstance(sle, str) or not sle or sle in seen_names):
            return None
        position = (_stamp(row.get("posting_datetime")), _stamp(row.get("creation")))
        key = (item, *position)
        if (position[0] != cutoff or key in order_keys
                or not stock_position_is_unique(frappe, item, warehouse, position, sle, for_update=for_update)):
            return None
        order_keys.add(key)
        seen_names.add(sle)
        if item not in positions or position < positions[item]:
            positions[item] = position
    return positions


def _receipt_cutoff(frappe, posting_date, posting_time):
    try:
        return _stamp(frappe.utils.get_datetime(f"{posting_date} {posting_time}"))
    except (ValueError, TypeError, OverflowError):
        raise StockPredecessorUnavailable("receipt posting time is invalid") from None


def delivery_posting_expectations(frappe, doc, *, for_update=False, posted=False):
    """Return independent kwargs and immutable JSON context for reviewed native PR.

    Unlocked draft observation is advisory until the caller recomputes and compares
    the signed snapshot under the receipt lock. Check posted exact readback separately
    and roll back any mismatch. Native submit owns stock concurrency. Recovery
    uses current verified configuration and earlier history only, not current Bin
    or this voucher's SLE/GL amounts. A draft repeat proves the same native
    transition from the read-only predecessor instead, and carries the internal
    ``stock_transitions`` block. Unsupported proof returns None. Only the
    unlocked posted read distinguishes an unprovable ledger position/state
    with StockPredecessorUnavailable.
    """
    name, company, currency, warehouse = (
        doc.get(field) for field in ("name", "company", "currency", "set_warehouse")
    )
    rows, today = doc.get("items"), frappe.utils.nowdate()
    posting_date = str(doc.get("posting_date") or "")
    if (doc.doctype != "Purchase Receipt" or doc.get("docstatus") != int(posted)
            or not all(isinstance(value, str) and value.strip()
                       for value in (name, company, currency, warehouse))
            or not 1 <= len(rows or ()) <= 50 or _decimal(doc.get("conversion_rate")) != 1
            or not posting_date or posting_date > today or (not posted and posting_date != today)
            or any(doc.get(field) for field in (
                "set_posting_time", "project", "finance_book", "is_return", "is_internal_supplier",
                "inter_company_reference", "is_subcontracted", "supplied_items", "set_from_warehouse",
                "rejected_warehouse", "taxes", "taxes_and_charges", "rounding_adjustment",
                "base_rounding_adjustment",
            ))):
        return None
    center = posting_cost_center(doc)
    if center is None:
        return None
    boundary = _posting_boundary(frappe)
    if boundary is None:
        return None
    historical = posted and not for_update

    def unproved_history():
        if historical:
            raise StockPredecessorUnavailable("posted stock history could not be verified")
        return None

    cutoff, positions = None, None
    if posted:
        try:
            cutoff = _receipt_cutoff(frappe, posting_date, doc.get("posting_time"))
            positions = _posted_positions(frappe, name, company, warehouse, rows, cutoff, for_update=for_update)
        except StockPredecessorUnavailable:
            return unproved_history()
        if positions is None:
            return unproved_history()

    db = frappe.db

    def exact(doctype, key, fields):
        row = db.get_value(doctype, key, fields, as_dict=True)
        return row if row is not None and all(field in row for field in fields) else None

    company_row = exact("Company", company, ("default_currency", "enable_perpetual_inventory",
                                            "enable_item_wise_inventory_account", "valuation_method"))
    if (not company_row or company_row["default_currency"] != currency
            or company_row["enable_perpetual_inventory"] != 1
            or company_row["enable_item_wise_inventory_account"] != 0):
        return None
    for doctype, key in (("Warehouse", warehouse), ("Cost Center", center)):
        row = exact(doctype, key, ("company", "is_group", "disabled"))
        if not row or (row["company"], row["is_group"], row["disabled"]) != (company, 0, 0):
            return None
    if (frappe.get_hooks("update_gl_dict_with_app_based_fields")
            or db.get_single_value("Accounts Settings", "book_stock_expense_gl_entries") not in (None, 0)
            or db.exists("Accounting Dimension", {"disabled": 0})
            or db.exists("Inventory Dimension", {})
            or db.exists("Cost Center Allocation", {
                "docstatus": 1, "company": company, "main_cost_center": center,
                "valid_from": ("<=", posting_date),
             })):
        return None
    if db.exists("Repost Item Valuation", {
        "company": company, "docstatus": 1, "status": ("in", ("Queued", "In Progress", "Failed")),
    }):
        return unproved_history()

    stock = doc.get_company_default("default_inventory_account", ignore_validation=True)
    received = doc.get_company_default("stock_received_but_not_billed", ignore_validation=True)
    if not stock or not received or stock == received:
        return None
    for account, kind in ((stock, "Stock"), (received, "Stock Received But Not Billed")):
        row = exact("Account", account, ("company", "account_currency", "is_group", "disabled", "account_type"))
        if not row or (row["company"], row["account_currency"], row["is_group"],
                       row["disabled"], row["account_type"]) != (company, currency, 0, 0, kind):
            return None
    accounts = doc.get_inventory_account_map()
    precision = _posting_precision(frappe, currency)
    if precision is None:
        return None
    svd_precision, gl_precision, rate_precision, round_native = precision
    raw_qty_precision = db.get_default("float_precision")
    if raw_qty_precision not in (None, "") and not str(raw_qty_precision).isdecimal():
        return None
    qty_precision = int(raw_qty_precision or 0) or 2  # stock_ledger.set_precision()
    if not all(type(p) is int and 0 <= p <= 9 for p in (qty_precision, svd_precision, gl_precision, rate_precision)):
        return None

    snapshot, items, revisions = [], {}, []
    predecessors, tracked_baselines, transitions = {}, {}, {}
    tracked_items = set()
    base_net_precision = None
    stock_items = [row.get("item_code") for row in rows]
    if not all(isinstance(item, str) and item.strip() for item in stock_items):
        return None
    try:
        # One warehouse per voucher. Acquire current tail locks in pair order
        # without changing native line/child order in the signed review.
        stock_tails = {
            item: read_stock_predecessor(
                frappe, item, warehouse, before=positions[item] if posted else None, for_update=for_update,
            )
            for item in sorted(set(stock_items))
        }
    except StockPredecessorUnavailable:
        return unproved_history()
    # Stay on an exact binary lattice throughout FIFO queue addition and native
    # stock-value subtraction (including repeated rows), not a float simulation.
    binary_scale, bound = 4096, 10**12
    qty_units_total = value_units_total = 0
    for row in rows:
        detail, item, uom = (row.get(field) for field in ("name", "item_code", "stock_uom"))
        if (not all(isinstance(value, str) and value.strip() for value in (detail, item, uom))
                or (row.get("parent"), row.get("parenttype"), row.get("parentfield")) != (name, doc.doctype, "items")
                or (row.get("warehouse"), row.get("uom")) != (warehouse, uom)
                or _decimal(row.get("conversion_factor")) != 1
                or any(row.get(field) for field in (
                    "batch_no", "serial_no", "project", "finance_book",
                    "from_warehouse", "rejected_warehouse", "rejected_qty", "is_fixed_asset",
                    "is_free_item", "allow_zero_valuation_rate", "landed_cost_voucher_amount",
                    "item_tax_amount", "purchase_order", "purchase_order_item", "purchase_invoice",
                    "purchase_invoice_item", "amount_difference_with_purchase_invoice", "rm_supp_cost",
                ))):
            return None
        account = doc.get_inventory_account_dict(row, accounts, raise_error=False)
        if not account or (account.get("account"), account.get("account_currency")) != (stock, currency):
            return None
        if item not in items:
            item_row = exact("Item", item, ("stock_uom", "is_stock_item", "has_batch_no", "has_serial_no",
                                            "disabled", "valuation_method", "is_fixed_asset"))
            if (not item_row or (item_row["is_stock_item"], item_row["has_serial_no"],
                                 item_row["disabled"], item_row["is_fixed_asset"]) != (1, 0, 0, 0)
                    or item_row["has_batch_no"] not in (0, 1)
                    or (item_row["valuation_method"] or company_row["valuation_method"]) != "FIFO"):
                return None
            scope = {"item_code": item, "warehouse": warehouse}
            predecessor = stock_tails[item]
            try:
                if predecessor is not None and not posted:
                    # The native controller refreshes time on submit. Use the
                    # current clock here; check the persisted time again after submit.
                    if predecessor["posting_datetime"] >= _receipt_cutoff(
                        frappe, today, frappe.utils.nowtime(),
                    ):
                        return None
            except StockPredecessorUnavailable:
                return unproved_history()
            if predecessor is not None and (
                (predecessor["voucher_type"], predecessor["voucher_no"]) == (doc.doctype, name)
                or (predecessor["company"], predecessor["stock_uom"]) != (company, uom)
                or predecessor["serial_no"] or predecessor["batch_no"]
            ):
                return unproved_history()
            if predecessor is None:
                if posted:
                    # Earlier rows are covered by the cursor. First inward also
                    # excludes foreign rows later in the same native time bucket.
                    same_time = dict(scope, is_cancelled=0, posting_datetime=cutoff)
                    foreign = (dict(same_time, voucher_no=("!=", name)),
                               dict(same_time, voucher_no=name, voucher_type=("!=", doc.doctype)))
                    if any(db.get_values("Stock Ledger Entry", filters, ("name",), as_dict=True,
                                         limit=1, for_update=for_update) for filters in foreign):
                        return unproved_history()
                else:
                    bin_row = db.get_value("Bin", scope, ("actual_qty",), as_dict=True)
                    if bin_row is not None and _decimal(bin_row.get("actual_qty")) != 0:
                        return None
            items[item] = item_row["stock_uom"], item_row["has_batch_no"], predecessor
        native_uom, tracked, predecessor = items[item]
        if native_uom != uom:
            return None
        qty, rate, value = (_decimal(row.get(field)) for field in
                            ("stock_qty", "valuation_rate", "base_net_amount"))
        if (any(part is None or not 0 < part < bound for part in (qty, rate, value))
                or any(_decimal(row.get(field)) != qty for field in ("qty", "received_qty"))
                or _minor_units(qty, 10**qty_precision) is None or _minor_units(rate, 10**rate_precision) is None):
            return None
        scale, batchwise, initial_queue = binary_scale, None, ()
        if predecessor is None:
            qty_units, rate_units, value_units = (_minor_units(part, binary_scale) for part in (qty, rate, value))
            if (None in (qty_units, rate_units, value_units)
                    or qty_units * rate_units != value_units * binary_scale
                    or any(_minor_units(value, 10**p) is None for p in (svd_precision, gl_precision))):
                return None
            qty_units_total += qty_units
            value_units_total += value_units
            if max(qty_units_total, value_units_total) >= bound * binary_scale:
                return None
        else:
            # Same-voucher repeat ordering and legacy histories are not proven.
            if (item in predecessors or max(qty, rate, value) >= 10**6
                    or bool(tracked) != bool(predecessor["serial_and_batch_bundle"])):
                return unproved_history()
            from erpnext.stock.utils import get_valuation_method

            if get_valuation_method(item, company) != "FIFO":
                return None
            predecessors[item] = predecessor
            if tracked:
                try:
                    verified = _tracked_repeat_baseline(
                        frappe, exact, predecessor, qty_precision=qty_precision, svd_precision=svd_precision,
                        gl_precision=gl_precision, rate_precision=rate_precision, round_native=round_native,
                        for_update=for_update, strict_read=posted,
                    )
                except StockPredecessorUnavailable:
                    return unproved_history()
                if verified is None:
                    return unproved_history()
                baseline, batchwise, tracked_baselines[item] = verified
                initial_queue = baseline[2]
            else:
                baseline = _predecessor_baseline(
                    predecessor, qty_precision=qty_precision, svd_precision=svd_precision, round_native=round_native,
                )
                if baseline is None:
                    return unproved_history()
            scale = 10**max(qty_precision, rate_precision, svd_precision, gl_precision)
            qty_units, rate_units, value_units = (_minor_units(part, scale) for part in (qty, rate, value))
            if None in (qty_units, rate_units, value_units):
                return None
        line_precision = row.precision("base_net_amount")
        if type(line_precision) is not int or (base_net_precision is not None and line_precision != base_net_precision):
            return None
        base_net_precision = line_precision
        bundle = row.get("serial_and_batch_bundle") or None
        parts = ()
        if tracked:
            # Same-voucher cross-bundle SLE queue ordering is not proven.
            if item in tracked_items or not isinstance(bundle, str) or not bundle:
                return None
            parts = _posting_bundle(
                frappe, exact, bundle, company=company, warehouse=warehouse, voucher=name,
                line_id=detail, item=item, posted=posted, for_update=for_update, rate=rate,
                qty_units=qty_units, rate_units=rate_units, scale=scale,
                precisions=(svd_precision, gl_precision), posting_date=posting_date,
                initial_queue=initial_queue, batchwise=batchwise, strict_read=posted,
                posting_datetime=cutoff,
            )
            if parts is None:
                return unproved_history()
            tracked_items.add(item)
        elif bundle is not None:
            return None
        if predecessor is not None:
            if tracked:
                transition = _bundle_transition(
                    baseline, qty, rate, parts[0], scale, batchwise, qty_precision=qty_precision,
                    svd_precision=svd_precision, round_native=round_native,
                )
            else:
                transition = _stock_transition(
                    baseline, qty, rate, qty_precision=qty_precision, svd_precision=svd_precision, round_native=round_native,
                )
            if transition is None or transition[0] != value or _minor_units(value, 10**gl_precision) is None:
                return unproved_history()  # No divisional loss or round-off adjustment is proven.
            transitions[detail] = (item, warehouse, qty, rate, *transition)
        snapshot.append(dict(line_id=detail, item_code=item, warehouse=warehouse, stock_uom=uom, stock_qty=qty,
                             valuation_rate=rate, base_net_amount=value, bundle=bundle, conversion_factor=1,
                             merge_group={"cost_center": center}))
        revisions.append((detail, item, uom, qty_units, rate_units, value_units, bundle, parts))

    expected = _derive_posting_expectations(
        snapshot, voucher_no=name, company=company, warehouse=warehouse, stock_account=stock,
        received_account=received, cost_center=center, conversion_rate=1, svd_precision=svd_precision,
        base_net_precision=base_net_precision, gl_precision=gl_precision, round_native=round_native,
    )
    if expected is None:
        return None
    context = (
        ("profile", "fifo-repeat-inward-v1" if transitions else "fifo-first-inward-v1"),
        ("native_boundary", boundary),
        ("company", company), ("voucher", name), ("posting_date", posting_date),
        ("currency", currency), ("warehouse", warehouse),
        ("stock_account", stock), ("received_account", received), ("cost_center", center),
        ("valuation_method", "FIFO"), ("stock_qty_precision", qty_precision), ("svd_precision", svd_precision),
        ("base_net_precision", base_net_precision), ("gl_precision", gl_precision),
        ("incoming_rate_precision", rate_precision), ("native_lines", tuple(revisions)),
    )
    if transitions:
        # Keep the accounting verifier; require its independent line amounts
        # to agree exactly with the native predecessor-derived deltas.
        if any(expected["lines"][detail][-1] != transition[4] for detail, transition in transitions.items()):
            return None
        context += (
            ("stock_predecessors", tuple((item, warehouse, previous) for item, previous in predecessors.items())),
            ("tracked_baselines", tuple(tracked_baselines.items())),
            ("stock_transitions", tuple(transitions.items())),
        )
        expected = expected | {"stock_transitions": MappingProxyType(transitions)}
    return MappingProxyType(expected | {"cost_center": center}), context


def allocate_bundle(frappe, doc, line, entries, warehouse, *, bundle=None):
    if bundle is not None:
        # Native controller save uses the current actor's permissions, unlike
        # the ERPNext selector helper's update branch.
        bundle.voucher_detail_no = line.get("name")
        bundle.set("entries", [])
        for entry in entries:
            bundle.append("entries", {**entry, "warehouse": warehouse})
        bundle.save()
        return bundle

    from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
        add_serial_batch_ledgers,
    )

    # New bundle only. Never pass a client-supplied or existing bundle ID.
    return add_serial_batch_ledgers(
        entries=entries,
        child_row=frappe._dict(parenttype="Purchase Receipt", item_code=line.get("item_code")),
        doc=frappe._dict(doctype="Purchase Receipt", company=doc.get("company"),
                         posting_date=doc.get("posting_date"), posting_time=doc.get("posting_time")),
        warehouse=warehouse,
    )


def select_link(doctype, txt, filters, page_length):
    """Native link-selector scope; separate from a document read permission."""
    from frappe.desk.search import search_widget

    # Do not invoke the whitelisted link RPC's HTTP cache decorator.
    return search_widget(doctype=doctype, txt=txt, filters=filters, page_length=page_length,
                         reference_doctype="Purchase Receipt")


def supplier_with_defaults(frappe):
    return frappe.new_doc("Supplier")


def insert_supplier(doc):
    return doc.insert()
