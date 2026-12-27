"""Canonical snapshot for published Clinical Note certificate layouts."""

import base64
import json
import re
from unicodedata import category

from clinic_ui.core.certificate_fields import FIELD_NAMES
from clinic_ui.core.print_layout import parse_print_layout


PREFIX = "Clinic MC Layout - "
INERT_HTML = "<p>Print unavailable.</p>\n"
_HEADER = "{# clinic-certificate-publication:v1 "
_MARKER = re.compile(re.escape(_HEADER) + r"([A-Za-z0-9_=-]+) #}\n")


def safe_title(title):
    return (
        isinstance(title, str)
        and 0 < len(title) <= 90
        and title == title.strip()
        and not any(token in title for token in ("<", ">", "{{", "{%", "{#"))
        and not any(category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in title)
    )


def render_snapshot(layout: dict) -> str:
    """Generate the only accepted fixed output for a validated applied layout."""
    if not isinstance(layout, dict):
        raise ValueError("Invalid certificate layout snapshot")
    try:
        raw = json.dumps(
            layout, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        )
        parsed = parse_print_layout(raw)
        canonical = json.dumps(
            parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError, RecursionError):
        raise ValueError("Invalid certificate layout snapshot") from None
    payload = base64.urlsafe_b64encode(canonical.encode("utf-8")).decode("ascii")
    return _HEADER + payload + " #}\n" + INERT_HTML


def parse_snapshot(html: str) -> dict:
    """Recover an applied layout only if the complete snapshot matches its regeneration."""
    marker = _MARKER.match(html) if isinstance(html, str) else None
    if marker is None:
        raise ValueError("Missing certificate layout snapshot")
    try:
        payload = base64.b64decode(marker[1], altchars=b"-_", validate=True)
        layout = parse_print_layout(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise ValueError("Invalid certificate layout snapshot") from None
    try:
        expected = render_snapshot(layout)
    except ValueError:
        raise ValueError("Invalid certificate layout snapshot") from None
    if expected != html:
        raise ValueError("Certificate layout snapshot does not match its content")
    return layout


def layout_has_certificate_fields(layout: dict) -> bool:
    if not isinstance(layout, dict):
        return False
    for section in layout.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for column in section.get("columns") or []:
            if not isinstance(column, dict):
                continue
            for field in column.get("fields") or []:
                if isinstance(field, dict) and field.get("fieldname") in FIELD_NAMES:
                    return True
    return False


def source_has_certificate_fields(raw: str) -> bool:
    """Detect certificate field placement in applied native format_data."""
    if not isinstance(raw, str) or not raw:
        return False
    try:
        return layout_has_certificate_fields(parse_print_layout(raw))
    except ValueError:
        return any(name in raw for name in FIELD_NAMES)
