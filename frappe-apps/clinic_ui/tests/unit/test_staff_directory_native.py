"""Independent directory read: native authority, scope and safe projection."""

from types import SimpleNamespace as NS
from unittest.mock import Mock, call, patch

import pytest

from clinic_ui.endpoints import owner_staff, session
from clinic_ui.runtime import staff_access
from clinic_ui.runtime.frappe_gateway import Gateway
from .fake_gateway import SECRET
from .test_endpoints_session import gateway as session_gateway
from clinic_ui.core.config import Settings
from clinic_ui.core.epoch import session_epoch
from clinic_ui.core import production_enrollment
from .fake_gateway import Denied, session_view
from .test_production_read_adapter import gateway as production_gateway
from .test_staff_access import gateway as native_gateway, grant


FIELDS = ("full_name", "enabled", "user_type", "role_profile_name", "roles")


def scope_gateway(count=1, visible=("Clinic",)):
    docs = {name: NS(name=name, is_group=0, check_permission=Mock()) for name in visible}
    f = NS(
        db=NS(count=Mock(return_value=count)),
        get_meta=Mock(return_value=object()),
        get_list=Mock(return_value=[NS(name=name) for name in visible]),
        get_doc=Mock(side_effect=lambda _doctype, name: docs[name]),
        session=NS(user="reader"),
        permissions=NS(has_permission=Mock(return_value=True)),
    )
    return NS(frappe=f, _fields_readable=Mock(return_value=True))


def ordinary_role_evidence(f):
    f.db = NS(count=Mock(return_value=0),
              get_value=Mock(side_effect=lambda _doctype, name, *_args, **_kwargs:
                             {"name": name, "disabled": 0}))
    f.permissions = NS(
        get_all_perms=Mock(side_effect=lambda role: [
            {"role": role, "parent": "Patient", "read": 1},
        ]),
        get_rights=Mock(return_value=["read"]),
    )


@pytest.mark.parametrize("count,visible,expected", [
    (1, ("Clinic",), True), (2, ("Clinic",), False),
    (None, ("Clinic",), False), (True, ("Clinic",), False),
    (1, (), False), (1, ("A", "B"), False),
])
def test_new_reader_requires_one_sitewide_and_visible_company(count, visible, expected):
    g = scope_gateway(count, visible)
    assert staff_access.directory_company_scoped(g) is expected


def test_new_reader_denied_when_company_document_read_fails():
    g = scope_gateway()
    g.frappe.permissions.has_permission.side_effect = PermissionError()
    assert staff_access.directory_company_scoped(g) is False


def test_bootstrap_only_advertises_implemented_list_action():
    g = session_gateway()
    g.frappe = NS(local=NS())
    g.staff_directory_preflight = Mock(return_value=object())
    enrolled = Settings(role_map=(), allowlist=(), epoch_secret=SECRET.encode())
    with patch("clinic_ui.endpoints.production_read.authorize_if_selected",
               return_value=(enrolled, g.current_session, "REC", ["REC"])), \
         patch.object(staff_access, "directory_read_allowed", return_value=True):
        payload = session.bootstrap(g, workspace="REC")
    assert payload["staffActions"] == ["list"]
    assert payload["capabilities"]["write.owner.staff"] == "read_only"


def test_rec_list_requires_native_authority_and_uses_read_only_projection():
    settings = NS(as_role_map=lambda: {"REC": ("Clinic Reception",)})
    g = NS(
        frappe=NS(local=NS(request=NS(headers={
            "X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": "epoch",
        }))),
        fresh_user_roles=Mock(return_value=("Clinic Reception",)),
        staff_directory_preflight=Mock(return_value="prepared"),
        owner_staff_list=Mock(return_value={"staff": []}),
        deny=Mock(side_effect=PermissionError),
    )
    view = NS(user="reader@example.test")
    with patch.object(owner_staff.production_read, "authorize_if_selected",
                      return_value=(settings, view, "REC")) as authorize, \
         patch.object(staff_access, "directory_read_allowed", return_value=True):
        result = owner_staff.list_staff(g)
    assert result == {"staff": []}
    assert authorize.call_args.kwargs["strict_selection"] is True
    g.owner_staff_list.assert_called_once_with(
        0, 25, settings.as_role_map(), view.user, read_only=True, preflight="prepared",
    )


def test_new_reader_without_native_authority_cannot_query():
    settings = NS(as_role_map=lambda: {})
    g = NS(frappe=NS(local=NS()), deny=Mock(side_effect=PermissionError),
           staff_directory_preflight=Mock(return_value=object()),
           owner_staff_list=Mock())
    with patch.object(owner_staff.production_read, "authorize_if_selected",
                      return_value=(settings, NS(user="reader"), "REC")), \
         patch.object(staff_access, "directory_read_allowed", return_value=False):
        with pytest.raises(PermissionError):
            owner_staff.list_staff(g)
    g.owner_staff_list.assert_not_called()


def test_read_only_projection_includes_safe_profiles_without_exposing_names_or_resolving_writes():
    def doc(name, roles, **extra):
        return NS(name=name, roles=[NS(role=r) for r in roles], enabled=1,
                  user_type=extra.get("user_type", "System User"),
                  role_profile_name=extra.get("profile"),
                  role_profiles=extra.get("profiles", []), full_name=name,
                  modified="version", check_permission=Mock())

    docs = {
        "reader": doc("reader", ["Clinic Reception"]),
        "ordinary": doc("ordinary", ["Clinic Reception"]),
        "admin": doc("admin", ["System Manager", "Clinic Reception"]),
        "profile": doc("profile", ["Clinic Reception"], profile="Private Profile"),
        "profiles": doc("profiles", ["Clinic Reception"], profiles=[NS(role_profile="Private Profile Row")]),
        "unmapped": doc("unmapped", ["Other"]),
        "web": doc("web", ["Clinic Reception"], user_type="Website User"),
    }
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(return_value=[{"name": n} for n in docs]),
           get_doc=Mock(side_effect=lambda _type, name: docs[name]))
    ordinary_role_evidence(f)
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    g.owner_role_choices = Mock(side_effect=AssertionError("write path"))
    g.owner_role_target = Mock(side_effect=AssertionError("write path"))
    result = g.owner_staff_list(0, 25, {"REC": ("Clinic Reception",)}, "reader",
                                read_only=True)
    assert [r["userId"] for r in result["staff"]] == ["ordinary", "profile", "profiles"]
    assert result["staff"][0]["editable"] is False
    assert result["staff"][1:] == [
        {"userId": name, "displayName": name, "enabled": True, "roles": ["REC"],
         "editable": False, "protectedReason": "role_profile",
         "onboardingStatus": None, "version": "version"}
        for name in ("profile", "profiles")
    ]
    assert "capabilities" not in result
    g.owner_role_choices.assert_not_called()
    g.owner_role_target.assert_not_called()
    assert all(d.check_permission.call_args.args == ("read",) for d in docs.values())


def test_directory_read_requires_actor_session_and_profile_field_authority():
    g = NS(frappe=NS(session=NS(user="reader", sid="sid")),
           _staff_fields_authorized=Mock(return_value=True))
    view = NS(user="reader", sid="sid")
    with patch.object(staff_access, "staff_allowed", return_value=True), \
         patch.object(staff_access, "directory_company_scoped", return_value=True):
        assert staff_access.directory_read_allowed(g, view) is True
        g._staff_fields_authorized.return_value = False
        assert staff_access.directory_read_allowed(g, view) is False
        g._staff_fields_authorized.return_value = True
        view.user = "other"
        assert staff_access.directory_read_allowed(g, view) is False
        view.user = "reader"
        view.sid = "stale"
        assert staff_access.directory_read_allowed(g, view) is False


def test_new_reader_never_receives_forged_write_capabilities():
    settings = NS(as_role_map=lambda: {})
    g = NS(frappe=NS(local=NS()), deny=Mock(side_effect=PermissionError),
           staff_directory_preflight=Mock(return_value=object()),
           owner_staff_list=Mock(return_value={
               "staff": [], "capabilities": {"write.owner.staff.role_assignment": "enabled"},
           }))
    with patch.object(owner_staff.production_read, "authorize_if_selected",
                      return_value=(settings, NS(user="reader"), "REC")), \
         patch.object(staff_access, "directory_read_allowed", return_value=True):
        result = owner_staff.list_staff(g)
    assert "capabilities" not in result


def test_real_production_gate_rejects_missing_stale_and_other_workspace_headers():
    g = production_gateway(clinic_ui_production_role_map={
        "REC": ["Reception"], "DOC": ["Doctor"],
    })
    g.current_session = session_view(roles=("Reception",))
    g.frappe.session = NS(user=g.current_session.user, sid=g.current_session.sid)
    g._staff_active_actor = Mock(return_value=True)
    g.frappe.has_permission = Mock(return_value=False)
    g.fresh_user_roles = Mock(return_value=("Reception",))
    g.staff_directory_preflight = Mock(return_value=object())
    g.owner_staff_list = Mock(return_value={"staff": []})
    request = g.frappe.local.request
    request.cookies = {"sid": g.current_session.sid}
    epoch = session_epoch(SECRET.encode(), g.site, g.current_session.sid)
    with patch.object(production_enrollment, "verify_production_enrollment", return_value=True), \
         patch.object(staff_access, "directory_read_allowed", return_value=True):
        for headers in ({}, {"X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": "stale"},
                        {"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": epoch}):
            request.headers = headers
            with pytest.raises(Denied):
                owner_staff.list_staff(g)
        assert not g.owner_staff_list.called
        request.headers = {"X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": epoch}
        assert owner_staff.list_staff(g) == {"staff": []}
        with pytest.raises(Denied):
            owner_staff.create_options(g)
    g.frappe.has_permission.assert_called_once_with(
        "User", ptype="create", user=g.current_session.user,
    )


@pytest.mark.parametrize("session_state", ["missing", "no user", "no sid", "wrong user", "wrong sid"])
@pytest.mark.parametrize("create", [owner_staff.create_staff, owner_staff.create_cashier])
def test_create_denies_unbound_native_session_before_write(session_state, create):
    g = production_gateway(clinic_ui_production_role_map={"REC": ["Reception"]})
    view = session_view(roles=("Reception",))
    g.current_session = view
    g.fresh_user_roles = Mock(return_value=("Reception",))
    g.csrf_token_valid = Mock(return_value=True)
    g.owner_staff_create = Mock()
    request = g.frappe.local.request
    request.cookies = {"sid": view.sid}
    request.headers = {
        "X-Clinic-Workspace": "REC",
        "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), g.site, view.sid),
    }
    if session_state != "missing":
        g.frappe.session = NS()
        if session_state != "no user":
            g.frappe.session.user = "other@example.test" if session_state == "wrong user" else view.user
        if session_state != "no sid":
            g.frappe.session.sid = "other-sid" if session_state == "wrong sid" else view.sid
    body = {"email": "staff@example.test", "firstName": "New", "lastName": "Staff"}
    if create is owner_staff.create_staff:
        body["roles"] = ["Reception"]
    with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
        with pytest.raises(Denied):
            create(g, body, "csrf")
    g.csrf_token_valid.assert_not_called()
    g.owner_staff_create.assert_not_called()


def test_read_only_projection_fails_closed_on_document_permission_error():
    doc = NS(name="ordinary", check_permission=Mock(side_effect=PermissionError))
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(return_value=[{"name": "ordinary"}]),
           get_doc=Mock(return_value=doc))
    ordinary_role_evidence(f)
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader",
                              read_only=True) is None
    doc.check_permission.assert_called_once_with("read")


def test_hidden_accounts_do_not_affect_pagination_or_counts():
    docs = {
        "person": NS(name="person", roles=[NS(role="Reception")], enabled=1,
                     user_type="System User", role_profile_name=None, role_profiles=[],
                     full_name="Person", modified="v", check_permission=Mock()),
        "hidden": NS(name="hidden", roles=[NS(role="System Manager")], enabled=1,
                     user_type="System User", role_profile_name=None, role_profiles=[],
                     full_name="Hidden", modified="v", check_permission=Mock()),
    }
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(return_value=[{"name": n} for n in docs]),
           get_doc=Mock(side_effect=lambda _type, name: docs[name]))
    ordinary_role_evidence(f)
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    result = g.owner_staff_list(0, 1, {"REC": ("Reception",)}, "reader", read_only=True)
    assert len(result["staff"]) == 1
    assert result["hasMore"] is False


def test_bootstrap_denied_authority_advertises_no_staff_actions():
    g = session_gateway()
    g.frappe = NS(local=NS())
    enrolled = Settings(role_map=(), allowlist=(), epoch_secret=SECRET.encode())
    with patch("clinic_ui.endpoints.production_read.authorize_if_selected",
               return_value=(enrolled, g.current_session, "REC", ["REC"])), \
         patch.object(staff_access, "directory_read_allowed", return_value=False):
        payload = session.bootstrap(g, workspace="REC")
    assert payload["staffActions"] == []
    assert payload["capabilities"]["write.owner.staff"] == "read_only"


def test_directory_gate_rechecks_real_native_permissions_and_actor():
    g = native_gateway(actor="reader@example.test", roles=("Clinic Reception",))
    f = g.frappe
    grant(f, "User", "read")
    grant(f, "Has Role", "read", parent_doctype="User")
    view = NS(user=f.session.user, sid=f.session.sid)
    with patch.object(staff_access, "directory_company_scoped", return_value=True):
        assert staff_access.directory_read_allowed(g, view)
        f.permission_rows.remove(("Has Role", "read", None, "User"))
        assert not staff_access.directory_read_allowed(g, view)
        grant(f, "Has Role", "read", parent_doctype="User")
        f.meta["User"].masked.add("full_name")
        assert not staff_access.directory_read_allowed(g, view)
        f.meta["User"].masked.clear()
        f.accounts[view.user]["enabled"] = 0
        assert not staff_access.directory_read_allowed(g, view)


def test_bootstrap_advertises_legacy_directory_when_original_checks_pass():
    g = session_gateway()
    g.frappe = NS(local=NS())
    g.fresh_user_roles = Mock(return_value=("System Manager",))
    g.native_doctype_can_read = Mock(return_value=True)
    enrolled = Settings(role_map=(), allowlist=(), epoch_secret=SECRET.encode())
    with patch("clinic_ui.endpoints.production_read.authorize_if_selected",
               return_value=(enrolled, g.current_session, "MGR", ["MGR"])), \
         patch.object(staff_access, "directory_read_allowed", return_value=False):
        assert session.bootstrap(g, workspace="MGR")["staffActions"] == ["list"]


def test_read_only_projection_uses_actual_role_effects_not_role_name():
    def doc(name, roles, profile=None):
        return NS(name=name, roles=[NS(role=r) for r in roles], enabled=1,
                  user_type="System User", role_profile_name=profile, role_profiles=[],
                  full_name=name, modified="v", check_permission=Mock())

    docs = {
        "health": doc("health", ["Healthcare Administrator"]),
        "stock": doc("stock", ["Stock Manager", "Purchase Master Manager"]),
        "hidden": doc("hidden", ["Stock Manager", "Unlabelled Role"]),
        "self": doc("self", ["Stock Manager"]),
        "profile": doc("profile", ["Stock Manager"], profile="Some Profile"),
        "profile-unsafe": doc("profile-unsafe", ["Stock Manager", "Unlabelled Role"], profile="Unsafe"),
        "profile-unmapped": doc("profile-unmapped", ["Purchase Master Manager"], profile="Unmapped"),
        "profile-missing-role": doc("profile-missing-role", ["Missing Role"], profile="Missing"),
        "system": doc("system", ["Stock Manager", "System Manager"]),
        "mgr": doc("mgr", ["Clinic Manager"]),
    }
    role_rows = {
        "Healthcare Administrator": [{"role": "Healthcare Administrator", "parent": "Patient", "read": 1}],
        "Stock Manager": [{"role": "Stock Manager", "parent": "Stock Entry", "write": 1}],
        "Purchase Master Manager": [{"role": "Purchase Master Manager", "parent": "Purchase Order", "write": 1}],
        "Unlabelled Role": [{"role": "Unlabelled Role", "parent": "User", "write": 1}],
        "System Manager": [], "Clinic Manager": [], "All": [], "Guest": [], "Desk User": [],
    }
    f = NS(
        get_meta=Mock(return_value=object()),
        get_list=Mock(return_value=[{"name": n} for n in docs]),
        get_doc=Mock(side_effect=lambda _type, name: docs[name]),
        db=NS(count=Mock(return_value=0), get_value=Mock(side_effect=lambda _type, name, *_args, **_kwargs:
                            {"name": name, "disabled": 0} if name in role_rows else None)),
        permissions=NS(get_all_perms=Mock(side_effect=lambda role: role_rows[role]),
                       get_rights=Mock(return_value=["read", "write"])),
    )
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    mapping = {"REC": ("Healthcare Administrator",), "PHA": ("Stock Manager", "Missing Role"),
               "MGR": ("Clinic Manager",)}
    first = g.owner_staff_list(0, 1, mapping, "self", read_only=True)
    assert [row["userId"] for row in first["staff"]] == ["health"]
    assert first["hasMore"] is True
    second = g.owner_staff_list(1, 1, mapping, "self", read_only=True)
    assert [row["userId"] for row in second["staff"]] == ["stock"]
    assert second["hasMore"] is True
    third = g.owner_staff_list(2, 1, mapping, "self", read_only=True)
    assert [row["userId"] for row in third["staff"]] == ["profile"]
    assert third["hasMore"] is False
    assert not first["staff"][0]["editable"] and not second["staff"][0]["editable"]


@pytest.mark.parametrize("metadata,rows", [
    (None, []),
    ({"name": "Other", "disabled": 0}, []),
    ({"name": "Clinic Worker", "disabled": 1}, []),
    ({"name": "Clinic Worker", "disabled": 0}, None),
    ({"name": "Clinic Worker", "disabled": 0},
     [{"role": "Clinic Worker", "parent": "Patient", "mystery": 1}]),
    ({"name": "Clinic Worker", "disabled": 0},
     [{"role": "Clinic Worker", "parent": "User", "write": 1}]),
    ({"name": "Clinic Worker", "disabled": 0},
     [{"role": "Clinic Worker", "parent": "Patient", "impersonate": 1}]),
])
def test_unverified_or_privileged_role_effects_fail_closed(metadata, rows):
    f = NS(db=NS(get_value=Mock(return_value=metadata)),
           permissions=NS(get_all_perms=Mock(return_value=rows),
                          get_rights=Mock(return_value=["read", "write", "impersonate"])))
    assert Gateway(f)._staff_directory_roles_safe(["Clinic Worker"]) is False


def test_unselected_bootstrap_contains_empty_staff_actions():
    g = session_gateway()
    enrolled = Settings(role_map=(), allowlist=(), epoch_secret=SECRET.encode())
    with patch("clinic_ui.endpoints.production_read.authorize_if_selected",
               return_value=(enrolled, g.current_session, None, ["REC", "PHA"])):
        assert session.bootstrap(g)["staffActions"] == []


def test_discovery_probe_restores_existing_message_and_response_state():
    flags = {"error_message": "prior error", "has_permission_check_logs": ["prior log"]}
    response = {"_error_message": "prior response", "unrelated": "keep"}
    local = NS(flags=flags, response=response, message_log=["prior message"],
               error_log=["prior error log"], debug_log=["prior debug"])
    g = NS(frappe=NS(local=local))
    def deny():
        local.flags["error_message"] = "secret company"
        local.flags["has_permission_check_logs"].append("secret log")
        local.message_log.append("secret message")
        local.error_log.append("secret error")
        local.debug_log.append("secret debug")
        local.response["_server_messages"] = "secret"
        local.response["debug"] = ["secret"]
        local.response["_error_message"] = "secret company"
        return False
    assert staff_access.safe_discovery_probe(g, deny) is False
    assert local.flags == {"error_message": "prior error", "has_permission_check_logs": ["prior log"]}
    assert local.message_log == ["prior message"]
    assert local.error_log == ["prior error log"]
    assert local.debug_log == ["prior debug"]
    assert local.response == {"_error_message": "prior response", "unrelated": "keep"}


def test_company_permission_probe_is_nonthrowing_and_silent():
    g = scope_gateway()
    g.frappe.session = NS(user="reader")
    g.frappe.permissions = NS(has_permission=Mock(return_value=False))
    assert staff_access.directory_company_scoped(g) is False
    args, kwargs = g.frappe.permissions.has_permission.call_args
    assert args == ("Company",)
    assert kwargs["print_logs"] is False
    assert kwargs["ptype"] == "read"
    assert kwargs["user"] == "reader"


@pytest.mark.parametrize("privileged_role", ["All", "Guest", "Desk User"])
def test_automatic_privileged_roles_deny_before_any_user_query(privileged_role):
    f = NS(db=NS(count=Mock(return_value=0), get_value=Mock(side_effect=lambda _doctype, name, *_a, **_kw:
                                {"name": name, "disabled": 0})),
           permissions=NS(
               get_all_perms=Mock(side_effect=lambda role:
                   [{"role": role, "parent": "User", "write": 1}] if role == privileged_role else []),
               get_rights=Mock(return_value=["read", "write"]),
           ),
           get_list=Mock(), get_meta=Mock(return_value=object()))
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True) is None
    f.get_list.assert_not_called()


def test_request_role_checks_are_deduplicated_but_rechecked_next_request():
    docs = [NS(name=f"user-{i}", roles=[NS(role="Reception")], enabled=1,
               user_type="System User", role_profile_name=None, role_profiles=[],
               full_name=f"user-{i}", modified="v", check_permission=Mock())
            for i in range(3)]
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(return_value=[{"name": d.name} for d in docs]),
           get_doc=Mock(side_effect=lambda _type, name: next(d for d in docs if d.name == name)))
    ordinary_role_evidence(f)
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    for _ in range(2):
        result = g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True)
        assert len(result["staff"]) == 3
    assert f.permissions.get_all_perms.call_args_list.count(call("Reception")) == 2
    for role in ("All", "Guest", "Desk User"):
        assert f.permissions.get_all_perms.call_args_list.count(call(role)) == 2


def test_navigation_admin_excluded_with_stock_personal_automatic_grants_allowed():
    def record(name, roles):
        return NS(name=name, roles=[NS(role=r) for r in roles], enabled=1,
                  user_type="System User", role_profile_name=None, role_profiles=[],
                  full_name=name, modified="v", check_permission=Mock())
    docs = {
        "worker": record("worker", ["Reception"]),
        "native-admin": record("native-admin", ["Reception", "Workspace Manager"]),
        "custom-admin": record("custom-admin", ["Reception", "Editor"]),
        "custom-admin-two": record("custom-admin-two", ["Reception", "Editor"]),
    }
    rows = {
        "All": [], "Guest": [],
        "Desk User": [
            {"role": "Desk User", "parent": "Workspace", "create": 1, "write": 1, "delete": 1},
            {"role": "Desk User", "parent": "Custom Sidebar", "create": 1, "write": 1, "delete": 1},
            {"role": "Desk User", "parent": "Custom HTML Block", "share": 1},
            {"role": "Desk User", "parent": "Custom HTML Block", "if_owner": 1, "write": 1},
        ],
        "Reception": [{"role": "Reception", "parent": "Patient", "read": 1}],
        "Editor": [{"role": "Editor", "parent": "Dock", "write": 1}],
    }
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(return_value=[{"name": name} for name in docs]),
           get_doc=Mock(side_effect=lambda _doctype, name: docs[name]),
           db=NS(count=Mock(return_value=0), get_value=Mock(side_effect=lambda _doctype, name, *_a, **_kw:
                                {"name": name, "disabled": 0})),
           permissions=NS(get_all_perms=Mock(side_effect=lambda role: rows[role]),
                          get_rights=Mock(return_value=["read", "write", "create", "delete", "share"])))
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    result = g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True)
    assert [row["userId"] for row in result["staff"]] == ["worker"]
    assert f.permissions.get_all_perms.call_args_list.count(call("Editor")) == 1


@pytest.mark.parametrize("doctype", ["Workspace", "Dock", "Custom Sidebar",
                                      "Custom Workspace", "Custom HTML Block"])
def test_custom_navigation_role_with_write_grant_is_privileged(doctype):
    f = NS(db=NS(get_value=Mock(return_value={"name": "Editor", "disabled": 0})),
           permissions=NS(get_all_perms=Mock(return_value=[
               {"role": "Editor", "parent": doctype, "write": 1}]),
               get_rights=Mock(return_value=["write"])))
    assert Gateway(f)._staff_directory_roles_safe(["Editor"]) is False


@pytest.mark.parametrize("doctype,grant", [
    ("Dock", {"write": 1}),
    ("Custom Workspace", {"write": 1}),
    ("Custom HTML Block", {"write": 1}),
    ("Workspace", {"set_user_permissions": 1}),
])
def test_automatic_navigation_exceptions_do_not_allow_extra_grants(doctype, grant):
    f = NS(db=NS(get_value=Mock(return_value={"name": "Desk User", "disabled": 0})),
           permissions=NS(get_all_perms=Mock(return_value=[
               {"role": "Desk User", "parent": doctype, **grant},
           ]), get_rights=Mock(return_value=list(grant))))
    assert Gateway(f)._staff_directory_roles_safe(["Desk User"], automatic=True) is False


def test_user_scan_cap_exhaustion_fails_closed_without_hidden_count():
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(side_effect=lambda _doctype, **kwargs: [
               {"name": f"user-{i}"} for i in range(kwargs["limit_start"], kwargs["limit_start"] + 100)
           ]),
           get_doc=Mock(side_effect=lambda _doctype, name: NS(
               name=name, roles=[], user_type="System User", role_profile_name=None,
               role_profiles=[], check_permission=lambda _permission: None)))
    ordinary_role_evidence(f)
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True) is None
    assert f.get_list.call_count == 100


def test_permission_row_budget_exhaustion_denies_whole_directory():
    f = NS(get_meta=Mock(return_value=object()), get_list=Mock(),
           db=NS(count=Mock(return_value=0), get_value=Mock(side_effect=lambda _type, name, *_a, **_kw:
                                {"name": name, "disabled": 0})),
           permissions=NS(get_all_perms=Mock(side_effect=lambda role: [
               {"role": role, "parent": "Patient", "read": 1}
           ] * 7000), get_rights=Mock(return_value=["read"])))
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True) is None
    f.get_list.assert_not_called()


def test_excessive_role_references_deny_instead_of_exposing_filtered_count():
    doc = NS(name="person", roles=[NS(role="Reception")] * 257, enabled=1,
             user_type="System User", role_profile_name=None, role_profiles=[],
             full_name="Person", modified="v", check_permission=Mock())
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(return_value=[{"name": "person"}]),
           get_doc=Mock(return_value=doc))
    ordinary_role_evidence(f)
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True) is None


def test_unique_role_query_budget_fails_closed():
    roles = [f"Role-{i}" for i in range(254)]
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(side_effect=lambda _doctype, **kw: [
               {"name": roles[i]} for i in range(
                   kw["limit_start"], min(kw["limit_start"] + 100, len(roles))
               )
           ]),
           get_doc=Mock(side_effect=lambda _doctype, name: NS(
               name=name, roles=[NS(role=name)], enabled=1, user_type="System User",
               role_profile_name=None, role_profiles=[], full_name=name, modified="v",
               check_permission=lambda _ptype: None,
           )))
    ordinary_role_evidence(f)
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    # Skip all qualifying rows so classification reaches the query budget.
    assert g.owner_staff_list(1000, 25, {"REC": tuple(roles)}, "reader", read_only=True) is None
    assert f.permissions.get_all_perms.call_count == 256


def test_oversized_permission_source_is_rejected_before_fetch():
    f = NS(get_meta=Mock(return_value=object()), get_list=Mock(),
           db=NS(count=Mock(return_value=20001),
                 get_value=Mock(side_effect=lambda _type, name, *_a, **_kw:
                                {"name": name, "disabled": 0})),
           permissions=NS(get_all_perms=Mock()))
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True) is None
    f.permissions.get_all_perms.assert_not_called()
    f.get_list.assert_not_called()


def test_custom_permission_parent_scan_counts_against_each_role_lookup():
    f = NS(get_meta=Mock(return_value=object()), get_list=Mock(),
           db=NS(count=Mock(side_effect=lambda doctype, *args:
                            10000 if doctype == "Custom DocPerm" and not args else 0),
                 get_value=Mock(side_effect=lambda _type, name, *_a, **_kw:
                                {"name": name, "disabled": 0})),
           permissions=NS(get_all_perms=Mock(return_value=[])))
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True) is None
    assert f.permissions.get_all_perms.call_count == 2
    f.get_list.assert_not_called()


def test_native_workspace_manager_protected_even_when_overlay_has_no_sensitive_rows():
    f = NS(db=NS(get_value=Mock(return_value={"name": "Workspace Manager", "disabled": 0})),
           permissions=NS(get_all_perms=Mock(return_value=[
               {"role": "Workspace Manager", "parent": "Patient", "read": 1},
           ]), get_rights=Mock(return_value=["read"])))
    assert Gateway(f)._staff_directory_roles_safe(["Workspace Manager"]) is False


@pytest.mark.parametrize("raises", [False, True])
def test_bootstrap_denied_discovery_does_not_leak_or_erase_prior_state(raises):
    g = session_gateway()
    local = NS(flags={"error_message": "existing"}, message_log=["existing"],
               response={"_server_messages": "existing", "other": "untouched"})
    g.frappe = NS(local=local)
    def probe(*_args):
        local.flags["error_message"] = "secret company"
        local.message_log.append("secret")
        local.response["_error_message"] = "secret"
        if raises:
            raise PermissionError("secret")
        return False
    enrolled = Settings(role_map=(), allowlist=(), epoch_secret=SECRET.encode())
    with patch("clinic_ui.endpoints.production_read.authorize_if_selected",
               return_value=(enrolled, g.current_session, "REC", ["REC"])), \
         patch.object(staff_access, "directory_read_allowed", side_effect=probe):
        assert session.bootstrap(g, workspace="REC")["staffActions"] == []
    assert local.flags == {"error_message": "existing"}
    assert local.message_log == ["existing"]
    assert local.response == {"_server_messages": "existing", "other": "untouched"}


def test_bootstrap_does_not_advertise_list_when_native_preflight_fails():
    g = session_gateway()
    g.frappe = NS(local=NS())
    g.staff_directory_preflight = Mock(return_value=None)
    enrolled = Settings(role_map=(), allowlist=(), epoch_secret=SECRET.encode())
    with patch("clinic_ui.endpoints.production_read.authorize_if_selected",
               return_value=(enrolled, g.current_session, "REC", ["REC"])), \
         patch.object(staff_access, "directory_read_allowed", return_value=True):
        assert session.bootstrap(g, workspace="REC")["staffActions"] == []
    g.staff_directory_preflight.assert_called_once_with()


@pytest.mark.parametrize("privileged", [False, True])
def test_bootstrap_real_native_preflight_never_scans_user_directory(privileged):
    f = NS(get_list=Mock())
    ordinary_role_evidence(f)
    if privileged:
        f.permissions.get_all_perms.side_effect = lambda role: (
            [{"role": "All", "parent": "User", "write": 1}] if role == "All" else []
        )
        f.permissions.get_rights.return_value = ["read", "write"]
    adapter = Gateway(f)
    g = session_gateway()
    g.frappe = NS(local=NS())
    g.staff_directory_preflight = adapter.staff_directory_preflight
    enrolled = Settings(role_map=(), allowlist=(), epoch_secret=SECRET.encode())
    with patch("clinic_ui.endpoints.production_read.authorize_if_selected",
               return_value=(enrolled, g.current_session, "REC", ["REC"])), \
         patch.object(staff_access, "directory_read_allowed", return_value=True):
        actions = session.bootstrap(g, workspace="REC")["staffActions"]
    assert actions == ([] if privileged else ["list"])
    f.get_list.assert_not_called()


def test_rpc_reuses_single_native_preflight_and_denies_when_unavailable():
    settings = NS(as_role_map=lambda: {"REC": ("Reception",)})
    preflight = object()
    g = NS(frappe=NS(local=NS()), deny=Mock(side_effect=PermissionError),
           staff_directory_preflight=Mock(return_value=preflight),
           owner_staff_list=Mock(return_value={"staff": []}))
    with patch.object(owner_staff.production_read, "authorize_if_selected",
                      return_value=(settings, NS(user="reader"), "REC")), \
         patch.object(staff_access, "directory_read_allowed", return_value=True):
        assert owner_staff.list_staff(g) == {"staff": []}
        g.staff_directory_preflight.assert_called_once_with()
        assert g.owner_staff_list.call_args.kwargs["preflight"] is preflight
        g.owner_staff_list.reset_mock()
        g.staff_directory_preflight.return_value = None
        with pytest.raises(PermissionError):
            owner_staff.list_staff(g)
        g.owner_staff_list.assert_not_called()


def test_legacy_directory_does_not_depend_on_new_preflight():
    settings = NS(as_role_map=lambda: {"MGR": ("Manager",)})
    g = NS(frappe=NS(local=NS(request=NS(headers={
        "X-Clinic-Workspace": "MGR", "X-Clinic-Session-Epoch": "epoch",
    }))), fresh_user_roles=Mock(return_value=("System Manager",)),
        native_doctype_can_read=Mock(return_value=True),
        staff_directory_preflight=Mock(side_effect=AssertionError("new path")),
        owner_staff_list=Mock(return_value={"staff": []}),
        deny=Mock(side_effect=PermissionError))
    with patch.object(owner_staff.production_read, "authorize_if_selected",
                      return_value=(settings, NS(user="owner"), "MGR")):
        assert owner_staff.list_staff(g) == {"staff": []}
    g.staff_directory_preflight.assert_not_called()
    g.owner_staff_list.assert_called_once_with(0, 25, settings.as_role_map(), "owner")


def test_rpc_runs_real_automatic_preflight_only_once():
    doc = NS(name="staff", roles=[NS(role="Reception")], enabled=1,
             user_type="System User", role_profile_name=None, role_profiles=[],
             full_name="Staff", modified="v", check_permission=Mock())
    f = NS(local=NS(), get_meta=Mock(return_value=object()),
           get_list=Mock(return_value=[{"name": "staff"}]), get_doc=Mock(return_value=doc))
    ordinary_role_evidence(f)
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    g.deny = Mock(side_effect=PermissionError)
    g.staff_directory_preflight = Mock(wraps=g.staff_directory_preflight)
    settings = NS(as_role_map=lambda: {"REC": ("Reception",)})
    with patch.object(owner_staff.production_read, "authorize_if_selected",
                      return_value=(settings, NS(user="reader"), "REC")), \
         patch.object(staff_access, "directory_read_allowed", return_value=True):
        result = owner_staff.list_staff(g)
    assert [row["userId"] for row in result["staff"]] == ["staff"]
    g.staff_directory_preflight.assert_called_once_with()
    for role in ("All", "Guest", "Desk User", "Reception"):
        assert f.permissions.get_all_perms.call_args_list.count(call(role)) == 1


def test_user_role_children_are_counted_before_materialization():
    f = NS(get_meta=Mock(return_value=object()), get_list=Mock(return_value=[{"name": "person"}]),
           get_doc=Mock())
    ordinary_role_evidence(f)
    f.db.count.side_effect = lambda doctype, *args: 257 if doctype == "Has Role" else 0
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True) is None
    f.get_doc.assert_not_called()
    f.db.count.assert_any_call("Has Role", {
        "parent": "person", "parenttype": "User", "parentfield": "roles",
    })


@pytest.mark.parametrize("bad_count", [None, True, -1, "1"])
def test_unknown_scoped_child_count_denies_before_materialization(bad_count):
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(return_value=[{"name": "person"}]), get_doc=Mock())
    ordinary_role_evidence(f)
    f.db.count.side_effect = lambda doctype, *args: bad_count if doctype == "Has Role" else 0
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True) is None
    f.get_doc.assert_not_called()


def test_role_child_aggregate_limit_is_checked_before_loading_next_document():
    names = [f"person-{i}" for i in range(80)]
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(return_value=[{"name": name} for name in names]),
           get_doc=Mock(side_effect=lambda _doctype, name: NS(
               name=name, roles=[], user_type="System User", role_profile_name=None,
               role_profiles=[], check_permission=lambda _permission: None)))
    ordinary_role_evidence(f)
    f.db.count.side_effect = lambda doctype, *args: 256 if doctype == "Has Role" else 0
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader", read_only=True) is None
    assert f.get_doc.call_count == 78
