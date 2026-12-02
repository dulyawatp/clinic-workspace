"""Payload validation and exact draft review for native delivery receipts."""

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from fractions import Fraction

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import common, purchase_receipts as receipts
from clinic_ui.endpoints.delivery_receipt_posting import _posting_matches
from clinic_ui.endpoints.purchase_receipts import DELIVERY_KEY, _finite_positive, _invalid
from clinic_ui.runtime.delivery_receipt_history import (
    StockPredecessorUnavailable, _stamp, stock_append_matches, stock_append_supported, stock_closing_snapshot,
)

MAX_ITEMS = 50
MAX_IDENTIFIER_LENGTH = 140
ITEM_FIELDS = {"line_id", "item_code", "qty", "rate", "lots"}
BUNDLE_OWNERS = ("voucher_no", "voucher_detail_no")
# Include indirect db_set writes from the pinned Receipt controller.
BUNDLE_EDIT_FIELDS = ("entries", *BUNDLE_OWNERS, "posting_datetime", "is_cancelled",
                      "total_qty", "avg_rate", "total_amount")
ATTACHED_SAVE_FIELDS = ("posting_datetime", "is_cancelled", "total_qty", "avg_rate", "total_amount")
ENTRY_VALUATION_FIELDS = ("incoming_rate", "stock_value_difference", "stock_queue")
ENTRY_COPIED_FIELDS = ("warehouse", "voucher_type", *BUNDLE_OWNERS, "type_of_transaction", "item_code")
ENTRY_EDIT_FIELDS = ("batch_no", "qty", *ENTRY_COPIED_FIELDS, "posting_datetime", "is_outward",
                     *ENTRY_VALUATION_FIELDS)
VERSION_PATTERN = re.compile(r"[0-9a-f]{64}")
DRAFT_ENABLED_KEY = "clinic_ui_delivery_receipt_draft_enabled"
WORKFLOW_ENABLED_KEY = "clinic_ui_delivery_receipt_workflow_enabled"


def _draft_enabled(gateway):
    return gateway.setting(DRAFT_ENABLED_KEY) is True


def _workflow_enabled(gateway):
    return gateway.setting(WORKFLOW_ENABLED_KEY) is True


def _authorize_delivery(gateway, csrf_token, *, require_create=True):
    if not _draft_enabled(gateway):
        common.begin(gateway)
        gateway.deny()
    frappe, site_key = receipts._authorize(gateway, csrf_token, signed_lots=True)
    if require_create and not frappe.has_permission(receipts.RECEIPT, ptype="create"):
        gateway.deny()
    # Strict authorization already verified this epoch against the current
    # browser session. Never fall back to the legacy site-only signing key.
    try:
        epoch = frappe.local.request.headers.get("X-Clinic-Session-Epoch")
    except AttributeError:
        gateway.deny()
    if type(epoch) is not str or not VERSION_PATTERN.fullmatch(epoch):
        gateway.deny()
    signing_key = hmac.new(site_key, b"clinic-ui-delivery-signing-key-v1\0" + epoch.encode("ascii"),
                           hashlib.sha256).digest()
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
                     verify_bundle_time=False, can_save=False, posting_status=None):
    frappe = gateway.frappe
    editing = edit_state is not None
    posting = posting_status is not None
    docstatus = posting_status if posting else 0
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
    if (doc.get("docstatus") != docstatus or not 1 <= len(rows or ()) <= MAX_ITEMS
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
    edit_bundles = {}
    posting_facts = []
    amounts = []
    for row in rows:
        if (row.get("parent") != name or row.get("parenttype") != receipts.RECEIPT
                or row.get("parentfield") != "items"
                or not frappe.has_permission(receipts.LINE, ptype="read", doc=row)):
            gateway.deny()
        if posting and (row.get("docstatus") != docstatus or not _finite_positive(row.get("valuation_rate"))):
            _invalid(frappe)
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
            if posting:
                _invalid(frappe)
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
            if editing:
                receipts._require_lot_fields(gateway, bundle.meta, bundle.get_permlevel_access("read"),
                                             ("posting_datetime",))
                bundle_time = _native_posting_datetime(frappe, bundle.get("posting_datetime"))
                if expected_bundle_time is not None and bundle_time != expected_bundle_time:
                    _invalid(frappe)
            lots = receipts._lot_allocations(gateway, row, bundle)
            if not bundle.get("modified") or not all(_identifier(lot["batch_no"]) for lot in lots):
                _invalid(frappe)
            version = [line_id, bundle_name, str(bundle.get("modified")), *owners]
            if editing:
                children = bundle.get("entries")
                receipts._require_lot_fields(gateway, frappe.get_meta(receipts.ENTRY),
                                             bundle.get_permlevel_access("read"),
                                             ("posting_datetime",), receipts.BUNDLE)
                entries = [(entry.get("name"), entry.get("idx"), lot["batch_no"])
                           for entry, lot in zip(children, lots, strict=True)]
                if (any(not _identifier(entry[0]) or entry[1] != idx
                        for idx, entry in enumerate(entries, 1))
                        or len({entry[0] for entry in entries}) != len(entries)):
                    _invalid(frappe)
                edit_bundles[line_id] = (bundle, entries)
                version.extend((entries, [str(entry.get("modified")) for entry in children]))
                version.extend((bundle_time.isoformat(), [
                    _native_posting_datetime(frappe, entry.get("posting_datetime")).isoformat()
                    for entry in children
                ]))
            if posting:
                _bundle_edit_fields(gateway, bundle, "read")
                receipts._require_lot_fields(gateway, frappe.get_meta(receipts.ENTRY),
                                             bundle.get_permlevel_access("read"), ("is_cancelled",), receipts.BUNDLE)
                if bundle.get("is_cancelled") or any(
                    entry.get("docstatus") != docstatus or entry.get("is_cancelled") or entry.get("is_outward")
                    or (_native_posting_datetime(frappe, entry.get("posting_datetime")) != expected_bundle_time
                        if docstatus == 1 else
                        _native_posting_datetime(frappe, entry.get("posting_datetime")).date().isoformat() != posting_date)
                    or any(entry.get(field) != bundle.get(field)
                           and (docstatus == 1 or entry.get(field) not in (None, ""))
                           for field in ENTRY_COPIED_FIELDS)
                    for entry in children
                ):
                    _invalid(frappe)
                posting_facts.append((
                    line_id, bundle_name, entries,
                    [bundle.get(field) for field in ("total_qty", "avg_rate", "total_amount", "is_cancelled")],
                    [[entry.get(field) for field in (*ENTRY_COPIED_FIELDS, "is_outward", "incoming_rate",
                                                    "stock_value_difference", "stock_queue", "is_cancelled")]
                     for entry in children],
                ))
            bundle_versions.append(version)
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
             or (docstatus == 0 and any(frappe.db.get_values(
                 doctype, {"voucher_type": receipts.RECEIPT, "voucher_no": name}, "name",
                 limit=1, **current_read,
            ) for doctype in ("Stock Ledger Entry", "GL Entry")))):
        _invalid(frappe)

    result = dict(key, name=name, warehouse=warehouse, currency=currency, posting_date=posting_date,
                  net_total=total, grand_total=doc.get("grand_total"), items=items,
                  docstatus=docstatus, can_save=can_save, can_submit=False)
    claims = ["clinic-ui-delivery-draft-review-v1", source, frappe.session.user,
              str(doc.get("modified")), bundle_versions, result]
    if editing:
        edit_state.update(metadata=metadata, bundles=edit_bundles)
        claims.append(metadata)
    if posting:
        edit_state["posting_identity"] = [(line, bundle, entries) for line, bundle, entries, *_ in posting_facts]
        claims.append([_posting_wire(posting_facts), [str(row.get("modified")) for row in rows],
                       edit_state["posting_centers"]])
    result["version"] = hmac.new(signing_key, json.dumps(
        claims, sort_keys=True, separators=(",", ":"),
    ).encode(), hashlib.sha256).hexdigest()
    return result


def _delivery_status(gateway, payload, csrf_token):
    workflow_exact = (type(payload) is dict and set(payload) == {"name"} and _workflow_enabled(gateway))
    frappe, signing_key = _authorize_delivery(gateway, csrf_token, require_create=not workflow_exact)
    if type(payload) is not dict or not all(_identifier(value) for value in payload.values()):
        _invalid(frappe)
    if set(payload) == {"name"}:
        doc = receipts._named(gateway, payload["name"])
        if workflow_exact and doc.get("docstatus") == 1:
            result = _recover_posted_delivery(gateway, doc, signing_key)
        else:
            if workflow_exact and not frappe.has_permission(receipts.RECEIPT, ptype="create"):
                gateway.deny()
            result = _delivery_review(gateway, doc, signing_key, source="exact-review")
        if workflow_exact and doc.get("docstatus") == 0:
            result = _offer_workflow_edit(gateway, doc, signing_key, result)
            result = _offer_workflow_submit(gateway, doc, signing_key, result)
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


def _new_delivery_bundle(gateway, doc, line_meta, item_code, warehouse, lots):
    frappe = gateway.frappe
    receipts._require_lot_fields(gateway, line_meta, doc.get_permlevel_access("write"),
                                 ("serial_and_batch_bundle",), receipts.RECEIPT)
    if lots:
        receipts._lot_sources(gateway, item_code, lots)
    fields = {
        "voucher_type": receipts.RECEIPT, "item_code": item_code,
        "warehouse": warehouse, "type_of_transaction": "Inward", "is_rejected": 0,
        "company": doc.get("company"),
        "posting_datetime": frappe.utils.get_datetime(f'{doc.get("posting_date")} {doc.get("posting_time")}'),
        "entries": [{**lot, "warehouse": warehouse} for lot in lots],
    }
    # Build the same new inward document as the native selector. For an
    # opener with no selection yet, the empty candidate is never inserted.
    bundle = frappe.get_doc({"doctype": receipts.BUNDLE, **fields})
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
    return bundle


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

        bundles.append(_new_delivery_bundle(gateway, doc, line_meta, item["item_code"], warehouse, lots))
    if not _finite_positive(frappe.utils.flt(sum(amounts), doc.precision("net_total"))):
        _invalid(frappe)
    return bundles


def _save_delivery_draft(gateway, payload, csrf_token):
    """Create or edit an exact workflow draft. Native request owns rollback."""
    frappe, signing_key = _authorize_delivery(gateway, csrf_token)
    workflow = _workflow_enabled(gateway)
    if type(payload) is dict and ("name" in payload or "version" in payload):
        if not workflow:
            _invalid(frappe)
        return _save_exact_lot_edit(gateway, payload, signing_key, workflow=True)
    parsed = _delivery_payload(frappe, payload, edit=False)
    if not receipts._lot_settings_supported(frappe):
        _invalid(frappe)
    key, warehouse, items = parsed["key"], parsed["warehouse"], parsed["items"]
    matches, exact = receipts._delivery_matches(gateway, key, lock=True, strict=workflow)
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
    # Frappe adds child metadata such as "doctype" to the input row dicts.
    row_fieldnames = tuple(row_fields[0])
    doc = frappe.get_doc({"doctype": receipts.RECEIPT, **header_fields})
    for permission in ("create", "read"):
        receipts._require_permission(gateway, doc, permission)
    _delivery_visible(gateway, doc)
    line_meta = frappe.get_meta(receipts.LINE)
    receipts._require_lot_fields(gateway, line_meta, doc.get_permlevel_access("read"),
                                 ("expense_account",), receipts.RECEIPT)
    access = doc.get_permlevel_access("write")
    receipts._require_lot_fields(gateway, doc.meta, access, header_fields)
    receipts._require_lot_fields(gateway, line_meta, access, row_fieldnames, receipts.RECEIPT)
    build_bundles = _workflow_new_bundles if workflow else _new_delivery_bundles
    bundles = build_bundles(gateway, doc, items, warehouse)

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
    line_meta = frappe.get_meta(receipts.LINE)
    # The pinned Receipt controller loops over this alternate attachment
    # slot too. Standard Purchase Receipt Item does not declare it.
    alternate_link = "current_serial_and_batch_bundle"
    if line_meta.get_field(alternate_link) is not None:
        receipts._require_lot_fields(gateway, line_meta, access, (alternate_link,), receipts.RECEIPT)
        if any(row.get(alternate_link) for row in doc.get("items")):
            _invalid(frappe)
    header_fields = ("set_warehouse", "conversion_rate", "total_qty", "total",
                     "base_total", "base_net_total", "base_grand_total", *sorted(header_excluded))
    line_fields = ("item_tax_rate", "expense_account", "base_rate", "base_net_rate",
                   "base_amount", "base_net_amount", *sorted(line_excluded))
    receipts._require_lot_fields(gateway, doc.meta, access, ("posting_time",))
    receipts._require_lot_fields(gateway, line_meta, access, line_fields, receipts.RECEIPT)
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


def _exact_delivery_lot_edit(gateway, doc, signing_key, state, *, lock=False, verify_bundle_time=False,
                             workflow=False):
    source = "exact-lot-edit-v1"
    if workflow:
        source = "workflow-edit-readback" if verify_bundle_time else "workflow-lot-edit-v1"
    result = _delivery_review(gateway, doc, signing_key, source=source,
                              edit_state=state, lock=lock, verify_bundle_time=verify_bundle_time,
                              can_save=workflow and not verify_bundle_time)
    if result["posting_date"] != gateway.frappe.utils.nowdate():
        _invalid(gateway.frappe)
    return result


def _review_delivery_lot_edit(gateway, name, csrf_token):
    """Private exact-name authority, distinct from workflow and recovery."""
    frappe, signing_key = _authorize_delivery(gateway, csrf_token)
    if not _identifier(name) or not receipts._lot_settings_supported(frappe):
        _invalid(frappe)
    if not receipts._delivery_scope(frappe):
        gateway.deny()
    doc = receipts._named(gateway, name)
    return _exact_delivery_lot_edit(gateway, doc, signing_key, {})


def _split(lots):
    return {lot["batch_no"]: lot["qty"] for lot in lots}


def _native_posting_datetime(frappe, value):
    text = str(value)
    if len(text) < 19 or text[10] not in " T":
        _invalid(frappe)
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        _invalid(frappe)
    if stamp.tzinfo is not None:
        _invalid(frappe)
    return stamp


def _bundle_edit_fields(gateway, bundle, permission):
    access = bundle.get_permlevel_access(permission)
    receipts._require_lot_fields(gateway, bundle.meta, access, BUNDLE_EDIT_FIELDS)
    receipts._require_lot_fields(gateway, gateway.frappe.get_meta(receipts.ENTRY), access,
                                 ENTRY_EDIT_FIELDS, receipts.BUNDLE)


def _queue_batches(gateway, bundle, batches):
    def policy_field(doctype, name, field):
        doc = _select_exact_doc(gateway, doctype, name)
        # Like the delivery expense default, level-zero unmasked policy can
        # be used internally by an exact select-only actor; never emit it.
        receipts._require_lot_fields(gateway, gateway.frappe.get_meta(doctype), (), (field,))
        return doc.get(field)

    # Pinned get_valuation_method() uses Item first, then Company for a PR.
    method = policy_field("Item", bundle.get("item_code"), "valuation_method")
    if not method:
        method = policy_field("Company", bundle.get("company"), "valuation_method")
    if method == "Moving Average":
        return set()
    if method not in ("FIFO", "LIFO"):
        _invalid(gateway.frappe)
    queued = set()
    for batch in batches:
        batchwise = policy_field("Batch", batch, "use_batchwise_valuation")
        if type(batchwise) not in (int, bool) or batchwise not in (0, 1):
            _invalid(gateway.frappe)
        if not batchwise:
            queued.add(batch)
    return queued


def _queue_matches(frappe, raw, expected):
    if expected is None:
        # Even "[]" is a populated field to the stock ledger's last-entry lookup.
        return raw is None or raw == ""
    if type(raw) is not str or len(raw) > receipts.LOT_MAX_ENTRIES * 128:
        return False
    try:
        queue = json.loads(raw)
    except (ValueError, RecursionError):
        return False
    if type(queue) is not list or len(queue) != len(expected):
        return False
    # Native JSON keeps the unrounded valuation float; the stored rate may
    # be rounded. Quantities remain exact and compared in persisted order.
    precision = frappe.get_precision(receipts.ENTRY, "incoming_rate")
    flt = frappe.utils.flt
    return all(
        type(pair) is list and len(pair) == 2
        and all(_finite_positive(value) for value in pair)
        and pair[0] == qty and flt(pair[1], precision) == flt(rate, precision)
        for pair, (qty, rate) in zip(queue, expected, strict=True)
    )


def _preflight_attached_edit(gateway, line, bundle, item, receipt_time):
    frappe = gateway.frappe
    receipts._require_doc_permission(gateway, receipts.BUNDLE, bundle, "write")
    for permission in ("read", "write"):
        _bundle_edit_fields(gateway, bundle, permission)
    receipts._lot_precision(frappe, line, item["qty"], item["lots"])
    receipts._lot_sources(gateway, item["item_code"], item["lots"])
    rate = line.get("valuation_rate")
    if bundle.get("is_cancelled") or not _finite_positive(rate):
        _invalid(frappe)
    if _native_posting_datetime(frappe, bundle.get("posting_datetime")) != receipt_time:
        _invalid(frappe)
    quantities = _split(item["lots"])
    queued = _queue_batches(gateway, bundle, quantities)
    before_queue, target_queue, expected = [], [], []
    for entry in bundle.get("entries"):
        if not frappe.has_permission(receipts.ENTRY, ptype="write", doc=entry):
            gateway.deny()
        batch = entry.get("batch_no")
        qty = quantities[batch]
        # Prior native saves may leave entry time earlier than parent time.
        if (frappe.utils.flt(qty, entry.precision("qty")) != qty
                or _native_posting_datetime(frappe, entry.get("posting_datetime")).date() != receipt_time.date()):
            _invalid(frappe)
        if batch in queued:
            # Both draft controllers call incoming-rate calculation with no
            # prev_sle. Accumulate from empty in persisted entry order.
            before_queue.append([entry.get("qty"), rate])
            target_queue.append([qty, rate])
            if not _queue_matches(frappe, entry.get("stock_queue"), before_queue):
                _invalid(frappe)
            expected.append(target_queue.copy())
        else:
            if not _queue_matches(frappe, entry.get("stock_queue"), None):
                _invalid(frappe)
            expected.append(None)
    return expected


def _readback_attached_edit(gateway, line, bundle, entry_time, expected_queues):
    frappe = gateway.frappe
    _bundle_edit_fields(gateway, bundle, "read")
    rate, qty = line.get("valuation_rate"), line.get("stock_qty")

    def amount_matches(doc, field, expected):
        precision = doc.precision(field)
        actual = doc.get(field)
        return (_finite_positive(actual) and receipts._matches(
            frappe.utils.flt(actual, precision), frappe.utils.flt(expected, precision),
        ))

    if (bundle.get("is_cancelled") or not amount_matches(bundle, "total_qty", qty)
            or not amount_matches(bundle, "avg_rate", rate)
            or not amount_matches(bundle, "total_amount", qty * rate)):
        _invalid(frappe)
    for entry, expected_queue in zip(bundle.get("entries"), expected_queues, strict=True):
        entry_posting_time = _native_posting_datetime(frappe, entry.get("posting_datetime"))
        # Bundle.save copies its then-current timestamp to entries. The
        # subsequent Receipt.save refreshes the Bundle timestamp only.
        if (entry_posting_time != entry_time or entry.get("is_outward")
                or any(entry.get(field) != bundle.get(field) for field in ENTRY_COPIED_FIELDS)
                or not _queue_matches(frappe, entry.get("stock_queue"), expected_queue)
                or not amount_matches(entry, "incoming_rate", rate)
                or not amount_matches(entry, "stock_value_difference", entry.get("qty") * rate)):
            _invalid(frappe)


def _require_lot_edit_write_context(gateway, doc, reviewed):
    receipts._require_permission(gateway, doc, "write")
    receipts._lot_write_context(gateway, reviewed["company"], reviewed["supplier"],
                                reviewed["warehouse"], reviewed["currency"])
    receipts._require_lot_fields(gateway, doc.meta, doc.get_permlevel_access("write"), ("items",))


def _require_workflow_bundle_policy(gateway):
    frappe = gateway.frappe
    meta = frappe.get_meta(receipts.BUNDLE)
    role = frappe.permissions.get_role_permissions(meta, user=frappe.session.user, is_owner=False)
    if ({"create", "read", "write"}.intersection(role.get("if_owner", {}))
            or receipts._has_doc_override(frappe, receipts.BUNDLE)
            or frappe.db.exists("Server Script", {
                "reference_doctype": receipts.BUNDLE,
                "script_type": ("in", ("Permission Query", "DocType Event")), "disabled": 0,
            })):
        # Receipt binds owners through db_set. Unbound candidates cannot
        # establish bound authority under custom or owner-sensitive policies.
        gateway.deny()


def _workflow_new_bundles(gateway, doc, items, warehouse):
    if any(item["lots"] for item in items):
        _require_workflow_bundle_policy(gateway)
    bundles = _new_delivery_bundles(gateway, doc, items, warehouse)
    for bundle in bundles:
        if bundle is not None:
            # Unpersisted Entry authority is inherited from its candidate
            # parent plus these field checks, including indirect writes.
            for permission in ("read", "write"):
                _bundle_edit_fields(gateway, bundle, permission)
    return bundles


def _attached_save_facts(gateway, bundle):
    _bundle_edit_fields(gateway, bundle, "read")
    return (
        tuple(bundle.get(field) for field in ATTACHED_SAVE_FIELDS[1:]),
        [tuple(entry.get(field) for field in ("posting_datetime", *ENTRY_VALUATION_FIELDS))
         for entry in bundle.get("entries")],
    )


def _preflight_attached_save(gateway, bundle):
    # Receipt.save refreshes even unchanged bundles and may db_set entry
    # valuation. Unlike Bundle.save it does not write their split quantities.
    frappe = gateway.frappe
    receipts._require_doc_permission(gateway, receipts.BUNDLE, bundle, "write")
    access = bundle.get_permlevel_access("write")
    receipts._require_lot_fields(gateway, bundle.meta, access, ATTACHED_SAVE_FIELDS)
    receipts._require_lot_fields(gateway, frappe.get_meta(receipts.ENTRY), access,
                                 ENTRY_VALUATION_FIELDS, receipts.BUNDLE)
    for entry in bundle.get("entries"):
        if not frappe.has_permission(receipts.ENTRY, ptype="write", doc=entry):
            gateway.deny()
    facts = _attached_save_facts(gateway, bundle)
    if facts[0][0]:
        _invalid(frappe)
    return facts


def _preflight_workflow_edit_offer(gateway, doc, reviewed, state):
    frappe = gateway.frappe
    _require_lot_edit_write_context(gateway, doc, reviewed)
    attached = state["bundles"]
    for bundle, _ in attached.values():
        _preflight_attached_save(gateway, bundle)
    for line, item in zip(doc.get("items"), reviewed["items"], strict=True):
        if (item["allocation_state"] == "not_required"
                or not frappe.has_permission(receipts.LINE, ptype="write", doc=line)):
            continue
        try:
            if item["allocation_state"] == "unallocated":
                _require_workflow_bundle_policy(gateway)
                receipts._lot_precision(frappe, line, item["qty"], [])
                bundle = _new_delivery_bundle(gateway, doc, frappe.get_meta(receipts.LINE),
                                              item["item_code"], reviewed["warehouse"], [])
                for permission in ("read", "write"):
                    _bundle_edit_fields(gateway, bundle, permission)
            else:
                bundle, _ = attached[item["line_id"]]
                entries = bundle.get("entries")
                precision = min(*(line.precision(field) for field in ("qty", "stock_qty", "received_qty")),
                                *(entry.precision("qty") for entry in entries))
                step = Fraction(1, 10**precision)
                if len(entries) < 2 or not any(Fraction(str(entry.get("qty"))) > step for entry in entries):
                    continue
                entry_time = datetime.fromisoformat(f'{reviewed["posting_date"]} {state["metadata"][0]}')
                _preflight_attached_edit(gateway, line, bundle, item, entry_time)
        except (frappe.PermissionError, frappe.ValidationError) as error:
            if type(error) not in (frappe.PermissionError, frappe.ValidationError):
                raise
        else:
            return
    _invalid(frappe)


def _offer_workflow_edit(gateway, doc, signing_key, baseline):
    frappe = gateway.frappe
    if (not receipts._lot_settings_supported(frappe) or not receipts._delivery_scope(frappe, strict=True)
            or not receipts._unique_delivery(frappe, baseline)):
        return baseline
    state = {}
    try:
        offered = _exact_delivery_lot_edit(gateway, doc, signing_key, state, workflow=True)
        _preflight_workflow_edit_offer(gateway, doc, offered, state)
    except (frappe.PermissionError, frappe.ValidationError) as error:
        if type(error) not in (frappe.PermissionError, frappe.ValidationError):
            raise
        return baseline
    return offered


def _edit_delivery_draft_lots(gateway, payload, csrf_token):
    """Private, same-day lot edits. Native request owns rollback."""
    _, signing_key = _authorize_delivery(gateway, csrf_token)
    return _save_exact_lot_edit(gateway, payload, signing_key)


def _save_exact_lot_edit(gateway, payload, signing_key, *, workflow=False):
    frappe = gateway.frappe
    parsed = _delivery_payload(frappe, payload, edit=True)
    if ((workflow and any(item["line_id"] is None for item in parsed["items"]))
            or not receipts._lot_settings_supported(frappe)):
        _invalid(frappe)
    # Same Supplier -> scoped key -> Receipt ordering as create. Native
    # get_doc(for_update=True) loads the Receipt and its children locked.
    matches, exact = receipts._delivery_matches(gateway, parsed["key"], lock=True, strict=workflow)
    if not exact or len(matches) != 1 or matches[0].get("name") != parsed["name"]:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    doc = matches[0]
    state = {}
    before = _exact_delivery_lot_edit(gateway, doc, signing_key, state, lock=True, workflow=workflow)
    if not hmac.compare_digest(before["version"], parsed["version"]):
        return gateway.respond_write(409, {"code": "STALE_VERSION"})

    warehouse, items = parsed["warehouse"], parsed["items"]
    if warehouse != before["warehouse"] or len(items) != len(before["items"]):
        _invalid(frappe)
    _require_lot_edit_write_context(gateway, doc, before)
    lines = doc.get("items")
    new_allocations, existing_edits = [], []
    for idx, (item, saved, line) in enumerate(zip(items, before["items"], lines, strict=True)):
        if any(item[field] != saved[field] for field in ("line_id", "item_code", "qty", "rate")):
            _invalid(frappe)
        lots = item["lots"]
        split, old_split = _split(lots), _split(saved["lots"])
        if saved["allocation_state"] == "unallocated" and lots:
            if not frappe.has_permission(receipts.LINE, ptype="write", doc=line):
                gateway.deny()
            new_allocations.append(item)
        else:
            new_allocations.append({**item, "lots": []})
            if split != old_split:
                if saved["allocation_state"] != "allocated" or split.keys() != old_split.keys():
                    _invalid(frappe)
                if not frappe.has_permission(receipts.LINE, ptype="write", doc=line):
                    gateway.deny()
                existing_edits.append(idx)

    adding = any(item["lots"] for item in new_allocations)
    if not adding and not existing_edits:
        if workflow:
            _invalid(frappe)
        gateway.strip_message_channels()
        return before
    attached = state["bundles"]
    if not workflow and attached and (adding or len(attached) != 1 or len(existing_edits) != 1):
        _invalid(frappe)

    attachments = [line.get("serial_and_batch_bundle") or None for line in lines]
    changed = set(existing_edits)
    attached_facts = {line_id: _preflight_attached_save(gateway, bundle)
                      for line_id, (bundle, _) in attached.items()} if workflow else {}
    entry_time = datetime.fromisoformat(f'{before["posting_date"]} {state["metadata"][0]}')
    edits = {}
    for idx in existing_edits:
        item = items[idx]
        bundle, _ = attached[item["line_id"]]
        edits[idx] = _preflight_attached_edit(gateway, lines[idx], bundle, item, entry_time)
    if adding:
        # Preflight every new candidate before the first insert.
        build_bundles = _workflow_new_bundles if workflow else _new_delivery_bundles
        bundles = build_bundles(gateway, doc, new_allocations, warehouse)
        for idx, (line, bundle) in enumerate(zip(lines, bundles, strict=True)):
            if bundle is not None:
                receipts.native.insert_draft(bundle)
                name = bundle.get("name")
                if not _identifier(name) or name in attachments:
                    _invalid(frappe)
                line.serial_and_batch_bundle = attachments[idx] = name
                changed.add(idx)
    for idx in existing_edits:
        item = items[idx]
        bundle, _ = attached[item["line_id"]]
        quantities = _split(item["lots"])
        for entry in bundle.get("entries"):
            entry.qty = quantities[entry.get("batch_no")]
        receipts.native.save_draft(bundle)
    receipts.native.save_draft(doc)

    # No conflict returns here: any incomplete readback raises for rollback.
    persisted = receipts._named(gateway, parsed["name"], lock=True)
    readback_state = {}
    after = _exact_delivery_lot_edit(gateway, persisted, signing_key, readback_state, lock=True,
                                     verify_bundle_time=True, workflow=workflow)
    # Native save refreshes internal time. Posting date and other metadata
    # must still match; the refreshed time was checked against every bundle.
    if (state["metadata"][1:] != readback_state["metadata"][1:]
            or any(after[field] != before[field] for field in before if field not in ("version", "items", "can_save"))
            or len(after["items"]) != len(items)):
        _invalid(frappe)
    for idx, (actual, saved, item, row, attachment) in enumerate(zip(
        after["items"], before["items"], items, persisted.get("items"), attachments, strict=True,
    )):
        if ((row.get("serial_and_batch_bundle") or None) != attachment
                or _split(actual["lots"]) != _split(item["lots"])
                or any(actual[field] != saved[field] for field in ("line_id", "item_code", "stock_uom", "qty", "rate"))
                or (actual != saved if idx not in changed else actual["allocation_state"] != "allocated")):
            _invalid(frappe)
        line_id = actual["line_id"]
        if idx in edits or line_id in attached_facts:
            bundle, actual_ids = readback_state["bundles"][line_id]
            if actual_ids != attached[line_id][1]:
                _invalid(frappe)
            if idx in edits:
                if ([(lot["batch_no"], lot["expiry_date"]) for lot in actual["lots"]]
                        != [(lot["batch_no"], lot["expiry_date"]) for lot in saved["lots"]]):
                    _invalid(frappe)
                _readback_attached_edit(gateway, row, bundle, entry_time, edits[idx])
            elif _attached_save_facts(gateway, bundle) != attached_facts[line_id]:
                _invalid(frappe)
    gateway.strip_message_channels()
    return after


def _posting_wire(value):
    """Normalize runtime matcher facts for an internal signed claim."""
    if isinstance(value, Mapping):
        return {key: _posting_wire(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_posting_wire(item) for item in value]
    if isinstance(value, Decimal) and value.is_finite():
        return str(value)
    return value


def _posting_profile(gateway, doc, reviewed, *, center, lock=False, posted=False):
    adapter = getattr(receipts.native, "delivery_posting_expectations", None)
    if not callable(adapter):
        return None
    profile = adapter(gateway.frappe, doc, for_update=lock, posted=posted)
    if type(profile) is not tuple or len(profile) != 2:
        return None
    expected, context = profile
    if (not isinstance(expected, Mapping) or set(expected) - {"stock_transitions"} != {
        "voucher_no", "company", "lines", "gl_precision", "stock_debits", "received_account",
        "received_credits", "cost_center",
    } or not isinstance(expected["lines"], Mapping)
            or expected["voucher_no"] != reviewed["name"] or expected["company"] != reviewed["company"]
            or expected["cost_center"] != center
            or type(expected["gl_precision"]) is not int or not 0 <= expected["gl_precision"] <= 9
            or not isinstance(context, (Mapping, tuple)) or not context
            or tuple(expected["lines"]) != tuple(item["line_id"] for item in reviewed["items"])):
        return None
    if "stock_transitions" in expected:
        transitions = expected["stock_transitions"]
        if not isinstance(transitions, Mapping) or not transitions or transitions.keys() - expected["lines"].keys():
            return None
    for row in doc.get("items"):
        line = expected["lines"][row.get("name")]
        protected = (
            row.get("item_code"), row.get("warehouse"), row.get("stock_uom"),
            Decimal(str(row.get("stock_qty"))), Decimal(str(row.get("valuation_rate"))),
            row.get("serial_and_batch_bundle") or None,
        )
        if not isinstance(line, (tuple, list)) or len(line) != 7 or tuple(line[:6]) != protected:
            return None
    return expected, _posting_wire(profile)


def _posting_snapshot(gateway, doc, signing_key, *, lock=False, posted=False):
    frappe = gateway.frappe
    access = doc.get_permlevel_access("read")
    receipts._require_lot_fields(gateway, doc.meta, access, ("cost_center",))
    receipts._require_lot_fields(gateway, frappe.get_meta(receipts.LINE), access, ("cost_center",), receipts.RECEIPT)
    derive_center = getattr(receipts.native, "posting_cost_center", None)
    center = derive_center(doc) if callable(derive_center) else None
    if not _identifier(center):
        _invalid(frappe)
    # All child centers are the resolved center. Preserve header absence or
    # presence independently: it is not the posting authority.
    state = {"posting_centers": (center, doc.get("cost_center") or None)}
    reviewed = _delivery_review(
        gateway, doc, signing_key, source="workflow-posted-recovery" if posted else "workflow-submit-snapshot",
        edit_state=state, lock=lock, verify_bundle_time=True, posting_status=int(posted),
    )
    if not posted and reviewed["posting_date"] != frappe.utils.nowdate():
        _invalid(frappe)
    return reviewed, state


def _require_submit_context(gateway, doc, reviewed, state):
    frappe = gateway.frappe
    _require_lot_edit_write_context(gateway, doc, reviewed)
    receipts._require_permission(gateway, doc, "submit")
    access = doc.get_permlevel_access("write")
    receipts._require_lot_fields(
        gateway, doc.meta, access, ("posting_date", "posting_time", "status", "cost_center", "net_total",
                                    "grand_total", "base_net_total"),
    )
    receipts._require_lot_fields(
        gateway, frappe.get_meta(receipts.LINE), access,
        ("qty", "stock_qty", "received_qty", "valuation_rate", "serial_and_batch_bundle",
         "net_amount", "base_net_amount", "cost_center"), receipts.RECEIPT,
    )
    for line in doc.get("items"):
        if not all(frappe.has_permission(receipts.LINE, ptype=permission, doc=line)
                   for permission in ("write", "submit")):
            gateway.deny()
    for bundle, _ in state["bundles"].values():
        for permission in ("write", "submit"):
            receipts._require_doc_permission(gateway, receipts.BUNDLE, bundle, permission)
        _bundle_edit_fields(gateway, bundle, "write")
        receipts._require_lot_fields(gateway, frappe.get_meta(receipts.ENTRY),
                                     bundle.get_permlevel_access("write"), ("is_cancelled",), receipts.BUNDLE)
        for entry in bundle.get("entries"):
            if not all(frappe.has_permission(receipts.ENTRY, ptype=permission, doc=entry)
                       for permission in ("write", "submit")):
                gateway.deny()


def _submit_version(signing_key, reviewed, profile_claim):
    claims = ["clinic-ui-delivery-submit-v1", reviewed["version"], profile_claim]
    return hmac.new(signing_key, json.dumps(
        claims, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode(), hashlib.sha256).hexdigest()


def _offer_workflow_submit(gateway, doc, signing_key, baseline):
    frappe = gateway.frappe
    if (not receipts._lot_settings_supported(frappe) or not receipts._delivery_scope(frappe, strict=True)
            or not receipts._unique_delivery(frappe, baseline)
            or any(item["allocation_state"] == "unallocated" for item in baseline["items"])):
        return baseline
    try:
        reviewed, state = _posting_snapshot(gateway, doc, signing_key)
        _require_submit_context(gateway, doc, reviewed, state)
    except (frappe.PermissionError, frappe.ValidationError) as error:
        if type(error) not in (frappe.PermissionError, frappe.ValidationError):
            raise
        return baseline
    profile = _posting_profile(gateway, doc, reviewed, center=state["posting_centers"][0])
    if profile is None:
        return baseline
    if "stock_transitions" in profile[0] and (not stock_append_supported(frappe)
            or stock_closing_snapshot(frappe, reviewed["company"], reviewed["posting_date"]) is None):
        return baseline
    return {**baseline, "can_submit": True, "submit_version": _submit_version(signing_key, reviewed, profile[1])}


def _posted_ledger_matches(gateway, reviewed, posted_state, expected, *, lock=False):
    frappe = gateway.frappe
    stock, gl = receipts.native.read_posting_ledger(
        frappe, reviewed["name"], len(reviewed["items"]), for_update=lock,
    )
    posting_date = reviewed["posting_date"]
    posting_time = posted_state["metadata"][0]
    cutoff = _stamp(f"{posting_date} {posting_time}")
    try:
        dates_match = all(str(row.get("posting_date")) == posting_date
                          and _stamp(row.get("posting_datetime")) == cutoff for row in stock)
    except StockPredecessorUnavailable:
        return False
    if (not dates_match
            or any(str(row.get("posting_date")) != posting_date for row in gl)
            or not _posting_matches(stock, gl, **expected)):
        return False
    return not lock or "stock_transitions" not in expected or stock_append_matches(
        frappe, stock, voucher_type=receipts.RECEIPT, voucher_no=reviewed["name"],
        company=reviewed["company"], posting_date=posting_date, posting_time=posting_time,
    )


def _recover_posted_delivery(gateway, doc, signing_key):
    frappe = gateway.frappe
    if not receipts._delivery_scope(frappe, strict=True):
        gateway.deny()
    reviewed, state = _posting_snapshot(gateway, doc, signing_key, posted=True)
    if not receipts._unique_delivery(frappe, reviewed):
        _invalid(frappe)
    try:
        profile = _posting_profile(gateway, doc, reviewed, center=state["posting_centers"][0], posted=True)
    except StockPredecessorUnavailable:
        return {**reviewed, "posted_verification": "unverified"}
    if profile is None:
        _invalid(frappe)
    if _posted_ledger_matches(gateway, reviewed, state, profile[0]):
        return reviewed
    return {**reviewed, "posted_verification": "unverified"}


def _submit_delivery_draft(gateway, payload, csrf_token):
    """Private native posting orchestration; request owns commit and rollback."""
    frappe, signing_key = _authorize_delivery(gateway, csrf_token, require_create=False)
    if not _workflow_enabled(gateway) or not receipts._delivery_scope(frappe, strict=True):
        gateway.deny()
    if (type(payload) is not dict or set(payload) != {"name", "version"}
            or not _identifier(payload["name"]) or type(payload["version"]) is not str
            or not VERSION_PATTERN.fullmatch(payload["version"]) or not receipts._lot_settings_supported(frappe)):
        _invalid(frappe)
    name = payload["name"]
    initial = receipts._named(gateway, name)
    receipts._lot_visible(gateway, initial)
    key = {field: initial.get(field) for field in DELIVERY_KEY}
    if not all(_identifier(value) for value in key.values()):
        _invalid(frappe)
    receipts._require_choice(gateway, "Company", key["company"])
    receipts._require_choice(gateway, "Supplier", key["supplier"], **receipts.SUPPLIER_FILTERS)
    receipts._lock_supplier(gateway, key["supplier"])
    if receipts._delivery_names(frappe, key, lock=True) != [name]:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    doc = receipts._named(gateway, name, lock=True)
    if any(doc.get(field) != value for field, value in key.items()):
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    if doc.get("docstatus") != 0:
        return gateway.respond_write(409, {"code": "STALE_VERSION"})
    before, state = _posting_snapshot(gateway, doc, signing_key, lock=True)
    _require_submit_context(gateway, doc, before, state)
    profile = _posting_profile(gateway, doc, before, center=state["posting_centers"][0], lock=True)
    if profile is None:
        _invalid(frappe)
    if not hmac.compare_digest(_submit_version(signing_key, before, profile[1]), payload["version"]):
        return gateway.respond_write(409, {"code": "STALE_VERSION"})
    repeat = "stock_transitions" in profile[0]
    if repeat:
        if not stock_append_supported(frappe, locked=True):
            _invalid(frappe)
        closing = stock_closing_snapshot(frappe, before["company"], before["posting_date"], for_update=True)
        if closing is None:
            _invalid(frappe)

    receipts.native.post_receipt(doc)

    # No recoverable response after the native controller call. Failures
    # propagate so the request rolls back the original posting transaction.
    persisted = receipts._named(gateway, name, lock=True)
    after, posted_state = _posting_snapshot(gateway, persisted, signing_key, lock=True, posted=True)
    if (state["metadata"][1:] != posted_state["metadata"][1:]
            or state["posting_identity"] != posted_state["posting_identity"]
            or state["posting_centers"] != posted_state["posting_centers"]
            or any(after[field] != before[field] for field in before if field not in ("version", "docstatus"))
            or not receipts._unique_delivery(frappe, after, lock=True)):
        _invalid(frappe)
    posted_profile = _posting_profile(
        gateway, persisted, after, center=posted_state["posting_centers"][0], lock=True, posted=True,
    )
    if (posted_profile is None or posted_profile[1] != profile[1]
            or not _posted_ledger_matches(gateway, after, posted_state, profile[0], lock=True)
            or (repeat and stock_closing_snapshot(
                frappe, after["company"], after["posting_date"], for_update=True,
            ) != closing)):
        _invalid(frappe)
    gateway.strip_message_channels()
    return after
