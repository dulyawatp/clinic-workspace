"""Native Purchase Receipt and Supplier lifecycle calls; the request owns the transaction."""


def insert_draft(doc):
    doc.insert()


def post_receipt(doc):
    doc.submit()


def supplier_with_defaults(frappe):
    return frappe.new_doc("Supplier")


def insert_supplier(doc):
    return doc.insert()
