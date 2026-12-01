"""Native Purchase Receipt and Supplier lifecycle calls; the request owns the transaction."""

import json
from decimal import Context, Decimal
from types import MappingProxyType

from clinic_ui.endpoints.delivery_receipt_posting import (
    _decimal,
    _derive_posting_expectations,
    _minor_units,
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
        (*scope, "posting_datetime", "item_code", "warehouse", "stock_uom", "actual_qty", "incoming_rate",
         "serial_and_batch_bundle", "batch_no", "serial_no", "stock_value_difference"),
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
                    posted, for_update, rate, qty_units, rate_units, scale, precisions, posting_date):
    """Validate a previously authorized native inward batch allocation; do not price from it."""
    try:
        bundle = frappe.get_doc("Serial and Batch Bundle", bundle_name, for_update=for_update)
    except (frappe.DoesNotExistError, frappe.PermissionError):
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
    parts, queue, batches, names, total = [], [], set(), set(), 0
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
        if posted:
            queued = batch_row["use_batchwise_valuation"] == 0
            if queued:
                # No earlier active SLE and only one bundle per item in this profile.
                # Queue starts empty; native appends each non-batchwise entry in order.
                queue.append((Context(prec=32).divide(Decimal(units), Decimal(scale)), rate))
            if not _posting_queue_matches(entry.get("stock_queue"), queue if queued else ()):
                return None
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


def delivery_posting_expectations(frappe, doc, *, for_update=False, posted=False):
    """Return independent kwargs and immutable JSON context for reviewed native PR.

    Unlocked draft observation is advisory until the caller recomputes and compares
    the signed snapshot under the receipt lock. Check posted exact readback separately
    and roll back any mismatch. Native submit owns stock concurrency. Recovery
    uses current verified configuration and earlier history only, not current Bin
    or this voucher's SLE/GL amounts. Unsupported proof returns None.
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
    try:
        cutoff = frappe.utils.get_datetime(f'{posting_date} {doc.get("posting_time")}') if posted else None
    except (ValueError, TypeError, OverflowError):
        return None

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
            })
            or db.exists("Repost Item Valuation", {
                "company": company, "docstatus": 1, "status": ("in", ("Queued", "In Progress", "Failed")),
            })):
        return None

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
    tracked_items = set()
    base_net_precision = None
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
            previous = dict(scope, is_cancelled=0)
            if posted:
                previous["posting_datetime"] = ("<=", cutoff)
                filters = (dict(previous, voucher_no=("!=", name)),
                           dict(previous, voucher_no=name, voucher_type=("!=", doc.doctype)))
            else:
                filters = (previous,)
            if any(db.get_values("Stock Ledger Entry", filter_set, ("name",),
                                 as_dict=True, limit=1, for_update=for_update) for filter_set in filters):
                return None
            if not posted:
                bin_row = db.get_value("Bin", scope, ("actual_qty",), as_dict=True)
                if bin_row is not None and _decimal(bin_row.get("actual_qty")) != 0:
                    return None
            items[item] = item_row["stock_uom"], item_row["has_batch_no"]
        native_uom, tracked = items[item]
        if native_uom != uom:
            return None
        qty, rate, value = (_decimal(row.get(field)) for field in
                            ("stock_qty", "valuation_rate", "base_net_amount"))
        if (any(part is None or not 0 < part < bound for part in (qty, rate, value))
                or any(_decimal(row.get(field)) != qty for field in ("qty", "received_qty"))
                or _minor_units(qty, 10**qty_precision) is None or _minor_units(rate, 10**rate_precision) is None):
            return None
        qty_units, rate_units, value_units = (_minor_units(part, binary_scale) for part in (qty, rate, value))
        if (None in (qty_units, rate_units, value_units) or qty_units * rate_units != value_units * binary_scale
                or any(_minor_units(value, 10**p) is None for p in (svd_precision, gl_precision))):
            return None
        qty_units_total += qty_units
        value_units_total += value_units
        if max(qty_units_total, value_units_total) >= bound * binary_scale:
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
                qty_units=qty_units, rate_units=rate_units, scale=binary_scale,
                precisions=(svd_precision, gl_precision), posting_date=posting_date,
            )
            if parts is None:
                return None
            tracked_items.add(item)
        elif bundle is not None:
            return None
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
        ("profile", "fifo-first-inward-v1"), ("native_boundary", boundary),
        ("company", company), ("voucher", name), ("posting_date", posting_date),
        ("currency", currency), ("warehouse", warehouse),
        ("stock_account", stock), ("received_account", received), ("cost_center", center),
        ("valuation_method", "FIFO"), ("stock_qty_precision", qty_precision), ("svd_precision", svd_precision),
        ("base_net_precision", base_net_precision), ("gl_precision", gl_precision),
        ("incoming_rate_precision", rate_precision), ("native_lines", tuple(revisions)),
    )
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
