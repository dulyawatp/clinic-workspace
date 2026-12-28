"""Permissioned, explicitly shared native certificate options."""

from clinic_ui.core.certificate_fields import FIELD_NAMES
from clinic_ui.core.certificate_publication import PREFIX as _LAYOUT_PREFIX
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import certificate_access as access, certificate_formats as formats
from clinic_ui.runtime.certificate_publication import (
    PUBLICATION_FIELDS,
    publication_item,
    publication_row,
    publication_state,
)

CERTIFICATE_TYPE = "Medical Certificate"
_DOCSHARE = "DocShare"


class LayoutConflict(Exception):
    pass


def _named_read_shares(doctype, actor):
    from frappe import share

    # get_shared includes public grants by default; require both predicates.
    return share.get_shared(
        doctype, user=actor, rights=["read"],
        filters=[["user", "=", actor], ["everyone", "=", 0]],
    )


def _share_additional_checks(gateway):
    f = gateway.frappe
    try:
        fields = getattr(f.get_meta(_DOCSHARE), "fields", None)
        if not isinstance(fields, (list, tuple)):
            raise ValueError
        names = set()
        for field in fields:
            fieldname = getattr(field, "fieldname", None)
            if getattr(field, "fieldtype", None) == "Check":
                if not isinstance(fieldname, str) or not fieldname:
                    raise ValueError
                names.add(fieldname)
        if not set(access._READ_ONLY).issubset(names) or "notify_by_email" not in names:
            raise ValueError
    except Exception:
        raise f.PermissionError from None
    return frozenset(names.difference(access._READ_ONLY, {"notify_by_email"}))


def _has_exact_share(gateway, doctype, name, actor, additional, *, current=False):
    f = gateway.frappe
    filters = {"share_doctype": doctype, "share_name": name}
    fields = [
        "name", "share_doctype", "share_name", "user",
        *access._READ_ONLY, *sorted(additional),
    ]
    lock = {"for_update": True, "wait": False} if current else {}
    # Use DB collation to find every possible actor match, then require exact
    # identity and rights. Do not filter out non-read-only duplicates.
    rows = f.db.get_values(
        _DOCSHARE, {**filters, "user": actor}, fields,
        as_dict=True, cache=False, order_by=None, limit=2, **lock,
    )
    if (
        not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
        or not set(fields).issubset(rows[0])
        or not access._exact_share(rows[0], doctype, name, actor, additional)
    ):
        return False
    # Public grants are independent of recipient. Native query errors (including
    # NOWAIT contention) propagate as unavailable, not as denied authority.
    everyone = f.db.get_values(
        _DOCSHARE, {**filters, "everyone": 1}, ["name"],
        as_dict=True, cache=False, order_by=None, limit=1, **lock,
    )
    return isinstance(everyone, list) and not everyone


def _read_master(gateway, doctype, name, *, current=False):
    if not current:
        return gateway._clinical_master_readable(doctype, name)
    f = gateway.frappe
    try:
        doc = f.get_doc(doctype, name, for_update=True)
    except f.DoesNotExistError:
        raise f.PermissionError from None
    gateway._clinical_master_permission(doctype, "read", doc)
    if getattr(doc, "name", None) != name:
        raise f.PermissionError
    return doc


def _require_certificate_type(gateway, actor, additional=None, *, current=False):
    note_type, field = "Clinical Note Type", "clinical_note_type"
    if additional is None:
        additional = _share_additional_checks(gateway)
    if not _has_exact_share(
        gateway, note_type, CERTIFICATE_TYPE, actor, additional, current=current,
    ):
        raise gateway.frappe.PermissionError
    formats._require(gateway, note_type, "read", (field,))
    doc = _read_master(gateway, note_type, CERTIFICATE_TYPE, current=current)
    if doc.get(field) != CERTIFICATE_TYPE:
        raise gateway.frappe.PermissionError


def _format_item(gateway, actor, name, additional, *, current=False):
    doc = _read_master(gateway, formats._DOCTYPE, name, current=current)
    if not _has_exact_share(
        gateway, formats._DOCTYPE, name, actor, additional, current=current,
    ):
        raise gateway.frappe.PermissionError
    return formats._item(doc.as_dict())


def _publication_format_item(gateway, actor, name, additional, *, current=False):
    doc = _read_master(gateway, formats._DOCTYPE, name, current=current)
    if not _has_exact_share(
        gateway, formats._DOCTYPE, name, actor, additional, current=current,
    ):
        raise gateway.frappe.PermissionError
    return publication_item(doc)


def read_format(gateway, actor, name, *, current=False):
    layout = isinstance(name, str) and name.startswith(_LAYOUT_PREFIX)
    if layout:
        formats._refresh_permissions(gateway, "Clinical Note Type", formats._DOCTYPE)
    additional = _share_additional_checks(gateway)
    _require_certificate_type(gateway, actor, additional, current=current)
    if layout:
        formats._require(gateway, formats._DOCTYPE, "read", PUBLICATION_FIELDS)
        return _publication_format_item(gateway, actor, name, additional, current=current)
    formats._require(gateway, formats._DOCTYPE, "read", formats._FIELDS)
    return _format_item(gateway, actor, name, additional, current=current)


def list_formats(gateway, actor, page, query):
    f = gateway.frappe
    formats._refresh_permissions(gateway, "Clinical Note Type")
    additional = _share_additional_checks(gateway)
    _require_certificate_type(gateway, actor, additional)
    names = _named_read_shares(formats._DOCTYPE, actor)
    if not isinstance(names, (list, tuple)):
        raise f.PermissionError
    if any(isinstance(name, str) and name.startswith(_LAYOUT_PREFIX) for name in names):
        formats._refresh_permissions(gateway, formats._DOCTYPE)
    if not names:
        return [], False
    needle = query.casefold()
    candidates = []
    for name in sorted(set(names)):
        if not isinstance(name, str):
            continue
        layout = name.startswith(_LAYOUT_PREFIX)
        legacy = name.startswith(formats._PREFIX)
        if (not layout and not legacy) or needle not in name.casefold():
            continue
        candidates.append((layout, name))
    if not candidates:
        return [], False
    if any(not layout for layout, _ in candidates):
        formats._require(gateway, formats._DOCTYPE, "read", formats._FIELDS)
    if any(layout for layout, _ in candidates):
        formats._require(gateway, formats._DOCTYPE, "read", PUBLICATION_FIELDS)
    items = []
    skip = (page - 1) * formats._PAGE_SIZE
    for layout, name in candidates:
        try:
            if layout:
                item = _publication_format_item(gateway, actor, name, additional)
            else:
                item = _format_item(gateway, actor, name, additional)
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


def read_layout(gateway, actor, name, modified, *, current=False):
    """Return only the current canonical applied layout for an authorized doctor."""
    from clinic_ui.runtime import certificate_fields, print_layouts
    from clinic_ui.runtime.certificate_publication import check_name

    f = gateway.frappe
    check_name(name)
    if (
        not isinstance(modified, str) or not modified or len(modified) > 80
        or not is_wire_safe_text(modified, 80)
    ):
        raise ValueError("Invalid layout revision")
    formats._refresh_permissions(gateway, "Clinical Note Type", formats._DOCTYPE)
    additional = _share_additional_checks(gateway)
    _require_certificate_type(gateway, actor, additional, current=current)
    formats._require(gateway, formats._DOCTYPE, "read", PUBLICATION_FIELDS)
    try:
        doc = _read_master(gateway, formats._DOCTYPE, name, current=current)
    except f.DoesNotExistError:
        raise f.PermissionError from None
    if not _has_exact_share(
        gateway, formats._DOCTYPE, name, actor, additional, current=current,
    ):
        raise f.PermissionError
    state = publication_state(publication_row(doc), disabled=0)
    if state is None or state["modified"] != modified:
        raise LayoutConflict
    layout = state["layout"]

    print_layouts._refresh_read_permissions(f, "Clinical Note")
    links = {}
    certificate = False
    for section in layout.get("sections") or []:
        for column in section.get("columns") or []:
            for field in column.get("fields") or []:
                fieldname = field.get("fieldname")
                if fieldname in FIELD_NAMES:
                    certificate = True
                if field.get("fieldtype") == "Link":
                    links[fieldname] = field.get("options")
    if certificate:
        if not certificate_fields.certificate_fields_ready(f):
            raise f.PermissionError
        formats._require(gateway, "Clinical Note", "read", FIELD_NAMES)
    if links:
        formats._require(gateway, "Clinical Note", "read", tuple(links))
        meta = f.get_meta("Clinical Note")
        get_field = getattr(meta, "get_field", None)
        if callable(get_field):
            for fieldname, options in links.items():
                definition = get_field(fieldname)
                if (
                    definition is None or getattr(definition, "fieldtype", None) != "Link"
                    or getattr(definition, "options", None) != options
                ):
                    raise f.PermissionError
    return layout
