"""Permissioned, explicitly shared native certificate options."""

from clinic_ui.core.certificate_publication import PREFIX as _LAYOUT_PREFIX
from clinic_ui.runtime import certificate_formats as formats
from clinic_ui.runtime.certificate_publication import PUBLICATION_FIELDS, publication_item

CERTIFICATE_TYPE = "Medical Certificate"


def _named_read_shares(doctype, actor):
    from frappe import share

    # get_shared includes public grants by default; require both predicates.
    return share.get_shared(
        doctype, user=actor, rights=["read"],
        filters=[["user", "=", actor], ["everyone", "=", 0]],
    )


def _has_exact_share(doctype, name, actor):
    from frappe import share

    # Compare native evidence exactly, independently of database collation.
    return any(
        row.get("share_doctype") == doctype and row.get("share_name") == name
        and row.get("user") == actor and row.get("read") == 1 and row.get("everyone") == 0
        for row in share.get_users(doctype, name)
    )


def _require_certificate_type(gateway, actor):
    note_type, field = "Clinical Note Type", "clinical_note_type"
    if not _has_exact_share(note_type, CERTIFICATE_TYPE, actor):
        raise gateway.frappe.PermissionError
    formats._require(gateway, note_type, "read", (field,))
    if gateway._clinical_master_readable(note_type, CERTIFICATE_TYPE).get(field) != CERTIFICATE_TYPE:
        raise gateway.frappe.PermissionError


def _format_item(gateway, actor, name):
    doc = gateway._clinical_master_readable(formats._DOCTYPE, name)
    if not _has_exact_share(formats._DOCTYPE, name, actor):
        raise gateway.frappe.PermissionError
    return formats._item(doc.as_dict())


def _publication_format_item(gateway, actor, name):
    formats._require(gateway, formats._DOCTYPE, "read", PUBLICATION_FIELDS)
    doc = gateway._clinical_master_readable(formats._DOCTYPE, name)
    if not _has_exact_share(formats._DOCTYPE, name, actor):
        raise gateway.frappe.PermissionError
    return publication_item(doc)


def read_format(gateway, actor, name):
    layout = isinstance(name, str) and name.startswith(_LAYOUT_PREFIX)
    if layout:
        formats._refresh_permissions(gateway, "Clinical Note Type", formats._DOCTYPE)
    _require_certificate_type(gateway, actor)
    if layout:
        return _publication_format_item(gateway, actor, name)
    formats._require(gateway, formats._DOCTYPE, "read", formats._FIELDS)
    return _format_item(gateway, actor, name)


def list_formats(gateway, actor, page, query):
    f = gateway.frappe
    _require_certificate_type(gateway, actor)
    names = _named_read_shares(formats._DOCTYPE, actor)
    if not names:
        return [], False
    formats._require(gateway, formats._DOCTYPE, "read", formats._FIELDS)
    items = []
    skip = (page - 1) * formats._PAGE_SIZE
    needle = query.casefold()
    for name in sorted(set(names)):
        if not name.startswith(formats._PREFIX) or needle not in name.casefold():
            continue
        try:
            item = _format_item(gateway, actor, name)
        except (f.DoesNotExistError, f.PermissionError):
            continue
        if item is None:
            continue
        if skip:
            skip -= 1
            continue
        if len(items) == formats._PAGE_SIZE:
            return items, True
        items.append(item)
    return items, False
