"""Pure validator for the editable subset of native Clinical Note format_data."""

import json
import re

from clinic_ui.core.certificate_fields import CERTIFICATE_FIELDS

_ERROR = "Unsupported native print layout"
# JSON decoding combines valid escaped pairs into supplementary code points.
_UNSAFE_TEXT = re.compile(r"[<>]|\{[{%#]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
_STATIC_NAME = re.compile(r"static_text(?:_[A-Za-z0-9]+)*")
_CERTIFICATE_FIELD_TYPES = tuple((field["fieldname"], field["fieldtype"]) for field in CERTIFICATE_FIELDS)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(_ERROR)
        result[key] = value
    return result


def _object(value, keys):
    if not isinstance(value, dict) or value.keys() - keys:
        raise ValueError(_ERROR)
    return value


def _plain_text(value):
    return isinstance(value, str) and not _UNSAFE_TEXT.search(value)


def _flag(value):
    return type(value) in (int, float) and value in (0, 1)


def _validate_field(value):
    field = _object(value, {
        "label", "fieldtype", "fieldname", "align", "bold", "font_size", "custom",
        "text", "options", "show_label",
    })
    size = field.get("font_size")
    if (not _plain_text(field.get("label"))
            or ("align" in field and field["align"] not in ("left", "center", "right"))
            or ("bold" in field and not _flag(field["bold"]))
            or ("font_size" in field and not (
                type(size) in (int, float) and 1 <= size <= 144 and size % 1 == 0
            ))):
        raise ValueError(_ERROR)

    name = field.get("fieldname")
    fieldtype = field.get("fieldtype")
    if fieldtype == "Static Text":
        custom = field.get("custom")
        if ("options" in field or "show_label" in field
                or not _flag(custom) or custom != 1
                or not isinstance(name, str) or not _STATIC_NAME.fullmatch(name)
                or not _plain_text(field.get("text"))):
            raise ValueError(_ERROR)
        return

    if ("text" in field
            or ("custom" in field and (not _flag(field["custom"]) or field["custom"] != 0))
            or ("show_label" in field and (not _flag(field["show_label"]) or field["show_label"] != 1))):
        raise ValueError(_ERROR)
    if fieldtype == "Link":
        if (name, field.get("options")) in (("patient", "Patient"), ("practitioner", "Healthcare Practitioner")):
            return
    elif "options" not in field and (name, fieldtype) in _CERTIFICATE_FIELD_TYPES:
        return
    raise ValueError(_ERROR)


def parse_print_layout(raw: str) -> dict:
    """Return validated JSON unchanged; runtime checks native availability."""
    try:
        layout = json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise ValueError(_ERROR) from None

    _object(layout, {"header", "footer", "sections"})
    for zone_name in ("header", "footer"):
        zone = _object(layout.get(zone_name), {"columns"})
        if zone.get("columns") != []:
            raise ValueError(_ERROR)
    sections = layout.get("sections")
    if not isinstance(sections, list):
        raise ValueError(_ERROR)
    for value in sections:
        section = _object(value, {"label", "columns"})
        columns = section.get("columns")
        if not _plain_text(section.get("label")) or not isinstance(columns, list) or not 1 <= len(columns) <= 2:
            raise ValueError(_ERROR)
        for value in columns:
            column = _object(value, {"label", "fields"})
            fields = column.get("fields")
            if not _plain_text(column.get("label")) or not isinstance(fields, list):
                raise ValueError(_ERROR)
            for field in fields:
                _validate_field(field)
    return layout
