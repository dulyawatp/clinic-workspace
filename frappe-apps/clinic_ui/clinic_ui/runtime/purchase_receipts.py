"""Native Purchase Receipt and Supplier lifecycle calls; the request owns the transaction."""


def insert_draft(doc):
    doc.insert()


def save_draft(doc):
    doc.save()


def post_receipt(doc):
    doc.submit()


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
