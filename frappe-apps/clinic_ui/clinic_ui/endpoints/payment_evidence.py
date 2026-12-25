"""Validate a settled Customer Receive before attaching private image bytes."""

from io import BytesIO
from uuid import uuid4

from clinic_ui.core import finance_contract as finance
from clinic_ui.endpoints import production_read
from clinic_ui.endpoints.payment_receipt_scope import _identifier, require_receipt_actor, settled_receipt


MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 16_000_000
FORMATS = {"JPEG": "jpg", "PNG": "png"}
FILE_FIELDS = ("is_private", "is_folder", "attached_to_doctype", "attached_to_name",
               "attached_to_field", "file_name", "file_url", "file_size")


def authorize(gateway, csrf):
    session = gateway.frappe.session
    if (not gateway.csrf_token_valid(csrf) or session.data.get("impersonated_by")
            or session.data.get("audit_user")):
        gateway.deny()
    selected = production_read.authorize_if_selected(
        gateway, ("CAS",), begun=True, strict_selection=True, current_actor=True,
        include_roles=True,
    )
    if selected is None:
        gateway.deny()
    _, view, role, roles = selected
    return require_receipt_actor(gateway, view, role, roles)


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


def attach(gateway, actor, payment, invoice, kind, content, maximum):
    if not _identifier(payment) or not _identifier(invoice):
        gateway.deny()
    extension = _image_extension(content)
    expected = gateway.payment_evidence_jpeg_bytes(content) if extension == "jpg" else content
    if not isinstance(expected, bytes) or not expected or len(expected) > maximum:
        gateway.deny()
    pe, _ = settled_receipt(gateway, actor, payment, invoice, for_attachment=True)
    gateway._linked_fields("File", FILE_FIELDS)
    filename = f"{kind}-{uuid4().hex}.{extension}"
    inserted = gateway.insert_payment_evidence(pe.name, filename, content)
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
