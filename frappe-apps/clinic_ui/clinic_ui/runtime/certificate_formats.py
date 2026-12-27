"""Permissioned native storage for canonical Clinic medical certificate formats."""

import re

from clinic_ui.core.certificate_format import format_name, parse_format, render_format
from clinic_ui.core.certificate_publication import PREFIX as _LAYOUT_PREFIX
from clinic_ui.runtime.certificate_publication import PUBLICATION_FIELDS, publication_item


_DOCTYPE = "Print Format"
_PREFIX = "Clinic MC - "
_DISABLE_FIELDS = ("disabled",)
_PAGE_SIZE = 20
_NATIVE = {
    "standard": "No",
    "custom_format": 1,
    "print_format_type": "Jinja",
    "print_format_for": "DocType",
    "doc_type": "Clinical Note",
    "disabled": 0,
    "pdf_generator": "wkhtmltopdf",
    "raw_printing": 0,
    "print_format_builder": 0,
    "print_format_builder_beta": 0,
    "raw_commands": None,
    "format_data": None,
    "classic_format_data": None,
    "draft_data": None,
    "report": None,
    "css": None,
}
_FIELDS = (*_NATIVE, "html")


def _require(gateway, doctype, permission, fields):
    gateway._clinical_master_permission(doctype, permission)
    gateway._clinical_master_fields(doctype, permission, fields)
    if permission == "read" and any(
        field.fieldname in fields for field in gateway.frappe.get_meta(doctype).get_masked_fields()
    ):
        raise gateway.frappe.PermissionError


def _refresh_permissions(gateway, *doctypes):
    from clinic_ui.runtime.print_layouts import _refresh_read_permissions

    for doctype in doctypes:
        _refresh_read_permissions(gateway.frappe, doctype)


def _readable_layout(gateway, name):
    f = gateway.frappe
    try:
        return gateway._clinical_master_readable(_DOCTYPE, name)
    except (f.PermissionError, getattr(f, "DoesNotExistError", f.PermissionError)):
        return None


def _can_disable(gateway, doc):
    try:
        doc.check_permission("write")
        gateway._clinical_master_permission(_DOCTYPE, "write", doc)
        gateway._clinical_master_fields(_DOCTYPE, "write", _DISABLE_FIELDS)
    except gateway.frappe.PermissionError:
        return False
    return True


def _item(row):
    for field, value in _NATIVE.items():
        allowed = (None, "") if value is None else (value,)
        if field not in row or row[field] not in allowed:
            return None
    try:
        config = parse_format(row.get("html"))
    except ValueError:
        return None
    name = row.get("name")
    if name == format_name(config):
        return {"name": name, "config": config}
    return None


def list_formats(gateway, page, query):
    _refresh_permissions(gateway, _DOCTYPE)
    _require(gateway, _DOCTYPE, "read", (*_FIELDS, *PUBLICATION_FIELDS))
    filters = [["name", "like", "Clinic MC%"]]
    if query:
        literal = re.sub(r"([\\%_])", r"\\\1", query)
        filters.append(["name", "like", f"%{literal}%"])
    fields = tuple(dict.fromkeys(("name", "modified", *_FIELDS, *PUBLICATION_FIELDS)))
    items = []
    skip = (page - 1) * _PAGE_SIZE
    offset = 0
    # Page on canonical records, not on the potentially drifted native candidates.
    while True:
        rows = gateway.frappe.get_list(
            _DOCTYPE, fields=fields, filters=filters, order_by="name asc",
            limit_start=offset, limit_page_length=_PAGE_SIZE + 1,
        )
        for row in rows:
            name = row.get("name")
            if not isinstance(name, str):
                continue
            doc = None
            if name.startswith(_LAYOUT_PREFIX):
                item = publication_item(row)
                if item is None:
                    continue
                doc = _readable_layout(gateway, name)
                if doc is None:
                    continue
            elif name.startswith(_PREFIX):
                item = _item(row)
            else:
                continue
            if item is None:
                continue
            if skip:
                skip -= 1
                continue
            if len(items) == _PAGE_SIZE:
                return items, True
            if doc is not None:
                item["canDisable"] = _can_disable(gateway, doc)
            items.append(item)
        if len(rows) < _PAGE_SIZE + 1:
            return items, False
        offset += len(rows)


def can_create(gateway):
    _require(gateway, _DOCTYPE, "create", _FIELDS)
    doctype, field, name = "Clinical Note Type", "clinical_note_type", "Medical Certificate"
    _require(gateway, doctype, "read", (field,))
    rows = gateway.frappe.get_list(
        doctype, fields=["name", field], filters={"name": name, field: name}, limit_page_length=2,
    )
    return rows == [{"name": name, field: name}]


def name_exists(gateway, config):
    _require(gateway, _DOCTYPE, "read", _FIELDS)
    name = format_name(config)
    rows = gateway.frappe.get_list(
        _DOCTYPE, fields=["name"], filters={"name": name}, limit_page_length=2,
    )
    return rows == [{"name": name}]


def create_format(gateway, config):
    _require(gateway, _DOCTYPE, "read", _FIELDS)
    if not can_create(gateway):
        raise gateway.frappe.ValidationError
    name = format_name(config)
    html = render_format(config)
    doc = gateway.frappe.get_doc({"doctype": _DOCTYPE, "name": name, **_NATIVE, "html": html})
    doc.check_permission("create")
    doc.insert()
    expected = {"name": name, "config": config}
    try:
        rows = gateway.frappe.get_list(
            _DOCTYPE, fields=["name", *_FIELDS], filters={"name": name}, limit_page_length=2,
        )
        if (
            doc.name == name and len(rows) == 1
            and rows[0].get("html") == html and _item(rows[0]) == expected
        ):
            return expected
    except Exception:
        # A native insert was dispatched; caller must roll back if not proven.
        pass
    return None
