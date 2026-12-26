from copy import deepcopy
from types import SimpleNamespace

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.dispensing_recipients import pharmacy_recipients


@pytest.fixture
def gateway():
    actor = "doctor@example.test"
    member = "pha@example.test"
    other = "other@example.test"
    roles = {member: ["Stock Manager"], other: ["Stock Manager"]}
    fresh_roles = {member: ("Stock Manager",), other: ("Stock Manager",)}
    company = SimpleNamespace(doctype="Company", name="A")
    group = SimpleNamespace(
        doctype="User Group",
        name="Pharmacy A",
        user_group_members=[SimpleNamespace(user=member)],
    )
    docs = {
        ("Company", "A"): company,
        ("User Group", "Pharmacy A"): group,
        ("User", member): SimpleNamespace(
            doctype="User", name=member, enabled=1, user_type="System User",
        ),
        ("User", other): SimpleNamespace(
            doctype="User", name=other, enabled=1, user_type="System User",
        ),
    }
    grants = {
        ("User Group", "Pharmacy A", "read", actor),
        ("User", member, "select", actor),
        ("User", other, "select", actor),
        ("Company", "A", "select", member),
        ("Company", "A", "select", other),
    }
    fields = {
        ("User Group", ("user_group_members",), None),
        ("User Group Member", ("user",), "User Group"),
    }
    settings = {
        "clinic_ui_dispensing_pharmacy_groups": {"A": "Pharmacy A"},
        "clinic_ui_production_role_map": {"DOC": ["Physician"], "PHA": ["Stock Manager"]},
    }

    def has_permission(doctype, *, ptype, doc, user, print_logs=False):
        return (
            any(doc is source[doctype, doc.name] for source in (docs, current_docs))
            and (doctype, doc.name, ptype, user) in grants
        )

    current_docs = deepcopy(docs)
    current_roles = {user: [(role,) for role in names] for user, names in fresh_roles.items()}

    def get_doc(doctype, name, *, for_update=False):
        return (current_docs if for_update else docs)[doctype, name]

    def get_values(doctype, filters, fieldname, *, order_by, for_update, cache):
        assert doctype == "Has Role" and fieldname == "role"
        user = filters["parent"]
        assert filters == {"parent": user, "parenttype": "User", "parentfield": "roles"}
        assert order_by == "name asc" and for_update is True and cache is False
        return current_roles[user]

    frappe = SimpleNamespace(
        session=SimpleNamespace(user=actor),
        get_doc=get_doc,
        db=SimpleNamespace(get_values=get_values),
        get_meta=lambda doctype: doctype,
        get_roles=roles.__getitem__,
        permissions=SimpleNamespace(has_permission=has_permission),
    )
    return SimpleNamespace(
        frappe=frappe,
        setting=settings.get,
        fresh_user_roles=fresh_roles.get,
        _fields_readable=lambda meta, names, parenttype=None: (meta, names, parenttype) in fields,
        settings=settings,
        group=group,
        docs=docs,
        grants=grants,
        fields=fields,
        fresh_roles=fresh_roles,
        roles=roles,
        current_docs=current_docs,
        current_roles=current_roles,
    )


def test_named_members_only(gateway):
    # No Doctor User read, Pharmacy Company read, or direct User Permission rows.
    assert pharmacy_recipients(gateway, "A") == ("pha@example.test",)


def test_exact_group_members_are_sorted(gateway):
    gateway.group.user_group_members.append(SimpleNamespace(user="other@example.test"))
    assert pharmacy_recipients(gateway, "A") == ("other@example.test", "pha@example.test")


@pytest.mark.parametrize("bindings", [
    None,
    {"a": "Pharmacy A"},
    {"B": "Pharmacy A"},
    {"A": ["Pharmacy A"]},
    {"A": "pharmacy a"},
    {"A": "Pharmacy A", "B": "Pharmacy A"},
])
def test_missing_invalid_or_reused_binding_is_unavailable(gateway, bindings):
    gateway.settings["clinic_ui_dispensing_pharmacy_groups"] = bindings
    with pytest.raises(LinkedEncounterError):
        pharmacy_recipients(gateway, "A")


def test_unreadable_group_is_unavailable(gateway):
    gateway.grants.remove(("User Group", "Pharmacy A", "read", "doctor@example.test"))
    with pytest.raises(LinkedEncounterError):
        pharmacy_recipients(gateway, "A")


def test_unreadable_child_field_is_unavailable(gateway):
    gateway.fields.remove(("User Group Member", ("user",), "User Group"))
    with pytest.raises(LinkedEncounterError):
        pharmacy_recipients(gateway, "A")


@pytest.mark.parametrize("members", [
    [],
    ["pha@example.test", "pha@example.test"],
    ["pha@example.test", None],
    ["pha@example.test", "missing@example.test"],
])
def test_empty_duplicate_or_partial_group_is_unavailable(gateway, members):
    gateway.group.user_group_members = [SimpleNamespace(user=user) for user in members]
    with pytest.raises(LinkedEncounterError):
        pharmacy_recipients(gateway, "A")


@pytest.mark.parametrize("reason", [
    "disabled", "website user", "wrong workspace", "wrong company", "unselectable user",
])
def test_ineligible_member_blocks_entire_roster(gateway, reason):
    member = "other@example.test"
    gateway.group.user_group_members.append(SimpleNamespace(user=member))
    if reason == "disabled":
        gateway.docs["User", member].enabled = 0
    elif reason == "website user":
        gateway.docs["User", member].user_type = "Website User"
    elif reason == "wrong workspace":
        gateway.roles[member] = ["Physician"]
        gateway.fresh_roles[member] = ("Physician",)
    elif reason == "wrong company":
        gateway.grants.remove(("Company", "A", "select", member))
        gateway.grants.add(("Company", "B", "select", member))
    else:
        gateway.grants.remove(("User", member, "select", "doctor@example.test"))
    with pytest.raises(LinkedEncounterError):
        pharmacy_recipients(gateway, "A")


def test_named_pharmacy_member_can_have_another_workspace(gateway):
    member = "pha@example.test"
    gateway.roles[member].append("Physician")
    gateway.fresh_roles[member] = ("Stock Manager", "Physician")
    assert pharmacy_recipients(gateway, "A") == ("pha@example.test",)


@pytest.mark.parametrize("fresh_roles", [("Physician",), None])
def test_cached_pha_role_does_not_override_fresh_roles(gateway, fresh_roles):
    gateway.fresh_roles["pha@example.test"] = fresh_roles
    with pytest.raises(LinkedEncounterError):
        pharmacy_recipients(gateway, "A")


def test_stock_manager_does_not_replace_missing_pha_mapping(gateway):
    gateway.settings["clinic_ui_production_role_map"] = {"DOC": ["Physician"]}
    with pytest.raises(LinkedEncounterError):
        pharmacy_recipients(gateway, "A")


def test_locked_roster_comes_from_current_group_children(gateway):
    gateway.current_docs["User Group", "Pharmacy A"].user_group_members.append(
        SimpleNamespace(user="other@example.test"),
    )
    assert pharmacy_recipients(gateway, "A") == ("pha@example.test",)
    assert pharmacy_recipients(gateway, "A", for_update=True) == (
        "other@example.test", "pha@example.test",
    )


def test_locked_roster_accepts_matching_multi_workspace_role_sets(gateway):
    member = "pha@example.test"
    gateway.roles[member] = ["All", "Physician", "Stock Manager", "Desk User"]
    gateway.current_roles[member] = [("Stock Manager",), ("Physician",)]
    assert pharmacy_recipients(gateway, "A", for_update=True) == (member,)


@pytest.mark.parametrize("cause", [
    "group_name", "empty_group", "duplicate_member", "user_name", "disabled", "user_type",
    "revoked_role", "revoked_company_selector", "ambiguous_role", "company_name",
    "company_select", "user_select", "group_read", "group_field", "child_field",
])
def test_locked_roster_refuses_entire_group_if_current_eligibility_fails(gateway, cause):
    user = "pha@example.test"
    doctor = "doctor@example.test"
    group = gateway.current_docs["User Group", "Pharmacy A"]
    account = gateway.current_docs["User", user]
    if cause == "group_name":
        group.name = "Pharmacy B"
    elif cause == "empty_group":
        group.user_group_members = []
    elif cause == "duplicate_member":
        group.user_group_members *= 2
    elif cause == "user_name":
        account.name = "PHA@example.test"
    elif cause == "disabled":
        account.enabled = 0
    elif cause == "user_type":
        account.user_type = "Website User"
    elif cause == "revoked_role":
        gateway.current_roles[user] = [("Physician",)]
    elif cause == "revoked_company_selector":
        gateway.roles[user].append("Company Selector")
    elif cause == "ambiguous_role":
        gateway.current_roles[user].append(())
    elif cause == "company_name":
        gateway.current_docs["Company", "A"].name = "B"
    elif cause == "company_select":
        gateway.grants.remove(("Company", "A", "select", user))
    elif cause == "user_select":
        gateway.grants.remove(("User", user, "select", doctor))
    elif cause == "group_read":
        gateway.grants.remove(("User Group", "Pharmacy A", "read", doctor))
    elif cause == "group_field":
        gateway.fields.remove(("User Group", ("user_group_members",), None))
    else:
        gateway.fields.remove(("User Group Member", ("user",), "User Group"))
    with pytest.raises(LinkedEncounterError):
        pharmacy_recipients(gateway, "A", for_update=True)
