"""Payload validation and exact draft review for native delivery receipts."""

import hashlib
import hmac
import json
import re
from datetime import date, datetime, time
from fractions import Fraction

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import common, purchase_receipts as receipts
from clinic_ui.endpoints.purchase_receipts import DELIVERY_KEY, _finite_positive, _invalid

MAX_ITEMS = 50
MAX_IDENTIFIER_LENGTH = 140
ITEM_FIELDS = {"line_id", "item_code", "qty", "rate", "lots"}
BUNDLE_OWNERS = ("voucher_no", "voucher_detail_no")
VERSION_PATTERN = re.compile(r"[0-9a-f]{64}")
DRAFT_ENABLED_KEY = "clinic_ui_delivery_receipt_draft_enabled"


def _draft_enabled(gateway):
    return gateway.setting(DRAFT_ENABLED_KEY) is True


def _authorize_delivery(gateway, csrf_token):
    if not _draft_enabled(gateway):
        common.begin(gateway)
        gateway.deny()
    frappe, signing_key = receipts._authorize(gateway, csrf_token, signed_lots=True)
    if not frappe.has_permission(receipts.RECEIPT, ptype="create"):
        gateway.deny()
    return frappe, signing_key


def _identifier(value):
    return (type(value) is str and is_wire_safe_text(value, MAX_IDENTIFIER_LENGTH)
            and len(value.encode("utf-16-le")) // 2 <= MAX_IDENTIFIER_LENGTH)


def _delivery_lots(frappe, lots, qty):
    if type(lots) is not list or len(lots) > receipts.LOT_MAX_ENTRIES:
        _invalid(frappe)
    entries, seen = [], set()
    for lot in lots:
        if type(lot) is not dict or set(lot) != {"batch_no", "qty"}:
            _invalid(frappe)
        batch, amount = lot["batch_no"], lot["qty"]
        if not _identifier(batch) or not _finite_positive(amount) or batch in seen:
            _invalid(frappe)
        seen.add(batch)
        entries.append({"batch_no": batch, "qty": amount})
    # Decimal arithmetic depends on context precision; compare exact decimal inputs.
    if entries and sum(Fraction(str(lot["qty"])) for lot in entries) != Fraction(str(qty)):
        _invalid(frappe)
    return entries


def _delivery_payload(frappe, payload, *, edit):
    required = {*DELIVERY_KEY, "warehouse", "items"} | ({"name", "version"} if edit else set())
    if type(payload) is not dict or set(payload) != required:
        _invalid(frappe)
    identifiers = (*DELIVERY_KEY, "warehouse", "name") if edit else (*DELIVERY_KEY, "warehouse")
    if not all(_identifier(payload[field]) for field in identifiers):
        _invalid(frappe)
    if edit and (type(payload["version"]) is not str or not VERSION_PATTERN.fullmatch(payload["version"])):
        _invalid(frappe)

    rows = payload["items"]
    if type(rows) is not list or not 1 <= len(rows) <= MAX_ITEMS:
        _invalid(frappe)
    items, seen = [], set()
    for row in rows:
        if type(row) is not dict or set(row) != ITEM_FIELDS:
            _invalid(frappe)
        line_id, item_code, qty, rate, lots = (row[field] for field in ("line_id", "item_code", "qty", "rate", "lots"))
        if line_id is not None:
            if not edit or not _identifier(line_id) or line_id in seen:
                _invalid(frappe)
            seen.add(line_id)
        if not _identifier(item_code) or not _finite_positive(qty) or not _finite_positive(rate):
            _invalid(frappe)

        # Empty here describes payload shape only; saving requires native state checks.
        entries = _delivery_lots(frappe, lots, qty)
        items.append({"line_id": line_id, "item_code": item_code, "qty": qty, "rate": rate, "lots": entries})

    return {
        "key": {field: payload[field] for field in DELIVERY_KEY},
        "warehouse": payload["warehouse"],
        "items": items,
        **({"name": payload["name"], "version": payload["version"]} if edit else {}),
    }


def _review_item(gateway, item_code, stock_uom=None):
    frappe = gateway.frappe
    receipts._require_choice(gateway, "Item", item_code)
    try:
        item = frappe.get_doc("Item", item_code)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        gateway.deny()
    receipts._require_doc_permission(gateway, "Item", item, "read")
    receipts._require_lot_fields(gateway, item.meta, item.get_permlevel_access("read"),
                                 (*receipts.LOT_ITEM_FILTERS, "stock_uom", "taxes"))
    tracked = item.get("has_batch_no") or 0
    native_uom = item.get("stock_uom")
    if (item.get("name") != item_code or not _identifier(native_uom)
            or (stock_uom is not None and native_uom != stock_uom)
            or tracked not in (0, 1) or item.get("taxes")
            or any((item.get(field) or 0) != value
                   for field, value in receipts.LOT_ITEM_FILTERS.items() if field != "has_batch_no")):
        _invalid(frappe)
    return bool(tracked), native_uom


def _delivery_visible(gateway, doc):
    frappe = gateway.frappe
    receipts._lot_visible(gateway, doc)
    access = doc.get_permlevel_access("read")
    header_excluded = tuple(field for field in receipts.HEADER_EXCLUDED if doc.meta.get_field(field) is not None)
    line_meta = frappe.get_meta(receipts.LINE)
    line_excluded = tuple(field for field in receipts.LOT_LINE_EXCLUDED if line_meta.get_field(field) is not None)
    receipts._require_lot_fields(
        gateway, doc.meta, access,
        ("set_warehouse", "conversion_rate", "total_qty", "total", "base_total", "base_net_total",
         "base_grand_total", *header_excluded),
    )
    receipts._require_lot_fields(gateway, line_meta, access, ("item_tax_rate", *line_excluded), receipts.RECEIPT)
    return header_excluded, line_excluded


def _delivery_review(gateway, doc, signing_key, *, source, creating=False, edit_state=None, lock=False,
                     verify_bundle_time=False):
    frappe = gateway.frappe
    editing = edit_state is not None
    current_read = {"for_update": True} if editing and lock else {}
    header_excluded, line_excluded = _delivery_visible(gateway, doc)
    rows = doc.get("items")
    key = {field: doc.get(field) for field in DELIVERY_KEY}
    name, currency = doc.get("name"), doc.get("currency")
    posting_date = str(doc.get("posting_date") or "")
    try:
        canonical_date = date.fromisoformat(posting_date).isoformat()
    except ValueError:
        _invalid(frappe)
    if (doc.get("docstatus") != 0 or not 1 <= len(rows or ()) <= MAX_ITEMS
            or not _identifier(name) or not doc.get("modified") or posting_date != canonical_date
            or not all(_identifier(value) for value in key.values())
            or not receipts._currency(currency) or doc.get("conversion_rate") != 1
            or any(doc.get(field) for field in header_excluded)):
        _invalid(frappe)

    warehouse = rows[0].get("warehouse")
    if not _identifier(warehouse) or doc.get("set_warehouse") not in (None, "", warehouse):
        _invalid(frappe)
    receipts._require_choice(gateway, "Company", key["company"])
    receipts._require_choice(gateway, "Supplier", key["supplier"], **receipts.SUPPLIER_FILTERS)
    receipts._require_choice(gateway, "Warehouse", warehouse, company=key["company"], is_group=0, disabled=0)
    if currency != receipts._company_currency(frappe, key["company"]):
        _invalid(frappe)

    metadata = _lot_edit_metadata(gateway, doc, header_excluded, line_excluded) if editing else None
    expected_bundle_time = (datetime.fromisoformat(f"{posting_date} {metadata[0]}")
                            if verify_bundle_time else None)
    items, bundle_versions, seen = [], [], set()
    amounts = []
    for row in rows:
        if (row.get("parent") != name or row.get("parenttype") != receipts.RECEIPT
                or row.get("parentfield") != "items"
                or not frappe.has_permission(receipts.LINE, ptype="read", doc=row)):
            gateway.deny()
        line_id, item_code, stock_uom = (row.get(field) for field in ("name", "item_code", "stock_uom"))
        qty, rate, amount = (row.get(field) for field in ("qty", "rate", "net_amount"))
        if (not all(_identifier(value) for value in (line_id, item_code, stock_uom))
                or line_id in seen or row.get("warehouse") != warehouse
                or row.get("uom") != stock_uom or row.get("conversion_factor") != 1
                or any(row.get(field) for field in (*line_excluded, *receipts.LOT_PO_FIELDS))
                or row.get("item_tax_rate") not in (None, "", "{}")
                or not all(_finite_positive(value) for value in (qty, rate, amount))
                or not all(receipts._matches(qty, row.get(field)) for field in ("stock_qty", "received_qty"))
                or not receipts._matches(rate, row.get("net_rate"))
                or not receipts._matches(amount, frappe.utils.flt(qty * rate, row.precision("net_amount")))):
            _invalid(frappe)
        seen.add(line_id)
        amounts.append(amount)

        tracked, _ = _review_item(gateway, item_code, stock_uom)
        bundle_name = row.get("serial_and_batch_bundle")
        lots, allocation = [], "not_required"
        if editing:
            # Lock owner slots too: a detached or additional owner-bound bundle
            # makes this receipt unsafe for allocation, even on another row.
            owned = frappe.db.get_values(
                receipts.BUNDLE, {"voucher_type": receipts.RECEIPT, "voucher_detail_no": line_id},
                "name", pluck=True, limit=2, **current_read,
            )
            if owned != ([bundle_name] if bundle_name else []):
                _invalid(frappe)
        if tracked and bundle_name in (None, ""):
            # Reject a still-owned detached bundle; never read or disclose its contents.
            if not editing and frappe.db.get_values(
                receipts.BUNDLE, {"voucher_type": receipts.RECEIPT, "voucher_detail_no": line_id},
                "name", limit=1,
            ):
                _invalid(frappe)
            allocation = "unallocated"
        elif tracked:
            if not _identifier(bundle_name):
                _invalid(frappe)
            bundle = receipts._lot_bundle(gateway, doc, row, lock=creating or lock)
            owners = tuple(bundle.get(field) for field in BUNDLE_OWNERS)
            if (creating or editing) and owners != (name, line_id):
                _invalid(frappe)
            if expected_bundle_time is not None:
                receipts._require_lot_fields(gateway, bundle.meta, bundle.get_permlevel_access("read"),
                                             ("posting_datetime",))
                try:
                    bundle_time = datetime.fromisoformat(str(bundle.get("posting_datetime")))
                except ValueError:
                    _invalid(frappe)
                if bundle_time != expected_bundle_time:
                    _invalid(frappe)
            lots = receipts._lot_allocations(gateway, row, bundle)
            if not bundle.get("modified") or not all(_identifier(lot["batch_no"]) for lot in lots):
                _invalid(frappe)
            bundle_versions.append([line_id, bundle_name, str(bundle.get("modified")), *owners])
            allocation = "allocated"
        elif bundle_name not in (None, ""):
            _invalid(frappe)
        items.append(dict(line_id=line_id, item_code=item_code, stock_uom=stock_uom, qty=qty, rate=rate,
                          allocation_state=allocation, lots=lots))

    total = doc.get("net_total")
    if (not _finite_positive(total)
            or not receipts._matches(total, frappe.utils.flt(sum(amounts), doc.precision("net_total")))
            or not receipts._matches(sum(row["qty"] for row in items), doc.get("total_qty"))
            or not all(receipts._matches(total, doc.get(field)) for field in
                       ("total", "base_total", "base_net_total", "grand_total", "base_grand_total"))
             or any(frappe.db.get_values(
                 doctype, {"voucher_type": receipts.RECEIPT, "voucher_no": name}, "name",
                 limit=1, **current_read,
            ) for doctype in ("Stock Ledger Entry", "GL Entry"))):
        _invalid(frappe)

    result = dict(key, name=name, warehouse=warehouse, currency=currency, posting_date=posting_date,
                  net_total=total, grand_total=doc.get("grand_total"), items=items,
                  docstatus=0, can_save=False, can_submit=False)
    claims = ["clinic-ui-delivery-draft-review-v1", source, frappe.session.user,
              str(doc.get("modified")), bundle_versions, result]
    if editing:
        edit_state.update(metadata=metadata, has_attachments=bool(bundle_versions))
        claims.append(metadata)
    result["version"] = hmac.new(signing_key, json.dumps(
        claims, sort_keys=True, separators=(",", ":"),
    ).encode(), hashlib.sha256).hexdigest()
    return result


def _delivery_status(gateway, payload, csrf_token):
    frappe, signing_key = _authorize_delivery(gateway, csrf_token)
    if type(payload) is not dict or not all(_identifier(value) for value in payload.values()):
        _invalid(frappe)
    if set(payload) == {"name"}:
        result = _delivery_review(gateway, receipts._named(gateway, payload["name"]), signing_key,
                                  source="exact-review")
    elif set(payload) == set(DELIVERY_KEY):
        docs, exact = receipts._delivery_matches(gateway, payload)
        if len(docs) > 1 or not exact:
            return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
        result = (_delivery_review(gateway, docs[0], signing_key, source="delivery-key-recovery")
                  if docs else None)
    else:
        _invalid(frappe)
    gateway.strip_message_channels()
    return result


def _select_exact_doc(gateway, doctype, name):
    frappe = gateway.frappe
    try:
        doc = frappe.get_doc(doctype, name)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        gateway.deny()
    receipts._require_doc_permission(gateway, doctype, doc, "select")
    if doc.get("name") != name:
        gateway.deny()
    return doc


def _delivery_expense_account(gateway, company):
    frappe = gateway.frappe
    # The shared delivery-key guard already checked Company link-list scope.
    # A select-only actor may use a level-zero, unmasked default internally.
    receipts._require_lot_fields(gateway, frappe.get_meta("Company"), (), ("default_expense_account",))
    company_doc = _select_exact_doc(gateway, "Company", company)
    account = company_doc.get("default_expense_account")
    if not _identifier(account):
        _invalid(frappe)
    receipts._require_choice(gateway, "Account", account, company=company,
                             root_type="Expense", is_group=0, disabled=0)
    _select_exact_doc(gateway, "Account", account)
    return account


def _new_delivery_bundles(gateway, doc, items, warehouse):
    frappe = gateway.frappe
    line_meta = frappe.get_meta(receipts.LINE)
    lines = doc.get("items")
    bundles, amounts = [], []
    for line, item in zip(lines, items, strict=True):
        qty, rate, lots = item["qty"], item["rate"], item["lots"]
        receipts._lot_precision(frappe, line, qty, lots)
        amount = frappe.utils.flt(qty * rate, line.precision("net_amount"))
        if frappe.utils.flt(rate, line.precision("rate")) != rate or not _finite_positive(amount):
            _invalid(frappe)
        amounts.append(amount)
        if not lots:
            bundles.append(None)
            continue

        receipts._require_lot_fields(gateway, line_meta, doc.get_permlevel_access("write"),
                                     ("serial_and_batch_bundle",), receipts.RECEIPT)
        receipts._lot_sources(gateway, item["item_code"], lots)
        fields = {
            "voucher_type": receipts.RECEIPT, "item_code": item["item_code"],
            "warehouse": warehouse, "type_of_transaction": "Inward", "is_rejected": 0,
            "company": doc.get("company"),
            "posting_datetime": frappe.utils.get_datetime(
                f'{doc.get("posting_date")} {doc.get("posting_time")}',
            ),
            "entries": [{**lot, "warehouse": warehouse} for lot in lots],
        }
        # Build the same new inward document as the native selector. Insert that
        # exact checked candidate; never enter the selector's update branch.
        bundle = frappe.get_doc({"doctype": receipts.BUNDLE, **fields})
        # Receipt controller attaches owner IDs via db_set; preflight the
        # underlying Bundle write authority instead of relying on that call.
        for permission in ("create", "read", "write"):
            receipts._require_doc_permission(gateway, receipts.BUNDLE, bundle, permission)
        entry_meta = frappe.get_meta(receipts.ENTRY)
        for permission in ("read", "write"):
            access = bundle.get_permlevel_access(permission)
            receipts._require_lot_fields(gateway, bundle.meta, access, (*fields, *BUNDLE_OWNERS))
            entry_fields = ("batch_no", "qty", "warehouse")
            if permission == "read":
                entry_fields += ("serial_no",)
            receipts._require_lot_fields(gateway, entry_meta, access, entry_fields, receipts.BUNDLE)
        for entry, lot in zip(bundle.get("entries"), lots, strict=True):
            if frappe.utils.flt(lot["qty"], entry.precision("qty")) != lot["qty"]:
                _invalid(frappe)
        bundles.append(bundle)
    if not _finite_positive(frappe.utils.flt(sum(amounts), doc.precision("net_total"))):
        _invalid(frappe)
    return bundles


def _save_delivery_draft(gateway, payload, csrf_token):
    """Create only. Native request owns commit and rollback."""
    frappe, signing_key = _authorize_delivery(gateway, csrf_token)
    parsed = _delivery_payload(frappe, payload, edit=False)
    if not receipts._lot_settings_supported(frappe):
        _invalid(frappe)
    key, warehouse, items = parsed["key"], parsed["warehouse"], parsed["items"]
    matches, exact = receipts._delivery_matches(gateway, key, lock=True)
    if matches or not exact:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    account = _delivery_expense_account(gateway, key["company"])
    currency = receipts._company_currency(frappe, key["company"])
    if not receipts._currency(currency):
        _invalid(frappe)
    receipts._lot_write_context(gateway, key["company"], key["supplier"], warehouse, currency)
    posting_date, posting_time = frappe.utils.nowdate(), frappe.utils.nowtime()
    stock_uoms, row_fields = [], []
    for item in items:
        tracked, stock_uom = _review_item(gateway, item["item_code"])
        if not tracked and item["lots"]:
            _invalid(frappe)
        stock_uoms.append(stock_uom)
        row_fields.append(dict(item_code=item["item_code"], uom=stock_uom, stock_uom=stock_uom,
                               conversion_factor=1, qty=item["qty"], received_qty=item["qty"],
                               rate=item["rate"], warehouse=warehouse, expense_account=account))
    header_fields = dict(key, currency=currency, conversion_rate=1, set_warehouse=warehouse,
                         posting_date=posting_date, posting_time=posting_time, items=row_fields)
    doc = frappe.get_doc({"doctype": receipts.RECEIPT, **header_fields})
    for permission in ("create", "read"):
        receipts._require_permission(gateway, doc, permission)
    _delivery_visible(gateway, doc)
    line_meta = frappe.get_meta(receipts.LINE)
    receipts._require_lot_fields(gateway, line_meta, doc.get_permlevel_access("read"),
                                 ("expense_account",), receipts.RECEIPT)
    access = doc.get_permlevel_access("write")
    receipts._require_lot_fields(gateway, doc.meta, access, header_fields)
    receipts._require_lot_fields(gateway, line_meta, access, row_fields[0], receipts.RECEIPT)
    bundles = _new_delivery_bundles(gateway, doc, items, warehouse)

    lines = doc.get("items")
    bundle_names = []
    for line, bundle in zip(lines, bundles, strict=True):
        bundle_name = None
        if bundle is not None:
            receipts.native.insert_draft(bundle)
            bundle_name = bundle.get("name")
            if not _identifier(bundle_name):
                _invalid(frappe)
            line.serial_and_batch_bundle = bundle_name
        bundle_names.append(bundle_name)
    receipts.native.insert_draft(doc)
    created_ids = [line.get("name") for line in lines]
    persisted = receipts._named(gateway, doc.get("name"), lock=True)
    result = _delivery_review(gateway, persisted, signing_key, source="exact-review", creating=True)
    receipts._require_lot_fields(gateway, line_meta, persisted.get_permlevel_access("read"),
                                 ("expense_account",), receipts.RECEIPT)
    if (len(result["items"]) != len(items) or result["currency"] != currency
            or result["warehouse"] != warehouse or result["posting_date"] != posting_date
            or any(result[field] != value for field, value in key.items())
            or not receipts._unique_delivery(frappe, result, lock=True)):
        _invalid(frappe)
    for actual, row, item, line_id, stock_uom, bundle_name in zip(
        result["items"], persisted.get("items"), items, created_ids, stock_uoms, bundle_names, strict=True,
    ):
        if (actual["line_id"] != line_id or actual["stock_uom"] != stock_uom
                or row.get("expense_account") != account
                or (row.get("serial_and_batch_bundle") or None) != bundle_name
                or any(actual[field] != item[field] for field in ("item_code", "qty", "rate"))
                or {lot["batch_no"]: lot["qty"] for lot in actual["lots"]}
                != {lot["batch_no"]: lot["qty"] for lot in item["lots"]}):
            _invalid(frappe)
    gateway.strip_message_channels()
    return result


def _lot_edit_metadata(gateway, doc, header_excluded, line_excluded):
    frappe = gateway.frappe
    access = doc.get_permlevel_access("read")
    header_fields = ("set_warehouse", "conversion_rate", "total_qty", "total",
                     "base_total", "base_net_total", "base_grand_total", *sorted(header_excluded))
    line_fields = ("item_tax_rate", "expense_account", "base_rate", "base_net_rate",
                   "base_amount", "base_net_amount", *sorted(line_excluded))
    receipts._require_lot_fields(gateway, doc.meta, access, ("posting_time",))
    receipts._require_lot_fields(gateway, frappe.get_meta(receipts.LINE), access,
                                 line_fields, receipts.RECEIPT)
    posting_time = str(doc.get("posting_time"))
    if (not re.fullmatch(r"[0-9]{1,2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?", posting_time)
            or any(row.get("idx") != idx for idx, row in enumerate(doc.get("items"), 1))):
        _invalid(frappe)
    if posting_time[1] == ":":
        posting_time = "0" + posting_time  # MariaDB may return a timedelta.
    try:
        posting_time = time.fromisoformat(posting_time).isoformat()
    except ValueError:
        _invalid(frappe)
    # Core projection is signed separately; keep native amounts and metadata
    # that the lot-only controller must not change alongside that projection.
    return [
        posting_time, [doc.get(field) for field in header_fields],
        [[row.get(field) for field in (
            "idx", "uom", "conversion_factor", "warehouse", "received_qty", "stock_qty",
            "net_rate", "valuation_rate", "amount", "net_amount", *line_fields,
        )] for row in doc.get("items")],
    ]


def _exact_delivery_lot_edit(gateway, doc, signing_key, state, *, lock=False, verify_bundle_time=False):
    result = _delivery_review(gateway, doc, signing_key, source="exact-lot-edit-v1",
                              edit_state=state, lock=lock, verify_bundle_time=verify_bundle_time)
    if result["posting_date"] != gateway.frappe.utils.nowdate():
        _invalid(gateway.frappe)
    return result


def _review_delivery_lot_edit(gateway, name, csrf_token):
    """Private exact-name authority; public review and recovery cannot issue it."""
    frappe, signing_key = _authorize_delivery(gateway, csrf_token)
    if not _identifier(name) or not receipts._lot_settings_supported(frappe):
        _invalid(frappe)
    if not receipts._delivery_scope(frappe):
        gateway.deny()
    doc = receipts._named(gateway, name)
    return _exact_delivery_lot_edit(gateway, doc, signing_key, {})


def _split(lots):
    return {lot["batch_no"]: lot["qty"] for lot in lots}


def _edit_delivery_draft_lots(gateway, payload, csrf_token):
    """Private, same-day first allocation. Native request owns rollback."""
    frappe, signing_key = _authorize_delivery(gateway, csrf_token)
    parsed = _delivery_payload(frappe, payload, edit=True)
    if not receipts._lot_settings_supported(frappe):
        _invalid(frappe)
    # Same Supplier -> scoped key -> Receipt ordering as create. Native
    # get_doc(for_update=True) loads the Receipt and its children locked.
    matches, exact = receipts._delivery_matches(gateway, parsed["key"], lock=True)
    if not exact or len(matches) != 1 or matches[0].get("name") != parsed["name"]:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    doc = matches[0]
    state = {}
    before = _exact_delivery_lot_edit(gateway, doc, signing_key, state, lock=True)
    if not hmac.compare_digest(before["version"], parsed["version"]):
        return gateway.respond_write(409, {"code": "STALE_VERSION"})

    warehouse, items = parsed["warehouse"], parsed["items"]
    if warehouse != before["warehouse"] or len(items) != len(before["items"]):
        _invalid(frappe)
    receipts._require_permission(gateway, doc, "write")
    receipts._lot_write_context(gateway, before["company"], before["supplier"], warehouse, before["currency"])
    receipts._require_lot_fields(gateway, doc.meta, doc.get_permlevel_access("write"), ("items",))
    lines = doc.get("items")
    new_allocations = []
    for item, saved, line in zip(items, before["items"], lines, strict=True):
        if any(item[field] != saved[field] for field in ("line_id", "item_code", "qty", "rate")):
            _invalid(frappe)
        lots = item["lots"]
        if saved["allocation_state"] == "unallocated" and lots:
            if not frappe.has_permission(receipts.LINE, ptype="write", doc=line):
                gateway.deny()
            new_allocations.append(item)
        else:
            if _split(lots) != _split(saved["lots"]):
                _invalid(frappe)
            new_allocations.append({**item, "lots": []})

    if not any(item["lots"] for item in new_allocations):
        gateway.strip_message_channels()
        return before
    # ERPNext save db_set()s every attached bundle, even unchanged siblings.
    if state["has_attachments"]:
        _invalid(frappe)

    # Construct and permission/precision-check every candidate before the
    # first insert. The native Receipt save binds existing parent/child IDs.
    bundles = _new_delivery_bundles(gateway, doc, new_allocations, warehouse)
    attachments = [None] * len(lines)
    for idx, (line, bundle) in enumerate(zip(lines, bundles, strict=True)):
        if bundle is not None:
            receipts.native.insert_draft(bundle)
            name = bundle.get("name")
            if not _identifier(name) or name in attachments:
                _invalid(frappe)
            line.serial_and_batch_bundle = attachments[idx] = name
    receipts.native.save_draft(doc)

    # No conflict returns here: any incomplete readback raises for rollback.
    persisted = receipts._named(gateway, parsed["name"], lock=True)
    readback_state = {}
    after = _exact_delivery_lot_edit(gateway, persisted, signing_key, readback_state, lock=True,
                                     verify_bundle_time=True)
    # Native save refreshes internal time. Posting date and other metadata
    # must still match; the refreshed time was checked against every bundle.
    if (state["metadata"][1:] != readback_state["metadata"][1:]
            or any(after[field] != before[field] for field in before if field not in ("version", "items"))
            or len(after["items"]) != len(items)):
        _invalid(frappe)
    for actual, saved, item, row, attachment, bundle in zip(
        after["items"], before["items"], items, persisted.get("items"), attachments, bundles, strict=True,
    ):
        if ((row.get("serial_and_batch_bundle") or None) != attachment
                or _split(actual["lots"]) != _split(item["lots"])
                or any(actual[field] != saved[field] for field in ("line_id", "item_code", "stock_uom", "qty", "rate"))
                or (actual != saved if bundle is None else actual["allocation_state"] != "allocated")):
            _invalid(frappe)
    gateway.strip_message_channels()
    return after
