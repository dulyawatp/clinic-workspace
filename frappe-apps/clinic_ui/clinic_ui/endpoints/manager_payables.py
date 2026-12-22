"""Read-only, company-bound manager supplier invoice register."""
import re
from datetime import date
from decimal import Decimal
from math import isfinite

from clinic_ui.endpoints import common, production_read
from clinic_ui.endpoints import purchase_receipts as receipts
from clinic_ui.endpoints import supplier_invoices as invoices

INVOICE = invoices.INVOICE
LIMIT = 25
FIELDS = ("supplier", "posting_date", "due_date", "currency", "grand_total", "outstanding_amount")


def report(gateway):
    common.begin(gateway)
    production = production_read.authorize_if_selected(
        gateway, ("MGR",), begun=True, strict_selection=True)
    if production is None:
        gateway.deny()
    frappe = gateway.frappe
    args = frappe.local.request.args
    raw = args.get("offset", "0")
    if (set(args) - {"offset"}
            or (hasattr(args, "getlist") and any(len(args.getlist(key)) != 1 for key in args))
            or not isinstance(raw, str) or not re.fullmatch(r"(0|[1-9][0-9]{0,15})", raw)
            or int(raw) > 9007199254740991 or int(raw) % LIMIT):
        gateway.deny()
    offset = int(raw)
    actor = production[1].user
    company = _company(gateway, actor)
    _require_read(gateway, INVOICE, actor)
    candidates = frappe.get_list(
        INVOICE, filters={"company": company, "docstatus": 1, "is_return": 0},
        fields=["name"], order_by="posting_date desc, name desc", limit_start=offset,
        limit_page_length=LIMIT + 1,
    )
    # Recheck exact identity and native access, including the lookahead.
    rows = [_invoice(gateway, actor, company, row.get("name")) for row in candidates]
    return {"company": company, "offset": offset, "has_more": len(rows) > LIMIT, "rows": rows[:LIMIT]}


def _company(gateway, actor):
    frappe = gateway.frappe
    scopes = frappe.get_all(
        "User Permission", filters={"user": actor, "allow": "Company"},
        fields=["user", "allow", "for_value", "apply_to_all_doctypes", "applicable_for"],
        limit_page_length=1001,
    )
    if not isinstance(scopes, (list, tuple)) or len(scopes) > 1000:
        gateway.deny()
    companies = []
    for scope in scopes:
        if (not isinstance(scope, dict) or scope.get("user") != actor
                or scope.get("allow") != "Company" or not receipts._text(scope.get("for_value"))
                or type(scope.get("apply_to_all_doctypes")) is not int):
            gateway.deny()
        all_doctypes = scope["apply_to_all_doctypes"]
        applies_to = scope.get("applicable_for")
        if all_doctypes == 1 and applies_to in (None, ""):
            companies.append(scope["for_value"])
        elif all_doctypes != 0 or not receipts._text(applies_to):
            gateway.deny()
        elif applies_to == INVOICE:
            companies.append(scope["for_value"])
    if len(companies) != 1:
        gateway.deny()
    company, = companies
    doc = _read_doc(gateway, "Company", company, actor)
    if doc.name != company or doc.is_group != 0:
        gateway.deny()
    return company


def _require_read(gateway, doctype, actor, doc=None):
    frappe = gateway.frappe
    if (frappe.has_permission(doctype, ptype="read", doc=doc, user=actor,
                              ignore_share_permissions=True) is not True
            or (doc is not None and not frappe.permissions.has_user_permission(
                doc, user=actor, ptype="read"))):
        gateway.deny()


def _read_doc(gateway, doctype, name, actor):
    frappe = gateway.frappe
    try:
        doc = frappe.get_doc(doctype, name)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        gateway.deny()
    _require_read(gateway, doctype, actor, doc)
    return doc


def _invoice(gateway, actor, company, name):
    if not receipts._text(name):
        gateway.deny()
    doc = _read_doc(gateway, INVOICE, name, actor)
    if (doc.get("doctype") != INVOICE or doc.get("name") != name or doc.get("company") != company
            or doc.get("docstatus") != 1 or doc.get("is_return") != 0):
        gateway.deny()
    invoices._visible(gateway, doc, INVOICE, ("company", "is_return", *FIELDS))
    row = {field: doc.get(field) for field in FIELDS}
    if not all(receipts._text(row[field]) for field in ("supplier", "currency")):
        gateway.deny()
    try:
        for field in ("posting_date", "due_date"):
            value = row[field]
            if field == "due_date" and value is None:
                continue
            if type(value) is date:
                row[field] = value.isoformat()
            elif not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                gateway.deny()
        for field in ("grand_total", "outstanding_amount"):
            value = row[field]
            if type(value) not in (int, float, Decimal) or not isfinite(value):
                gateway.deny()
            if isinstance(value, Decimal):
                row[field] = float(value)
    except (ValueError, OverflowError):
        gateway.deny()
    return {"invoice": name, **row}
