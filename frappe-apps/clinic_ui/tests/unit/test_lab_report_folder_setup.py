import importlib
import sys
from types import SimpleNamespace

import pytest

from clinic_ui import hooks
from clinic_ui.endpoints.lab_reports import FOLDER


HOME = dict(name="Home", file_name="Home", folder=None, is_folder=1, is_home_folder=1)
REPORTS = dict(name=FOLDER, file_name="Lab Reports", folder="Home", is_folder=1)
HOOK = "clinic_ui.setup_lab_report_folder.ensure_lab_report_folder"


@pytest.fixture
def site(monkeypatch):
    rows = {"Home": HOME.copy()}
    calls = []

    def get_list(doctype, *, filters, fields, limit_page_length):
        assert doctype == "File"
        result = [
            SimpleNamespace(**{field: row.get(field) for field in fields})
            for row in rows.values()
            if all(
                row[key] != value[1] if isinstance(value, list) else row[key] == value
                for key, value in filters.items()
            )
        ]
        return result[:limit_page_length]

    def create(file_name, folder):
        rows.setdefault(FOLDER, REPORTS.copy())

    api = SimpleNamespace(create=create)

    def create_new_folder(file_name, folder):
        calls.append((file_name, folder))
        return api.create(file_name, folder)

    monkeypatch.setitem(sys.modules, "frappe", SimpleNamespace(get_list=get_list))
    monkeypatch.setitem(
        sys.modules, "frappe.core.api.file", SimpleNamespace(create_new_folder=create_new_folder)
    )
    return rows, calls, api


def run(path=HOOK):
    module, method = path.rsplit(".", 1)
    getattr(importlib.import_module(module), method)()


def test_install_and_migrate_share_idempotent_setup(site):
    rows, calls, _ = site
    assert hooks.after_install == hooks.after_migrate == HOOK
    for path in (hooks.after_install, hooks.after_install, hooks.after_migrate, hooks.after_migrate):
        run(path)
    assert rows == {"Home": HOME, FOLDER: REPORTS}
    assert calls == [("Lab Reports", "Home")]


@pytest.mark.parametrize("parent", [
    None,
    {**HOME, "is_folder": 0},
    {**HOME, "file_name": "Other"},
    {**HOME, "folder": "Other"},
    {**HOME, "is_home_folder": 0},
])
def test_invalid_home_stops_before_creation(site, parent):
    rows, calls, _ = site
    if parent is None:
        del rows["Home"]
    else:
        rows["Home"] = parent
    with pytest.raises(RuntimeError, match="Home"):
        run()
    assert not calls
    assert rows == ({"Home": parent} if parent is not None else {})


@pytest.mark.parametrize("conflict", [
    {**REPORTS, "is_folder": 0},
    {**REPORTS, "folder": "Other"},
    {**REPORTS, "file_name": "Other"},
    {**REPORTS, "name": "noncanonical-folder"},
    {**REPORTS, "name": "f82ab591cc", "is_folder": 0},
])
def test_conflicting_rows_are_untouched(site, conflict):
    rows, calls, _ = site
    rows[conflict["name"]] = conflict.copy()
    with pytest.raises(RuntimeError, match="conflict"):
        run()
    assert rows == {"Home": HOME, conflict["name"]: conflict}
    assert not calls


def test_sibling_conflict_stops_even_when_canonical_folder_exists(site):
    rows, calls, _ = site
    sibling = {**REPORTS, "name": "f82ab591cc", "is_folder": 0}
    rows.update({FOLDER: REPORTS.copy(), sibling["name"]: sibling.copy()})
    with pytest.raises(RuntimeError, match="conflict"):
        run()
    assert rows == {"Home": HOME, FOLDER: REPORTS, sibling["name"]: sibling}
    assert not calls


def test_creation_denial_propagates(site):
    rows, calls, api = site

    def deny(*args):
        raise PermissionError("native File create denied")

    api.create = deny
    with pytest.raises(PermissionError, match="native File create denied"):
        run()
    assert rows == {"Home": HOME}
    assert calls == [("Lab Reports", "Home")]


@pytest.mark.parametrize("stored", [None, {**REPORTS, "is_folder": 0}])
def test_creation_requires_valid_persisted_folder(site, stored):
    rows, calls, api = site

    def create(*args):
        if stored is not None:
            rows[FOLDER] = stored.copy()
        return REPORTS.copy()

    api.create = create
    with pytest.raises(RuntimeError, match=FOLDER):
        run()
    assert calls == [("Lab Reports", "Home")]
    assert rows == ({"Home": HOME, FOLDER: stored} if stored is not None else {"Home": HOME})
