"""Read-only, native-permission-scoped Purchase Receipt browsing."""

import math

from clinic_ui.endpoints import purchase_receipts as native

PAGE_SIZE = 25
TEXT_FIELDS = ("supplier", "supplier_delivery_note")
SUMMARY_FIELDS = (*TEXT_FIELDS, "posting_date", "currency", "grand_total")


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


def _headers(doc):
    access = doc.get_permlevel_access("read")
    visible = _visible_fields(doc.meta, (*SUMMARY_FIELDS, "items"), access)
    return _header(doc, visible), visible, access


def list_receipts(gateway, payload, csrf_token):
    frappe = native._authorize(gateway, csrf_token)
    status, query, offset = payload.get("status"), payload.get("query"), payload.get("offset")
    if (set(payload) != {"status", "query", "offset"} or status not in ("all", "draft", "posted")
            or not isinstance(query, str) or type(offset) is not int or offset < 0 or offset % PAGE_SIZE):
        native._invalid(frappe)
    query = query.strip()
    if len(query) > 140:
        native._invalid(frappe)
    search = query.casefold()
    statuses = {"all": (0, 1), "draft": (0,), "posted": (1,)}[status]

    # A readable exact receipt ID takes precedence over text matches.
    if search and (doc := _exact_doc(frappe, query, statuses)) is not None:
        rows = []
        if offset == 0:
            summary, visible, access = _headers(doc)
            summary["warehouse"] = _warehouse(frappe, doc, visible, access)
            rows.append(summary)
        return {"rows": rows, "next_offset": None}

    # One query-independent window: hidden text cannot influence continuation.
    candidates = _receipt_names(frappe, statuses, start=offset, length=PAGE_SIZE + 1)
    rows = []
    for candidate in candidates[:PAGE_SIZE]:
        doc = _read_doc(frappe, candidate["name"], statuses)
        if doc is None:
            continue
        summary, visible, access = _headers(doc)
        if search and not any(search in (summary[field] or "").casefold() for field in TEXT_FIELDS):
            continue
        summary["warehouse"] = _warehouse(frappe, doc, visible, access)
        rows.append(summary)
    return {"rows": rows, "next_offset": offset + PAGE_SIZE if len(candidates) > PAGE_SIZE else None}


class _UnsupportedReview(Exception):
    pass


def _unsupported(_frappe):
    raise _UnsupportedReview


def _optional_review(gateway, doc, summary):
    frappe = gateway.frappe
    if summary["warehouse"] is None or summary["posting_date"] is None:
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


def receipt_detail(gateway, payload, csrf_token):
    frappe = native._authorize(gateway, csrf_token)
    name = payload.get("name")
    if set(payload) != {"name"} or not native._text(name):
        native._invalid(frappe)
    statuses = (0, 1)
    doc = _exact_doc(frappe, name, statuses)
    if doc is None:
        gateway.deny()
    summary, visible, access = _headers(doc)
    summary["warehouse"] = _warehouse(frappe, doc, visible, access)
    review, state = _optional_review(gateway, doc, summary)
    return {"summary": summary, "review": review, "review_state": state}
