import importlib
import sys
from types import SimpleNamespace

import pytest

from clinic_ui import hooks


HOOK = "clinic_ui.setup_external_lab_roles.ensure_external_lab_roles"
DOCTYPE = "Clinic External Lab Request"
NATIVE_DOCTYPE = dict(name=DOCTYPE, module="Clinic UI", custom=0)
DOCTOR = "Clinic External Lab Doctor"
RECEPTION = "Clinic External Lab Reception"
FOLDER_HOOK = "clinic_ui.setup_lab_report_folder.ensure_lab_report_folder"


def role(name, **overrides):
    return dict(name=name, role_name=name, disabled=0, is_custom=1, desk_access=0) | overrides


@pytest.fixture
def site(monkeypatch):
    state = SimpleNamespace(doctype=None, roles={}, assignments=[], inserts=[])

    def matching_doctype(name):
        row = state.doctype
        return row if row and row["name"].casefold() == name.casefold() else None

    def exists(doctype, key):
        assert doctype == "Has Role" and set(key) == {"role"}
        return next(
            (row["parent"] for row in state.assignments if row["role"] == key["role"]), None
        )

    def get_value(doctype, name, fields):
        if doctype == "DocType":
            row = matching_doctype(name)
            return tuple(row[field] for field in fields) if row else None
        assert doctype == "Role"
        for stored_name, row in state.roles.items():
            if name.casefold() == stored_name.casefold():
                return tuple(row[field] for field in fields)

    def new_doc(doctype):
        assert doctype == "Role"
        doc = SimpleNamespace(disabled=0, is_custom=0, desk_access=1)

        def insert():
            name = doc.role_name
            assert name not in state.roles
            row = role(name, disabled=doc.disabled, is_custom=doc.is_custom, desk_access=doc.desk_access)
            state.inserts.append(row)
            state.roles[name] = row
            return doc

        doc.insert = insert
        return doc

    state.frappe = SimpleNamespace(
        db=SimpleNamespace(exists=exists, get_value=get_value), new_doc=new_doc
    )
    monkeypatch.setitem(sys.modules, "frappe", state.frappe)
    return state


def run(path=HOOK):
    module, method = path.rsplit(".", 1)
    getattr(importlib.import_module(module), method)()


def test_install_and_migrate_share_idempotent_setup(site):
    assert hooks.before_install == hooks.before_migrate == HOOK
    assert hooks.after_install == hooks.after_migrate == FOLDER_HOOK
    for path in (hooks.before_install, hooks.before_migrate, hooks.before_migrate):
        run(path)
    assert site.roles == {DOCTOR: role(DOCTOR), RECEPTION: role(RECEPTION)}
    assert site.inserts == [role(DOCTOR), role(RECEPTION)]
    assert not site.assignments


def test_first_adoption_keeps_compatible_role_and_creates_only_missing_one(site):
    original = site.roles[RECEPTION] = role(RECEPTION)
    run()
    assert site.roles[RECEPTION] is original
    assert site.inserts == [role(DOCTOR)]


@pytest.mark.parametrize("conflict", [
    role(RECEPTION, disabled=1),
    role(RECEPTION, is_custom=0),
    role(RECEPTION, desk_access=1),
    role(RECEPTION, role_name="Different Role"),
    role(RECEPTION.lower()),
])
@pytest.mark.parametrize("installed", [False, True])
def test_second_role_conflict_stops_before_first_insert(site, installed, conflict):
    site.doctype = NATIVE_DOCTYPE.copy() if installed else None
    site.roles[conflict["name"]] = conflict.copy()
    with pytest.raises(RuntimeError, match=f"{RECEPTION}.*conflict"):
        run()
    assert site.roles == {conflict["name"]: conflict}
    assert not site.inserts


@pytest.mark.parametrize("parenttype", ["User", "Role Profile"])
@pytest.mark.parametrize("existing_role", [False, True])
def test_first_adoption_rejects_all_prior_assignments(site, parenttype, existing_role):
    if existing_role:
        site.roles[RECEPTION] = role(RECEPTION)
    assignment = dict(role=RECEPTION, parenttype=parenttype, parent="existing")
    site.assignments.append(assignment)
    with pytest.raises(RuntimeError, match=f"{RECEPTION}.*assignment"):
        run()
    assert site.roles == ({RECEPTION: role(RECEPTION)} if existing_role else {})
    assert site.assignments == [assignment]
    assert not site.inserts


def test_upgrade_keeps_existing_assignments(site):
    site.doctype = NATIVE_DOCTYPE.copy()
    site.roles[DOCTOR] = role(DOCTOR)
    site.roles[RECEPTION] = role(RECEPTION)
    assignments = [
        dict(role=DOCTOR, parenttype="User", parent="staff"),
        dict(role=RECEPTION, parenttype="Role Profile", parent="front desk"),
    ]
    site.assignments.extend(assignments)
    run()
    assert site.roles == {DOCTOR: role(DOCTOR), RECEPTION: role(RECEPTION)}
    assert site.assignments == assignments
    assert not site.inserts


@pytest.mark.parametrize("collision", [
    {**NATIVE_DOCTYPE, "module": "Foreign Module"},
    {**NATIVE_DOCTYPE, "custom": 1},
    {**NATIVE_DOCTYPE, "name": DOCTYPE.lower()},
], ids=["foreign-module", "custom-doctype", "case-variant"])
def test_same_name_doctype_collision_blocks_setup_without_writes(site, collision):
    site.doctype = collision.copy()
    site.roles[DOCTOR] = role(DOCTOR)
    assignment = dict(role=DOCTOR, parenttype="User", parent="existing")
    site.assignments.append(assignment)
    with pytest.raises(RuntimeError, match=f"{DOCTYPE}.*conflict"):
        run()
    assert site.doctype == collision
    assert site.roles == {DOCTOR: role(DOCTOR)}
    assert site.assignments == [assignment]
    assert not site.inserts


def test_upgrade_rejects_missing_role_with_dangling_assignments(site):
    site.doctype = NATIVE_DOCTYPE.copy()
    assignment = dict(role=RECEPTION, parenttype="Role Profile", parent="front desk")
    site.assignments.append(assignment)
    with pytest.raises(RuntimeError, match=f"{RECEPTION}.*assignment"):
        run()
    assert site.assignments == [assignment]
    assert not site.roles
    assert not site.inserts


def test_upgrade_can_create_an_unassigned_missing_role(site):
    site.doctype = NATIVE_DOCTYPE.copy()
    site.roles[DOCTOR] = role(DOCTOR)
    run()
    assert site.roles == {DOCTOR: role(DOCTOR), RECEPTION: role(RECEPTION)}
    assert site.inserts == [role(RECEPTION)]


def test_failed_preflight_read_propagates_before_insert(site, monkeypatch):
    get_value = site.frappe.db.get_value

    def fail_on_second_role(doctype, name, fields):
        if name == RECEPTION:
            raise OSError("native Role read failed")
        return get_value(doctype, name, fields)

    monkeypatch.setattr(site.frappe.db, "get_value", fail_on_second_role)
    with pytest.raises(OSError, match="native Role read failed"):
        run()
    assert not site.inserts


def test_insert_denial_propagates_without_retry_or_bypass(site, monkeypatch):
    site.roles[DOCTOR] = role(DOCTOR)
    calls = []

    def deny():
        calls.append("insert")
        raise PermissionError("native Role create denied")

    monkeypatch.setattr(site.frappe, "new_doc", lambda doctype: SimpleNamespace(insert=deny))
    with pytest.raises(PermissionError, match="native Role create denied"):
        run()
    assert calls == ["insert"]
    assert site.roles == {DOCTOR: role(DOCTOR)}
