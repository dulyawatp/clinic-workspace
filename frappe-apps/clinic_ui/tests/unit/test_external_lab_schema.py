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
    "Clinic External Lab Doctor": {"read", "write", "create", "submit"},
    "Clinic External Lab Reception": {"read", "write", "submit"},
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
        "autoname", "doctype", "field_order", "fields", "is_submittable",
        "module", "name", "naming_rule", "permissions", "protect_attached_files",
        "track_changes",
    }
    assert meta["doctype"] == "DocType"
    assert meta["module"] == "Clinic UI"
    assert meta["name"] == "Clinic External Lab Request"
    assert type(meta["track_changes"]) is int and meta["track_changes"] == 1
    assert (meta["autoname"], meta["naming_rule"]) == ("hash", "Random")
    assert meta["is_submittable"] == meta["protect_attached_files"] == 1
    assert not meta.get("queue_in_background")
    assert {f["fieldname"] for f in meta["fields"] if f.get("allow_on_submit")} == {
        "interpretation", "workflow_state", "reviewed_by", "reviewed_at",
    }

    expected_fields = {
        "service_request": {
            "fieldtype": "Link", "options": "Service Request", "reqd": 1,
            "set_only_once": 1,
        },
        "practitioner": {
            "fieldtype": "Link", "options": "Healthcare Practitioner",
            "fetch_from": "service_request.practitioner", "fetch_if_empty": 0,
            "read_only": 1, "reqd": 1,
        },
        "provider": {"fieldtype": "Select", "options": ""},
        "provider_reference": {"fieldtype": "Data"},
        "sent_at": {"fieldtype": "Datetime"},
        "sent_by": {"fieldtype": "Link", "options": "User", "read_only": 1},
        "report_category": {"fieldtype": "Select", "options": ""},
        "report_file": {"fieldtype": "Link", "options": "File"},
        "received_at": {"fieldtype": "Datetime", "read_only": 1},
        "received_by": {"fieldtype": "Link", "options": "User", "read_only": 1},
        "interpretation": {"fieldtype": "Small Text", "allow_on_submit": 1},
        "reviewed_at": {"fieldtype": "Datetime", "read_only": 1, "allow_on_submit": 1},
        "reviewed_by": {
            "fieldtype": "Link", "options": "User", "read_only": 1, "allow_on_submit": 1,
        },
        "workflow_state": {
            "fieldtype": "Link", "options": "Workflow State", "read_only": 1,
            "allow_on_submit": 1,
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
    assert all(r["submit"] == 1 and not r["cancel"] and not r["amend"] for r in rows)
    for row in rows:
        assert set(row) == CHECKBOXES | {"role", "permlevel"}
        assert type(row["permlevel"]) is int and row["permlevel"] == 0
        for flag in CHECKBOXES:
            assert type(row[flag]) is int and row[flag] == int(flag in RIGHTS[row["role"]])


def test_external_lab_controller_save_scope():
    assert {entry.name for entry in DOCTYPE.iterdir() if entry.name != "__pycache__"} == {
        "__init__.py", "clinic_external_lab_request.json", "clinic_external_lab_request.py",
    }
    assert not ast.parse((DOCTYPE / "__init__.py").read_text(encoding="utf-8")).body
    source = (DOCTYPE / "clinic_external_lab_request.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    controller, = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    assert controller.name == "ClinicExternalLabRequest"
    assert [ast.unparse(base) for base in controller.bases] == ["Document"]
    assert not controller.decorator_list
    assert all(isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.FunctionDef, ast.Assign))
               for node in tree.body)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            assert isinstance(ast.literal_eval(node.value), (str, tuple))
    public_methods = [
        node for node in controller.body
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_")
    ]
    assert [node.name for node in public_methods] == ["validate", "before_update_after_submit"]
    for hook in public_methods:
        assert [ast.unparse(statement) for statement in hook.body] == ["self._validate_request()"]
    assert all(not node.decorator_list for node in ast.walk(tree)
               if isinstance(node, ast.FunctionDef))

    # No persistence, dispatch or permission overrides from this controller.
    calls = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    assert calls <= {
        "self._validate_request", "self.get_doc_before_save", "_read_exact", "frappe.get_doc",
        "doc.check_permission", "frappe.get_roles", "frappe.throw", "len",
        "get_workflow_name", "frappe.get_cached_doc", "frappe.get_meta",
        "get_datetime", "now_datetime", "getattr", "any", "isinstance",
        "self._verify_prescriber", "self._verify_encounter", "self._validate_evidence",
        "self._verify_report", "_require_role", "_evidence_value", "_select_option",
        "fields.splitlines", "value.strip", "previous.interpretation.strip",
        "file.file_url.startswith", "(file.file_type or '').upper", "_changed",
        "frappe.get_meta(doctype).get_field",
    }
    assert not any(
        isinstance(node, ast.keyword)
        and node.arg in {"ignore_permissions", "ignore_links", "for_update"}
        for node in ast.walk(tree)
    )
