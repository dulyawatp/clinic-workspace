"""Native Purchase Receipt lifecycle calls; the request owns the transaction."""


def insert_draft(doc):
    doc.insert()


def post_receipt(doc):
    doc.submit()
