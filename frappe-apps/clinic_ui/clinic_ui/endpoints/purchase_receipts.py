"""Single-line standalone native stock receipt; no accounting or stock writes of our own."""

import hashlib
import json
import math
import re

from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime import purchase_receipts as native

RECEIPT = "Purchase Receipt"
LINE = "Purchase Receipt Item"
DELIVERY_KEY = ("company", "supplier", "supplier_delivery_note")
DRAFT_TEXT = {*DELIVERY_KEY, "item_code", "stock_uom", "warehouse"}
REVIEW_HEADER = (*DELIVERY_KEY, "currency", "items", "net_total", "grand_total")
REVIEW_LINE = ("item_code", "stock_uom", "warehouse", "qty", "rate")
ITEM_FILTERS = {
    "disabled": 0, "is_stock_item": 1, "is_purchase_item": 1, "is_fixed_asset": 0,
    "has_batch_no": 0, "has_serial_no": 0, "inspection_required_before_purchase": 0,
    "has_variants": 0,
}
SUPPLIER_FILTERS = {"disabled": 0, "is_internal_supplier": 0}
HEADER_EXCLUDED = (
    "is_return", "return_against", "amended_from", "is_internal_supplier", "inter_company_reference",
    "is_subcontracted", "is_old_subcontracting_flow", "subcontracting_receipt", "supplied_items",
    "set_from_warehouse", "rejected_warehouse", "taxes", "taxes_and_charges",
    "buying_price_list", "set_posting_time",
    "additional_discount_percentage", "discount_amount", "base_discount_amount",
    "total_taxes_and_charges", "base_total_taxes_and_charges", "taxes_and_charges_added",
    "taxes_and_charges_deducted", "base_taxes_and_charges_added", "base_taxes_and_charges_deducted",
    "rounding_adjustment", "base_rounding_adjustment",
)
LINE_EXCLUDED = (
    "purchase_order", "purchase_order_item", "material_request", "material_request_item",
    "sales_order", "sales_order_item", "subcontracting_receipt_item", "from_warehouse",
    "rejected_warehouse", "rejected_qty", "quality_inspection", "serial_and_batch_bundle",
    "rejected_serial_and_batch_bundle", "serial_no", "rejected_serial_no", "batch_no",
    "is_fixed_asset", "is_free_item", "allow_zero_valuation_rate", "item_tax_template",
    "item_tax_amount", "discount_percentage", "discount_amount", "distributed_discount_amount",
    "margin_rate_or_amount", "landed_cost_voucher_amount", "amount_difference_with_purchase_invoice",
    "sales_incoming_rate", "bom", "rm_supp_cost",
)


def _authorize(gateway, csrf_token):
    common.begin(gateway)
    result = production_read.authorize_if_selected(gateway, ("PHA",), begun=True, strict_selection=True)
    if result is None or not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    frappe = gateway.frappe
    if not frappe.has_permission(RECEIPT, ptype="read"):
        gateway.deny()
    return frappe


def _invalid(frappe):
    frappe.throw("This purchase receipt is invalid or outside the supported standalone stock workflow.",
                 frappe.ValidationError)


def _text(value):
    return (isinstance(value, str) and 0 < len(value) <= 140 and value == value.strip()
            and not re.search(r"[\x00-\x1f\x7f]", value))


def _positive(value):
    return type(value) in (int, float) and 0 < value < 10**12


def _matches(left, right):
    if left is None or right is None:
        return False
    left, right = float(left), float(right)
    return math.isclose(left, right, rel_tol=0, abs_tol=max(1e-9, 4 * math.ulp(right)))


def _choice_rows(frappe, doctype, filters, fields):
    """Native list/select visibility, plus restrictions scoped to Purchase Receipt."""
    try:
        rows = frappe.get_list(
            doctype, filters=filters, fields=fields, order_by="name asc", limit_page_length=0,
        )
    except frappe.PermissionError:
        return []
    permissions = frappe.permissions.get_user_permissions(frappe.session.user).get(doctype, [])
    if not permissions:
        return rows
    allowed = set(frappe.permissions.get_allowed_docs_for_doctype(permissions, RECEIPT))
    return [row for row in rows if row["name"] in allowed] if allowed else rows


def _require_choice(gateway, doctype, name, **filters):
    rows = _choice_rows(gateway.frappe, doctype, {"name": name, **filters}, ["name"])
    if not any(row["name"] == name for row in rows):
        gateway.deny()


def _company_currency(frappe, company):
    # Company can be link-selectable without granting read on its record.
    # Read only the native transaction default, after checking Company scope.
    return frappe.db.get_value("Company", company, "default_currency")


def _currency(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Z]{3}", value)


def _masked_fields(meta, parenttype=None):
    return {df.fieldname for df in meta.get_masked_fields(parenttype=parenttype)}


def _purchase_settings_supported(frappe):
    return (
        frappe.db.get_single_value("Buying Settings", "po_required", cache=False) != "Yes"
        and frappe.db.get_single_value(
            "Stock Settings", "auto_insert_price_list_rate_if_missing", cache=False,
        ) not in (1, "1")
    )


def options(gateway, payload, csrf_token):
    from clinic_ui.endpoints import receipt_supplier

    frappe = _authorize(gateway, csrf_token)
    company = payload.get("company")
    supplier_limit = payload.get("supplier_limit")
    if (set(payload) - {"company", "supplier_limit"}
            or ("company" in payload and not _text(company))
            or ("supplier_limit" in payload and (
                type(supplier_limit) is not int or not 1 <= supplier_limit <= receipt_supplier.MAX_PAGE_SIZE
            ))):
        _invalid(frappe)
    meta = frappe.get_meta(RECEIPT)
    if ("currency" not in meta.get_permitted_fieldnames(permission_type="read")
            or "currency" in _masked_fields(meta)):
        gateway.deny()
    companies = []
    for row in _choice_rows(frappe, "Company", {}, ["name"]):
        currency = _company_currency(frappe, row["name"])
        if _currency(currency):
            companies.append({"name": row["name"], "currency": currency})
    allowed_companies = {row["name"] for row in companies}
    if company is not None and company not in allowed_companies:
        gateway.deny()
    filters = {"is_group": 0, "disabled": 0}
    if company:
        filters["company"] = company
    warehouses = _choice_rows(frappe, "Warehouse", filters, ["name", "company"])
    items = _choice_rows(frappe, "Item", ITEM_FILTERS, ["name", "stock_uom"])
    if supplier_limit is None:
        suppliers = _choice_rows(frappe, "Supplier", SUPPLIER_FILTERS, ["name"])
        supplier_page = {}
    else:
        suppliers, has_more = receipt_supplier.bounded_suppliers(frappe, supplier_limit)
        supplier_page = {"suppliers_has_more": has_more}
    return {
        "companies": companies,
        "suppliers": suppliers,
        **supplier_page,
        "items": [row for row in items if _text(row.get("stock_uom"))],
        "warehouses": [row for row in warehouses if row.get("company") in allowed_companies],
        "can_create": bool(frappe.has_permission(RECEIPT, ptype="create")
                           and _purchase_settings_supported(frappe)),
        "supplier_creation": receipt_supplier.creation_options(gateway),
    }


def _require_permission(gateway, doc, ptype):
    frappe = gateway.frappe
    if (not frappe.has_permission(RECEIPT, ptype=ptype, doc=doc)
            or not frappe.permissions.has_user_permission(doc, user=frappe.session.user, ptype=ptype)):
        gateway.deny()


def _named(gateway, name, *, lock=False):
    frappe = gateway.frappe
    try:
        doc = frappe.get_doc(RECEIPT, name, for_update=lock)
    except frappe.DoesNotExistError:
        gateway.deny()
    _require_permission(gateway, doc, "read")
    if doc.get("name") != name:
        gateway.deny()
    return doc


def _lock_supplier(gateway, supplier):
    # Supplier Delivery Note is not unique. Cooperating Clinic writers lock
    # Supplier before taking any receipt locks.
    if not gateway.frappe.db.get_value("Supplier", supplier, "name", for_update=True):
        gateway.deny()


def _delivery_names(frappe, key, *, lock=False):
    return frappe.db.get_values(RECEIPT, key, "name", pluck=True, limit=2, for_update=lock)


def _unique_delivery(frappe, reviewed, *, lock=False):
    key = {field: reviewed[field] for field in DELIVERY_KEY}
    # Include unreadable siblings in the uniqueness check; never load or
    # disclose them. Only the selected exact receipt may satisfy it.
    names = _delivery_names(frappe, key, lock=lock)
    return len(names) == 1 and names[0] == reviewed["name"]


def _delivery_matches(gateway, key, *, lock=False):
    frappe = gateway.frappe
    _require_choice(gateway, "Company", key["company"])
    _require_choice(gateway, "Supplier", key["supplier"])
    if lock:
        _lock_supplier(gateway, key["supplier"])
    names = _delivery_names(frappe, key, lock=lock)
    docs = [_named(gateway, name, lock=lock) for name in names]
    # The database collation may equate case variants. Never return a
    # different exact key; treat it as a conflict rather than authorizing a retry.
    exact = all(all(doc.get(field) == value for field, value in key.items()) for doc in docs)
    return docs, exact


def _require_receivable(frappe, company, item_code, stock_uom, *, invalid=_invalid):
    item = frappe.get_doc("Item", item_code)
    if (item.get("stock_uom") != stock_uom or item.get("taxes")
            or any((item.get(field) or 0) != value for field, value in ITEM_FILTERS.items())
            or not _purchase_settings_supported(frappe)
            or frappe.db.get_value("Purchase Taxes and Charges Template", {"company": company, "is_default": 1})):
        invalid(frappe)


def _require_visible_review(gateway, doc):
    access = doc.get_permlevel_access("read")
    for meta, fields, parenttype in (
        (doc.meta, REVIEW_HEADER, None),
        (gateway.frappe.get_meta(LINE), REVIEW_LINE, RECEIPT),
    ):
        if (set(fields).intersection(_masked_fields(meta, parenttype))
                or any((df := meta.get_field(field)) is None
                       or (df.permlevel and df.permlevel not in access) for field in fields)):
            gateway.deny()


def _review_fields(gateway, doc, *, invalid=_invalid):
    frappe = gateway.frappe
    _require_visible_review(gateway, doc)
    items = doc.get("items")
    if (doc.get("docstatus") not in (0, 1) or len(items or ()) != 1
            or not all(_text(doc.get(field)) for field in DELIVERY_KEY)
            or not _currency(doc.get("currency")) or doc.get("conversion_rate") != 1
            or any(doc.get(field) for field in HEADER_EXCLUDED)):
        invalid(frappe)
    line = items[0]
    if (not all(_text(line.get(field)) for field in ("item_code", "stock_uom", "warehouse"))
            or line.get("uom") != line.get("stock_uom") or line.get("conversion_factor") != 1
            or any(line.get(field) for field in LINE_EXCLUDED)
            or line.get("item_tax_rate") not in (None, "", "{}")
            or doc.get("set_warehouse") not in (None, "", line.get("warehouse"))):
        invalid(frappe)
    qty, rate = line.get("qty"), line.get("rate")
    total = doc.get("net_total")
    if (not _positive(qty) or not _positive(rate) or not _positive(total)
            or not all(_matches(qty, value) for value in
                       (line.get("stock_qty"), line.get("received_qty"), doc.get("total_qty")))
            or not _matches(rate, line.get("net_rate"))
            or not _matches(total, frappe.utils.flt(qty * rate, doc.precision("net_total")))
            or not all(_matches(total, doc.get(field)) for field in
                       ("total", "base_total", "base_net_total", "grand_total", "base_grand_total"))
            or not all(_matches(total, line.get(field)) for field in
                       ("amount", "base_amount", "net_amount", "base_net_amount"))
            or not _matches(line.get("valuation_rate"), total / qty)):
        invalid(frappe)

    _require_choice(gateway, "Company", doc.get("company"))
    _require_choice(gateway, "Warehouse", line.get("warehouse"), company=doc.get("company"))
    result = {field: doc.get(field) for field in (*DELIVERY_KEY, "currency")}
    result.update({field: line.get(field) for field in REVIEW_LINE})
    result.update(name=doc.get("name"), qty=float(qty), rate=float(rate),
                  net_total=float(total), grand_total=float(doc.get("grand_total")))
    posting_date = str(doc.get("posting_date") or "")
    if not _text(result["name"]) or not doc.get("modified") or not posting_date:
        invalid(frappe)
    version = hashlib.sha256(json.dumps(
        [str(doc.get("modified")), posting_date, result], sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    result.update(
        version=version,
        docstatus=int(doc.get("docstatus")),
        can_submit=bool(
            not doc.get("docstatus") and posting_date == frappe.utils.nowdate()
            and _purchase_settings_supported(frappe) and all(
                frappe.has_permission(RECEIPT, ptype=ptype, doc=doc) for ptype in ("write", "submit")
            )
        ),
    )
    return result


def _review(gateway, doc):
    result = _review_fields(gateway, doc)
    if result["docstatus"] == 1:
        _check_ledger(gateway.frappe, doc, posted=True)
    return result


def _ledger_matches(frappe, doc, *, posted):
    line = doc.get("items")[0]
    rows = frappe.db.get_values(
        "Stock Ledger Entry",
        {"voucher_type": RECEIPT, "voucher_no": doc.get("name"), "is_cancelled": 0},
        ["voucher_type", "voucher_no", "voucher_detail_no", "item_code", "warehouse",
         "actual_qty", "incoming_rate"],
        as_dict=True, limit=2,
    )
    if not posted:
        return not rows
    return (len(rows) == 1 and rows[0]["voucher_type"] == RECEIPT
            and rows[0]["voucher_no"] == doc.get("name") and bool(line.get("name"))
            and rows[0]["voucher_detail_no"] == line.get("name")
            and all(rows[0][field] == line.get(field) for field in ("item_code", "warehouse"))
            and (rows[0]["actual_qty"] or 0) > 0 and (rows[0]["incoming_rate"] or 0) > 0
            and _matches(rows[0]["actual_qty"], line.get("stock_qty"))
            and _matches(rows[0]["incoming_rate"], line.get("valuation_rate")))


def _check_ledger(frappe, doc, *, posted):
    if not _ledger_matches(frappe, doc, posted=posted):
        _invalid(frappe)


def create_draft(gateway, payload, csrf_token):
    frappe = _authorize(gateway, csrf_token)
    if not frappe.has_permission(RECEIPT, ptype="create"):
        gateway.deny()
    if (set(payload) != DRAFT_TEXT | {"qty", "rate"}
            or not all(_text(payload[field]) for field in DRAFT_TEXT)
            or not all(_positive(payload[field]) for field in ("qty", "rate"))):
        _invalid(frappe)
    key = {field: payload[field] for field in DELIVERY_KEY}
    matches, _ = _delivery_matches(gateway, key, lock=True)
    if matches:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    company, supplier = key["company"], key["supplier"]
    warehouse, item_code, stock_uom = (payload[field] for field in ("warehouse", "item_code", "stock_uom"))
    _require_choice(gateway, "Supplier", supplier, **SUPPLIER_FILTERS)
    _require_choice(gateway, "Warehouse", warehouse, is_group=0, disabled=0, company=company)
    _require_choice(gateway, "Item", item_code)
    _require_receivable(frappe, company, item_code, stock_uom)
    currency = _company_currency(frappe, company)
    if not _currency(currency):
        _invalid(frappe)
    doc = frappe.get_doc({
        "doctype": RECEIPT, **key, "currency": currency, "conversion_rate": 1,
        "set_warehouse": warehouse,
        "items": [{
            "item_code": item_code, "warehouse": warehouse, "uom": stock_uom, "stock_uom": stock_uom,
            "conversion_factor": 1, "qty": payload["qty"], "received_qty": payload["qty"],
            "rate": payload["rate"],
        }],
    })
    _require_permission(gateway, doc, "create")
    native.insert_draft(doc)
    doc = _named(gateway, doc.get("name"), lock=True)
    result = _review(gateway, doc)
    if (result["docstatus"] != 0 or result["currency"] != currency
            or any(result[field] != payload[field] for field in DRAFT_TEXT | {"qty", "rate"})):
        _invalid(frappe)
    _check_ledger(frappe, doc, posted=False)
    return result


def status(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token)
    if not all(_text(value) for value in payload.values()):
        _invalid(gateway.frappe)
    if set(payload) == {"name"}:
        return _review(gateway, _named(gateway, payload["name"]))
    if set(payload) != set(DELIVERY_KEY):
        _invalid(gateway.frappe)
    docs, exact = _delivery_matches(gateway, payload)
    if len(docs) > 1 or not exact:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    return _review(gateway, docs[0]) if docs else None


def _require_post_inputs(gateway, reviewed, *, invalid=_invalid):
    frappe = gateway.frappe
    company = reviewed["company"]
    _require_choice(gateway, "Supplier", reviewed["supplier"], **SUPPLIER_FILTERS)
    _require_choice(gateway, "Warehouse", reviewed["warehouse"], company=company, is_group=0, disabled=0)
    _require_choice(gateway, "Item", reviewed["item_code"])
    _require_receivable(frappe, company, reviewed["item_code"], reviewed["stock_uom"], invalid=invalid)
    if reviewed["currency"] != _company_currency(frappe, company):
        invalid(frappe)


def submit_receipt(gateway, payload, csrf_token):
    frappe = _authorize(gateway, csrf_token)
    if set(payload) != {"name", "version"} or not all(_text(value) for value in payload.values()):
        _invalid(frappe)
    # Only discover the lock key here. Re-read the receipt under lock before
    # trusting its current key, state, permissions or review version.
    initial = _named(gateway, payload["name"])
    key = None
    if initial.get("docstatus") == 0:
        _require_visible_review(gateway, initial)
        key = {field: initial.get(field) for field in DELIVERY_KEY}
        if not all(_text(value) for value in key.values()):
            _invalid(frappe)
        _require_choice(gateway, "Supplier", key["supplier"])
        _lock_supplier(gateway, key["supplier"])
    doc = _named(gateway, payload["name"], lock=True)
    reviewed = _review(gateway, doc)
    if reviewed["docstatus"] == 1:
        return reviewed
    for ptype in ("write", "submit"):
        _require_permission(gateway, doc, ptype)
    posting_date = str(doc.get("posting_date"))
    # ERPNext resets posting date/time to "now" during validation. Avoid
    # silently posting on a date different from the reviewed draft.
    if (key != {field: reviewed[field] for field in DELIVERY_KEY}
            or payload["version"] != reviewed["version"] or posting_date != frappe.utils.nowdate()):
        return gateway.respond_write(409, {"code": "STALE_VERSION"})
    _require_post_inputs(gateway, reviewed)
    if not _unique_delivery(frappe, reviewed, lock=True):
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    _check_ledger(frappe, doc, posted=False)
    native.post_receipt(doc)
    doc = _named(gateway, reviewed["name"], lock=True)
    result = _review(gateway, doc)
    if (result["docstatus"] != 1 or str(doc.get("posting_date")) != posting_date or any(
        result[field] != reviewed[field] for field in result.keys() - {"version", "docstatus", "can_submit"}
    )):
        _invalid(frappe)
    # Exceptions after insert/submit must escape: Frappe owns commit/rollback.
    return result
