"""Validate a settled Customer Receive before attaching private image bytes."""

from decimal import Decimal
from io import BytesIO
import re
from uuid import uuid4

from clinic_ui.core import finance_contract as finance
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.core.write_fence import LATCH_ACTOR
from clinic_ui.endpoints import production_read


MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 16_000_000
FORMATS = {"JPEG": "jpg", "PNG": "png"}
PAYMENT_FIELDS = (
    "company", "party", "party_type", "payment_type", "paid_from_account_currency",
    "paid_to_account_currency", "paid_amount", "received_amount", "difference_amount",
    "unallocated_amount", "references",
)
REFERENCE_FIELDS = ("reference_doctype", "reference_name", "allocated_amount", "outstanding_amount")
INVOICE_FIELDS = ("company", "customer", "currency", "party_account_currency", "is_return",
                  "status", "outstanding_amount")
FILE_FIELDS = ("is_private", "is_folder", "attached_to_doctype", "attached_to_name",
               "attached_to_field", "file_name", "file_url", "file_size")


def authorize(gateway, csrf):
    session = gateway.frappe.session
    if not gateway.csrf_token_valid(csrf) or session.data.get("impersonated_by"):
        gateway.deny()
    selected = production_read.authorize_if_selected(
        gateway, ("CAS",), begun=True, strict_selection=True, current_actor=True,
        include_roles=True,
    )
    if selected is None:
        gateway.deny()
    _, view, role, roles = selected
    if (
        role != "CAS" or view.user == LATCH_ACTOR or view.user != session.user
        or view.sid != session.sid or set(roles) != set(
            gateway.frappe.permissions.get_roles(view.user, with_standard=False)
        )
    ):
        gateway.deny()
    return view.user


def _image_extension(content):
    from PIL import Image

    with Image.open(BytesIO(content), formats=tuple(FORMATS)) as image:
        if not 0 < image.width * image.height <= MAX_PIXELS or getattr(image, "n_frames", 1) != 1:
            raise ValueError("Invalid payment evidence image")
        extension = FORMATS[image.format]
        image.verify()
    # verify() does not decode pixel data; use a fresh decoder on the same bytes.
    with Image.open(BytesIO(content), formats=tuple(FORMATS)) as image:
        image.load()
    return extension


def _money(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    money = Decimal(str(value))
    return money if money.is_finite() else None


def _exact_readable(gateway, doctype, name, actor, *, lock=False, write=False):
    frappe = gateway.frappe
    doc = frappe.get_doc(doctype, name, for_update=lock)
    for permission in ("read", "write") if write else ("read",):
        if frappe.has_permission(
            doctype, ptype=permission, doc=doc, user=actor, ignore_share_permissions=True
        ) is not True:
            gateway.deny()
    if doc.doctype != doctype or doc.name != name:
        gateway.deny()
    return doc


def _settled_payment(gateway, actor, payment, invoice):
    doc = _exact_readable(gateway, finance.PAYMENT_DOCTYPE, payment, actor, lock=True, write=True)
    parent_meta = gateway._linked_fields(finance.PAYMENT_DOCTYPE, PAYMENT_FIELDS)
    amount = _money(doc.paid_amount)
    currency = doc.paid_from_account_currency
    if (
        doc.owner != actor or doc.docstatus != 1 or doc.payment_type != "Receive"
        or doc.party_type != "Customer" or not is_wire_safe_text(doc.party)
        or not is_wire_safe_text(doc.company) or not re.fullmatch(r"[A-Z]{3}", currency or "")
        or doc.paid_to_account_currency != currency
        or amount is None or amount <= 0 or _money(doc.received_amount) != amount
        or _money(doc.unallocated_amount) != 0 or _money(doc.difference_amount) != 0
        or not isinstance(doc.references, (list, tuple)) or len(doc.references) != 1
    ):
        gateway.deny()
    gateway._linked_fields(finance.PAYMENT_REFERENCE_DOCTYPE, REFERENCE_FIELDS, parent_meta=parent_meta)
    ref, = doc.references
    if (
        ref.doctype != finance.PAYMENT_REFERENCE_DOCTYPE or ref.docstatus != 1
        or ref.parenttype != finance.PAYMENT_DOCTYPE or ref.parent != payment or ref.parentfield != "references"
        or ref.reference_doctype != finance.INVOICE_DOCTYPE or ref.reference_name != invoice
        or _money(ref.allocated_amount) != amount or _money(ref.outstanding_amount) != 0
    ):
        gateway.deny()
    target = _exact_readable(gateway, finance.INVOICE_DOCTYPE, invoice, actor, lock=True)
    gateway._linked_fields(finance.INVOICE_DOCTYPE, INVOICE_FIELDS)
    if (
        target.docstatus != 1 or target.is_return != 0 or target.status != finance.INVOICE_PAID_STATUS
        or target.company != doc.company or target.customer != doc.party
        or target.currency != currency or target.party_account_currency != currency
        or _money(target.outstanding_amount) != 0
    ):
        gateway.deny()
    _exact_readable(gateway, finance.CUSTOMER_DOCTYPE, doc.party, actor)


def attach(gateway, actor, payment, invoice, kind, content, maximum):
    if any(not is_wire_safe_text(name) or name in (".", "..") or any(char in name for char in "/\\%")
           for name in (payment, invoice)):
        gateway.deny()
    extension = _image_extension(content)
    expected = gateway.payment_evidence_jpeg_bytes(content) if extension == "jpg" else content
    if not isinstance(expected, bytes) or not expected or len(expected) > maximum:
        gateway.deny()
    _settled_payment(gateway, actor, payment, invoice)
    gateway._linked_fields("File", FILE_FIELDS)
    filename = f"{kind}-{uuid4().hex}.{extension}"
    inserted = gateway.insert_payment_evidence(payment, filename, content)
    doc = gateway.frappe.get_doc("File", inserted.name)
    doc.check_permission("read")
    if (
        doc.doctype != "File" or not doc.name or doc.name != inserted.name
        or doc.owner != actor or doc.is_private != 1 or doc.is_folder != 0
        or doc.attached_to_doctype != finance.PAYMENT_DOCTYPE or doc.attached_to_name != payment
        or doc.attached_to_field or doc.file_name != filename or doc.file_size != len(expected)
        or doc.file_url != f"/private/files/{filename}"
        or doc.get_content(encodings=()) != expected
    ):
        gateway.deny()
    return {"state": "attached", "kind": kind}
