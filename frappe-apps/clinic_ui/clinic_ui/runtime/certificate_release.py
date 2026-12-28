"""Release a certificate as one signed, private, natively shared File."""

import base64
import re
from pathlib import Path
from secrets import token_hex

from clinic_ui.core.certificate_binding import signed_filename
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import (
    certificate_access as access,
    certificate_formats as formats,
    certificate_publication as publications,
    certificate_recipients,
)

_FONT = Path(__file__).resolve().parents[1] / "core" / "fonts" / "Sarabun-Regular.ttf"
_NOTE = "Clinical Note"
_FILE = "File"


def _render(gateway, note, format_name, config, values):
    f = gateway.frappe
    formats._require(gateway, formats._DOCTYPE, "read", formats._FIELDS)
    fresh = access._read(gateway, formats._DOCTYPE, format_name)
    if fresh is None or formats._item(fresh.as_dict()) != {"name": format_name, "config": config}:
        raise access.UnverifiedAccess
    cached = f.get_cached_doc(formats._DOCTYPE, format_name)
    if cached.as_dict() != fresh.as_dict() or f.flags.get("ignore_print_permissions"):
        raise access.UnverifiedAccess

    flags = f._dict({
        "clinic_certificate_render": dict(values),
        "clinic_certificate_font_base64": base64.b64encode(_FONT.read_bytes()).decode("ascii"),
    })
    original_form, original_flags = f.local.form_dict, note.flags
    # Native rendering otherwise reads request form fields including settings,
    # pdf_generator and the alternate print-access key.
    try:
        f.local.form_dict = f._dict()
        note.flags = flags
        pdf = f.get_print(
            _NOTE, note.name, print_format=format_name, doc=note,
            as_pdf=True, no_letterhead=1, pdf_generator="wkhtmltopdf",
        )
    finally:
        note.flags = original_flags
        f.local.form_dict = original_form
    if not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF-"):
        raise access.UnverifiedAccess
    return pdf


def _private_file(gateway, company, owner, note_name, pdf):
    f = gateway.frappe
    file_id = token_hex(16)
    filename = signed_filename(
        gateway.setting("clinic_ui_certificate_signing"), site=gateway.site,
        company=company, owner=owner, note=note_name, file_id=file_id, pdf=pdf,
    )
    doc = f.get_doc({
        "doctype": _FILE, "owner": owner, "file_name": filename, "is_private": 1,
        "attached_to_doctype": _NOTE, "attached_to_name": note_name, "content": pdf,
    })
    doc.check_permission("create")
    doc.insert(set_name=file_id)
    if doc.name != file_id:
        raise access.UnverifiedAccess

    stored = f.get_doc(_FILE, file_id)
    stored.check_permission("read")
    stored.check_permission("share")
    url = f"/private/files/{filename}"
    if (
        stored.get("doctype") != _FILE or stored.name != file_id or stored.get("owner") != owner
        or stored.get("attached_to_doctype") != _NOTE or stored.get("attached_to_name") != note_name
        or stored.get("attached_to_field") not in (None, "") or stored.get("is_folder") != 0
        or stored.get("is_private") != 1 or stored.get("file_name") != filename
        or stored.get("file_url") != url or stored.get("file_size") != len(pdf) or stored.get("content")
    ):
        raise access.UnverifiedAccess
    # Check global aliases with an exact URL count; never read their identities.
    count = f.db.count(_FILE, {"file_url": url})
    if type(count) is not int or count != 1:
        raise access.UnverifiedAccess
    content = stored.get_content(encodings=())
    if not isinstance(content, bytes) or content != pdf:
        raise access.UnverifiedAccess
    return file_id


def _share_file(f, file_id, recipients):
    from frappe import share

    additional_checks = {
        field.fieldname for field in f.get_meta("DocShare").fields if field.fieldtype == "Check"
    }.difference(access._READ_ONLY, {"notify_by_email"})
    if share.get_users(_FILE, file_id) != []:
        raise access.UnverifiedAccess
    receipts = {}
    for user in recipients:
        row = share.add_docshare(
            _FILE, file_id, user=user, read=1, write=0, submit=0, share=0, everyone=0, notify=0,
        )
        if row.get("doctype") != "DocShare" or not access._exact_share(
            row, _FILE, file_id, user, additional_checks,
        ):
            raise access.UnverifiedAccess
        receipts[user] = row.get("name")
    rows = share.get_users(_FILE, file_id)
    if not isinstance(rows, list) or len(rows) != len(receipts) or len(set(receipts.values())) != len(receipts):
        raise access.UnverifiedAccess
    actual = {}
    for row in rows:
        user = row.get("user")
        if user not in receipts or user in actual or not access._exact_share(
            row, _FILE, file_id, user, additional_checks,
        ):
            raise access.UnverifiedAccess
        actual[user] = row.get("name")
    if actual != receipts:
        raise access.UnverifiedAccess


def _render_layout(gateway, note, format_name, layout, names):
    from clinic_ui.runtime import certificate_layout_render

    f = gateway.frappe
    if (
        not isinstance(layout, dict)
        or type(names) is not tuple or len(names) != 2
        or not all(type(name) is str for name in names)
    ):
        raise access.UnverifiedAccess
    formats._require(gateway, formats._DOCTYPE, "read", publications.PUBLICATION_FIELDS)
    fresh = access._read(gateway, formats._DOCTYPE, format_name)
    if fresh is None:
        raise access.UnverifiedAccess
    state = publications.publication_state(fresh, disabled=0)
    if (
        state is None or state["name"] != format_name or state["layout"] != layout
        or f.flags.get("ignore_print_permissions")
    ):
        raise access.UnverifiedAccess
    cached = f.get_cached_doc(formats._DOCTYPE, format_name)
    if (
        publications.publication_state(cached, disabled=0) is None
        or publications.publication_row(cached) != publications.publication_row(fresh)
    ):
        raise access.UnverifiedAccess
    return certificate_layout_render.render_layout(gateway, note, layout, names, preview=False)


def release_pdf(
    gateway, *, note, company, format_name, config, values, layout=None, names=None,
) -> None:
    """Render and release an authorized fresh note; caller owns transaction rollback."""
    owner = gateway.frappe.session.user
    name = note.get("name")
    if (
        not is_wire_safe_text(owner) or not isinstance(name, str) or not re.fullmatch(r"[0-9a-f]{32}", name)
        or note.get("doctype") != _NOTE or note.get("owner") != owner
        or note.get("clinical_note_type") != "Medical Certificate" or note.get("reference_doc") != "Patient Encounter"
    ):
        raise access.UnverifiedAccess
    recipients = certificate_recipients.resolve_recipients(gateway, company)
    if config is None:
        if layout is None or names is None:
            raise access.UnverifiedAccess
        pdf = _render_layout(gateway, note, format_name, layout, names)
    else:
        if layout is not None or names is not None:
            raise access.UnverifiedAccess
        pdf = _render(gateway, note, format_name, config, values)
    file_id = _private_file(gateway, company, owner, name, pdf)
    if certificate_recipients.resolve_recipients(gateway, company) != recipients:
        raise access.UnverifiedAccess
    _share_file(gateway.frappe, file_id, recipients)
