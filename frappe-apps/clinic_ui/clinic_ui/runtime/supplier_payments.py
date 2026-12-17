"""Native link selection, mapping, and scoped reference lookup."""

from clinic_ui.runtime.supplier_invoices import INVOICE

PAYMENT = "Payment Entry"
REFERENCE = "Payment Entry Reference"
METHOD = "Mode of Payment"


def _links(frappe, doctype, field, filters, *, page_length, start=0):
    search_widget = frappe.get_attr("frappe.desk.search.search_widget")
    try:
        return search_widget(doctype=doctype, txt="", filters=filters, page_length=page_length,
                             reference_doctype=PAYMENT, link_fieldname=field, start=start, as_dict=True)
    except frappe.PermissionError:
        return []


def method_names(frappe, method=None):
    filters = {"enabled": 1}
    if method is not None:
        yield from (row["name"] for row in _links(
            frappe, METHOD, "mode_of_payment", {**filters, "name": method}, page_length=1,
        ) if row["name"] == method)
        return
    size = 50
    start = 0
    while True:
        rows = _links(frappe, METHOD, "mode_of_payment", filters, page_length=size, start=start)
        yield from (row["name"] for row in rows)
        if len(rows) < size:
            break
        start += size


def method_account(frappe, company, method):
    account = frappe.db.get_value("Mode of Payment Account", {
        "parent": method, "parenttype": METHOD, "parentfield": "accounts", "company": company,
    }, "default_account")
    if account and any(row["name"] == account for row in _links(
        frappe, "Account", "paid_from", {
            "name": account, "company": company, "is_group": 0,
            "account_type": ("in", ["Bank", "Cash"]),
        }, page_length=1,
    )):
        return account
    return None


def map_payment(frappe, invoice, account, date):
    mapper = frappe.get_attr(
        "erpnext.accounts.doctype.payment_entry.payment_entry.get_payment_entry"
    )
    return mapper(INVOICE, invoice, bank_account=account, reference_date=date)


def reference_matches(frappe, invoice, reference, *, lock=False):
    filters = {
        "company": invoice["company"], "party": invoice["supplier"], "party_type": "Supplier",
        "payment_type": "Pay", "reference_no": reference,
    }
    if not lock:
        filters["docstatus"] = 1
    for name, number in frappe.db.get_values(
        PAYMENT, filters, ["name", "reference_no"], for_update=lock,
    ):
        if number != reference:
            continue
        refs = frappe.db.get_values(REFERENCE, {
            "parent": name, "parenttype": PAYMENT, "parentfield": "references",
            "reference_doctype": INVOICE, "reference_name": invoice["invoice"],
        }, "reference_name", for_update=lock)
        if any(ref_name == invoice["invoice"] for (ref_name,) in refs):
            yield name
