import base64
import json
from datetime import date, datetime

import pytest

from clinic_ui.core import certificate_publication as core
from clinic_ui.core.certificate_fields import CERTIFICATE_FIELDS
from clinic_ui.runtime import certificate_publication as publications


def layout(label="ผู้ป่วย", certificate=False):
    fields = [{"label": label, "fieldtype": "Link", "fieldname": "patient", "options": "Patient"}]
    if certificate:
        fields.extend(CERTIFICATE_FIELDS)
    return json.dumps({
        "header": {"columns": []}, "footer": {"columns": []},
        "sections": [{"label": "", "columns": [{"label": "", "fields": fields}]}],
    })


def publication_row(**changes):
    snapshot = core.render_snapshot(json.loads(layout(certificate=True)))
    return {
        "name": "Clinic MC Layout - Visit",
        **publications.NATIVE,
        "html": snapshot,
        "modified": "2026-12-27 10:00:00.000001",
        **changes,
    }


def test_snapshot_is_fixed_canonical_comment_with_no_interpolation():
    parsed = json.loads(layout("ผู้ป่วย & safe", certificate=True))
    html = core.render_snapshot(parsed)

    assert core.PREFIX == "Clinic MC Layout - "
    assert html.startswith("{# clinic-certificate-publication:v1 ")
    assert html.endswith(core.INERT_HTML)
    assert core.INERT_HTML == "<p>Print unavailable.</p>\n"
    assert "ผู้ป่วย" not in html
    assert "{{" not in html and "{%" not in html
    assert core.parse_snapshot(html) == parsed


def test_snapshot_is_canonical_json_and_rejects_tampering():
    parsed = json.loads(layout(certificate=True))
    html = core.render_snapshot(parsed)
    payload = base64.urlsafe_b64encode(
        json.dumps(parsed, ensure_ascii=False, separators=(", ", ": ")).encode()
    ).decode()
    marker = "{# clinic-certificate-publication:v1 " + payload + " #}\n"
    bad = [
        None,
        "",
        html + " ",
        html.replace(core.INERT_HTML, "<p>Printable</p>\n"),
        marker + core.INERT_HTML,
        html.replace(":v1 ", ":v2 "),
        "{# clinic-certificate-publication:v1 not-base64! #}\n" + core.INERT_HTML,
        "{# clinic-certificate-publication:v1 " + base64.b64encode(b"{}").decode()
        + " #}\n" + core.INERT_HTML,
        html.replace(
            base64.urlsafe_b64encode(
                json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
            ).decode(),
            base64.urlsafe_b64encode(b"[]").decode(),
        ),
    ]
    for value in bad:
        with pytest.raises(ValueError):
            core.parse_snapshot(value)


def test_snapshot_rejects_layout_outside_validator():
    raw = json.loads(layout())
    raw["sections"][0]["columns"][0]["fields"][0]["fieldname"] = "unapproved"
    with pytest.raises(ValueError):
        core.render_snapshot(raw)


def test_publication_item_accepts_only_canonical_enabled_publication():
    row = publication_row()
    assert "name" not in publications.PUBLICATION_FIELDS
    assert "modified" not in publications.PUBLICATION_FIELDS
    assert "html" in publications.PUBLICATION_FIELDS
    assert publications.publication_item(row) == {
        "name": "Clinic MC Layout - Visit", "kind": "layout",
        "modified": "2026-12-27 10:00:00.000001",
    }


@pytest.mark.parametrize("changes", [
    {"standard": "Yes"},
    {"custom_format": 0},
    {"print_format_type": "JS"},
    {"print_format_for": "Report"},
    {"doc_type": "Patient"},
    {"disabled": 1},
    {"pdf_generator": "wkhtmltopdf"},
    {"raw_printing": 1},
    {"print_format_builder": 1},
    {"print_format_builder_beta": 1},
    {"raw_commands": "command"},
    {"format_data": layout()},
    {"classic_format_data": layout()},
    {"draft_data": json.dumps({"format_data": layout()})},
    {"report": "Report"},
    {"css": "body { display: none }"},
    {"html": None},
    {"html": "<p>not the snapshot</p>"},
    {"html": "bad"},
    {"name": "Clinic Layout - Visit"},
    {"name": "Clinic MC Layout - Visit "},
    {"name": "Clinic MC Layout - "},
    {"name": "Clinic MC Layout - <Visit>"},
    {"modified": ""},
    {"modified": " 2026-12-27 "},
])
def test_publication_item_rejects_drift_or_noncanonical_rows(changes):
    assert publications.publication_item(publication_row(**changes)) is None


def test_publication_item_rejects_missing_field_and_bad_snapshot():
    row = publication_row()
    row.pop("css")
    assert publications.publication_item(row) is None
    row = publication_row()
    row["html"] = row["html"].replace(core.INERT_HTML, "<p>changed</p>")
    assert publications.publication_item(row) is None


def test_publication_item_rejects_disabled_but_state_recognizes_disabled_publication():
    row = publication_row(disabled=1)
    assert publications.publication_item(row) is None
    state = publications.publication_state(row, disabled=1)
    assert state["name"] == "Clinic MC Layout - Visit"
    assert state["layout"] == json.loads(layout(certificate=True))
    assert state["disabled"] == 1


class NativeDocument:
    """Model native Document.get(key, filters=None, limit=None, default=None)."""

    def __init__(self, values):
        self.values = values
        self.modified = values.get("modified")

    def get(self, key, filters=None, limit=None, default=None):
        return self.values.get(key, default)

    def as_dict(self):
        return {
            **self.values,
            "custom_format": int(bool(self.values["custom_format"])),
            "disabled": int(bool(self.values["disabled"])),
        }


def test_publication_item_normalizes_native_datetime_and_rejects_missing_document_field():
    native_modified = datetime(2026, 12, 27, 10, 0, 0, 1)
    row = publication_row(modified=native_modified)
    assert publications.publication_item(row) == {
        "name": "Clinic MC Layout - Visit", "kind": "layout",
        "modified": "2026-12-27 10:00:00.000001",
    }
    document = NativeDocument({**row, "modified": datetime(2026, 12, 27, 10, 0, 0, 1)})
    assert publications.publication_item(document) == {
        "name": "Clinic MC Layout - Visit", "kind": "layout",
        "modified": "2026-12-27 10:00:00.000001",
    }
    state = publications.publication_state(document, disabled=0)
    assert state["modified"] == "2026-12-27 10:00:00.000001"
    missing = NativeDocument({key: value for key, value in row.items() if key != "css"})
    assert publications.publication_item(missing) is None
    wrong = NativeDocument({
        **row, "modified": datetime(2026, 12, 27, 10, 0, 0, 1), "disabled": 1,
    })
    assert publications.publication_item(wrong) is None
    assert publications.publication_state(wrong, disabled=1)["modified"] == "2026-12-27 10:00:00.000001"


def test_publication_checks_do_not_accept_coerced_check_fields():
    modified = datetime(2026, 12, 27, 10, 0, 0, 1)
    enabled = NativeDocument(publication_row(custom_format=2, modified=modified))
    assert publications.publication_item(enabled.as_dict())["modified"] == str(modified)
    assert publications.publication_item(enabled) is None
    disabled = NativeDocument(publication_row(disabled=2, modified=modified))
    assert disabled.get("disabled", default=None) == 2
    assert publications.publication_state(disabled.as_dict(), disabled=1) is not None
    assert publications.publication_state(disabled, disabled=1) is None


def test_publication_item_rejects_missing_revision():
    row = publication_row()
    del row["modified"]
    assert publications.publication_item(row) is None
    assert publications.publication_item(NativeDocument(row)) is None


@pytest.mark.parametrize("modified", [
    123, 1.5, object(), date(2026, 12, 27), "x" * 81, "2026-12-27\t10:00:00", "revision\u200b",
])
def test_publication_rejects_non_wire_safe_revision(modified):
    row = publication_row(modified=modified)
    assert publications.publication_item(row) is None
    assert publications.publication_item(NativeDocument(row)) is None
