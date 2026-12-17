"""Native purchase invoice draft operations; request owns rollback and commit."""

from clinic_ui.runtime.purchase_receipts import insert_draft

INVOICE = "Purchase Invoice"


def map_invoice(frappe, receipt, row):
    mapper = frappe.get_attr(
        "erpnext.stock.doctype.purchase_receipt.purchase_receipt.make_purchase_invoice"
    )
    return mapper(receipt, args={"filtered_children": [row]})


def locked_bill_exists(frappe, key):
    # Hidden matches still block duplicate insertion, but not status reads.
    return bool(frappe.db.get_values(INVOICE, key, "name", pluck=True, limit=1, for_update=True))


def readable_bill_candidates(frappe, key):
    return frappe.get_list(INVOICE, filters=key, fields=["name"], limit_page_length=0)


def terms_supported(frappe, template):
    if not template:
        return True
    return frappe.db.get_value(
        "Payment Terms Template", template, "allocate_payment_based_on_payment_terms",
    ) in (0, "0")


def insert_and_check_effects(frappe, doc):
    insert_draft(doc)
    name = doc.get("name")
    if not isinstance(name, str) or not name or name.startswith("new-"):
        raise ValueError("Missing native purchase invoice identity")
    voucher = {"voucher_type": INVOICE, "voucher_no": name}
    checks = (
        ("Stock Ledger Entry", voucher),
        ("Serial and Batch Bundle", voucher),
        ("GL Entry", voucher),
        ("Payment Ledger Entry", voucher),
        ("Payment Ledger Entry", {"against_voucher_type": INVOICE, "against_voucher_no": name}),
        ("Payment Entry Reference", {"reference_doctype": INVOICE, "reference_name": name}),
    )
    for doctype, filters in checks:
        if frappe.db.get_values(doctype, filters, "name", limit=1, for_update=True):
            raise ValueError("Unexpected effect of purchase invoice draft")
    return name
