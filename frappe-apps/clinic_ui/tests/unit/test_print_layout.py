import json
from pathlib import Path

import pytest

from clinic_ui.core.certificate_fields import CERTIFICATE_FIELDS
from clinic_ui.core.print_layout import parse_print_layout

FIXTURE = Path(__file__).resolve().parents[4] / "contracts/fixtures/clinical-note-layout.json"


def test_native_certificate_fields():
    layout = json.loads(FIXTURE.read_text(encoding="utf-8"))
    fields = layout["sections"][0]["columns"][0]["fields"]
    fields.extend({**field, "show_label": 1} for field in CERTIFICATE_FIELDS)
    assert len(CERTIFICATE_FIELDS) == 7
    assert parse_print_layout(json.dumps(layout)) == layout
    fields[-1]["fieldtype"] = "Data"
    with pytest.raises(ValueError):
        parse_print_layout(json.dumps(layout))


def test_shared_layout_round_trips_native_keys():
    raw = FIXTURE.read_text(encoding="utf-8")
    layout = parse_print_layout(raw)
    assert json.loads(json.dumps(layout, ensure_ascii=False)) == json.loads(raw)


@pytest.mark.parametrize("key,replacement", [
    ('"sections":', '"sections":null,"sections":'),
    ('"label":', r'"label":"discarded","\u006cabel":'),
])
def test_rejects_duplicate_json_keys(key, replacement):
    raw = FIXTURE.read_text(encoding="utf-8").replace(key, replacement, 1)
    with pytest.raises(ValueError):
        parse_print_layout(raw)


def test_accepts_escaped_unicode_pairs_and_key_like_text_inside_strings():
    raw = FIXTURE.read_text(encoding="utf-8").replace(
        "ใบรับรองแพทย์ SAMPLE", r'Quoted \"label\": {Sample} \uD83D\uDE00',
    )
    layout = parse_print_layout(raw)
    assert layout["sections"][0]["columns"][0]["fields"][0]["text"] == 'Quoted "label": {Sample} 😀'


def test_accepts_omitted_show_label_and_inclusive_font_size_limits():
    layout = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for column, size in zip(layout["sections"][1]["columns"], (1, 144), strict=True):
        field = column["fields"][0]
        del field["show_label"]
        field["font_size"] = size
    assert parse_print_layout(json.dumps(layout)) == layout


def test_preserves_empty_columns_and_repeated_native_text():
    layout = json.loads(FIXTURE.read_text(encoding="utf-8"))
    fields = layout["sections"][0]["columns"][0]["fields"]
    fields[0].update(text="ไทย & English\nSample", fieldname="static_text_ab12",
                     align="right", bold=0, font_size=24)
    fields.append(fields[0].copy())
    layout["sections"][0]["columns"].append({"label": "", "fields": []})
    parsed = parse_print_layout(json.dumps(layout))
    assert parsed == layout
    first, second = parsed["sections"][0]["columns"][0]["fields"]
    assert first == second and first is not second


@pytest.mark.parametrize("raw", ["{", "[]", "null", '{"header":{},"footer":{},"sections":[]}'])
def test_rejects_malformed_or_non_native_root(raw):
    with pytest.raises(ValueError):
        parse_print_layout(raw)


@pytest.mark.parametrize("count", [0, 3])
def test_rejects_unsupported_column_count(count):
    layout = json.loads(FIXTURE.read_text(encoding="utf-8"))
    layout["sections"][0]["columns"] = [{"label": "", "fields": []}] * count
    with pytest.raises(ValueError):
        parse_print_layout(json.dumps(layout))


@pytest.mark.parametrize("level,key,value", [
    ("layout", "background", {}),
    ("section", "custom_style", ""),
    ("column", "label", "{{ value }}"),
    ("zone", "columns", [{"label": "", "fields": []}]),
    ("text", "text", "{{ value }}"),
    ("text", "text", "{% statement %}"),
    ("text", "text", "{# comment #}"),
    ("text", "text", "<b>heading</b>"),
    ("text", "text", "\uD83D"),
    ("text", "label", "\uDE00"),
    ("text", "align", {}),
    ("text", "align", "inherit"),
    ("text", "bold", True),
    ("text", "font_size", "18px"),
    ("text", "font_size", 0),
    ("text", "font_size", 145),
    ("text", "font_size", float("inf")),
    ("text", "html", ""),
    ("text", "id", "drag-id"),
    ("text", "remove", 1),
    ("link", "fieldname", "notes"),
    ("link", "fieldname", []),
    ("link", "fieldtype", "Data"),
    ("link", "options", "User"),
    ("link", "custom", 1),
    ("link", "show_label", 0),
    ("link", "link_path", "name"),
])
def test_rejects_unsupported_native_data(level, key, value):
    layout = json.loads(FIXTURE.read_text(encoding="utf-8"))
    section, link_section = layout["sections"]
    column = section["columns"][0]
    targets = {
        "layout": layout,
        "section": section,
        "column": column,
        "zone": layout["header"],
        "text": column["fields"][0],
        "link": link_section["columns"][0]["fields"][0],
    }
    targets[level][key] = value
    with pytest.raises(ValueError):
        parse_print_layout(json.dumps(layout))
