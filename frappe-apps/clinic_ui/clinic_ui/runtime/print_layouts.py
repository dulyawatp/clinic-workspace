"""Permissioned native storage for editable, disabled Clinical Note layouts."""

import json
import math
import re
from copy import deepcopy
from html import escape
from secrets import token_hex

from clinic_ui.core.certificate_fields import FIELD_NAMES, PREFIX
from clinic_ui.core.certificate_publication import (
    INERT_HTML,
    safe_title,
)
from clinic_ui.core.print_layout import parse_print_layout
from clinic_ui.runtime import certificate_fields
from clinic_ui.runtime import certificate_publication as publications
from clinic_ui.runtime.certificate_formats import _require


_DOCTYPE = "Print Format"
_PREFIX = "Clinic Layout - "
_PAGE_SIZE = 20
_NATIVE = {
    "standard": "No",
    "custom_format": 0,
    "print_format_type": "Jinja",
    "print_format_for": "DocType",
    "doc_type": "Clinical Note",
    "disabled": 1,
    "pdf_generator": "chrome",
    "raw_printing": 0,
    "print_format_builder": 0,
    "print_format_builder_beta": 1,
    "raw_commands": None,
    "classic_format_data": None,
    "report": None,
    "css": None,
    "html": None,
}
_READ_FIELDS = (*_NATIVE, "format_data", "draft_data", "module")
_WRITE_FIELDS = ("format_data", "draft_data")
_SETTINGS = (
    *_NATIVE, "module", "align_labels_right", "show_section_headings", "line_breaks",
    "default_print_language", "font", "label_color", "value_color", "absolute_value",
    "margin_top", "margin_bottom", "margin_left", "margin_right", "font_size",
    "page_number", "show_label_colon", "paper_size",
)
_PREVIEW_SIZE_FIELDS = ("font_size", "margin_top", "margin_bottom", "margin_left", "margin_right")
_PREVIEW_COLOR_FIELDS = ("label_color", "value_color")
_PREVIEW_FLAG_FIELDS = (
    "align_labels_right", "show_section_headings", "line_breaks", "absolute_value", "show_label_colon",
)
_PREVIEW_NAMED_FIELDS = (
    *_PREVIEW_SIZE_FIELDS, *_PREVIEW_COLOR_FIELDS, *_PREVIEW_FLAG_FIELDS, "page_number", "paper_size",
)


class LayoutConflict(Exception):
    pass


class LayoutUnavailable(Exception):
    pass


class LayoutWriteUncertain(Exception):
    pass


_safe_title = safe_title


def _check_name(name):
    if not isinstance(name, str) or not name.startswith(_PREFIX) or not _safe_title(name[len(_PREFIX):]):
        raise ValueError


def _fields(layout):
    return (
        field for section in layout["sections"] for column in section["columns"]
        for field in column["fields"]
    )


def _refresh_read_permissions(frappe, doctype):
    # Uncached metadata reloads native DocPerm/DocField rules and refreshes
    # Frappe's metadata cache. Role and mask decisions are cached separately.
    meta = frappe.get_meta(doctype, cached=False)
    user = frappe.session.user
    for is_owner in (False, True):
        frappe.local.role_permissions.pop((doctype, user, is_owner), None)
    frappe.cache.delete_value(f"masked_fields::{doctype}::::{user}")  # no parenttype
    return meta


def _certificate_fields_available(gateway):
    frappe = gateway.frappe
    if not certificate_fields.certificate_fields_ready(frappe):
        return False
    _refresh_read_permissions(frappe, "Clinical Note")
    try:
        _require(gateway, "Clinical Note", "read", FIELD_NAMES)
    except frappe.PermissionError:
        return False
    return True


def _parse(gateway, raw, *, preview=False, certificate_available=None):
    if not isinstance(raw, str) or len(raw) > 131_072:
        raise ValueError
    layout = parse_print_layout(raw)
    if any(field["fieldname"] in FIELD_NAMES for field in _fields(layout)):
        # List pages share one readiness check; individual reads and writes
        # never trust the result from a prior request.
        if certificate_available is None:
            certificate_available = _certificate_fields_available(gateway)
        if not certificate_available:
            raise gateway.frappe.PermissionError
    links = {field["fieldname"]: field["options"] for field in _fields(layout) if field["fieldtype"] == "Link"}
    if links:
        if preview:
            _refresh_read_permissions(gateway.frappe, "Clinical Note")
        _require(gateway, "Clinical Note", "read", tuple(links))
        meta = gateway.frappe.get_meta("Clinical Note")
        for name, options in links.items():
            field = meta.get_field(name)
            if not field or field.fieldtype != "Link" or field.options != options:
                raise ValueError
    return layout


def _has_certificate_fields(layout):
    return any(field["fieldname"] in FIELD_NAMES for field in _fields(layout))


def _published(gateway, get, *, preview=False, certificate_available=None):
    _check_name(get("name"))
    for field, value in _NATIVE.items():
        if field in ("custom_format", "html"):
            continue
        if get(field) not in ((None, "") if value is None else (value,)):
            raise ValueError
    layout = _parse(
        gateway, get("format_data"), preview=preview, certificate_available=certificate_available,
    )
    custom_format, html = get("custom_format"), get("html")
    if custom_format == 1 and html == INERT_HTML:
        return layout
    if _has_certificate_fields(layout):
        raise ValueError
    if custom_format != 0 or html not in (None, ""):
        raise ValueError
    return layout


def _draft_object(pairs):
    if len(pairs) != 1 or pairs[0][0] != "format_data":
        raise ValueError
    return dict(pairs)


def _draft(gateway, get, *, preview=False, certificate_available=None):
    raw = get("draft_data")
    if raw in (None, ""):
        return None
    if not isinstance(raw, str):
        raise ValueError
    try:
        payload = json.loads(raw, object_pairs_hook=_draft_object)
    except (ValueError, RecursionError):
        raise ValueError from None
    if not isinstance(payload, dict) or payload.keys() != {"format_data"}:
        raise ValueError
    _parse(gateway, payload["format_data"], preview=preview, certificate_available=certificate_available)
    return payload["format_data"]


def list_layouts(gateway, page, query):
    _require(gateway, _DOCTYPE, "read", _READ_FIELDS)
    certificate_available = _certificate_fields_available(gateway)
    filters = [["name", "like", f"{_PREFIX}%"]]
    items, offset, skip = [], 0, (page - 1) * _PAGE_SIZE
    needle = query.casefold()
    while True:
        rows = gateway.frappe.get_list(
            _DOCTYPE, fields=["name", *_READ_FIELDS], filters=filters,
            order_by="name asc", limit_start=offset, limit_page_length=_PAGE_SIZE + 1,
        )
        for row in rows:
            try:
                layout = _published(gateway, row.get, certificate_available=certificate_available)
                draft = _draft(gateway, row.get, certificate_available=certificate_available)
                if draft is not None:
                    layout = parse_print_layout(draft)
            except (ValueError, gateway.frappe.PermissionError):
                continue
            if (needle not in row["name"].casefold()
                    and not any(needle in field["label"].casefold() for field in _fields(layout))):
                continue
            if skip:
                skip -= 1
                continue
            if len(items) == _PAGE_SIZE:
                return items, True, certificate_available
            items.append({"name": row["name"], "hasDraft": row.get("draft_data") not in (None, "")})
        if len(rows) < _PAGE_SIZE + 1:
            return items, False, certificate_available
        offset += len(rows)


def _require_create(gateway):
    _require(gateway, _DOCTYPE, "create", (*_NATIVE, *_WRITE_FIELDS))


def can_create(gateway):
    _require_create(gateway)
    return _preview_guard(gateway.frappe) is not None


def _doc(gateway, name, *, lock=False):
    doc = gateway.frappe.get_doc(_DOCTYPE, name, for_update=lock)
    doc.check_permission("read")
    if doc.name != name:
        raise gateway.frappe.PermissionError
    return doc


def _check_write(gateway, doc):
    doc.check_permission("write")
    gateway._clinical_master_fields(_DOCTYPE, "write", _WRITE_FIELDS)


def _record(gateway, doc, write_enabled):
    draft = _draft(gateway, doc.get)
    if not doc.modified:
        raise ValueError
    can_write = False
    if write_enabled and doc.get("module"):
        try:
            _check_write(gateway, doc)
            can_write = True
        except gateway.frappe.PermissionError:
            pass
    return {
        "name": doc.name, "modified": str(doc.modified),
        "format_data": doc.get("format_data") if draft is None else draft,
        "hasDraft": draft is not None, "canWrite": can_write,
        "canApply": can_write and draft is not None and _preview_guard(gateway.frappe) is not None,
    }


def load_layout(gateway, name, write_enabled):
    _check_name(name)
    _require(gateway, _DOCTYPE, "read", _READ_FIELDS)
    doc = _doc(gateway, name)
    _published(gateway, doc.get)
    return _record(gateway, doc, write_enabled)


def load_applied_layout(gateway, name):
    _check_name(name)
    if not can_create(gateway):
        raise LayoutUnavailable
    _require(gateway, _DOCTYPE, "read", (*_NATIVE, "format_data"))
    doc = _doc(gateway, name)
    _published(gateway, doc.get)
    return {"name": doc.name, "format_data": doc.get("format_data")}


def prepare_preview(gateway, format_data, *, name=None, modified=None):
    meta = _refresh_read_permissions(gateway.frappe, _DOCTYPE)
    fields = _READ_FIELDS
    if name is not None:
        fields += _PREVIEW_NAMED_FIELDS
        # Native Browser also checks this optional Print Designer app field.
        if meta.has_field("print_designer"):
            fields += ("print_designer",)
    _require(gateway, _DOCTYPE, "read", fields)
    settings = {}
    if name is None:
        _require_create(gateway)
    else:
        _check_name(name)
        if not isinstance(modified, str) or not modified or len(modified) > 80:
            raise ValueError
        doc = _doc(gateway, name)
        if not doc.modified or modified != str(doc.modified):
            raise LayoutConflict
        _published(gateway, doc.get, preview=True)
        _draft(gateway, doc.get, preview=True)
        # Native templates interpolate these into CSS, not just HTML text.
        for field in _PREVIEW_SIZE_FIELDS:
            value = doc.get(field)
            if type(value) in (int, float) and 0 <= value <= 1000 and math.isfinite(value):
                settings[field] = value
        for field in _PREVIEW_COLOR_FIELDS:
            value = doc.get(field)
            if isinstance(value, str) and re.fullmatch(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})", value):
                settings[field] = value
        for field in _PREVIEW_FLAG_FIELDS:
            value = doc.get(field)
            if type(value) in (bool, int) and value in (0, 1):
                settings[field] = value
        page_number = doc.get("page_number")
        if page_number in (
            "Top Left", "Top Center", "Top Right", "Bottom Left", "Bottom Center", "Bottom Right",
        ):
            settings["page_number"] = page_number
    return _parse(gateway, format_data, preview=True), settings


def _preview_text_tokens(layout, prefix):
    # Native template versions differ in autoescaping. Keep request text out of
    # Jinja entirely, then insert escaped literals once into its HTML output.
    escaped = {}

    def tokenize(text):
        if not text.strip():
            return text
        key = f"{prefix}{len(escaped)}Z"
        escaped[key] = escape(text)
        return key

    for section in layout["sections"]:
        section["label"] = tokenize(section["label"])
        for column in section["columns"]:
            column["label"] = tokenize(column["label"])
            for field in column["fields"]:
                field["label"] = tokenize(field["label"])
                if field["fieldtype"] == "Static Text":
                    field["text"] = "\n".join(tokenize(line) for line in field["text"].split("\n"))
    return escaped


def render_preview(gateway, layout, settings, name=None):
    from frappe.utils.print_format_generator import PrintFormatGenerator

    frappe = gateway.frappe
    layout = deepcopy(layout)
    sample_values = {
        "patient": "SAMPLE-PATIENT",
        "practitioner": "SAMPLE-DOCTOR",
        PREFIX + "number": "SAMPLE-CERT-001",
        PREFIX + "license": "SAMPLE-LIC-001",
        PREFIX + "opinion": "อาการดีขึ้น พักผ่อนให้เพียงพอ",
        PREFIX + "issued_on": "2026-12-02",
        PREFIX + "visit_on": "2026-12-01",
        PREFIX + "leave_from": None,
        PREFIX + "leave_to": None,
    }
    rendered_values = {
        name: sample_values[name] for name in (field["fieldname"] for field in _fields(layout))
        if name in sample_values
    }
    identity = token_hex(16)
    prefix = f"ClinicPreview{identity}T"
    escaped = _preview_text_tokens(layout, prefix)
    layout["footer"] = {"columns": [{"label": "", "fields": [{
        "label": "", "fieldtype": "Static Text", "fieldname": "static_text_preview_sample", "custom": 1,
        "text": "ตัวอย่างเท่านั้น — SAMPLE ONLY", "bold": 1,
    }]}]}

    class PreviewGenerator(PrintFormatGenerator):
        def build_context(self):
            # Native before_print resolves link titles during this call.
            # Keep links empty until it finishes, then supply only rendered fields.
            super().build_context()
            self.doc.update(rendered_values)

        def get_main_html(self):
            # Site-wide Print Style can include arbitrary CSS or external URLs.
            self.context.print_style = None
            head, end_head, body = super().get_main_html().partition("</head>")
            if not end_head:
                raise LayoutUnavailable
            # Native Chromium copies head styles into its repeated footer.
            # Saved body colors and font size must not hide the sample notice.
            html = (
                head + '<style>.document-footer-content [data-fieldname="static_text_preview_sample"] > .value {'
                'color: #111 !important; background: #fff !important; font-size: 12px !important;'
                'line-height: 1.4 !important;}</style>' + end_head + body
            )
            return re.sub(rf"{prefix}[0-9]+Z", lambda match: escaped[match[0]], html)

    format_doc = frappe.new_doc("Print Format")
    format_doc.update({
        **_NATIVE, **settings, "font": None, "name": name if name is not None else f"preview-{identity}",
        "format_data": json.dumps(layout, ensure_ascii=False),
    })
    sample = frappe.get_doc({"doctype": "Clinical Note", "name": f"preview-{identity}"})
    renderer = PreviewGenerator(format_doc, sample, no_letterhead=1)
    renderer.print_settings.repeat_header_footer = 1
    # Frappe's Chromium Page copies the SID only when this context has a
    # request. Match native offline rendering without changing session identity.
    local = frappe.local
    has_request = hasattr(local, "request")
    if has_request:
        request = local.request
        del local.request
    try:
        pdf = renderer.render_pdf()
    finally:
        if has_request:
            local.request = request
    if frappe.db.transaction_writes or not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF-"):
        raise LayoutUnavailable
    return pdf


def _preview_guard(frappe):
    try:
        from clinic_ui.runtime.print_layout_preview import (
            sample_preview_suppression_available,
            without_sample_preview,
        )

        if callable(without_sample_preview) and sample_preview_suppression_available(frappe) is True:
            return without_sample_preview
    except Exception:
        pass
    return None


def _require_preview_guard(frappe):
    guard = _preview_guard(frappe)
    if guard is None:
        raise LayoutUnavailable
    return guard


def _settings(doc):
    # Compare native print settings without exposing them or broadening field grants.
    return tuple(doc.get(field) for field in _SETTINGS)


def _snapshot(doc):
    return {
        "settings": _settings(doc), "modified": str(doc.modified), "modified_by": doc.get("modified_by"),
        "format_data": doc.get("format_data"), "draft_data": doc.get("draft_data"),
    }


def _editable(gateway, name, modified):
    _check_name(name)
    if not isinstance(modified, str) or not modified or len(modified) > 80:
        raise ValueError
    _require(gateway, _DOCTYPE, "read", _READ_FIELDS)
    visible = _doc(gateway, name)
    _check_write(gateway, visible)
    ordinary = _snapshot(visible)
    locked = _doc(gateway, name, lock=True)
    _check_write(gateway, locked)
    current = _snapshot(locked)
    # Native draft operations reload the document before their own timestamp
    # check. Reject if that transaction snapshot differs from the locked row.
    if ordinary["settings"] != current["settings"]:
        raise LayoutWriteUncertain
    if modified != current["modified"] or ordinary != current:
        raise LayoutConflict
    _published(gateway, locked.get)
    if not locked.get("module"):
        raise ValueError  # Native save would change the document's module.
    return current, _draft(gateway, locked.get)


def _protected_source_settings(settings):
    values = list(settings)
    values[_SETTINGS.index("custom_format")] = 1
    values[_SETTINGS.index("html")] = INERT_HTML
    return tuple(values)


def _readback(gateway, name, expected, *, draft=False, before=None):
    try:
        doc = _doc(gateway, name, lock=True)
        _published(gateway, doc.get)
        record = _record(gateway, doc, True)
        if record["hasDraft"] != draft or parse_print_layout(record["format_data"]) != expected:
            return None
        if before is not None:
            settings = before["settings"]
            if not draft and _has_certificate_fields(expected):
                settings = _protected_source_settings(settings)
            if (
                str(doc.modified) == before["modified"]
                or doc.get("modified_by") != gateway.frappe.session.user
                or _settings(doc) != settings
                or (draft and doc.get("format_data") != before["format_data"])
            ):
                return None
        return record
    except Exception:
        # Native mutation dispatched; unreadable or unexpected write must roll back.
        return None


def create_layout(gateway, title, format_data):
    if not isinstance(title, str) or not _safe_title(title.strip()):
        raise ValueError
    name = f"{_PREFIX}{title.strip()}"
    _require(gateway, _DOCTYPE, "read", _READ_FIELDS)
    _require_create(gateway)
    expected = _parse(gateway, format_data)
    frappe = gateway.frappe
    without_sample_preview = _require_preview_guard(frappe)
    native = dict(_NATIVE)
    if _has_certificate_fields(expected):
        native.update(custom_format=1, html=INERT_HTML)
    doc = frappe.get_doc({"doctype": _DOCTYPE, "name": name, **native, "format_data": format_data})
    doc.check_permission("create")
    with without_sample_preview(frappe, name):
        doc.insert()
    if doc.name != name:
        return None
    return _readback(gateway, name, expected)


def save_draft(gateway, name, modified, format_data):
    from frappe.printing.doctype.print_format.print_format import save_draft as native_save_draft

    before, _ = _editable(gateway, name, modified)
    expected = _parse(gateway, format_data)
    native_save_draft(name, {"format_data": format_data}, modified)
    return _readback(gateway, name, expected, draft=True, before=before)


def apply_draft(gateway, name, modified):
    from frappe.printing.doctype.print_format.print_format import apply_draft as native_apply_draft

    before, draft = _editable(gateway, name, modified)
    if draft is None:
        raise LayoutConflict
    expected = parse_print_layout(draft)
    protect_source = (
        _has_certificate_fields(expected)
        and before["settings"] != _protected_source_settings(before["settings"])
    )
    if protect_source:
        _require(gateway, _DOCTYPE, "write", ("custom_format", "html"))
    frappe = gateway.frappe
    without_sample_preview = _require_preview_guard(frappe)
    with without_sample_preview(frappe, name, protect_source=protect_source):
        native_apply_draft(name, modified)
    return _readback(gateway, name, expected, before=before)


def _publication_guard(frappe):
    try:
        from clinic_ui.runtime.print_layout_preview import (
            publication_preview_suppression_available,
            without_publication_preview,
        )

        if (
            callable(without_publication_preview)
            and publication_preview_suppression_available(frappe) is True
        ):
            return without_publication_preview
    except Exception:
        pass
    return None


def _require_publication_guard(frappe):
    guard = _publication_guard(frappe)
    if guard is None:
        raise LayoutUnavailable
    return guard


def _publication_snapshot(doc):
    row = publications.publication_row(doc)
    return {
        "modified": str(row["modified"]), "modified_by": doc.get("modified_by"),
        "row": row,
    }


def _publication_readback(gateway, name, expected_layout, *, disabled, before=None):
    try:
        doc = _doc(gateway, name, lock=True)
        row = publications.publication_row(doc)
        state = publications.publication_state(row, disabled=disabled)
        if (
            state is None or state["name"] != name
            or state["layout"] != expected_layout
            or doc.get("modified_by") != gateway.frappe.session.user
        ):
            return None
        if before is not None:
            if state["modified"] == before["modified"]:
                return None
            for field in publications.PUBLICATION_FIELDS:
                if field == "disabled":
                    continue
                if row[field] != before["row"][field]:
                    return None
            if row["modified"] == before["row"]["modified"]:
                return None
        return {"name": name, "modified": state["modified"], "disabled": bool(disabled)}
    except Exception:
        return None


def publish_layout(gateway, name, modified, title):
    if not isinstance(title, str) or not _safe_title(title.strip()):
        raise ValueError
    title = title.strip()
    _check_name(name)
    if not isinstance(modified, str) or not modified or len(modified) > 80:
        raise ValueError
    frappe = gateway.frappe
    _refresh_read_permissions(frappe, _DOCTYPE)
    certificate_available = _certificate_fields_available(gateway)
    if not certificate_available:
        raise frappe.PermissionError
    _require(gateway, _DOCTYPE, "read", _READ_FIELDS)
    visible = _doc(gateway, name)
    if not visible.modified or str(visible.modified) != modified:
        raise LayoutConflict
    source = _doc(gateway, name, lock=True)
    if (
        not source.modified or str(source.modified) != modified
        or source.get("format_data") != visible.get("format_data")
    ):
        raise LayoutConflict
    layout = _published(gateway, source.get, certificate_available=certificate_available)
    publication_name = publications.PREFIX + title
    _require(gateway, _DOCTYPE, "create", publications.PUBLICATION_FIELDS)
    guard = _require_publication_guard(frappe)
    doc = frappe.get_doc({
        "doctype": _DOCTYPE, "name": publication_name,
        **publications.NATIVE, "html": publications.render_snapshot(layout),
    })
    doc.check_permission("create")
    with guard(frappe, publication_name):
        doc.insert()
    if doc.name != publication_name:
        return None
    return _publication_readback(gateway, publication_name, layout, disabled=0)


def disable_layout(gateway, name, modified):
    publications.check_name(name)
    if not isinstance(modified, str) or not modified or len(modified) > 80:
        raise ValueError
    frappe = gateway.frappe
    _refresh_read_permissions(frappe, _DOCTYPE)
    _require(gateway, _DOCTYPE, "read", publications.PUBLICATION_FIELDS)
    visible = _doc(gateway, name)
    _require(gateway, _DOCTYPE, "write", ("disabled",))
    visible.check_permission("write")
    before = _publication_snapshot(visible)
    publication = frappe.get_doc(_DOCTYPE, name, for_update=True)
    publication.check_permission("write")
    current = _publication_snapshot(publication)
    if before != current:
        raise LayoutWriteUncertain
    if modified != current["modified"]:
        raise LayoutConflict
    state = publications.publication_state(current["row"], disabled=0)
    if state is None:
        raise ValueError
    guard = _require_publication_guard(frappe)
    publication.disabled = 1
    with guard(frappe, name):
        publication.save()
    if publication.name != name:
        return None
    return _publication_readback(gateway, name, state["layout"], disabled=1, before=current)
