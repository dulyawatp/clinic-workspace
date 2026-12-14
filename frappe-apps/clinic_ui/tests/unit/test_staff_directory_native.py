"""Independent directory read: native authority, scope and safe projection."""

from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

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
    )
    return NS(frappe=f, _fields_readable=Mock(return_value=True))


def ordinary_role_evidence(f):
    f.db = NS(get_value=Mock(side_effect=lambda _doctype, name, *_args, **_kwargs:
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
    g.frappe.get_doc.return_value = None
    g.frappe.get_doc.side_effect = PermissionError()
    assert staff_access.directory_company_scoped(g) is False


def test_bootstrap_only_advertises_implemented_list_action():
    g = session_gateway()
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
        0, 25, settings.as_role_map(), view.user, read_only=True,
    )


def test_new_reader_without_native_authority_cannot_query():
    settings = NS(as_role_map=lambda: {})
    g = NS(deny=Mock(side_effect=PermissionError), owner_staff_list=Mock())
    with patch.object(owner_staff.production_read, "authorize_if_selected",
                      return_value=(settings, NS(user="reader"), "REC")), \
         patch.object(staff_access, "directory_read_allowed", return_value=False):
        with pytest.raises(PermissionError):
            owner_staff.list_staff(g)
    g.owner_staff_list.assert_not_called()


def test_read_only_projection_excludes_protected_users_and_never_resolves_writes():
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
        "profile": doc("profile", ["Clinic Reception"], profile="Privileged"),
        "profiles": doc("profiles", ["Clinic Reception"], profiles=[NS(role_profile="Privileged")]),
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
    assert [r["userId"] for r in result["staff"]] == ["ordinary"]
    assert result["staff"][0]["editable"] is False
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
    g = NS(deny=Mock(side_effect=PermissionError),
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
    g.fresh_user_roles = Mock(return_value=("Reception",))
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


def test_read_only_projection_fails_closed_on_document_permission_error():
    doc = NS(name="ordinary", check_permission=Mock(side_effect=PermissionError))
    f = NS(get_meta=Mock(return_value=object()),
           get_list=Mock(return_value=[{"name": "ordinary"}]),
           get_doc=Mock(return_value=doc))
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    assert g.owner_staff_list(0, 25, {"REC": ("Reception",)}, "reader",
                              read_only=True) is None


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
        "system": doc("system", ["Stock Manager", "System Manager"]),
        "mgr": doc("mgr", ["Clinic Manager"]),
    }
    role_rows = {
        "Healthcare Administrator": [{"role": "Healthcare Administrator", "parent": "Patient", "read": 1}],
        "Stock Manager": [{"role": "Stock Manager", "parent": "Stock Entry", "write": 1}],
        "Purchase Master Manager": [{"role": "Purchase Master Manager", "parent": "Purchase Order", "write": 1}],
        "Unlabelled Role": [{"role": "Unlabelled Role", "parent": "User", "write": 1}],
        "System Manager": [], "Clinic Manager": [],
    }
    f = NS(
        get_meta=Mock(return_value=object()),
        get_list=Mock(return_value=[{"name": n} for n in docs]),
        get_doc=Mock(side_effect=lambda _type, name: docs[name]),
        db=NS(get_value=Mock(side_effect=lambda _type, name, *_args, **_kwargs:
                            {"name": name, "disabled": 0} if name in role_rows else None)),
        permissions=NS(get_all_perms=Mock(side_effect=lambda role: role_rows[role]),
                       get_rights=Mock(return_value=["read", "write"])),
    )
    g = Gateway(f)
    g._fields_readable = Mock(return_value=True)
    mapping = {"REC": ("Healthcare Administrator",), "PHA": ("Stock Manager",),
               "MGR": ("Clinic Manager",)}
    first = g.owner_staff_list(0, 1, mapping, "self", read_only=True)
    assert [row["userId"] for row in first["staff"]] == ["health"]
    assert first["hasMore"] is True
    second = g.owner_staff_list(1, 1, mapping, "self", read_only=True)
    assert [row["userId"] for row in second["staff"]] == ["stock"]
    assert second["hasMore"] is False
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
