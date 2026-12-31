"""Read-only, native-permission-scoped Purchase Receipt browsing."""

import math
from itertools import islice

from clinic_ui.endpoints import delivery_receipts
from clinic_ui.endpoints import purchase_receipts as native

PAGE_SIZE = 25
ITEM_SNIPPET_SIZE = 5
TEXT_FIELDS = ("supplier", "supplier_delivery_note")
SUMMARY_FIELDS = (*TEXT_FIELDS, "posting_date", "currency", "grand_total")
ITEM_TEXT_FIELDS = ("item_code", "item_name")
ITEM_FIELDS = (*ITEM_TEXT_FIELDS, "qty", "uom")


def _receipt_names(frappe, statuses, *, name=None, start=0, length=1):
    filters = {"docstatus": ["in", statuses]}
    if name is not None:
        filters["name"] = name
    return frappe.get_list(
        native.RECEIPT, filters=filters, fields=["name"], order_by="modified desc, name desc",
        limit_start=start, limit_page_length=length,
    )


def _exact_doc(frappe, name, statuses):
    candidates = _receipt_names(frappe, statuses, name=name)
    if candidates and candidates[0]["name"] == name:
        return _read_doc(frappe, name, statuses)
    return None


def _read_doc(frappe, name, statuses):
    try:
        doc = frappe.get_doc(native.RECEIPT, name)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        return None
    if (doc.get("name") == name and doc.get("docstatus") in statuses
            and frappe.has_permission(native.RECEIPT, ptype="read", doc=doc)
            and frappe.permissions.has_user_permission(doc, user=frappe.session.user, ptype="read")):
        return doc
    return None


def _visible_fields(meta, fields, access, *, parenttype=None):
    masked = native._masked_fields(meta, parenttype)
    return {
        field for field in fields
        if field not in masked and (df := meta.get_field(field)) is not None
        and (not df.permlevel or df.permlevel in access)
    }


def _header(doc, visible):
    summary = {"name": doc.get("name"), "docstatus": int(doc.get("docstatus"))}
    for field in SUMMARY_FIELDS:
        value = doc.get(field) if field in visible else None
        if field == "grand_total" and value is not None:
            value = float(value)
            summary[field] = value if math.isfinite(value) else None
        else:
            summary[field] = str(value) if value else None
    return summary


def _warehouse(frappe, doc, visible, access):
    if "items" not in visible or not doc.get("items"):
        return None
    meta = frappe.get_meta(native.LINE)
    if not _visible_fields(meta, ("warehouse",), access, parenttype=native.RECEIPT):
        return None
    warehouses = set()
    for line in doc.get("items"):
        if (line.get("parent") != doc.get("name") or line.get("parenttype") != native.RECEIPT
                or line.get("parentfield") != "items"
                or not frappe.has_permission(native.LINE, ptype="read", doc=line)):
            return None
        name = line.get("warehouse")
        if not name:
            return None
        if name not in warehouses:
            rows = native._choice_rows(
                frappe, "Warehouse", {"name": name, "company": doc.get("company")}, ["name"],
            )
            if not any(row["name"] == name for row in rows):
                return None
            warehouses.add(name)
    if len(warehouses) > 1:
        return {"kind": "multiple"}
    return {"kind": "single", "name": next(iter(warehouses))}


def _headers(frappe, doc, cache):
    access = doc.get_permlevel_access("read")
    visible = _visible_fields(doc.meta, (*SUMMARY_FIELDS, "items"), access)
    summary = _header(doc, visible)
    summary["supplier_name"] = _supplier_name(frappe, summary["supplier"], cache)
    return summary, visible, access


def _linked_read(frappe, doctype, name, cache):
    key = (doctype, name)
    if key not in cache:
        cache[key] = None
        messages = frappe.local.message_log
        message_count = len(messages)
        try:
            rows = native._choice_rows(frappe, doctype, {"name": name}, ["name"])
            if any(row["name"] == name for row in rows):
                try:
                    doc = frappe.get_doc(doctype, name)
                except (frappe.DoesNotExistError, frappe.PermissionError):
                    return None
                if (doc.get("name") == name and frappe.has_permission(doctype, ptype="read", doc=doc)
                        and frappe.permissions.has_user_permission(doc, user=frappe.session.user, ptype="read")):
                    cache[key] = doc
        finally:
            # Optional lookups can emit messages even when the native helper catches the error.
            del messages[message_count:]
    return cache[key]


def _items(frappe, doc, visible, access, cache):
    if "items" not in visible or not doc.get("items"):
        return
    fields = _visible_fields(frappe.get_meta(native.LINE), ITEM_FIELDS, access, parenttype=native.RECEIPT)
    # Without a readable link, even the denormalized line name cannot be safely used.
    if "item_code" not in fields:
        return
    for line in doc.get("items"):
        if (line.get("parent") != doc.get("name") or line.get("parenttype") != native.RECEIPT
                or line.get("parentfield") != "items"
                or not frappe.has_permission(native.LINE, ptype="read", doc=line)):
            continue
        code = line.get("item_code")
        if not code or _linked_read(frappe, "Item", code, cache) is None:
            continue
        item = {}
        for field in ITEM_FIELDS:
            value = line.get(field) if field in fields else None
            if field == "qty" and value is not None:
                value = float(value)
                item[field] = value if math.isfinite(value) else None
            else:
                item[field] = str(value) if value else None
        yield item


def _matches_text(search, values):
    return bool(search) and any(search in (value or "").casefold() for value in values)


def _item_matches(item, search):
    return _matches_text(search, (item[field] for field in ITEM_TEXT_FIELDS))


def _supplier_name(frappe, name, cache):
    if not name or (doc := _linked_read(frappe, "Supplier", name, cache)) is None:
        return None
    fields = _visible_fields(doc.meta, ("supplier_name",), doc.get_permlevel_access("read"))
    if "supplier_name" in fields and (value := doc.get("supplier_name")):
        return str(value)
    return None


def _supplier_matches(summary, search):
    return not search or _matches_text(search, (summary["supplier"], summary["supplier_name"]))


def _search_text(frappe, value):
    if not isinstance(value, str):
        native._invalid(frappe)
    stripped = value.strip()
    if len(stripped) > 140:
        native._invalid(frappe)
    return stripped


def _matching_rows(frappe, statuses, candidates, search, supplier, cache):
    for candidate in candidates:
        doc = _read_doc(frappe, candidate["name"], statuses)
        if doc is None:
            continue
        summary, visible, access = _headers(frappe, doc, cache)
        if not _supplier_matches(summary, supplier):
            continue
        items = _items(frappe, doc, visible, access, cache)
        if search:
            snippets, matches = [], []
            for item in items:
                if len(snippets) < ITEM_SNIPPET_SIZE:
                    snippets.append(item)
                if _item_matches(item, search):
                    matches.append(item)
                    if len(matches) == ITEM_SNIPPET_SIZE:
                        break
            if not matches and not _matches_text(search, (summary[field] for field in TEXT_FIELDS)):
                continue
            summary["items"] = matches or snippets
        else:
            summary["items"] = list(islice(items, ITEM_SNIPPET_SIZE))
        yield summary, doc, visible, access


def list_receipts(gateway, payload, csrf_token):
    frappe = native._authorize(gateway, csrf_token)
    status, query, offset = payload.get("status"), payload.get("query"), payload.get("offset")
    if (set(payload) - {"supplier"} != {"status", "query", "offset"}
            or status not in ("all", "draft", "posted")
            or type(offset) is not int or offset < 0 or offset % PAGE_SIZE):
        native._invalid(frappe)
    query = _search_text(frappe, query)
    search = query.casefold()
    supplier = _search_text(frappe, payload.get("supplier", "")).casefold()
    statuses = {"all": (0, 1), "draft": (0,), "posted": (1,)}[status]
    cache = {}

    # A readable exact receipt ID satisfying the supplier filter takes precedence.
    if search and (doc := _exact_doc(frappe, query, statuses)) is not None:
        summary, visible, access = _headers(frappe, doc, cache)
        if _supplier_matches(summary, supplier):
            rows = []
            if offset == 0:
                summary["items"] = list(islice(_items(frappe, doc, visible, access, cache), ITEM_SNIPPET_SIZE))
                summary["warehouse"] = _warehouse(frappe, doc, visible, access)
                rows.append(summary)
            return {"rows": rows, "next_offset": None}

    # Only supplier-filtered requests count projected matches instead of native rows.
    matched_paging = "supplier" in payload
    start, skip = (0, offset) if matched_paging else (offset, 0)
    rows = []
    while True:
        candidates = _receipt_names(frappe, statuses, start=start, length=PAGE_SIZE + 1)
        window = candidates if matched_paging else candidates[:PAGE_SIZE]
        for summary, doc, visible, access in _matching_rows(frappe, statuses, window, search, supplier, cache):
            if skip:
                skip -= 1
                continue
            if len(rows) == PAGE_SIZE:
                return {"rows": rows, "next_offset": offset + PAGE_SIZE}
            summary["warehouse"] = _warehouse(frappe, doc, visible, access)
            rows.append(summary)
        if len(candidates) <= PAGE_SIZE:
            return {"rows": rows, "next_offset": None}
        if not matched_paging:
            return {"rows": rows, "next_offset": offset + PAGE_SIZE}
        start += len(candidates)
        cache.clear()


class _UnsupportedReview(Exception):
    pass


def _unsupported(_frappe):
    raise _UnsupportedReview


def _optional_review(gateway, doc, summary, items):
    frappe = gateway.frappe
    if summary["warehouse"] is None or summary["posting_date"] is None:
        return None, "unavailable"
    # Native review can only project a single line; it must not bypass browse visibility.
    if len(doc.get("items") or ()) == 1 and not items:
        return None, "unavailable"
    try:
        review = native._review_fields(gateway, doc, invalid=_unsupported)
        posted = summary["docstatus"] == 1
        if not native._ledger_matches(frappe, doc, posted=posted):
            return None, "unavailable"
        if not posted and not review["can_submit"] and not native._purchase_settings_supported(frappe):
            return None, "unsupported"
        if not posted and summary["posting_date"] != frappe.utils.nowdate():
            review["can_submit"] = False
            return review, "stale"
        if review["can_submit"]:
            review["can_submit"] = all(
                frappe.permissions.has_user_permission(doc, user=frappe.session.user, ptype=ptype)
                for ptype in ("write", "submit")
            )
        if review["can_submit"]:
            native._require_post_inputs(gateway, review, invalid=_unsupported)
            if not native._unique_delivery(frappe, review):
                return None, "unavailable"
        return review, "available"
    except _UnsupportedReview:
        return None, "unsupported"
    except Exception:
        # Only the optional Clinic review degrades; authorization and the
        # native summary have already succeeded. A failed check grants nothing.
        return None, "unavailable"


def _lot_review_available(gateway, doc, items, csrf_token):
    """True only for a positively supported, authorized single-line lot receipt.

    Legacy receipts pay one field check: without a visible bundle on the single
    line nothing further is read. Hidden, masked, unsupported or failed review
    paths return False and never change the general review state.
    """
    frappe = gateway.frappe
    messages = frappe.local.message_log
    prior_messages = list(messages)
    try:
        if not items:
            return False
        lines = doc.get("items") or ()
        if len(lines) != 1:
            return False
        access = doc.get_permlevel_access("read")
        meta = frappe.get_meta(native.LINE)
        fields = _visible_fields(meta, ("serial_and_batch_bundle",), access,
                                 parenttype=native.RECEIPT)
        if "serial_and_batch_bundle" not in fields or not lines[0].get("serial_and_batch_bundle"):
            return False
        if native._lot_linked(doc):
            name = doc.get("name")
            status = native.lot_status(gateway, {"name": name}, csrf_token)
            return (isinstance(status, dict) and status.get("name") == name
                    and type(status.get("docstatus")) is int
                    and status["docstatus"] == doc.get("docstatus"))
        native._lot_review(gateway, doc, invalid=_unsupported)
        return True
    except Exception:
        return False
    finally:
        # Suppress only optional lot review messages, including on a caught
        # native PermissionError; never serialize internal bundle facts.
        frappe.local.message_log = prior_messages


def _delivery_review_available(gateway, name, docstatus, csrf_token):
    if not (delivery_receipts._draft_enabled(gateway) and delivery_receipts._workflow_enabled(gateway)):
        return False
    frappe = gateway.frappe
    prior_messages = list(frappe.local.message_log)
    try:
        status = delivery_receipts._delivery_status(gateway, {"name": name}, csrf_token)
    except (frappe.PermissionError, frappe.ValidationError) as error:
        if type(error) not in (frappe.PermissionError, frappe.ValidationError):
            raise
        return False
    finally:
        frappe.local.message_log = prior_messages
    # The exact status guard owns profile and field authorization. Do not
    # expose the projection, version, or any write capability here.
    return (isinstance(status, dict) and status.get("name") == name
            and type(status.get("docstatus")) is int and status["docstatus"] == docstatus)


def _standalone_invoice_source(frappe, doc, items, access):
    """Offer a preview, not write authority. The mapper checks current billable quantity."""
    from clinic_ui.endpoints import po_receipts as po, supplier_invoices as invoices

    lines = doc.get("items") or ()
    if not po._docstatus(doc, 1) or not lines or len(lines) != len(items):
        return None
    header = invoices.RECEIPT_HEADER
    fields = invoices.RECEIPT_LINE
    prior_messages = list(frappe.local.message_log)
    try:
        if (not all(frappe.has_permission(invoices.INVOICE, ptype=p) for p in ("read", "create"))
                or set(header) != _visible_fields(doc.meta, header, access)
                or set(fields) != _visible_fields(frappe.get_meta(native.LINE), fields, access, parenttype=native.RECEIPT)
                or doc.get("is_return") or doc.get("return_against") or doc.get("status") == "Closed"):
            return None
        names = set()
        for line in lines:
            name = line.get("name")
            if (not invoices._child(line, doc, native.LINE) or name in names
                    or not frappe.permissions.has_user_permission(line, user=frappe.session.user, ptype="read")
                    or invoices._po_pair(frappe, line, "purchase_order_item") is not None):
                return None
            if len(lines) > 1 and (not all(native._text(line.get(field)) for field in ("item_code", "uom"))
                                  or not all(native._positive(line.get(field)) for field in ("qty", "rate"))):
                return None
            names.add(name)
    except (frappe.PermissionError, frappe.ValidationError):
        return None
    finally:
        frappe.local.message_log = prior_messages
    modified = po._version(doc.get("modified"))
    if modified:
        return {"receipt": doc.get("name"), "receipt_modified": modified}
    return None


def receipt_detail(gateway, payload, csrf_token):
    frappe = native._authorize(gateway, csrf_token)
    name = payload.get("name")
    if set(payload) - {"query"} != {"name"} or not native._text(name):
        native._invalid(frappe)
    search = _search_text(frappe, payload.get("query", "")).casefold()
    statuses = (0, 1)
    doc = _exact_doc(frappe, name, statuses)
    if doc is None:
        gateway.deny()
    cache = {}
    summary, visible, access = _headers(frappe, doc, cache)
    summary["warehouse"] = _warehouse(frappe, doc, visible, access)
    items = [
        dict(item, matches_query=_item_matches(item, search))
        for item in _items(frappe, doc, visible, access, cache)
    ]
    review, state = _optional_review(gateway, doc, summary, items)
    detail = {
        "summary": summary, "items": items, "review": review, "review_state": state,
        "lot_review_available": _lot_review_available(gateway, doc, items, csrf_token),
    }
    if _delivery_review_available(gateway, name, summary["docstatus"], csrf_token):
        detail["delivery_review_available"] = True
    source = _standalone_invoice_source(frappe, doc, items, access)
    if source:
        detail["invoice_source"] = source
    return detail
