"""Canonical native publication rows for applied certificate layouts."""

from datetime import datetime

from clinic_ui.core.certificate_publication import PREFIX, parse_snapshot, render_snapshot, safe_title
from clinic_ui.core.text import is_wire_safe_text


DOCTYPE = "Print Format"
NATIVE = {
    "standard": "No",
    "custom_format": 1,
    "print_format_type": "Jinja",
    "print_format_for": "DocType",
    "doc_type": "Clinical Note",
    "disabled": 0,
    "pdf_generator": "chrome",
    "raw_printing": 0,
    "print_format_builder": 0,
    "print_format_builder_beta": 0,
    "raw_commands": None,
    "format_data": None,
    "classic_format_data": None,
    "draft_data": None,
    "report": None,
    "css": None,
    "html": None,
}
PUBLICATION_FIELDS = tuple(NATIVE)
_MISSING = object()


def check_name(name):
    if not isinstance(name, str) or not name.startswith(PREFIX) or not safe_title(name[len(PREFIX):]):
        raise ValueError


def _get(row, field):
    if isinstance(row, dict):
        return row.get(field, _MISSING)
    getter = getattr(row, "get", None)
    if callable(getter):
        # Document.as_dict() coerces Check values before canonical validation.
        return getter(field, default=_MISSING)
    return _MISSING


def publication_row(row):
    return {field: _get(row, field) for field in ("name", "modified", *PUBLICATION_FIELDS)}


def _matches(actual, expected):
    if actual is _MISSING:
        return False
    if expected is None:
        return actual in (None, "")
    return type(actual) is type(expected) and actual == expected


def _modified(value):
    if not isinstance(value, (datetime, str)):
        return None
    text = str(value)
    return text if is_wire_safe_text(text, 80) else None


def publication_state(row, *, disabled=0):
    """Return canonical publication state for the exact enabled/disabled revision."""
    name = _get(row, "name")
    try:
        check_name(name)
    except ValueError:
        return None
    for field, expected in NATIVE.items():
        if field == "html":
            continue
        actual = _get(row, field)
        if field == "disabled":
            expected = disabled
        if not _matches(actual, expected):
            return None
    html = _get(row, "html")
    if not isinstance(html, str):
        return None
    try:
        layout = parse_snapshot(html)
    except ValueError:
        return None
    modified = _modified(_get(row, "modified"))
    if modified is None:
        return None
    return {
        "name": name, "modified": modified, "layout": layout, "html": html, "disabled": disabled,
    }


def publication_item(row) -> dict | None:
    """Return the layout selection item only for a canonical enabled publication."""
    state = publication_state(row, disabled=0)
    if state is None:
        return None
    return {"name": state["name"], "kind": "layout", "modified": state["modified"]}
