"""Single-line native stock receipts; no accounting or stock writes of our own."""

import hashlib
import hmac
import json
import math
import re
from collections.abc import Mapping
from datetime import date
from decimal import Decimal

from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime import purchase_receipts as native

RECEIPT = "Purchase Receipt"
LINE = "Purchase Receipt Item"
BUNDLE = "Serial and Batch Bundle"
ENTRY = "Serial and Batch Entry"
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
LOT_MAX = 200
_UNSELECTABLE = object()
LOT_PAYLOAD = {*DELIVERY_KEY, "item_code", "stock_uom", "warehouse", "qty", "rate", "lots"}
LOT_PO_LINKS = ("purchase_order", "purchase_order_item")
LOT_PO_FIELDS = {*LOT_PO_LINKS, "po_modified"}
LOT_ITEM_FILTERS = {
    "disabled": 0, "is_stock_item": 1, "is_purchase_item": 1, "is_fixed_asset": 0,
    "has_batch_no": 1, "has_serial_no": 0, "create_new_batch": 0,
    "inspection_required_before_purchase": 0, "has_variants": 0,
}
LOT_LINE_EXCLUDED = tuple(set(LINE_EXCLUDED) - {"serial_and_batch_bundle", *LOT_PO_LINKS})
LOT_LINE_FIELDS = (
    "item_code", "stock_uom", "uom", "warehouse", "qty", "stock_qty", "received_qty",
    "rate", "net_rate", "valuation_rate", "amount", "net_amount", "conversion_factor",
    "serial_and_batch_bundle", *LOT_PO_LINKS,
)



def _authorize(gateway, csrf_token, *, signed_lots=False):
    common.begin(gateway)
    result = production_read.authorize_if_selected(gateway, ("PHA",), begun=True, strict_selection=True)
    if result is None or not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    frappe = gateway.frappe
    if not frappe.has_permission(RECEIPT, ptype="read"):
        gateway.deny()
    if signed_lots:
        key = result[0].epoch_secret
        if not isinstance(key, bytes) or not key:
            gateway.deny()
        return frappe, key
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
        and _item_price_safe(frappe)
    )


def _item_price_safe(frappe):
    if frappe.db.get_single_value(
        "Stock Settings", "auto_insert_price_list_rate_if_missing", cache=False,
    ) not in (1, "1"):
        return True
    # ERPNext insert_item_price checks this same current-user permission
    # before inserting or updating a price. Unknown authority is not denial.
    try:
        return frappe.has_permission("Item Price", ptype="write") is False
    except Exception:
        return False


def _lot_settings_supported(frappe, *, linked=False):
    return ((_item_price_safe(frappe) if linked else _purchase_settings_supported(frappe))
            and frappe.db.get_single_value(
                "Stock Settings", "enable_serial_and_batch_no_for_item", cache=False,
            ) in (1, "1"))


def _has_doc_override(frappe, doctype, *extra_hooks):
    for hook in ("has_permission", "permission_query_conditions",
                 "override_doctype_class", "extend_doctype_class", *extra_hooks):
        entries = frappe.get_hooks(hook, default={})
        if not isinstance(entries, dict) or entries.get(doctype) or entries.get("*"):
            return True
    return False


def _unrestricted_receipt_user_permissions(frappe, user):
    rules = frappe.permissions.get_user_permissions(user)
    if not isinstance(rules, Mapping) or any(
        not _text(doctype) or not isinstance(entries, list) for doctype, entries in rules.items()
    ):
        return False
    if not any(rules.values()):
        return True
    if set(rules) != {"Bank Account"}:
        return False
    bank_rules = rules["Bank Account"]
    if not all(
        isinstance(rule, Mapping) and _text(rule.get("doc"))
        and rule.get("applicable_for") == "Bank Account"
        for rule in bank_rules
    ):
        return False
    # Native User Permissions apply to parent and child links. Accept only an
    # explicit Bank Account selector rule proven neutral across this workflow.
    for doctype in (
        RECEIPT, LINE, "Batch", "Item", BUNDLE, ENTRY, "Company", "Supplier", "Warehouse",
    ):
        allowed = frappe.permissions.get_allowed_docs_for_doctype(bank_rules, doctype)
        if not isinstance(allowed, list) or allowed:
            return False
    return True


def _delivery_scope(frappe, *, strict=False):
    """Only unrestricted receipt readers can learn a delivery-key collision.

    A hidden existing receipt must still block another insert. A restricted
    actor cannot probe the difference between hidden and absent via writes
    or delivery-key recovery; exact authorized receipt read remains separate.
    """
    try:
        meta = frappe.get_meta(RECEIPT)
        user = frappe.session.user
        role = frappe.permissions.get_role_permissions(meta, user=user, is_owner=False)
        if (not role.get("read") or "read" in role.get("if_owner", {})
                or not _unrestricted_receipt_user_permissions(frappe, user)):
            return False
        if (set(DELIVERY_KEY).intersection(_masked_fields(meta))
                or any((df := meta.get_field(field)) is None or df.permlevel
                       for field in DELIVERY_KEY)):
            return False
        return not _has_doc_override(frappe, RECEIPT) and not frappe.db.exists("Server Script", {
            "reference_doctype": RECEIPT, "script_type": "Permission Query", "disabled": 0,
        })
    except Exception:
        if strict:
            raise
        return False


def _can_assign_receipt_lots(frappe):
    """Optional capability for the native lot editor; false on any doubt.

    No new site flag or grant is introduced. The verified configuration is the
    site-wide explicit batch workflow; the actor must already hold the native
    receipt read/create and bundle create permissions this lane writes with.
    PO-linked receipts stay outside this capability until their own gate clears.
    """
    return bool(
        _lot_settings_supported(frappe)
        and frappe.has_permission(RECEIPT, ptype="read")
        and frappe.has_permission(RECEIPT, ptype="create")
        and frappe.has_permission(BUNDLE, ptype="read")
        and frappe.has_permission(BUNDLE, ptype="create")
        and frappe.has_permission("Batch", ptype="select")
        and _delivery_scope(frappe)
    )


def options(gateway, payload, csrf_token):
    from clinic_ui.endpoints import delivery_receipts, receipt_supplier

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
    result = {
        "companies": companies,
        "suppliers": suppliers,
        **supplier_page,
        "items": [row for row in items if _text(row.get("stock_uom"))],
        "warehouses": [row for row in warehouses if row.get("company") in allowed_companies],
        "can_create": bool(frappe.has_permission(RECEIPT, ptype="create")
                           and _purchase_settings_supported(frappe) and _delivery_scope(frappe)),
        "can_assign_receipt_lots": _can_assign_receipt_lots(frappe),
        "supplier_creation": receipt_supplier.creation_options(gateway),
    }
    if delivery_receipts._draft_enabled(gateway) and result["can_create"] and _lot_settings_supported(frappe):
        result["can_record_delivery"] = True
    return result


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


def _delivery_matches(gateway, key, *, lock=False, strict=False):
    frappe = gateway.frappe
    if not _delivery_scope(frappe, strict=strict):
        gateway.deny()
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


def _buying_price_list_facts(frappe, doc, *, invalid):
    price_list = doc.get("buying_price_list")
    if not price_list:
        return None
    currency = doc.get("currency")
    if (not _text(price_list) or doc.get("price_list_currency") != currency
            or doc.get("plc_conversion_rate") != 1
            or currency != _company_currency(frappe, doc.get("company"))
            or price_list != frappe.db.get_single_value("Buying Settings", "buying_price_list", cache=False)):
        invalid(frappe)
    # Match the native actor resolution, not a static fallback or cached new-doc template.
    df = doc.meta.get_field("buying_price_list")
    if not df or df.fieldtype != "Link" or df.options != "Price List":
        invalid(frappe)
    permissions = frappe.permissions.get_user_permissions(frappe.session.user).get(df.options, [])
    allowed, default_doc = frappe.permissions.filter_allowed_docs_for_doctype(
        permissions, df.parent, with_default_doc=True,
    )
    get_user_default = frappe.get_attr("frappe.model.create_new.get_user_default_value")
    if price_list != get_user_default(df, frappe.defaults.get_defaults(), permissions, allowed, default_doc):
        invalid(frappe)
    details = frappe.db.get_value("Price List", price_list, ["enabled", "buying", "currency"], as_dict=True)
    if (not details or details.get("enabled") != 1 or details.get("buying") != 1
            or details.get("currency") != currency):
        invalid(frappe)
    return price_list, currency, 1


def _review_fields_with_price_list(gateway, doc, *, invalid=_invalid):
    frappe = gateway.frappe
    _require_visible_review(gateway, doc)
    items = doc.get("items")
    if (doc.get("docstatus") not in (0, 1) or len(items or ()) != 1
            or not all(_text(doc.get(field)) for field in DELIVERY_KEY)
            or not _currency(doc.get("currency")) or doc.get("conversion_rate") != 1
            or any(doc.get(field) for field in HEADER_EXCLUDED if field != "buying_price_list")):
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
    price_list_facts = _buying_price_list_facts(frappe, doc, invalid=invalid)
    result = {field: doc.get(field) for field in (*DELIVERY_KEY, "currency")}
    result.update({field: line.get(field) for field in REVIEW_LINE})
    result.update(name=doc.get("name"), qty=float(qty), rate=float(rate),
                  net_total=float(total), grand_total=float(doc.get("grand_total")))
    posting_date = str(doc.get("posting_date") or "")
    if not _text(result["name"]) or not doc.get("modified") or not posting_date:
        invalid(frappe)
    version_fields = [str(doc.get("modified")), posting_date, result]
    if price_list_facts is not None:
        version_fields.append(price_list_facts)
    version = hashlib.sha256(json.dumps(version_fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    result.update(
        version=version,
        docstatus=int(doc.get("docstatus")),
        can_submit=bool(
            not doc.get("docstatus") and posting_date == frappe.utils.nowdate()
            and _purchase_settings_supported(frappe) and _delivery_scope(frappe) and all(
                frappe.has_permission(RECEIPT, ptype=ptype, doc=doc) for ptype in ("write", "submit")
            )
        ),
    )
    return result, price_list_facts


def _review_fields(gateway, doc, *, invalid=_invalid):
    result, _ = _review_fields_with_price_list(gateway, doc, invalid=invalid)
    return result


def _review_with_price_list(gateway, doc):
    result, price_list_facts = _review_fields_with_price_list(gateway, doc)
    if result["docstatus"] == 1:
        _check_ledger(gateway.frappe, doc, posted=True)
    return result, price_list_facts


def _review(gateway, doc):
    result, _ = _review_with_price_list(gateway, doc)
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
    reviewed, price_list_facts = _review_with_price_list(gateway, doc)
    if reviewed["docstatus"] == 1:
        return reviewed
    if not _delivery_scope(frappe):
        gateway.deny()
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
    result, posted_price_list_facts = _review_with_price_list(gateway, doc)
    if (result["docstatus"] != 1 or str(doc.get("posting_date")) != posting_date
            or posted_price_list_facts != price_list_facts or any(
                result[field] != reviewed[field]
                for field in result.keys() - {"version", "docstatus", "can_submit"}
            )):
        _invalid(frappe)
    # Exceptions after insert/submit must escape: Frappe owns commit/rollback.
    return result


# --- lot-aware draft lane -------------------------------------------------
#
# The standalone draft 6 + 4 lifecycle, same-draft/same-bundle edit and
# rejected-save rollback were verified on a disposable site. Batch document
# read was denied to the ordinary actor there, so an allocation is validated by
# its native selector scope; expiry is only read (and returned) when the actor
# can also read the Batch document.


def _finite_positive(value):
    return _positive(value)


def _sum_matches(entries, qty):
    return sum(Decimal(str(entry["qty"])) for entry in entries) == Decimal(str(qty))


def _require_doc_permission(gateway, doctype, doc, ptype):
    frappe = gateway.frappe
    if (not frappe.has_permission(doctype, ptype=ptype, doc=doc)
            or not frappe.permissions.has_user_permission(
                doc, user=frappe.session.user, ptype=ptype)):
        gateway.deny()


def _selectable_batches(frappe, item_code, query, limit, *, exact=False):
    """Native link-selector scope for one item; never a Batch document read."""
    try:
        filters = {"item": item_code, "disabled": 0}
        if exact:
            filters["name"] = query
        elif query:
            # Search only the authorized identifier, not link descriptions,
            # item fields or other values that could crowd the result window.
            literal = re.sub(r"([\\%_])", r"\\\1", query)
            filters["name"] = ("like", f"%{literal}%")
        rows = native.select_link("Batch", "", filters, limit)
    except frappe.PermissionError:
        return []
    names = []
    for row in rows or ():
        if isinstance(row, dict):
            name = row.get("value")
        elif isinstance(row, (list, tuple)) and row:
            name = row[0]
        else:
            name = None
        if (_text(name) and name not in names
                and (name == query if exact else query.casefold() in name.casefold())):
            names.append(name)
    return names


def _batch_selector_complete_scope(frappe):
    """Prove stock selector can't be broader than document-level Batch select."""
    try:
        user = frappe.session.user
        roles = frappe.permissions.get_role_permissions(
            frappe.get_meta("Batch"), user=user, is_owner=False,
        )
        return bool((roles.get("select") or roles.get("read"))
                    and not {"select", "read"}.intersection(roles.get("if_owner", {}))
                    and _unrestricted_receipt_user_permissions(frappe, user)
                    and not _has_doc_override(frappe, "Batch", "standard_queries"))
    except Exception:
        return False


def _lot_expiry(gateway, item_code, batch_no, *, selected=False):
    """Batch identity facts only when the actor can read the Batch document."""
    frappe = gateway.frappe
    if not selected and batch_no not in _selectable_batches(frappe, item_code, batch_no, 1, exact=True):
        return _UNSELECTABLE
    try:
        batch = frappe.get_doc("Batch", batch_no)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        return _UNSELECTABLE
    if (batch.get("name") != batch_no or batch.get("item") != item_code or batch.get("disabled")
            or not frappe.has_permission("Batch", ptype="select", doc=batch)
            or not frappe.permissions.has_user_permission(batch, user=frappe.session.user, ptype="select")):
        return _UNSELECTABLE
    permitted = (frappe.has_permission("Batch", ptype="read", doc=batch)
                 and frappe.permissions.has_user_permission(
                     batch, user=frappe.session.user, ptype="read"))
    if not permitted:
        return None
    meta = frappe.get_meta("Batch")
    df = meta.get_field("expiry_date")
    if (df is None or "expiry_date" in _masked_fields(meta)
            or (df.permlevel and df.permlevel not in batch.get_permlevel_access("read"))):
        return None
    expiry = batch.get("expiry_date")
    return str(expiry) if expiry else None


def _lot_entries(frappe, value, qty):
    if type(value) is not list or not value:
        _invalid(frappe)
    entries, seen = [], set()
    for row in value:
        if type(row) is not dict or set(row) != {"batch_no", "qty"}:
            _invalid(frappe)
        batch, amount = row.get("batch_no"), row.get("qty")
        if not _text(batch) or not _finite_positive(amount) or batch in seen:
            _invalid(frappe)
        seen.add(batch)
        entries.append({"batch_no": batch, "qty": amount})
    if not _sum_matches(entries, qty):
        _invalid(frappe)
    return entries


def _lot_payload(frappe, payload, *, edit):
    allowed = LOT_PAYLOAD | LOT_PO_FIELDS | ({"name", "version"} if edit else set())
    required = LOT_PAYLOAD | ({"name", "version"} if edit else set())
    if set(payload) - allowed or not required <= set(payload):
        _invalid(frappe)
    po = LOT_PO_FIELDS & set(payload)
    if po and po != LOT_PO_FIELDS:
        _invalid(frappe)
    text = {*DELIVERY_KEY, "item_code", "stock_uom", "warehouse"} | po | (
        {"name", "version"} if edit else set())
    if not all(_text(payload[field]) for field in text):
        _invalid(frappe)
    if not all(_finite_positive(payload[field]) for field in ("qty", "rate")):
        _invalid(frappe)
    return {
        "key": {field: payload[field] for field in DELIVERY_KEY},
        "qty": payload["qty"], "rate": payload["rate"],
        "item_code": payload["item_code"], "stock_uom": payload["stock_uom"],
        "warehouse": payload["warehouse"],
        "lots": _lot_entries(frappe, payload["lots"], payload["qty"]),
        **{field: payload.get(field) for field in LOT_PO_FIELDS},
        **({"name": payload["name"], "version": payload["version"]} if edit else {}),
    }


def _lot_linked(doc):
    return any(
        line.get(field) not in (None, "")
        for line in doc.get("items") or () for field in LOT_PO_LINKS
    )


def _authorize_linked_lot(gateway, csrf_token):
    from clinic_ui.endpoints import po_receipts

    po_receipts._authorize(gateway, csrf_token)


def _lot_item(gateway, item_code, stock_uom=None, *, invalid=_invalid):
    frappe = gateway.frappe
    _require_choice(gateway, "Item", item_code)
    try:
        item = frappe.get_doc("Item", item_code)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        gateway.deny()
    _require_doc_permission(gateway, "Item", item, "read")
    _check_lot_item(gateway, item, item_code, stock_uom, invalid=invalid)
    return item


def _check_lot_item(gateway, item, item_code, stock_uom=None, *, invalid=_invalid):
    _require_lot_fields(gateway, item.meta, item.get_permlevel_access("read"),
                        (*LOT_ITEM_FILTERS, "stock_uom"))
    if (item.get("name") != item_code or not _text(item.get("stock_uom"))
            or (stock_uom is not None and item.get("stock_uom") != stock_uom)
            or any((item.get(field) or 0) != value for field, value in LOT_ITEM_FILTERS.items())
            or item.get("taxes")):
        invalid(gateway.frappe)


def _lot_sources(gateway, item_code, entries):
    for entry in entries:
        if _lot_expiry(gateway, item_code, entry["batch_no"]) is _UNSELECTABLE:
            _invalid(gateway.frappe)


def _lot_write_context(gateway, company, supplier, warehouse, currency):
    frappe = gateway.frappe
    _require_choice(gateway, "Supplier", supplier, **SUPPLIER_FILTERS)
    _require_choice(gateway, "Warehouse", warehouse, is_group=0, disabled=0, company=company)
    if (currency != _company_currency(frappe, company)
            or frappe.db.get_value("Purchase Taxes and Charges Template",
                                   {"company": company, "is_default": 1})):
        _invalid(frappe)


def _lot_po(gateway, facts, *, invalid=_invalid):
    from clinic_ui.endpoints import po_receipts

    if not all(_text(facts[field]) for field in LOT_PO_LINKS):
        invalid(gateway.frappe)
    po, poi, _ = po_receipts._load_order_line(gateway, facts, lock=False, mode="status")
    if (not po_receipts._docstatus(po, 1) or not po_receipts._docstatus(poi, 1)
            or po.get("currency") != facts["currency"] or poi.get("uom") != facts["stock_uom"]
            or not po_receipts._version(po.get("modified")) or not _po_selectable(gateway, po)):
        invalid(gateway.frappe)
    return po, poi


def _lot_po_mapping(gateway, facts, item):
    from clinic_ui.endpoints import po_receipts

    po, poi = _lot_po(gateway, facts)
    if po_receipts._version(po.get("modified")) != facts["po_modified"]:
        return None, None
    doc, mapped, remaining = po_receipts._map_manual_receipt(gateway, facts, item, po, poi)
    if (mapped.get("warehouse") != facts["warehouse"] or mapped.get("rate") != facts["rate"]
            or Decimal(str(facts["qty"])) > remaining):
        _invalid(gateway.frappe)
    return doc, poi.get("received_qty") or 0


def _po_selectable(gateway, po):
    frappe = gateway.frappe
    name = po.get("name")
    try:
        rows = native.select_link(
            "Purchase Order", "",
            {"name": name, "company": po.get("company"), "supplier": po.get("supplier")}, 1)
    except frappe.PermissionError:
        return False
    for row in rows or ():
        value = row.get("value") if isinstance(row, dict) else (
            row[0] if isinstance(row, (list, tuple)) and row else None)
        if value == name:
            return True
    return False


def _require_lot_fields(gateway, meta, access, fields, parenttype=None):
    if (set(fields).intersection(_masked_fields(meta, parenttype))
            or any((df := meta.get_field(field)) is None
                   or (df.permlevel and df.permlevel not in access) for field in fields)):
        gateway.deny()


def _lot_visible(gateway, doc):
    access = doc.get_permlevel_access("read")
    # Framework defaults (name, modified, docstatus) are not DocFields.
    _require_lot_fields(gateway, doc.meta, access, (*REVIEW_HEADER, "posting_date"))
    _require_lot_fields(gateway, gateway.frappe.get_meta(LINE), access,
                        LOT_LINE_FIELDS, RECEIPT)


def _lot_bundle(gateway, doc, line, *, lock=False):
    frappe = gateway.frappe
    name = line.get("serial_and_batch_bundle")
    if not _text(name):
        _invalid(frappe)
    try:
        bundle = frappe.get_doc(BUNDLE, name, for_update=lock)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        gateway.deny()
    _require_doc_permission(gateway, BUNDLE, bundle, "read")
    _require_lot_fields(gateway, bundle.meta, bundle.get_permlevel_access("read"),
                        ("entries", "item_code", "company", "warehouse", "voucher_type",
                         "voucher_no", "voucher_detail_no", "type_of_transaction", "is_rejected"))
    if (bundle.get("name") != name or bundle.get("item_code") != line.get("item_code")
            or bundle.get("warehouse") != line.get("warehouse")
            or bundle.get("company") != doc.get("company")
            or bundle.get("type_of_transaction") != "Inward" or bundle.get("is_rejected")
            or bundle.get("docstatus") != doc.get("docstatus")
            or bundle.get("voucher_type") != RECEIPT):
        _invalid(frappe)
    if ((bundle.get("voucher_detail_no") and bundle.get("voucher_detail_no") != line.get("name"))
            or (bundle.get("voucher_no") and bundle.get("voucher_no") != doc.get("name"))):
        _invalid(frappe)
    if doc.get("docstatus") and (bundle.get("voucher_no") != doc.get("name")
                                 or bundle.get("voucher_detail_no") != line.get("name")):
        _invalid(frappe)
    refs = frappe.db.get_values(
        LINE, {"serial_and_batch_bundle": name}, ["name", "parent", "parenttype", "parentfield"],
        as_dict=True, limit=2, for_update=lock,
    )
    if len(refs) != 1 or any(refs[0].get(f) != line.get(f)
                             for f in ("name", "parent", "parenttype", "parentfield")):
        _invalid(frappe)
    return bundle


def _lot_allocations(gateway, line, bundle):
    frappe = gateway.frappe
    entries = bundle.get("entries") or ()
    if not entries:
        _invalid(frappe)
    lots, seen = [], set()
    _require_lot_fields(gateway, frappe.get_meta(ENTRY), bundle.get_permlevel_access("read"),
                        ("batch_no", "qty", "serial_no", "warehouse"), BUNDLE)
    for entry in entries:
        batch, amount = entry.get("batch_no"), entry.get("qty")
        if (not _text(batch) or not _finite_positive(amount) or entry.get("serial_no")
                or entry.get("parent") != bundle.get("name") or entry.get("parenttype") != BUNDLE
                or entry.get("parentfield") != "entries" or entry.get("warehouse") != line.get("warehouse")
                or batch in seen):
            _invalid(frappe)
        if not frappe.has_permission(ENTRY, ptype="read", doc=entry):
            gateway.deny()
        expiry = _lot_expiry(gateway, line.get("item_code"), batch)
        if expiry is _UNSELECTABLE:
            _invalid(frappe)
        lots.append({"batch_no": batch, "qty": amount, "expiry_date": expiry})
        seen.add(batch)
    if not _sum_matches(lots, line.get("stock_qty")):
        _invalid(frappe)
    return lots


def _lot_totals(frappe, doc, line):
    qty, rate = line.get("qty"), line.get("rate")
    total = doc.get("net_total")
    if (not _finite_positive(qty) or not _finite_positive(rate) or not _finite_positive(total)
            or not all(_matches(qty, value) for value in
                       (line.get("stock_qty"), line.get("received_qty"), doc.get("total_qty")))
            or not _matches(rate, line.get("net_rate"))
            or not _matches(total, frappe.utils.flt(qty * rate, doc.precision("net_total")))
            or not all(_matches(total, doc.get(field)) for field in
                       ("total", "base_total", "base_net_total", "grand_total", "base_grand_total"))
            or not all(_matches(total, line.get(field)) for field in
                       ("amount", "base_amount", "net_amount", "base_net_amount"))
            or not _matches(line.get("valuation_rate"), total / qty)):
        _invalid(frappe)


def _lot_line_excluded(line):
    return any(line.get(field) for field in LOT_LINE_EXCLUDED)


def _lot_ledger_matches(frappe, doc, line, *, posted):
    rows = frappe.db.get_values(
        "Stock Ledger Entry",
        {"voucher_type": RECEIPT, "voucher_no": doc.get("name"), "is_cancelled": 0},
        ["voucher_type", "voucher_no", "voucher_detail_no", "item_code", "warehouse",
         "actual_qty", "incoming_rate", "serial_and_batch_bundle"],
        as_dict=True, limit=2,
    )
    if not posted:
        return not rows
    return (len(rows) == 1 and rows[0].get("voucher_type") == RECEIPT
            and rows[0].get("voucher_no") == doc.get("name") and bool(line.get("name"))
            and rows[0].get("voucher_detail_no") == line.get("name")
            and rows[0].get("item_code") == line.get("item_code")
            and rows[0].get("warehouse") == line.get("warehouse")
            and (rows[0].get("actual_qty") or 0) > 0
            and _matches(rows[0].get("actual_qty"), line.get("stock_qty"))
            and (rows[0].get("incoming_rate") or 0) > 0
            and _matches(rows[0].get("incoming_rate"), line.get("valuation_rate"))
            and rows[0].get("serial_and_batch_bundle") == line.get("serial_and_batch_bundle"))


def _lot_review_with_price_list(gateway, doc, *, lock=False, key=None, source="exact-review",
                                invalid=_invalid):
    from clinic_ui.endpoints import po_receipts

    frappe = gateway.frappe
    _lot_visible(gateway, doc)
    items = doc.get("items")
    if doc.get("docstatus") not in (0, 1) or len(items or ()) != 1:
        invalid(frappe)
    if (not all(_text(doc.get(field)) for field in DELIVERY_KEY)
            or not _currency(doc.get("currency")) or doc.get("conversion_rate") != 1
            or any(doc.get(field) for field in HEADER_EXCLUDED if field != "buying_price_list")):
        invalid(frappe)
    line = items[0]
    if (line.get("parent") != doc.get("name") or line.get("parenttype") != RECEIPT
            or line.get("parentfield") != "items" or not _text(line.get("name"))
            or not frappe.has_permission(LINE, ptype="read", doc=line)):
        gateway.deny()
    if (not all(_text(line.get(field)) for field in ("item_code", "stock_uom", "warehouse"))
            or line.get("uom") != line.get("stock_uom") or line.get("conversion_factor") != 1
            or _lot_line_excluded(line)
            or line.get("item_tax_rate") not in (None, "", "{}")
            or doc.get("set_warehouse") not in (None, "", line.get("warehouse"))):
        invalid(frappe)
    _lot_totals(frappe, doc, line)
    _require_choice(gateway, "Company", doc.get("company"))
    _require_choice(gateway, "Supplier", doc.get("supplier"))
    _require_choice(gateway, "Warehouse", line.get("warehouse"), company=doc.get("company"))
    price_list_facts = _buying_price_list_facts(frappe, doc, invalid=invalid)
    _lot_item(gateway, line.get("item_code"), line.get("stock_uom"), invalid=invalid)
    bundle = _lot_bundle(gateway, doc, line, lock=lock)
    lots = _lot_allocations(gateway, line, bundle)
    posting_date = str(doc.get("posting_date") or "")
    try:
        canonical_date = date.fromisoformat(posting_date).isoformat()
    except ValueError:
        invalid(frappe)
    if not _text(doc.get("name")) or not doc.get("modified") or posting_date != canonical_date:
        invalid(frappe)
    result = {field: doc.get(field) for field in (*DELIVERY_KEY, "currency")}
    result.update({field: line.get(field) for field in
                   ("item_code", "stock_uom", "warehouse", "qty", "rate")})
    result.update(
        name=doc.get("name"), qty=float(line.get("qty")), rate=float(line.get("rate")),
        net_total=float(doc.get("net_total")), grand_total=float(doc.get("grand_total")),
        posting_date=posting_date,
        **{field: None if line.get(field) in (None, "") else line.get(field)
           for field in LOT_PO_LINKS},
        lots=lots,
    )
    linked = _lot_linked(doc)
    order_open = within_remaining = True
    if linked:
        po, poi = _lot_po(gateway, result, invalid=invalid)
        result["po_modified"] = po_receipts._version(po.get("modified"))
        remaining = po_receipts._remaining(po, poi)
        order_open = remaining is not None
        within_remaining = order_open and Decimal(str(result["qty"])) <= remaining
    result["docstatus"] = int(doc.get("docstatus"))
    result["can_save"] = bool(source == "exact-review" and not doc.get("docstatus")
                              and posting_date == frappe.utils.nowdate()
                               and order_open and _lot_settings_supported(frappe, linked=linked)
                              and _lot_can_write(frappe, doc, line, bundle, "write")
                              and _delivery_scope(frappe))
    result["can_submit"] = bool(
        result["can_save"] and within_remaining and _lot_can_write(frappe, doc, line, bundle, "submit")
    )
    if not _lot_ledger_matches(frappe, doc, line, posted=bool(result["docstatus"])):
        invalid(frappe)
    if key is not None:
        # Signed snapshot binds current actor, exact native source, state/date
        # and permitted actions. A read-only status token cannot authorize a
        # future write after permissions change. No raw system metadata leaks.
        claims = ["clinic-ui-receipt-lot-review-v1", source, frappe.session.user,
                  str(doc.get("modified")), posting_date, line.get("name"),
                  bundle.get("name"), str(bundle.get("modified")), result]
        if price_list_facts is not None:
            claims.append(price_list_facts)
        result["version"] = hmac.new(key, json.dumps(
            claims, sort_keys=True, separators=(",", ":"), default=str,
        ).encode(), hashlib.sha256).hexdigest()
    return result, price_list_facts


def _lot_review(gateway, doc, *, lock=False, key=None, source="exact-review", invalid=_invalid):
    result, _ = _lot_review_with_price_list(
        gateway, doc, lock=lock, key=key, source=source, invalid=invalid,
    )
    return result


def _lot_version_matches(issued, supplied):
    return hmac.compare_digest(issued.encode("utf-8"), supplied.encode("utf-8"))


def _lot_can_write(frappe, doc, line, bundle, ptype):
    return (frappe.has_permission(LINE, ptype=ptype, doc=line)
            and all(frappe.has_permission(doctype, ptype=ptype, doc=value)
                    and frappe.permissions.has_user_permission(
                        value, user=frappe.session.user, ptype=ptype)
                    for doctype, value in ((RECEIPT, doc), (BUNDLE, bundle))))


def lot_options(gateway, payload, csrf_token):
    frappe = _authorize(gateway, csrf_token)
    if (set(payload) - {"query", "exact"} != {"item_code"} or not _text(payload.get("item_code"))
            or type(payload.get("exact", False)) is not bool
            or ("query" in payload and (
                not isinstance(payload["query"], str) or len(payload["query"].strip()) > 140))):
        _invalid(frappe)
    item_code = payload["item_code"]
    item = _lot_item(gateway, item_code)
    query = (payload.get("query") or "").strip()
    exact = payload.get("exact", False)
    if (query and not _text(query)) or (exact and not query):
        _invalid(frappe)
    names = _selectable_batches(frappe, item_code, query, 1 if exact else LOT_MAX + 1, exact=exact)
    lots = []
    for name in names:
        expiry = _lot_expiry(gateway, item_code, name, selected=True)
        if expiry is not _UNSELECTABLE:
            lots.append({"name": name, "expiry_date": expiry})
    gateway.strip_message_channels()
    return {
        "item_code": item_code, "stock_uom": item.get("stock_uom"),
        "lots": lots[:LOT_MAX], "has_more": len(lots) > LOT_MAX,
        # A narrower/unknown document-read filter must never leak whether a
        # private 201st candidate existed. Exact lookup has no partial window.
        "may_have_more": not exact and (
            not _batch_selector_complete_scope(frappe) or len(lots) > LOT_MAX
        ),
    }


def _lot_insert(gateway, parsed, signing_key):
    frappe = gateway.frappe
    key = parsed["key"]
    item_code, stock_uom = parsed["item_code"], parsed["stock_uom"]
    warehouse = parsed["warehouse"]
    item = _lot_item(gateway, item_code, stock_uom)
    currency = _company_currency(frappe, key["company"])
    if not _currency(currency):
        _invalid(frappe)
    _lot_write_context(gateway, key["company"], key["supplier"], warehouse, currency)
    _lot_sources(gateway, item_code, parsed["lots"])
    if parsed["purchase_order"]:
        doc, _ = _lot_po_mapping(gateway, {**parsed, **key, "currency": currency}, item)
        if doc is None:
            return gateway.respond_write(409, {"code": "STALE_VERSION"})
        doc.supplier_delivery_note = key["supplier_delivery_note"]
        row = doc.get("items")[0]
        row.qty = row.stock_qty = row.received_qty = parsed["qty"]
    else:
        doc = frappe.get_doc({
            "doctype": RECEIPT, **key, "currency": currency, "conversion_rate": 1,
            "set_warehouse": warehouse, "items": [{
                "item_code": item_code, "warehouse": warehouse, "uom": stock_uom,
                "stock_uom": stock_uom, "conversion_factor": 1,
                "qty": parsed["qty"], "received_qty": parsed["qty"], "rate": parsed["rate"],
            }],
        })
        row = doc.get("items")[0]
    _require_permission(gateway, doc, "create")
    _lot_precision(frappe, row, parsed["qty"], parsed["lots"])
    posting_date = frappe.utils.nowdate()
    bundle = native.allocate_bundle(frappe, doc, row, parsed["lots"], warehouse)
    row.serial_and_batch_bundle = bundle.get("name")
    native.insert_draft(doc)
    doc = _named(gateway, doc.get("name"), lock=True)
    result = _lot_review(gateway, doc, lock=True, key=signing_key)
    if result["posting_date"] != posting_date:
        _invalid(frappe)
    _lot_readback(gateway, doc, result, parsed, bundle.get("name"), currency)
    return result


def _lot_precision(frappe, line, qty, lots):
    for field in ("qty", "stock_qty", "received_qty"):
        precision = line.precision(field)
        if any(Decimal(str(value)) != Decimal(str(frappe.utils.flt(value, precision)))
               for value in [qty, *(lot["qty"] for lot in lots)]):
            _invalid(frappe)


def _lot_readback(gateway, doc, result, parsed, bundle_name, currency):
    if (result["docstatus"] != 0 or result["currency"] != currency
            or doc.get("items")[0].get("serial_and_batch_bundle") != bundle_name
            or any(result[field] != parsed["key"][field] for field in DELIVERY_KEY)
            or any(result.get(field) != parsed[field] for field in (
                "item_code", "stock_uom", "warehouse", "qty", "rate", *LOT_PO_FIELDS))
            or {lot["batch_no"]: lot["qty"] for lot in result["lots"]}
            != {lot["batch_no"]: lot["qty"] for lot in parsed["lots"]}):
        _invalid(gateway.frappe)


def _lot_draft_doc(gateway, name, version, signing_key, csrf_token):
    frappe = gateway.frappe
    initial = _named(gateway, name)
    _lot_visible(gateway, initial)
    linked = _lot_linked(initial)
    if linked:
        _authorize_linked_lot(gateway, csrf_token)
    if not _lot_settings_supported(frappe, linked=linked):
        _invalid(frappe)
    key = {field: initial.get(field) for field in DELIVERY_KEY}
    if initial.get("docstatus") != 0 or not all(_text(value) for value in key.values()):
        _invalid(frappe)
    _require_choice(gateway, "Supplier", key["supplier"])
    _lock_supplier(gateway, key["supplier"])
    doc = _named(gateway, name, lock=True)
    if _lot_linked(doc) != linked:
        return None, None, None
    reviewed, price_list_facts = _lot_review_with_price_list(
        gateway, doc, lock=True, key=signing_key,
    )
    if reviewed["docstatus"] != 0:
        _invalid(frappe)
    if (not _lot_version_matches(reviewed["version"], version)
            or any(reviewed[field] != key[field] for field in DELIVERY_KEY)):
        return None, None, None
    return doc, reviewed, price_list_facts


def save_lot_draft(gateway, payload, csrf_token):
    frappe, signing_key = _authorize(gateway, csrf_token, signed_lots=True)
    edit = "name" in payload
    if edit and not _delivery_scope(frappe):
        gateway.deny()
    if not edit:
        if not frappe.has_permission(RECEIPT, ptype="create"):
            gateway.deny()
        if not all(frappe.has_permission(BUNDLE, ptype=ptype) for ptype in ("read", "create")):
            gateway.deny()
    parsed = _lot_payload(frappe, payload, edit=edit)
    if not edit:
        linked = bool(parsed["purchase_order"])
        if linked:
            _authorize_linked_lot(gateway, csrf_token)
        if not _lot_settings_supported(frappe, linked=linked):
            _invalid(frappe)
        matches, _ = _delivery_matches(gateway, parsed["key"], lock=True)
        if matches:
            return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
        result = _lot_insert(gateway, parsed, signing_key)
        gateway.strip_message_channels()
        return result

    doc, reviewed, price_list_facts = _lot_draft_doc(
        gateway, parsed["name"], parsed["version"], signing_key, csrf_token,
    )
    if doc is None:
        return gateway.respond_write(409, {"code": "STALE_VERSION"})
    if not reviewed["can_save"]:
        gateway.deny()
    _lot_write_context(gateway, reviewed["company"], reviewed["supplier"],
                       reviewed["warehouse"], reviewed["currency"])
    line = doc.get("items")[0]
    if (any(reviewed[field] != parsed["key"][field] for field in DELIVERY_KEY)
            or reviewed["item_code"] != parsed["item_code"]
            or reviewed["stock_uom"] != parsed["stock_uom"]
            or reviewed["warehouse"] != parsed["warehouse"]
            or any(reviewed[field] != parsed[field] for field in LOT_PO_LINKS)):
        _invalid(frappe)
    if reviewed.get("po_modified") != parsed["po_modified"]:
        return gateway.respond_write(409, {"code": "STALE_VERSION"})
    bundle = _lot_bundle(gateway, doc, line, lock=True)
    _require_lot_fields(gateway, frappe.get_meta(LINE), doc.get_permlevel_access("write"),
                        ("qty", "received_qty", "rate"), RECEIPT)
    _require_lot_fields(gateway, bundle.meta, bundle.get_permlevel_access("write"),
                        ("entries", "voucher_detail_no"))
    _require_lot_fields(gateway, frappe.get_meta(ENTRY), bundle.get_permlevel_access("write"),
                        ("batch_no", "qty", "warehouse"), BUNDLE)
    _lot_precision(frappe, line, parsed["qty"], parsed["lots"])
    _lot_sources(gateway, parsed["item_code"], parsed["lots"])
    if parsed["purchase_order"]:
        item = _lot_item(gateway, parsed["item_code"], parsed["stock_uom"])
        mapped, _ = _lot_po_mapping(
            gateway, {**reviewed, "qty": parsed["qty"], "rate": parsed["rate"]}, item,
        )
        if mapped is None:
            return gateway.respond_write(409, {"code": "STALE_VERSION"})
    if not _unique_delivery(frappe, reviewed, lock=True):
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    old_line, old_date = line.get("name"), str(doc.get("posting_date"))
    line.qty = parsed["qty"]
    line.stock_qty = parsed["qty"]
    line.received_qty = parsed["qty"]
    line.rate = parsed["rate"]
    native.allocate_bundle(frappe, doc, line, parsed["lots"], parsed["warehouse"], bundle=bundle)
    native.save_draft(doc)
    doc = _named(gateway, parsed["name"], lock=True)
    result, posted_price_list_facts = _lot_review_with_price_list(
        gateway, doc, lock=True, key=signing_key,
    )
    if (result["version"] == parsed["version"]
            or doc.get("items")[0].get("name") != old_line
            or str(doc.get("posting_date")) != old_date
            or posted_price_list_facts != price_list_facts):
        _invalid(frappe)
    _lot_readback(gateway, doc, result, parsed, bundle.get("name"), reviewed["currency"])
    gateway.strip_message_channels()
    return result


def lot_status(gateway, payload, csrf_token):
    frappe, signing_key = _authorize(gateway, csrf_token, signed_lots=True)
    if set(payload) == {"name"}:
        if not _text(payload["name"]):
            _invalid(gateway.frappe)
        doc = _named(gateway, payload["name"])
        if _lot_linked(doc):
            _authorize_linked_lot(gateway, csrf_token)
        result = _lot_review(gateway, doc, key=signing_key)
        gateway.strip_message_channels()
        return result
    fields = set(payload)
    if (fields not in (set(DELIVERY_KEY), set(DELIVERY_KEY) | LOT_PO_FIELDS)
            or not all(_text(value) for value in payload.values())):
        _invalid(gateway.frappe)
    linked_source = "purchase_order" in payload
    if linked_source:
        _authorize_linked_lot(gateway, csrf_token)
    key = {field: payload[field] for field in DELIVERY_KEY}
    docs, exact = _delivery_matches(gateway, key)
    if len(docs) > 1 or not exact:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    if docs and not linked_source and _lot_linked(docs[0]):
        _authorize_linked_lot(gateway, csrf_token)
    result = (_lot_review(gateway, docs[0], key=signing_key, source="delivery-key-recovery")
              if docs else None)
    # Posting may advance the PO revision. Recover only the same native links,
    # without treating a recovery token as authority to edit or submit.
    if result and any(result[field] != payload.get(field) for field in LOT_PO_LINKS):
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    gateway.strip_message_channels()
    return result


def submit_lot_draft(gateway, payload, csrf_token):
    frappe, signing_key = _authorize(gateway, csrf_token, signed_lots=True)
    if set(payload) != {"name", "version"} or not all(_text(value) for value in payload.values()):
        _invalid(frappe)
    initial = _named(gateway, payload["name"])
    linked = _lot_linked(initial)
    if linked:
        _authorize_linked_lot(gateway, csrf_token)
    if initial.get("docstatus") == 1:
        # The posted state does not prove which reviewed draft produced it.
        # Recover read-only with lot_status; never return submit success here.
        return gateway.respond_write(409, {"code": "STALE_VERSION"})
    if not _delivery_scope(frappe):
        gateway.deny()
    _lot_visible(gateway, initial)
    if not _lot_settings_supported(frappe, linked=linked):
        _invalid(frappe)
    key = {field: initial.get(field) for field in DELIVERY_KEY}
    if not all(_text(value) for value in key.values()):
        _invalid(frappe)
    _require_choice(gateway, "Supplier", key["supplier"])
    _lock_supplier(gateway, key["supplier"])
    doc = _named(gateway, payload["name"], lock=True)
    if doc.get("docstatus") == 1 or _lot_linked(doc) != linked:
        return gateway.respond_write(409, {"code": "STALE_VERSION"})
    reviewed, price_list_facts = _lot_review_with_price_list(
        gateway, doc, lock=True, key=signing_key,
    )
    posting_date = str(doc.get("posting_date"))
    if (not _lot_version_matches(reviewed["version"], payload["version"])
            or posting_date != frappe.utils.nowdate()
            or any(reviewed[field] != key[field] for field in DELIVERY_KEY)):
        return gateway.respond_write(409, {"code": "STALE_VERSION"})
    if not reviewed["can_submit"]:
        gateway.deny()
    _lot_write_context(gateway, reviewed["company"], reviewed["supplier"],
                       reviewed["warehouse"], reviewed["currency"])
    line = doc.get("items")[0]
    _lot_precision(frappe, line, reviewed["qty"], reviewed["lots"])
    old_line, old_bundle = line.get("name"), line.get("serial_and_batch_bundle")
    if reviewed["purchase_order"]:
        item = _lot_item(gateway, reviewed["item_code"], reviewed["stock_uom"])
        mapped, received = _lot_po_mapping(gateway, reviewed, item)
        if mapped is None:
            return gateway.respond_write(409, {"code": "STALE_VERSION"})
        if not native._posting_boundary(frappe):
            _invalid(frappe)
    if not _unique_delivery(frappe, reviewed, lock=True):
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    native.post_receipt(doc)
    if reviewed["purchase_order"]:
        # ERPNext owns progress updates; a mismatch aborts the request.
        progress = frappe.db.get_value(
            "Purchase Order Item", {"name": reviewed["purchase_order_item"],
                                    "parent": reviewed["purchase_order"]}, "received_qty",
        )
        expected = Decimal(str(received)) + Decimal(str(reviewed["qty"]))
        if progress is None or progress <= 0 or not _matches(progress, expected):
            _invalid(frappe)
    doc = _named(gateway, reviewed["name"], lock=True)
    result, posted_price_list_facts = _lot_review_with_price_list(
        gateway, doc, lock=True, key=signing_key,
    )
    if (result["docstatus"] != 1 or str(doc.get("posting_date")) != posting_date
            or any(result[field] != reviewed[field] for field in
                   ("company", "supplier", "supplier_delivery_note", "currency",
                    "item_code", "stock_uom", "warehouse", "qty", "rate",
                    "net_total", "grand_total", "purchase_order", "purchase_order_item"))
            or doc.get("items")[0].get("name") != old_line
            or doc.get("items")[0].get("serial_and_batch_bundle") != old_bundle
            or posted_price_list_facts != price_list_facts
            or sorted(result["lots"], key=lambda lot: lot["batch_no"])
            != sorted(reviewed["lots"], key=lambda lot: lot["batch_no"])):
        _invalid(frappe)
    gateway.strip_message_channels()
    return result
