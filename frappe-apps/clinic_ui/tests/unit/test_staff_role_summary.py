import sys
from types import SimpleNamespace

import pytest

from clinic_ui.endpoints import owner_staff
from clinic_ui.runtime.frappe_gateway import Gateway


REPORT_MODULE = "frappe.core.page.permission_manager.permission_manager"
ACTOR = "staff@example.test"
ROLE = "Clinic Reception"
ALTERNATE = "Front Desk Alternate"


def native_row(parent="Patient", **fields):
    return {
        "role": ROLE, "parent": parent, "permlevel": 0, "if_owner": 0,
        "read": 0, "create": 0, "write": 0, "submit": 0,
        "linked_doctypes": [parent, "Other Linked Doctype"],
        "is_submittable": 0, "in_create": 0,
        "owner": "internal@example.test", "delete": 1,
        **fields,
    }


@pytest.fixture
def options(monkeypatch):
    native_roles = ["Clinic Staff", "System Manager", "All", "Guest", "Desk User"]
    stored_roles = ["Clinic Staff", "System Manager"]
    reports = {}
    calls = []
    view = SimpleNamespace(user=ACTOR, sid="staff-session")
    f = SimpleNamespace(
        session=SimpleNamespace(user=view.user, sid=view.sid),
        local=SimpleNamespace(message_log=["previous"], response={}),
        get_roles=lambda user=None: native_roles,
        db=SimpleNamespace(
            get_value=lambda *args, **kwargs: {"name": ACTOR, "enabled": 1, "user_type": "System User"},
            get_all=lambda *args, **kwargs: stored_roles,
        ),
    )
    gateway = Gateway(f)

    def get_permissions(*, role):
        assert (f.session.user, f.session.sid) == (ACTOR, "staff-session")
        calls.append(role)
        if "System Manager" not in native_roles:
            f.local.message_log.append("internal denial")
            f.local.response["_server_messages"] = "internal denial"
            raise PermissionError
        return reports[role]

    monkeypatch.setitem(sys.modules, REPORT_MODULE, SimpleNamespace(get_permissions=get_permissions))
    role_map = {"REC": [ROLE, ALTERNATE]}
    monkeypatch.setattr(owner_staff, "_create_gate", lambda gateway: (view, role_map, "REC"))
    monkeypatch.setattr(owner_staff, "_generic_create_choices", lambda gateway, role_map: (ROLE,))
    monkeypatch.setattr(owner_staff, "_role_gate", lambda gateway: (
        SimpleNamespace(as_role_map=lambda: role_map), view, "REC", (ROLE, ALTERNATE),
    ))
    monkeypatch.setattr(gateway, "staff_role_edit_target", lambda *args: (
        SimpleNamespace(name="target@example.test", modified="target-v1"), (ROLE,),
    ))
    monkeypatch.setattr(gateway, "staff_role_edit_choices_for_target", lambda *args: (ROLE,))
    return SimpleNamespace(
        gateway=gateway, reports=reports, calls=calls, native_roles=native_roles,
        stored_roles=stored_roles,
    )


def test_native_standard_and_custom_rows_keep_levels_and_only_explicit_grants(options):
    # Pinned report supplies effective source rows: custom replaces standard for
    # its parent; Clinic must not merge in standard rows or discard owner/level.
    options.reports[ROLE] = [
        native_row("Visit", read=1, create=1, write=1, submit=1, is_submittable=1),
        native_row(read=1, permlevel=2, if_owner=1, creation="internal"),
        native_row(read=1),
    ]

    assert owner_staff.create_options(options.gateway) == {"choices": [{
        "role": ROLE, "label": ROLE, "clinicRole": "REC",
        "permissionSummary": [
            {"doctype": "Patient", "level": 0, "ifOwner": False, "actions": ["read"]},
            {"doctype": "Patient", "level": 2, "ifOwner": True, "actions": ["read"]},
            {"doctype": "Visit", "level": 0, "ifOwner": False, "actions": [
                "read", "create", "write", "submit",
            ]},
        ],
    }]}
    assert options.calls == [ROLE]


def test_edit_only_inspects_choices_authorized_for_exact_target(options):
    options.reports.update({ROLE: [], ALTERNATE: [native_row(role=ALTERNATE, read=1)]})

    assert owner_staff.role_options(options.gateway, "target@example.test") == {
        "userId": "target@example.test", "version": "target-v1",
        "editContract": "checked-membership-v1", "roles": [ROLE],
        "choices": [{"role": ROLE, "label": ROLE, "clinicRole": "REC", "permissionSummary": []}],
    }
    assert options.calls == [ROLE]


def test_missing_native_visibility_preserves_authorized_choice_without_diagnostics(options):
    options.native_roles.remove("System Manager")
    options.stored_roles.remove("System Manager")

    restricted, = owner_staff.create_options(options.gateway)["choices"]

    assert restricted["permissionSummary"] is None
    assert restricted["role"] == ROLE
    assert options.gateway.frappe.local.message_log == ["previous"]
    assert options.gateway.frappe.local.response == {}


def test_revoked_cached_inspection_role_cannot_read_native_report(options):
    options.stored_roles.remove("System Manager")
    options.reports[ROLE] = [native_row(read=1)]

    restricted, = owner_staff.create_options(options.gateway)["choices"]

    assert restricted["permissionSummary"] is None
    assert restricted["role"] == ROLE
    assert options.calls == []


@pytest.mark.parametrize("bad_row", [
    native_row(role=ROLE.lower()),
    native_row(parent=""),
    native_row(linked_doctypes=["Wrong Parent"]),
    native_row(permlevel=-1),
    native_row(permlevel=True),
    native_row(if_owner=2),
    native_row(submit="0"),
    {key: value for key, value in native_row().items() if key != "read"},
    {key: value for key, value in native_row().items() if key != "is_submittable"},
    # Pinned native report can return an unannotated row for a deleted parent.
    {key: value for key, value in native_row("Deleted").items()
     if key not in {"linked_doctypes", "is_submittable", "in_create"}},
])
def test_partial_native_report_never_returns_visible_subset(options, bad_row):
    options.reports[ROLE] = [native_row(read=1), bad_row]

    restricted, = owner_staff.create_options(options.gateway)["choices"]

    assert restricted["permissionSummary"] is None
    assert restricted["role"] == ROLE
