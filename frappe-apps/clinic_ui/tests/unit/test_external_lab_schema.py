"""Check packaged metadata, not installed Frappe permissions."""

import ast
import json
from pathlib import Path

DOCTYPE = (
    Path(__file__).resolve().parents[2]
    / "clinic_ui/clinic_ui/doctype/clinic_external_lab_request"
)
METADATA = DOCTYPE / "clinic_external_lab_request.json"
RIGHTS = {
    "Clinic External Lab Doctor": {"read", "write", "create"},
    "Clinic External Lab Reception": {"read", "write"},
}
# Installed DocPerm checkboxes from Task 1.
CHECKBOXES = {
    "amend", "cancel", "create", "delete", "email", "export", "if_owner",
    "impersonate", "import", "mask", "print", "read", "report", "select",
    "share", "submit", "write",
}


def _load_meta():
    assert METADATA.is_file(), f"packaged metadata missing: {METADATA}"
    return json.loads(METADATA.read_text(encoding="utf-8"))


def test_external_lab_identity():
    meta = _load_meta()
    # Allow only qualified metadata; no uncontrolled flags or dispatch actions.
    assert set(meta) == {
        "autoname", "doctype", "field_order", "fields", "module", "name",
        "naming_rule", "permissions", "track_changes",
    }
    assert meta["doctype"] == "DocType"
    assert meta["module"] == "Clinic UI"
    assert meta["name"] == "Clinic External Lab Request"
    assert type(meta["track_changes"]) is int and meta["track_changes"] == 1
    assert (meta["autoname"], meta["naming_rule"]) == ("hash", "Random")

    expected_fields = {
        "service_request": {
            "fieldtype": "Link", "options": "Service Request", "reqd": 1,
        },
        "practitioner": {
            "fieldtype": "Link", "options": "Healthcare Practitioner",
            "fetch_from": "service_request.practitioner", "fetch_if_empty": 0,
            "read_only": 1, "reqd": 1,
        },
        "provider": {"fieldtype": "Select", "options": ""},
        "workflow_state": {
            "fieldtype": "Link", "options": "Workflow State", "read_only": 1,
        },
    }
    names = [field["fieldname"] for field in meta["fields"]]
    assert names == meta["field_order"] == list(expected_fields)
    for field in meta["fields"]:
        expected = expected_fields[field["fieldname"]]
        assert set(field) == {"fieldname", "label"} | expected.keys()
        for key, value in expected.items():
            assert type(field[key]) is type(value) and field[key] == value


def test_external_lab_permissions():
    rows = _load_meta()["permissions"]
    assert len(rows) == len(RIGHTS)
    assert {row["role"] for row in rows} == RIGHTS.keys()
    for row in rows:
        assert set(row) == CHECKBOXES | {"role", "permlevel"}
        assert type(row["permlevel"]) is int and row["permlevel"] == 0
        assert row["submit"] == row["cancel"] == row["amend"] == 0
        for flag in CHECKBOXES:
            assert type(row[flag]) is int and row[flag] == int(flag in RIGHTS[row["role"]])


def test_external_lab_no_automatic_dispatch_or_controller_logic():
    assert {entry.name for entry in DOCTYPE.iterdir() if entry.name != "__pycache__"} == {
        "__init__.py", "clinic_external_lab_request.json", "clinic_external_lab_request.py",
    }
    assert not ast.parse((DOCTYPE / "__init__.py").read_text(encoding="utf-8")).body
    source = (DOCTYPE / "clinic_external_lab_request.py").read_text(encoding="utf-8")
    expected = """\
from frappe.model.document import Document


class ClinicExternalLabRequest(Document):
    pass
"""
    assert ast.dump(ast.parse(source)) == ast.dump(ast.parse(expected))
