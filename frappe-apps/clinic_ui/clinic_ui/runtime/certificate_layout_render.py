"""Render applied certificate layouts through Frappe's transient builder."""

import base64
import json
import re
from copy import deepcopy
from html import escape
from pathlib import Path
from secrets import token_hex

from clinic_ui.core.certificate_fields import FIELD_NAMES
from clinic_ui.core.print_layout import parse_print_layout
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import certificate_access as access
from clinic_ui.runtime import certificate_publication as publications
from clinic_ui.runtime.print_layouts import _preview_text_tokens, _refresh_read_permissions

_FONT = Path(__file__).resolve().parents[1] / "core" / "fonts" / "Sarabun-Regular.ttf"
_NOTE = "Clinical Note"
_CERTIFICATE = "Medical Certificate"
_ENCOUNTER = "Patient Encounter"
_TARGETS = {
    "patient": ("Patient", "patient_name"),
    "practitioner": ("Healthcare Practitioner", "practitioner_name"),
}
_WATERMARK = "ตัวอย่างเท่านั้น — PREVIEW ONLY"
_WATERMARK_FIELD = "static_text_preview_watermark"


def _font_css():
    encoded = base64.b64encode(_FONT.read_bytes()).decode("ascii")
    return (
        "@font-face { font-family: Sarabun; src: url(data:font/ttf;base64,"
        + encoded
        + ") format('truetype'); }\n"
        "html, body, .print-format-doc { font-family: Sarabun, sans-serif; }\n"
    )


def _layout_css(preview):
    css = _font_css()
    if preview:
        css += (
            f'.document-footer-content [data-fieldname="{_WATERMARK_FIELD}"] .value {{'
            " color:#9b1c1c !important; font-size:12px !important; text-align:center; }\n"
        )
    return css


def _require_fields(gateway, doctype, fields):
    from clinic_ui.runtime.frappe_gateway import LinkedFieldAccessError

    try:
        gateway._linked_fields(doctype, fields)
    except LinkedFieldAccessError:
        raise gateway.frappe.PermissionError from None


def _definition(meta, fieldname):
    if meta is None or not callable(getattr(meta, "get_field", None)):
        return None
    return meta.get_field(fieldname)


def linked_names(gateway, note):
    """Resolve only native permitted patient and practitioner display names."""
    f = gateway.frappe
    if note.get("doctype") != _NOTE:
        raise f.PermissionError
    note_meta = _refresh_read_permissions(f, _NOTE)
    _require_fields(gateway, _NOTE, tuple(_TARGETS))
    result = []
    for link_field, (target_doctype, target_field) in _TARGETS.items():
        link_definition = _definition(note_meta, link_field)
        if (
            link_definition is None
            or link_definition.fieldtype != "Link"
            or link_definition.options != target_doctype
        ):
            raise f.PermissionError
        target_meta = _refresh_read_permissions(f, target_doctype)
        _require_fields(gateway, target_doctype, (target_field,))
        target_definition = _definition(target_meta, target_field)
        if (
            target_definition is None
            or target_definition.fieldtype != "Data"
            or getattr(target_definition, "fieldname", target_field) != target_field
        ):
            raise f.PermissionError
        name = note.get(link_field)
        if not is_wire_safe_text(name, 140):
            raise f.PermissionError
        if not f.has_permission(target_doctype, ptype="read", doc=name):
            raise f.PermissionError
        value = f.db.get_value(target_doctype, name, target_field)
        if not is_wire_safe_text(value, 140):
            raise f.PermissionError
        result.append(value)
    return tuple(result)


def _validated_layout(layout):
    if not isinstance(layout, dict):
        raise access.UnverifiedAccess
    try:
        raw = json.dumps(layout, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        parsed = parse_print_layout(raw)
    except (TypeError, ValueError, RecursionError):
        raise access.UnverifiedAccess from None
    if parsed != layout:
        raise access.UnverifiedAccess
    return deepcopy(parsed)


def _iter_fields(layout):
    for section in layout["sections"]:
        for column in section["columns"]:
            yield from column["fields"]


def _require_note(note):
    if (
        note.get("doctype") != _NOTE
        or note.get("clinical_note_type") != _CERTIFICATE
        or note.get("reference_doc") != _ENCOUNTER
    ):
        raise access.UnverifiedAccess


def _preview_layout(layout):
    layout["footer"] = {"columns": [{"label": "", "fields": [{
        "label": "", "fieldtype": "Static Text", "fieldname": _WATERMARK_FIELD,
        "custom": 1, "text": _WATERMARK, "bold": 1,
    }]}]}
    return layout


def _format_document(f, layout, preview):
    identity = token_hex(16)
    doc = f.new_doc("Print Format")
    doc.update({
        **publications.NATIVE,
        "name": f"certificate-render-{identity}",
        "format_data": json.dumps(layout, ensure_ascii=False),
        "font": None,
        "label_color": None,
        "value_color": None,
        "align_labels_right": 0,
        "show_section_headings": 0,
        "line_breaks": 0,
        "absolute_value": 0,
        "page_number": None,
        "show_label_colon": 0,
        "margin_top": 15,
        "margin_bottom": 15,
        "margin_left": 15,
        "margin_right": 15,
        "css": _layout_css(preview),
    })
    return doc


def render_layout(gateway, note, layout, names, *, preview: bool):
    """Render one applied layout without persisting anything."""
    from frappe.utils.print_format_generator import PrintFormatGenerator

    f = gateway.frappe
    _require_note(note)
    prepared = _validated_layout(layout)
    if not (
        type(names) is tuple and len(names) == 2
        and all(type(value) is str for value in names)
    ):
        raise access.UnverifiedAccess
    if linked_names(gateway, note) != names:
        raise access.UnverifiedAccess

    certificate_fields = set()
    for field in _iter_fields(prepared):
        if field["fieldtype"] == "Link":
            target = _TARGETS.get(field["fieldname"])
            if target is None or field.get("options") != target[0]:
                raise access.UnverifiedAccess
        elif field["fieldname"] in FIELD_NAMES:
            certificate_fields.add(field["fieldname"])
    if certificate_fields:
        _require_fields(gateway, _NOTE, tuple(sorted(certificate_fields)))

    for field in _iter_fields(prepared):
        if field["fieldtype"] == "Link":
            _, target_field = _TARGETS[field["fieldname"]]
            field["fieldtype"] = "Linked Field"
            field["link_path"] = f"{field['fieldname']}.{target_field}"
            field.pop("options", None)
    if type(preview) is not bool:
        raise access.UnverifiedAccess
    prefix = f"ClinicCertificate{token_hex(16)}T"
    escaped = _preview_text_tokens(prepared, prefix)
    if preview:
        _preview_layout(prepared)

    class CertificateLayoutGenerator(PrintFormatGenerator):
        def __init__(self, print_format, doc):
            self._names = names
            super().__init__(print_format, doc, no_letterhead=1)

        def get_main_html(self):
            # Site-wide Print Style may inject arbitrary CSS or URLs.
            self.context.print_style = None
            return re.sub(
                rf"{prefix}[0-9]+Z", lambda match: escaped[match[0]], super().get_main_html(),
            )

        def _prepare_field(self, df, section, eval_locals):
            super()._prepare_field(df, section, eval_locals)
            fieldname = df.get("fieldname")
            if fieldname in _TARGETS:
                index = 0 if fieldname == "patient" else 1
                expected = self._names[index]
                resolved = df.get("_value")
                if (
                    df.get("fieldtype") != "Linked Field"
                    or type(resolved) is not str
                    or resolved != expected
                ):
                    raise access.UnverifiedAccess
                df["_value"] = escape(resolved)
                return
            if fieldname not in FIELD_NAMES:
                return
            raw = self.doc.get(fieldname)
            if raw in (None, ""):
                # Native Data uses `_value or doc.get_formatted(...)`.
                df["_value"] = "<!-- -->"
            elif df.get("fieldtype") == "Small Text":
                df["_value"] = escape(str(raw)).replace("\n", "<br>")
            else:
                formatted = self.doc.get_formatted(fieldname)
                text = raw if formatted in (None, "") else formatted
                df["_value"] = escape(str(text))

    local = f.local
    had_request = hasattr(local, "request")
    previous_request = getattr(local, "request", None)
    had_form_dict = hasattr(local, "form_dict")
    previous_form_dict = getattr(local, "form_dict", None)
    had_flags = hasattr(note, "flags")
    previous_flags = getattr(note, "flags", None)
    writes = f.db.transaction_writes
    try:
        if had_request:
            del local.request
        if f.flags.get("ignore_print_permissions"):
            raise access.UnverifiedAccess
        local.form_dict = f._dict()
        from frappe.www.printview import validate_print_permission

        if had_flags:
            note.flags = f._dict()
        if not (
            f.has_permission(_NOTE, ptype="read", doc=note)
            or f.has_permission(_NOTE, ptype="print", doc=note)
        ):
            raise f.PermissionError
        validate_print_permission(note)
        format_doc = _format_document(f, prepared, preview)
        renderer = CertificateLayoutGenerator(format_doc, note)
        if preview:
            renderer.print_settings.repeat_header_footer = 1
        pdf = renderer.render_pdf()
    finally:
        if had_request:
            local.request = previous_request
        if had_form_dict:
            local.form_dict = previous_form_dict
        elif hasattr(local, "form_dict"):
            del local.form_dict
        if had_flags:
            note.flags = previous_flags
    if f.db.transaction_writes != writes:
        raise access.UnverifiedAccess
    if not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF-"):
        raise access.UnverifiedAccess
    return pdf
