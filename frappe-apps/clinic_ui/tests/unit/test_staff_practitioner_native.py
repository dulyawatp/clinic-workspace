from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import owner_doctor_profile, session
from clinic_ui.runtime.frappe_gateway import Gateway

from .fake_gateway import SECRET
from .test_staff_access import CurrentStaffEvidence, Meta, enroll_create, gateway, grant

PRACTITIONER = "Healthcare Practitioner"
DEPARTMENT = "Medical Department"
BODY = {"firstName": "Ada", "lastName": "Narin", "department": "Dept-1"}


@pytest.fixture
def enrolled_practitioner(monkeypatch):
    value = gateway(actor="delegate@example.test", roles=("Custom Staff Clerk",))
    enroll_create(value, monkeypatch)
    f = value.frappe
    f.meta["Company"] = Meta({"is_group": ("Check", None)}, {("read", None): (0,)})
    f.db.count = lambda doctype, filters: 1
    f.db.rollback = Mock()
    f.documents[("Company", "Clinic")] = {"name": "Clinic", "is_group": 0}
    f.documents[(DEPARTMENT, "Dept-1")] = {"name": "Dept-1", "department": "General"}
    draft = {"name": "Draft-1", "status": "Disabled", "user_id": "", "department": "Dept-1",
             "show_in_portal": 0, "practitioner_name": "Available draft", "modified": "v1"}
    f.documents[(PRACTITIONER, "Draft-1")] = draft
    f.documents[(PRACTITIONER, "Linked")] = {**draft, "name": "Linked", "user_id": "linked"}
    f.documents[(PRACTITIONER, "Enabled")] = {**draft, "name": "Enabled", "status": "Active"}
    f.documents[(PRACTITIONER, "Portal")] = {**draft, "name": "Portal", "show_in_portal": 1}
    f.documents[(PRACTITIONER, "Hidden")] = {**draft, "name": "Hidden"}
    for doctype, name in (("Company", "Clinic"), (DEPARTMENT, None), (DEPARTMENT, "Dept-1"),
                          (PRACTITIONER, None), (PRACTITIONER, "Draft-1"),
                          (PRACTITIONER, "Linked"), (PRACTITIONER, "Enabled"),
                          (PRACTITIONER, "Portal")):
        grant(f, doctype, "read", doc=name)
    grant(f, PRACTITIONER, "create")
    f.meta[PRACTITIONER].access[("write", None)] = ()
    f.cached_roles[f.session.user] += ("Guest",)
    f.local.role_permissions = {("User", f.session.user, False): {"read": 0}}
    f.db._conn = evidence = CurrentStaffEvidence(f)
    for doctype, create in ((PRACTITIONER, 1), (DEPARTMENT, 0)):
        row = {"parent": doctype, "role": "Custom Staff Clerk", "permlevel": 0,
               "read": 1, "create": create, "write": 0, "select": 0, "if_owner": 0, "mask": 0}
        evidence.standard[doctype] = [row]
        f.meta[doctype].permissions = [dict(row)]
    get_doc = f.get_doc
    f.inserts = []
    f.lists = []
    f.draft_probes = []
    f.draft_denied_departments = set()
    f.draft_defaults = {}
    f.default_attempts = []
    f.allowed_draft_currencies = None
    f.default_init_failed = False

    def native_list(doctype, filters=None, **kwargs):
        assert doctype in {"Company", DEPARTMENT, PRACTITIONER}
        f.lists.append(doctype)
        return [
            SimpleNamespace(name=name) for (dt, name), row in f.documents.items()
            if dt == doctype and all(row.get(key) == val for key, val in (filters or {}).items())
        ]

    def native_doc(doctype, name=None):
        if not isinstance(doctype, dict):
            return get_doc(doctype, name)
        doc = SimpleNamespace(**doctype)

        def set_defaults():
            f.default_attempts.append(f.draft_defaults.get("default_currency"))
            if f.default_init_failed:
                f.local.response["_server_messages"] = ["private default diagnostic"]
                raise RuntimeError("Defaults unavailable")
            for key, value in f.draft_defaults.items():
                if getattr(doc, key, None) is None:
                    setattr(doc, key, value)

        def insert(*, set_name):
            set_defaults()
            currency = getattr(doc, "default_currency", None)
            if f.allowed_draft_currencies is not None and currency not in f.allowed_draft_currencies:
                raise PermissionError("Native strict Currency permission denied")
            doc.name = set_name
            f.inserts.append((f.session.user, doctype))
            f.documents[(PRACTITIONER, doc.name)] = {**doctype, "name": doc.name, "modified": "v2"}
            grant(f, PRACTITIONER, "read", doc=doc.name)

        doc._set_defaults = set_defaults
        doc.insert = insert
        return doc

    native_permission = f.has_permission

    def has_permission(doctype, ptype="read", doc=None, **kwargs):
        if doctype == PRACTITIONER and ptype == "create" and doc is not None:
            assert doc.owner == f.session.user and getattr(doc, "name", None) is None
            assert doc.status == "Disabled" and not doc.user_id and not doc.show_in_portal
            assert not doc.practitioner_schedules
            f.draft_probes.append((doc.department, doc.first_name, doc.last_name))
            f.local.response["_server_messages"] = ["private draft permission diagnostic"]
            f.local.message_log = ["private permission diagnostic"]
            return (
                doc.department not in f.draft_denied_departments
                and (f.allowed_draft_currencies is None
                     or getattr(doc, "default_currency", None) in f.allowed_draft_currencies)
            )
        return native_permission(doctype, ptype, getattr(doc, "name", doc), **kwargs)

    f.permissions.has_permission = f.has_permission = has_permission
    f.get_list, f.get_doc = native_list, native_doc
    return value


@pytest.fixture
def share_only_department(enrolled_practitioner):
    value = enrolled_practitioner
    f = value.frappe
    meta = f.meta[DEPARTMENT]
    other_role = {**meta.permissions[0], "role": "Department Reader"}
    meta.permissions = [other_role]
    f.db._conn.standard[DEPARTMENT] = [dict(other_role)]
    meta.access[("read", None)] = ()
    meta.get_permissions = lambda: meta.permissions
    f.department_shares = {"Dept-1"}
    meta.get_permitted_fieldnames = lambda *, user, permission_type: (
        ["department"] if user == f.session.user and permission_type == "read" and f.department_shares else []
    )
    f.permission_rows.remove((DEPARTMENT, "read", None, None))
    f.permission_rows.remove((DEPARTMENT, "read", "Dept-1", None))
    permission = f.has_permission

    def native_permission(doctype, ptype="read", doc=None, **kwargs):
        if doctype == DEPARTMENT and ptype == "read":
            return bool(f.department_shares) if doc is None else getattr(doc, "name", doc) in f.department_shares
        return permission(doctype, ptype, doc, **kwargs)

    f.has_permission = native_permission
    return value


def test_share_only_department_has_discovery_lookup_and_exact_draft_access(share_only_department):
    value = share_only_department
    f = value.frappe
    f.documents[(DEPARTMENT, "Other dept")] = {"name": "Other dept", "department": "Unshared"}
    f.documents[(PRACTITIONER, "Other draft")] = {
        **f.documents[(PRACTITIONER, "Draft-1")], "name": "Other draft", "department": "Other dept",
    }
    grant(f, PRACTITIONER, "read", doc="Other draft")
    assert f.meta[DEPARTMENT].get_permlevel_access("read", user=f.session.user) == []
    assert session.bootstrap(value, workspace="REC")["staffActions"] == ["practitioner"]
    assert owner_doctor_profile.lookup(value) == {
        "departments": [{"name": "Dept-1", "displayName": "General"}],
        "practitioners": [{"name": "Draft-1", "displayName": "Available draft", "version": "v1"}],
        "canCreate": True,
    }
    with pytest.raises(PermissionError):
        owner_doctor_profile.create(value, {**BODY, "department": "Other dept"}, "csrf")
    assert f.inserts == []
    assert owner_doctor_profile.create(value, BODY, "csrf")["displayName"] == "Ada Narin"
    assert f.inserts[0][1]["department"] == "Dept-1"


@pytest.mark.parametrize("failure", ["no share", "missing permissions", "empty permissions", "unknown fields",
                                    "field denied", "mask", "elevated", "bad schema", "invalid read levels"])
def test_shared_department_requires_known_unmasked_level_zero_field(share_only_department, failure):
    value = share_only_department
    f = value.frappe
    meta = f.meta[DEPARTMENT]
    if failure == "no share":
        f.department_shares.clear()
    elif failure == "missing permissions":
        meta.permissions = None
    elif failure == "empty permissions":
        meta.permissions = []
    elif failure == "unknown fields":
        meta.get_permitted_fieldnames = lambda **kwargs: {"department": True}
    elif failure == "field denied":
        meta.get_permitted_fieldnames = lambda **kwargs: []
    elif failure == "mask":
        meta.masked.add("department")
    elif failure == "elevated":
        meta.fields["department"] = SimpleNamespace(permlevel=1, fieldtype="Data", options=None)
    elif failure == "bad schema":
        meta.fields["department"] = ("Select", None)
    else:
        meta.access[("read", None)] = (False,)
    assert session.bootstrap(value, workspace="REC")["staffActions"] == []
    with pytest.raises(PermissionError):
        owner_doctor_profile.lookup(value)
    assert PRACTITIONER not in f.lists and DEPARTMENT not in f.lists
    with pytest.raises(PermissionError):
        owner_doctor_profile.create(value, BODY, "csrf")
    assert f.draft_probes == [] and f.inserts == []


def test_shared_department_still_denies_write_on_current_acl_drift(share_only_department):
    value = share_only_department
    f = value.frappe
    evidence = f.db._conn
    evidence.custom[DEPARTMENT] = [
        {**evidence.standard[DEPARTMENT][0], "role": "Custom Staff Clerk"},
    ]
    assert owner_doctor_profile.lookup(value)["canCreate"] is True
    with pytest.raises(PermissionError):
        owner_doctor_profile.create(value, BODY, "csrf")
    assert f.inserts == []
    f.db.rollback.assert_called_once_with()


@pytest.mark.parametrize("has_elevated_read", [True, False])
def test_shared_department_elevated_field_needs_independent_role_read(
    share_only_department, has_elevated_read,
):
    value = share_only_department
    f = value.frappe
    meta = f.meta[DEPARTMENT]
    meta.fields["department"] = SimpleNamespace(permlevel=1, fieldtype="Data", options=None)
    select = {**meta.permissions[0], "role": "Custom Staff Clerk", "read": 0, "select": 1}
    meta.permissions = [select]
    if has_elevated_read:
        meta.permissions.append({**select, "permlevel": 1, "read": 1, "select": 0})
        meta.access[("read", None)] = (1,)
    f.db._conn.standard[DEPARTMENT] = [dict(row) for row in meta.permissions]
    assert session.bootstrap(value, workspace="REC")["staffActions"] == (
        ["practitioner"] if has_elevated_read else []
    )
    if has_elevated_read:
        assert owner_doctor_profile.lookup(value)["canCreate"] is True
        assert owner_doctor_profile.create(value, BODY, "csrf")["displayName"] == "Ada Narin"
    else:
        with pytest.raises(PermissionError):
            owner_doctor_profile.lookup(value)
        with pytest.raises(PermissionError):
            owner_doctor_profile.create(value, BODY, "csrf")
        assert f.inserts == []


def test_custom_non_manager_creates_only_disabled_unlinked_draft(enrolled_practitioner):
    value = enrolled_practitioner
    result = owner_doctor_profile.create(value, BODY, "csrf")
    assert result["name"].startswith("clinic-ui-draft-")
    assert result == {"name": result["name"], "displayName": "Ada Narin", "version": "v2"}
    assert value.frappe.inserts == [("delegate@example.test", {
        "doctype": PRACTITIONER, "first_name": "Ada", "last_name": "Narin",
        "practitioner_name": "Ada Narin", "department": "Dept-1", "status": "Disabled",
        "user_id": "", "show_in_portal": 0, "practitioner_schedules": [],
    })]
    assert not any(call[0] in {"User", "Has Role"} for call in value.frappe.calls)
    statements = value.frappe.db._conn.statements
    assert any("FROM `tabUser` FORCE INDEX" in sql for sql in statements)
    assert any("FROM `tabHas Role` FORCE INDEX" in sql for sql in statements)
    assert any("FROM `tabRole` FORCE INDEX" in sql for sql in statements)


@pytest.mark.parametrize("failure", ["membership revoked", "role disabled", "ACL changed", "lock denied",
                                    "connection replaced"])
def test_final_practitioner_fence_refuses_stale_native_snapshot(enrolled_practitioner, failure):
    value = enrolled_practitioner
    f = value.frappe
    evidence = f.db._conn
    actor = f.session.user
    expected_roles = value.fresh_user_roles(actor)
    if failure == "membership revoked":
        evidence.grants[actor] = []
    elif failure == "role disabled":
        evidence.role_docs["Custom Staff Clerk"]["disabled"] = 1
    elif failure == "ACL changed":
        evidence.custom[PRACTITIONER] = [{**evidence.standard[PRACTITIONER][0], "create": 0}]
    elif failure == "lock denied":
        evidence.lock_failure = True
    else:
        permission = f.has_permission

        def replace_connection(doctype, ptype="read", doc=None, **kwargs):
            if doctype == DEPARTMENT and doc == "Dept-1":
                f.db._conn = object()
            return permission(doctype, ptype, doc, **kwargs)

        f.has_permission = replace_connection
    assert owner_doctor_profile.lookup(value)["canCreate"] is True
    assert f.has_permission(PRACTITIONER, "create")
    with pytest.raises(PermissionError):
        owner_doctor_profile.create(value, BODY, "csrf")
    assert value.fresh_user_roles(actor) == expected_roles == ("Custom Staff Clerk",)
    assert f.inserts == []
    f.db.rollback.assert_called_once_with()


def test_final_practitioner_fence_refreshes_only_relevant_native_permission_cache(enrolled_practitioner):
    value = enrolled_practitioner
    f = value.frappe
    actor = f.session.user
    cache = f.local.role_permissions
    cache[(PRACTITIONER, actor, False)] = {"create": 1}
    cache[(DEPARTMENT, actor, True)] = {"read": 1}
    cache[(DEPARTMENT, "someone-else", True)] = {"read": 1}
    assert owner_doctor_profile.create(value, BODY, "csrf")["displayName"] == "Ada Narin"
    assert cache == {("User", actor, False): {"read": 0}, (DEPARTMENT, "someone-else", True): {"read": 1}}


@pytest.mark.parametrize("write_levels, can_create", [((), False), ((1,), False), ((2,), True)])
def test_elevated_draft_field_requires_exact_write_level(enrolled_practitioner, write_levels, can_create):
    value = enrolled_practitioner
    meta = value.frappe.meta[PRACTITIONER]
    meta.fields["first_name"].permlevel = 2
    meta.access[("read", None)] = (0, 2)
    meta.access[("write", None)] = write_levels
    assert session.bootstrap(value, workspace="REC")["staffActions"] == (
        ["practitioner"] if can_create else []
    )
    lookup = owner_doctor_profile.lookup(value)
    assert lookup["practitioners"][0]["name"] == "Draft-1"
    assert lookup["canCreate"] is can_create
    if can_create:
        assert owner_doctor_profile.create(value, BODY, "csrf")["displayName"] == "Ada Narin"
    else:
        with pytest.raises(PermissionError):
            owner_doctor_profile.create(value, BODY, "csrf")
        assert value.frappe.inserts == []


@pytest.mark.parametrize("level", [None, -1, False, 0.0])
def test_invalid_draft_field_level_fails_closed(enrolled_practitioner, level):
    value = enrolled_practitioner
    meta = value.frappe.meta[PRACTITIONER]
    meta.fields["first_name"].permlevel = level
    meta.access[("read", None)] = meta.access[("write", None)] = (0, level)
    assert session.bootstrap(value, workspace="REC")["staffActions"] == []
    with pytest.raises(PermissionError):
        owner_doctor_profile.lookup(value)
    assert PRACTITIONER not in value.frappe.lists
    with pytest.raises(PermissionError):
        owner_doctor_profile.create(value, BODY, "csrf")
    assert value.frappe.inserts == []


def test_read_only_lookup_remains_available_without_staff_or_create_permissions(enrolled_practitioner):
    value = enrolled_practitioner
    value.frappe.permission_rows.remove((PRACTITIONER, "create", None, None))
    assert owner_doctor_profile.lookup(value) == {
        "departments": [{"name": "Dept-1", "displayName": "General"}],
        "practitioners": [{"name": "Draft-1", "displayName": "Available draft", "version": "v1"}],
        "canCreate": False,
    }
    with pytest.raises(PermissionError):
        owner_doctor_profile.create(value, BODY, "csrf")
    assert value.frappe.inserts == []
    assert not any(call[0] in {"User", "Has Role"} for call in value.frappe.calls)
    assert value.frappe.draft_probes == []


def test_native_draft_denial_disables_discovery_without_hiding_readable_drafts(enrolled_practitioner):
    value = enrolled_practitioner
    f = value.frappe
    f.draft_denied_departments.add("Dept-1")
    assert f.has_permission(PRACTITIONER, "create")
    assert session.bootstrap(value, workspace="REC")["staffActions"] == []
    lookup = owner_doctor_profile.lookup(value)
    assert lookup["canCreate"] is False
    assert [row["name"] for row in lookup["practitioners"]] == ["Draft-1"]
    assert f.inserts == []
    assert "_server_messages" not in f.local.response
    assert not getattr(f.local, "message_log", None)
    with pytest.raises(PermissionError):
        owner_doctor_profile.create(value, BODY, "csrf")
    assert f.draft_probes[-1] == ("Dept-1", "Ada", "Narin")
    assert f.inserts == []
    assert "_server_messages" not in f.local.response
    assert not getattr(f.local, "message_log", None)


@pytest.mark.parametrize("default, can_create", [
    ("THB", True), ("USD", False), (None, False), ("unknown", False),
])
def test_draft_probe_checks_native_currency_default_before_create(enrolled_practitioner, default, can_create):
    value = enrolled_practitioner
    f = value.frappe
    f.allowed_draft_currencies = {"THB"}
    f.draft_defaults = {"default_currency": default, "department": "Not submitted",
                        "first_name": "Not submitted", "last_name": "Not submitted"}
    f.default_init_failed = default == "unknown"
    assert session.bootstrap(value, workspace="REC")["staffActions"] == (
        ["practitioner"] if can_create else []
    )
    lookup = owner_doctor_profile.lookup(value)
    assert lookup["canCreate"] is can_create
    assert lookup["practitioners"][0]["name"] == "Draft-1"
    assert f.default_attempts == [default, default]
    assert len(f.draft_probes) == (0 if default == "unknown" else 2)
    assert f.inserts == []
    assert "_server_messages" not in f.local.response
    body = {**BODY, "lastName": ""}
    if can_create:
        assert owner_doctor_profile.create(value, body, "csrf")["displayName"] == "Ada"
        assert len(f.inserts) == 1
        assert f.inserts[0][1]["department"] == "Dept-1"
        assert f.draft_probes[-1] == ("Dept-1", "Ada", "")
    else:
        with pytest.raises(PermissionError):
            owner_doctor_profile.create(value, body, "csrf")
        assert f.inserts == []
    assert "_server_messages" not in f.local.response


def test_discovery_finds_later_usable_department_but_checks_exact_submission(enrolled_practitioner):
    value = enrolled_practitioner
    f = value.frappe
    f.documents[(DEPARTMENT, "Dept-2")] = {"name": "Dept-2", "department": "Permitted"}
    grant(f, DEPARTMENT, "read", doc="Dept-2")
    f.draft_denied_departments.add("Dept-1")
    assert session.bootstrap(value, workspace="REC")["staffActions"] == ["practitioner"]
    assert owner_doctor_profile.lookup(value)["canCreate"] is True
    assert [item[0] for item in f.draft_probes] == ["Dept-1", "Dept-2", "Dept-1", "Dept-2"]
    assert f.inserts == []
    assert "_server_messages" not in f.local.response
    assert not getattr(f.local, "message_log", None)
    with pytest.raises(PermissionError):
        owner_doctor_profile.create(value, BODY, "csrf")
    assert f.inserts == []
    assert owner_doctor_profile.create(value, {**BODY, "department": "Dept-2"}, "csrf")["displayName"] == "Ada Narin"
    assert f.draft_probes[-1] == ("Dept-2", "Ada", "Narin")
    assert f.inserts[0][1]["department"] == "Dept-2"
    assert "_server_messages" not in f.local.response
    assert not getattr(f.local, "message_log", None)


@pytest.mark.parametrize("malformed", ["read level bool", "read level negative", "read levels mapping",
                                      "masks mapping", "mask without name", "department level bool"])
def test_unknown_draft_read_metadata_denies_before_disclosure(enrolled_practitioner, malformed):
    value = enrolled_practitioner
    f = value.frappe
    meta = f.meta[PRACTITIONER]
    if malformed == "read level bool":
        meta.access[("read", None)] = (0, False)
    elif malformed == "read level negative":
        meta.access[("read", None)] = (0, -1)
    elif malformed == "read levels mapping":
        meta.get_permlevel_access = lambda *args, **kwargs: {0: "read"}
    elif malformed == "masks mapping":
        meta.get_masked_fields = lambda: {}
    elif malformed == "mask without name":
        meta.get_masked_fields = lambda: [SimpleNamespace()]
    else:
        f.meta[DEPARTMENT].fields["department"].permlevel = False
    assert session.bootstrap(value, workspace="REC")["staffActions"] == []
    with pytest.raises(PermissionError):
        owner_doctor_profile.lookup(value)
    assert PRACTITIONER not in f.lists and DEPARTMENT not in f.lists
    with pytest.raises(PermissionError):
        owner_doctor_profile.create(value, BODY, "csrf")
    assert f.draft_probes == [] and f.inserts == []


def test_lookup_requires_exact_readable_department_even_with_native_practitioner_read(enrolled_practitioner):
    value = enrolled_practitioner
    f = value.frappe
    f.documents[(DEPARTMENT, "Dept-denied")] = {"name": "Dept-denied", "department": "Denied"}
    f.documents[(DEPARTMENT, "Dept-\nmalformed")] = {
        "name": "Dept-\nmalformed", "department": "Malformed",
    }
    grant(f, DEPARTMENT, "read", doc="Dept-\nmalformed")
    for i, department in enumerate(
        ["Dept-denied", "Dept-missing", None, "", ["Dept-1"], "Dept-1 ", "Dept-\nmalformed"],
    ):
        name = f"Out-of-scope-{i}"
        f.documents[(PRACTITIONER, name)] = {
            **f.documents[(PRACTITIONER, "Draft-1")], "name": name, "department": department,
        }
        grant(f, PRACTITIONER, "read", doc=name)
    del f.documents[(PRACTITIONER, "Out-of-scope-2")]["department"]

    assert owner_doctor_profile.lookup(value) == {
        "departments": [{"name": "Dept-1", "displayName": "General"}],
        "practitioners": [{"name": "Draft-1", "displayName": "Available draft", "version": "v1"}],
        "canCreate": True,
    }


@pytest.mark.parametrize("department_scope", ["denied", "empty", "malformed"])
def test_lookup_skips_practitioner_query_without_readable_departments(enrolled_practitioner, department_scope):
    value = enrolled_practitioner
    f = value.frappe
    f.permission_rows.remove((DEPARTMENT, "read", "Dept-1", None))
    if department_scope == "empty":
        del f.documents[(DEPARTMENT, "Dept-1")]
    elif department_scope == "malformed":
        f.documents[(DEPARTMENT, " ")] = {"name": " ", "department": "Malformed"}
        grant(f, DEPARTMENT, "read", doc=" ")

    assert session.bootstrap(value, workspace="REC")["staffActions"] == []
    assert owner_doctor_profile.lookup(value) == {
        "departments": [], "practitioners": [], "canCreate": False,
    }
    assert PRACTITIONER not in f.lists


@pytest.mark.parametrize("failure", ["missing headers", "wrong epoch", "wrong cookie", "wrong sid",
                                    "wrong actor", "wrong csrf", "stale roles", "no selected role",
                                    "read field masked", "write field denied", "ambiguous company",
                                    "department denied", "department revoked before insert",
                                    "role revoked before insert"])
def test_draft_creation_denies_before_insert(enrolled_practitioner, monkeypatch, failure):
    value = enrolled_practitioner
    f = value.frappe
    request = f.local.request
    csrf = "csrf"
    if failure == "missing headers":
        request.headers.clear()
    elif failure == "wrong epoch":
        request.headers["X-Clinic-Session-Epoch"] = "wrong"
    elif failure == "wrong cookie":
        request.cookies["sid"] = "wrong"
    elif failure == "wrong sid":
        view = replace(value.current_session, sid="other-sid")
        monkeypatch.setattr(Gateway, "current_session", property(lambda _: view))
        request.cookies["sid"] = view.sid
        request.headers["X-Clinic-Session-Epoch"] = session_epoch(SECRET.encode(), value.site, view.sid)
    elif failure == "wrong actor":
        view = replace(value.current_session, user="other@example.test")
        f.role_rows[view.user] = ["Custom Staff Clerk"]
        monkeypatch.setattr(Gateway, "current_session", property(lambda _: view))
    elif failure == "wrong csrf":
        csrf = "wrong"
    elif failure == "stale roles":
        f.cached_roles[f.session.user] += ("Revoked Creator",)
    elif failure == "no selected role":
        f.role_rows[f.session.user] = []
        f.cached_roles[f.session.user] = ("All", "Desk User")
    elif failure == "read field masked":
        f.meta[DEPARTMENT].masked.add("department")
    elif failure == "write field denied":
        meta = f.meta[PRACTITIONER]
        meta.fields["first_name"].permlevel = 2
        meta.access[("read", None)] = (0, 2)
    elif failure == "ambiguous company":
        f.db.count = lambda *args: 2  # Only one of two companies visible.
    elif failure == "department denied":
        f.permission_rows.remove((DEPARTMENT, "read", "Dept-1", None))
    else:
        def exists(*args):
            if failure == "department revoked before insert":
                f.permission_rows.remove((DEPARTMENT, "read", "Dept-1", None))
            else:
                f.role_rows[f.session.user] = []
                f.cached_roles[f.session.user] = ("All", "Desk User")
            return False
        f.db.exists = exists
    with pytest.raises(PermissionError):
        owner_doctor_profile.create(value, BODY, csrf)
    assert f.inserts == []


@pytest.mark.parametrize("failure", ["stale roles", "read field masked", "ambiguous company"])
def test_lookup_denies_before_practitioner_queries(enrolled_practitioner, failure):
    value = enrolled_practitioner
    f = value.frappe
    if failure == "stale roles":
        f.cached_roles[f.session.user] += ("Revoked Reader",)
    elif failure == "read field masked":
        f.meta[PRACTITIONER].masked.add("practitioner_name")
    else:
        f.db.count = lambda *args: 2
    with pytest.raises(PermissionError):
        owner_doctor_profile.lookup(value)
    assert PRACTITIONER not in f.lists


def test_native_readback_mismatch_rolls_back_without_diagnostics(enrolled_practitioner):
    value = enrolled_practitioner
    f = value.frappe
    get_doc = f.get_doc

    def wrong_readback(doctype, name=None):
        doc = get_doc(doctype, name)
        if doctype == PRACTITIONER:
            doc.user_id = "private-user"
            f.local.response["_server_messages"] = ["private-user"]
        return doc

    f.get_doc = wrong_readback
    value.respond_write = lambda status, payload: (status, payload)
    assert owner_doctor_profile.create(value, BODY, "csrf") == (409, {"code": "WRITE_UNCERTAIN"})
    f.db.rollback.assert_called_once_with()
    assert "_server_messages" not in f.local.response


@pytest.mark.parametrize("availability", ["usable", "read only", "no usable department",
                                         "ambiguous company", "stale roles", "legacy"])
def test_bootstrap_practitioner_advertises_only_usable_action_silently(enrolled_practitioner, availability):
    value = enrolled_practitioner
    f = value.frappe
    permission = f.has_permission

    def native_permission(doctype, *args, **kwargs):
        if doctype == PRACTITIONER:
            f.local.response["_server_messages"] = ["private diagnostics"]
        return permission(doctype, *args, **kwargs)

    f.has_permission = native_permission
    if availability == "read only":
        f.permission_rows.remove((PRACTITIONER, "create", None, None))
    elif availability == "no usable department":
        f.permission_rows.remove((DEPARTMENT, "read", "Dept-1", None))
    elif availability == "ambiguous company":
        f.db.count = lambda *args: 2
    elif availability == "stale roles":
        f.cached_roles[f.session.user] += ("Revoked Creator",)
    elif availability == "legacy":
        value._site_config["clinic_ui_production_read_enabled"] = False
        value._site_config.update({
            "clinic_ui_enabled": True, "clinic_ui_synthetic_site": value.site,
            "clinic_ui_role_map": {"REC": ["Custom Staff Clerk"]},
            "clinic_ui_epoch_secret": SECRET, "clinic_ui_synthetic_patients": [],
        })
        f.local.request.headers.clear()
    payload = session.bootstrap(value, workspace="REC")
    assert payload.get("staffActions", []) == (["practitioner"] if availability == "usable" else [])
    assert not {"practitioners", "departments", "staff"} & payload.keys()
    assert "Dept-1" not in repr(payload) and "Draft-1" not in repr(payload)
    assert "_server_messages" not in f.local.response
    assert PRACTITIONER not in f.lists
    if availability == "usable":
        assert owner_doctor_profile.lookup(value)["canCreate"] is True
