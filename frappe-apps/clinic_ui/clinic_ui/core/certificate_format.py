"""Canonical, closed-schema print formats for Clinic medical certificates."""

import base64
import json
import re
import unicodedata
from html import escape


_LENGTHS = {"title": 90, "clinicName": 140, "heading": 140, "statement": 1000}
_KEYS = set(_LENGTHS) | {"language", "kind"}
_MARKUP = re.compile(r"</?[a-zA-Z]|<[!?]|\{[{%#]")
_HEADER = "{# clinic-certificate-format:v1 "
_MARKER = re.compile(re.escape(_HEADER) + r"([A-Za-z0-9_=-]+) #}\n")

_LABELS = {
    "en": {
        "number": "Certificate number",
        "patientName": "Patient",
        "doctorName": "Physician",
        "license": "Medical license number",
        "visitDate": "Visit date",
        "issuedDate": "Date issued",
        "opinion": "Medical opinion",
        "leave": "Leave period",
        "signature": "Physician Signature",
    },
    "th": {
        "number": "เลขที่ใบรับรอง",
        "patientName": "ผู้ป่วย",
        "doctorName": "แพทย์",
        "license": "เลขที่ใบอนุญาตประกอบวิชาชีพเวชกรรม",
        "visitDate": "วันที่เข้ารับการตรวจ",
        "issuedDate": "วันที่ออกใบรับรอง",
        "opinion": "ความเห็นของแพทย์",
        "leave": "ช่วงวันหยุดพัก",
        "signature": "ลายมือชื่อแพทย์",
    },
}

_GUARD = """{% if doc is defined and doc is not none
   and doc.doctype|default('') == 'Clinical Note'
   and doc.clinical_note_type|default('') == 'Medical Certificate'
   and doc.reference_doc|default('') == 'Patient Encounter'
   and doc.flags is defined and doc.flags.clinic_certificate_render is mapping
   and doc.flags.clinic_certificate_render %}
{% set certificate = doc.flags.clinic_certificate_render %}
"""

_STYLE = """<style>
{% set font = doc.flags.clinic_certificate_font_base64 %}
{% if font is string and font
   and font|select('in', 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=')|join == font %}
@font-face { font-family: Sarabun; src: url(data:font/ttf;base64,{{ font }}) format('truetype'); }
{% endif %}
@page { size: A4; margin: 20mm; }
.clinic-certificate { font-family: Sarabun, sans-serif; font-size: 12pt; line-height: 1.5; word-wrap: break-word; }
.clinic-certificate-content { min-height: 155mm; }
.clinic-certificate-heading { text-align: center; padding-bottom: 5mm; border-bottom: 1px solid #d5d9dd; }
.clinic-certificate h1 { margin: 1mm 0 0; font-size: 19pt; line-height: 1.35; }
.clinic-certificate-fields { width: 100%; table-layout: fixed; border-collapse: collapse; margin: 4mm 0; }
.clinic-certificate-fields td { padding: 0 5mm 3mm 0; vertical-align: top; }
.clinic-certificate-label { color: #515d68; font-size: 11pt; }
.clinic-certificate p { margin: 0 0 4mm; }
.clinic-certificate-text { white-space: pre-wrap; }
.clinic-certificate-signature { margin: 15mm 0 0 auto; width: 48%; page-break-inside: avoid;
  border-top: 1px solid #777f89; padding-top: 1mm; text-align: center; }
</style>
"""


def validate_config(config: dict) -> dict:
    """Return a new normalized config, rejecting anything outside the schema."""
    if not isinstance(config, dict) or config.keys() != _KEYS:
        raise ValueError("Invalid certificate format configuration keys")

    validated = {}
    for key, value in config.items():
        if type(value) is not str:
            raise ValueError(f"Invalid certificate format {key}")
        validated[key] = value.strip()

    if validated["language"] not in ("th", "en"):
        raise ValueError("Invalid certificate format language")
    if validated["kind"] not in ("visit", "leave", "health", "custom"):
        raise ValueError("Invalid certificate format kind")

    for key, limit in _LENGTHS.items():
        value = validated[key]
        if key == "statement":
            value = value.replace("\r\n", "\n").replace("\r", "\n")
        if (
            not 1 <= len(value) <= limit
            or _MARKUP.search(value)
            or (key != "statement" and len(value.splitlines()) != 1)
            or any(
                unicodedata.category(char) in ("Cc", "Cs")
                and not (key == "statement" and char in "\n\t")
                for char in value
            )
        ):
            raise ValueError(f"Invalid certificate format {key}")
        validated[key] = value
    return validated


def format_name(config: dict) -> str:
    return "Clinic MC - " + validate_config(config)["title"]


def _text(value: str) -> str:
    # Static values are inserted before the Jinja parse, unlike runtime values.
    return escape(value).replace("{", "&#123;").replace("}", "&#125;")


def _value(key: str) -> str:
    value = "certificate['" + key + "']"
    return "{% if " + value + " is string %}{{ " + value + "|forceescape }}{% endif %}"


def _cell(label: str, key: str) -> str:
    return (
        f'<td><div class="clinic-certificate-label">{label}</div>'
        f'<div class="clinic-certificate-text">{_value(key)}</div></td>'
    )


def render_format(config: dict) -> str:
    """Generate the only accepted template for the normalized configuration."""
    config = validate_config(config)
    payload = json.dumps(config, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    marker = _HEADER + base64.urlsafe_b64encode(payload.encode()).decode("ascii") + " #}\n"
    language = config["language"]
    labels = _LABELS[language]
    field_pairs = (
        ("number", "issuedDate"),
        ("patientName", "doctorName"),
        ("license", "visitDate"),
    )
    rows = "".join(
        "<tr>" + _cell(labels[left], left) + _cell(labels[right], right) + "</tr>\n"
        for left, right in field_pairs
    )
    leave = ""
    if config["kind"] == "leave":
        leave = (
            f'<strong>{labels["leave"]}</strong><p class="clinic-certificate-text">'
            + _value("leaveFrom")
            + "{% if certificate['leaveFrom'] is string and certificate['leaveFrom'] "
            "and certificate['leaveTo'] is string and certificate['leaveTo'] %} – {% endif %}"
            + _value("leaveTo")
            + "</p>\n"
        )
    return (
        marker + _GUARD + _STYLE
        + f'<section class="clinic-certificate" lang="{language}">\n'
        + '<div class="clinic-certificate-content">\n'
        + '<div class="clinic-certificate-heading">\n'
        + f'<div>{_text(config["clinicName"])}</div>\n'
        + f'<h1>{_text(config["heading"])}</h1></div>\n'
        + '<table class="clinic-certificate-fields"><tbody>\n' + rows + "</tbody></table>\n"
        + f'<p class="clinic-certificate-text">{_text(config["statement"])}</p>\n'
        + f'<strong>{labels["opinion"]}</strong>'
        + f'<p class="clinic-certificate-text">{_value("opinion")}</p>\n'
        + leave
        + "</div>\n"
        + f'<div class="clinic-certificate-signature">{labels["signature"]}</div>\n'
        + "</section>\n{% else %}<p>Print unavailable.</p>{% endif %}\n"
    )


def parse_format(html: str) -> dict:
    """Recover config only if the complete template matches its regeneration."""
    marker = _MARKER.match(html) if isinstance(html, str) else None
    if marker is None:
        raise ValueError("Missing certificate format configuration")
    try:
        payload = base64.b64decode(marker[1], altchars=b"-_", validate=True)
        config = validate_config(json.loads(payload))
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid certificate format configuration") from exc
    if render_format(config) != html:
        raise ValueError("Certificate format does not match its configuration")
    return config
