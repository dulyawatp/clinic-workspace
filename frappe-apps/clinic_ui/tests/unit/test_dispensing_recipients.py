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
        return doc is docs[(doctype, doc.name)] and (doctype, doc.name, ptype, user) in grants

    frappe = SimpleNamespace(
        session=SimpleNamespace(user=actor),
        get_doc=lambda doctype, name: docs[(doctype, name)],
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
