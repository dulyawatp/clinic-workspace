from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest

from clinic_ui.runtime import payment_settings as settings


MODE = "Mode of Payment"
CHILD = "Mode of Payment Account"
MODIFIED = "2026-12-22 10:00:00.123456"
SAVED = "2026-12-22 10:00:01.123456"


class Denied(Exception):
    pass


class Missing(Exception):
    pass


class Doc(dict):
    __getattr__ = dict.__getitem__
    __setattr__ = dict.__setitem__

    def append(self, field, values):
        row = Doc(values, name="new-row", doctype=CHILD, parent=self.name,
                  parenttype=MODE, parentfield=field)
        self[field].append(row)
        return row

    def __deepcopy__(self, memo):
        return Doc(deepcopy(dict(self), memo))


class Native:
    PermissionError = Denied
    DoesNotExistError = Missing
    session = SimpleNamespace(user="settings@example.test")

    def __init__(self):
        self.docs = {}
        self.locked = []
        self.permission_locks = []
        self.writes = []
        self.hidden = set()
        self.denied = set()
        self.restricted = set()
        self.unreadable = set()
        self.masked = set()
        self.discard_mapping = False
        self.db = SimpleNamespace(exists=self._exists)
        self.add("Company", "Clinic", default_currency="THB", is_group=0)
        self.add(MODE, "Cash", mode_of_payment="Cash", type="Cash", enabled=1,
                 modified=datetime.fromisoformat(MODIFIED), accounts=[])
        self.add(MODE, "Credit Card", mode_of_payment="Credit Card", type="Bank",
                 enabled=0, modified=datetime.fromisoformat(MODIFIED), accounts=[])
        self.docs[MODE, "Cash"].append("accounts", {"company": "Another", "default_account": "Other"})
        self.docs[MODE, "Cash"].append("accounts", {"company": "Clinic", "default_account": "Old"})
        self.account("Old")
        self.account("Till")
        self.account("Cash Group", is_group=1)
        self.account("Bank", account_type="Bank")
        self.account("Bank Group", account_type="Bank", is_group=1)

    def add(self, doctype, name, **fields):
        self.docs[doctype, name] = Doc(doctype=doctype, name=name, **fields)

    def _exists(self, doctype, filters):
        assert doctype == "Company" and set(filters) == {"parent_company"}
        return next((name for (table, name), doc in self.docs.items() if table == doctype
                     and all(doc.get(field) == value for field, value in filters.items())), None)

    def account(self, name, **changes):
        fields = dict(company="Clinic", root_type="Asset", account_type="Cash",
                      account_currency="THB", disabled=0, is_group=0)
        self.add("Account", name, **(fields | changes))

    def get_doc(self, doctype, name=None, *, for_update=False):
        if isinstance(doctype, dict):
            doc = Doc(doctype)
            doc.insert = lambda: self._insert(doc)
            return doc
        if for_update:
            self.locked.append((doctype, name))
        try:
            doc = deepcopy(self.docs[doctype, name])
        except KeyError:
            raise Missing(name) from None
        if doctype in (MODE, "Bank Account"):
            doc.save = lambda: self._save(doc)
        return doc

    def has_permission(self, doctype, ptype, *, doc=None, parent_doctype=None, user):
        if doctype == CHILD:
            assert parent_doctype == MODE
        return (doctype, ptype, None) not in self.denied and (
            doc is None or (doctype, ptype, doc.get("name")) not in self.denied
        )

    def get_meta(self, doctype):
        return SimpleNamespace(
            get_permlevel_access=lambda ptype, parenttype=None, user=None: [0, 2] if ptype == "read" else [0, 3],
            get_masked_fields=lambda parenttype=None: [
                SimpleNamespace(fieldname=field) for table, field in self.masked if table == doctype
            ],
            get_field=lambda field: SimpleNamespace(
                permlevel=2 if (doctype, field) in self.restricted
                else 3 if (doctype, field) in self.unreadable else 0,
                fieldtype="Table" if field == "accounts" else None,
                options=CHILD if field == "accounts" else None,
            ),
        )

    def get_list(self, doctype, *, filters, fields, order_by, limit_start, limit_page_length, run=True):
        assert order_by == "name asc"
        def matches(value, rule):
            if isinstance(rule, list):
                assert rule[0] == "in"
                return value in rule[1]
            return str(value).casefold() == str(rule).casefold()

        rows = [{field: doc.get(field) for field in fields}
                for (table, name), doc in sorted(self.docs.items())
                if table == doctype and name not in self.hidden
                and all(matches(doc.get(key), value) for key, value in filters.items())]
        page = rows[limit_start:limit_start + limit_page_length]
        if run:
            return page

        def lock():
            self.permission_locks.append((doctype, filters))
            return SimpleNamespace(run=lambda *, as_dict: page)

        return SimpleNamespace(for_update=lock)

    def _insert(self, doc):
        self.writes.append("insert")
        if doc.doctype == "Account":
            doc.name = f"{doc.account_name} - C"
            doc.root_type = "Asset"
        elif doc.doctype == "Bank":
            doc.name = doc.bank_name
        else:
            doc.name = f"{doc.account_name} - {doc.bank}"
        doc.modified = datetime.fromisoformat(SAVED)
        self.docs[doc.doctype, doc.name] = Doc(doc)
        return doc

    def _save(self, doc):
        self.writes.append("save")
        assert (doc.doctype, doc.name) in self.locked
        doc.modified = datetime.fromisoformat(SAVED)
        persisted = deepcopy(doc)
        if self.discard_mapping:
            persisted.accounts = self.docs[MODE, doc.name].accounts
        self.docs[doc.doctype, doc.name] = persisted
        return doc


@pytest.fixture
def gateway():
    return SimpleNamespace(frappe=Native())


def test_options_return_only_eligible_visible_company_accounts(gateway):
    frappe = gateway.frappe
    for name, fields in (
        ("Foreign", {"company": "Another"}), ("Lookalike", {"company": "clinic"}),
        ("Wrong currency", {"account_currency": "USD"}), ("Disabled", {"disabled": 1}),
        ("Liability", {"root_type": "Liability"}), ("Hidden", {}),
    ):
        frappe.account(name, **fields)
    frappe.hidden.add("Hidden")

    assert settings.options(gateway, "Clinic") == {
        "company": "Clinic", "currency": "THB", "methods": [
            {"mode": "Cash", "type": "Cash", "enabled": True, "modified": MODIFIED,
             "account": "Old", "accounts": ["Old", "Till"], "parents": ["Cash Group"],
             "can_create": True, "can_write": True},
            {"mode": "Credit Card", "type": "Bank", "enabled": False, "modified": MODIFIED,
             "account": None, "accounts": ["Bank"], "parents": ["Bank Group"],
             "can_create": False, "can_write": False},
        ],
    }


def test_options_denies_unreadable_existing_mapping(gateway):
    gateway.frappe.hidden.add("Old")

    with pytest.raises(Denied):
        settings.options(gateway, "Clinic")


def test_options_rejects_ineligible_existing_mapping(gateway):
    gateway.frappe.account("Old", disabled=1)

    with pytest.raises(ValueError):
        settings.options(gateway, "Clinic")


def test_options_do_not_offer_creation_if_account_readback_fields_are_denied(gateway):
    gateway.frappe.unreadable.add(("Account", "account_name"))

    method = settings.options(gateway, "Clinic")["methods"][0]

    assert method["can_create"] is False
    assert method["can_write"] is True
    assert method["accounts"] == ["Old", "Till"]


@pytest.fixture(params=["group", "hidden child"])
def company_with_descendant_risk(gateway, request):
    frappe = gateway.frappe
    if request.param == "group":
        frappe.docs["Company", "Clinic"].is_group = 1
    else:
        frappe.add("Company", "Subsidiary", default_currency="THB", is_group=0, parent_company="Clinic")
        frappe.denied.add(("Company", "read", "Subsidiary"))
    return gateway


def test_options_disables_creation_only_for_company_with_descendant_risk(company_with_descendant_risk):
    method = settings.options(company_with_descendant_risk, "Clinic")["methods"][0]

    assert method["can_create"] is False
    assert method["can_write"] is True
    assert method["accounts"] == ["Old", "Till"]


def test_save_rechecks_company_and_rejects_creation_without_writes(company_with_descendant_risk):
    gateway = company_with_descendant_risk
    with pytest.raises(ValueError):
        settings.save_settings(gateway, "Clinic", dict(
            company="Clinic", mode="Cash", modified=MODIFIED, parent="Cash Group", account_name="Spare",
        ))
    assert gateway.frappe.writes == []


def test_save_links_existing_account_for_company_with_descendant_risk(company_with_descendant_risk):
    gateway = company_with_descendant_risk
    result = settings.save_settings(gateway, "Clinic", dict(
        company="Clinic", mode="Cash", modified=MODIFIED, account="Till",
    ))

    assert result["account"] == "Till"
    assert result["created"] is False
    assert gateway.frappe.writes == ["save"]


def test_frozen_default_is_visible_but_can_only_be_replaced(gateway):
    gateway.frappe.docs["Account", "Old"].freeze_account = "Yes"
    method = settings.options(gateway, "Clinic")["methods"][0]
    assert method["account"] == "Old" and method["accounts"] == ["Till"]
    result = settings.save_settings(gateway, "Clinic", dict(
        company="Clinic", mode="Cash", modified=MODIFIED, account="Till",
    ))
    assert result["account"] == "Till"


def test_save_links_existing_account_and_preserves_foreign_row(gateway):
    frappe = gateway.frappe
    foreign = deepcopy(frappe.docs[MODE, "Cash"].accounts[0])

    assert settings.save_settings(gateway, "Clinic", dict(
        company="Clinic", mode="Cash", modified=MODIFIED, account="Till",
    )) == {"company": "Clinic", "mode": "Cash", "account": "Till", "modified": SAVED, "created": False}
    rows = frappe.docs[MODE, "Cash"].accounts
    assert rows[0] == foreign
    assert [(row.company, row.default_account) for row in rows] == [("Another", "Other"), ("Clinic", "Till")]
    assert frappe.writes == ["save"]


def test_save_creates_ledger_then_appends_mapping(gateway):
    frappe = gateway.frappe
    frappe.docs[MODE, "Credit Card"].enabled = 1

    assert settings.save_settings(gateway, "Clinic", dict(
        company="Clinic", mode="Credit Card", modified=MODIFIED,
        parent="Bank Group", account_name="Card Clearing",
    )) == {"company": "Clinic", "mode": "Credit Card", "account": "Card Clearing - C",
           "modified": SAVED, "created": True}
    account = frappe.docs["Account", "Card Clearing - C"]
    assert (account.company, account.parent_account, account.account_type,
            account.account_currency, account.is_group) == ("Clinic", "Bank Group", "Bank", "THB", 0)
    assert frappe.docs[MODE, "Credit Card"].accounts[0].default_account == account.name
    assert frappe.writes == ["insert", "save"]


def test_save_cannot_replace_unreadable_existing_mapping(gateway):
    gateway.frappe.hidden.add("Old")

    with pytest.raises(Denied):
        settings.save_settings(gateway, "Clinic", dict(
            company="Clinic", mode="Cash", modified=MODIFIED, account="Till",
        ))
    assert gateway.frappe.writes == []


def test_save_cannot_replace_ineligible_existing_mapping(gateway):
    gateway.frappe.account("Old", root_type="Liability")

    with pytest.raises(ValueError):
        settings.save_settings(gateway, "Clinic", dict(
            company="Clinic", mode="Cash", modified=MODIFIED, account="Till",
        ))
    assert gateway.frappe.writes == []


def test_disabled_mode_cannot_be_configured(gateway):
    with pytest.raises(ValueError):
        settings.save_settings(gateway, "Clinic", dict(
            company="Clinic", mode="Credit Card", modified=MODIFIED, account="Bank",
        ))
    assert gateway.frappe.writes == []
    assert gateway.frappe.docs[MODE, "Credit Card"].accounts == []


def test_save_rejects_stale_creation_without_writes(gateway):
    with pytest.raises(settings.StaleSettings):
        settings.save_settings(gateway, "Clinic", dict(
            company="Clinic", mode="Cash", modified=SAVED, parent="Cash Group", account_name="Spare",
        ))

    assert gateway.frappe.locked == [(MODE, "Cash")]
    assert gateway.frappe.writes == []


@pytest.mark.parametrize("denial", ["mode", "child", "account_create", "account_field", "parent_hidden"])
def test_creation_denial_precedes_insert(gateway, denial):
    frappe = gateway.frappe
    if denial == "mode":
        frappe.denied.add((MODE, "write", "Cash"))
    elif denial == "child":
        frappe.restricted.add((CHILD, "default_account"))
    elif denial == "account_create":
        frappe.denied.add(("Account", "create", None))
    elif denial == "account_field":
        frappe.restricted.add(("Account", "account_currency"))
    else:
        frappe.hidden.add("Cash Group")

    with pytest.raises(Denied):
        settings.save_settings(gateway, "Clinic", dict(
            company="Clinic", mode="Cash", modified=MODIFIED, parent="Cash Group", account_name="Spare",
        ))
    assert frappe.writes == []


def test_masked_child_mapping_is_not_exposed(gateway):
    gateway.frappe.masked.add((CHILD, "default_account"))

    with pytest.raises(Denied):
        settings.options(gateway, "Clinic")


@pytest.mark.parametrize("fields", [
    {"company": "Another"}, {"account_currency": "USD"}, {"root_type": "Liability"},
    {"account_type": "Bank"}, {"is_group": 1}, {"disabled": 1}, {"freeze_account": "Yes"},
])
def test_save_rejects_ineligible_ledger_before_write(gateway, fields):
    gateway.frappe.account("Wrong", **fields)

    with pytest.raises(ValueError):
        settings.save_settings(gateway, "Clinic", dict(
            company="Clinic", mode="Cash", modified=MODIFIED, account="Wrong",
        ))
    assert gateway.frappe.writes == []


def test_save_does_not_acknowledge_unpersisted_mapping(gateway):
    gateway.frappe.discard_mapping = True

    with pytest.raises(ValueError):
        settings.save_settings(gateway, "Clinic", dict(
            company="Clinic", mode="Cash", modified=MODIFIED, account="Till",
        ))


@pytest.fixture
def transfer(gateway):
    frappe = gateway.frappe
    frappe.add("Has Role", "Cashier selector", role="Clinic Cashier Bank Selector",
               parent=frappe.session.user, parenttype="User", parentfield="roles")
    frappe.add(MODE, "Wire Transfer", mode_of_payment="Wire Transfer", type="Bank",
               enabled=1, modified=datetime.fromisoformat(MODIFIED), accounts=[])
    frappe.docs[MODE, "Wire Transfer"].append("accounts", {"company": "Clinic", "default_account": "East"})
    frappe.docs[MODE, "Credit Card"].append("accounts", {"company": "Clinic", "default_account": "Bank"})
    frappe.docs["Account", "Bank"].parent_account = "Bank Group"
    frappe.account("Receiving", account_type="Bank", is_group=1, parent_account="Bank Group")
    frappe.add("Bank", "Synthetic", bank_name="Synthetic", modified=MODIFIED)
    for label in ("East", "West"):
        frappe.account(label, account_type="Bank", parent_account="Receiving", modified=MODIFIED)
        frappe.add("Bank Account", f"{label} - Synthetic", company="Clinic", account=label,
                   bank="Synthetic", account_name=label, is_company_account=1, disabled=0,
                   is_credit_card=0, bank_account_no="123456789", modified=MODIFIED)
        frappe.add("User Permission", f"Scope {label}", user=frappe.session.user, allow="Bank Account",
                   for_value=f"{label} - Synthetic", applicable_for=None)

    def user_permissions(user):
        return {"Bank Account": [{"doc": doc.for_value, "applicable_for": doc.applicable_for}
                                 for (table, _), doc in frappe.docs.items()
                                 if table == "User Permission" and doc.user == user]}

    def doc_permissions(doc, *, user, ptype):
        assert doc.doctype == "Bank Account" and ptype == "select"
        return {"select": int(frappe.has_permission(doc.doctype, ptype, doc=doc, user=user))}

    frappe.permissions = SimpleNamespace(get_user_permissions=user_permissions, get_doc_permissions=doc_permissions)

    def values(doctype, filters, fields, *, for_update, **kwargs):
        if isinstance(filters, str):
            filters = {"name": filters}
        docs = (row for (table, _), doc in frappe.docs.items() if table == MODE for row in doc.accounts
                ) if doctype == CHILD else (doc for (table, _), doc in frappe.docs.items() if table == doctype)
        rows = [{field: doc.get(field) for field in fields}
                for doc in docs if settings._matches(doc, filters)]
        if for_update:
            frappe.locked.append((doctype, filters))
        return rows[:kwargs["limit"]]

    frappe.db.get_values = values
    return gateway


def test_transfer_setup_uses_one_explicit_default_and_two_bank_accounts(transfer):
    from clinic_ui.runtime.finance_publication import transfer_label

    secret = b"test-epoch-secret"
    setup = settings.transfer_setup(transfer, "Clinic", secret)
    assert setup["default_destination"] == "East - Synthetic"
    assert [(row["name"], row["account"]) for row in setup["destinations"]] == [
        ("East - Synthetic", "East"), ("West - Synthetic", "West"),
    ]
    assert setup["destinations"][1]["label"] == f"West - Synthetic · {transfer_label(secret, 'Clinic', 'West')}"
    assert "123456789" not in str(setup)


def test_transfer_setup_denies_missing_native_bank_account_rights(transfer):
    transfer.frappe.denied.add(("Bank Account", "read", None))
    with pytest.raises(Denied):
        settings.transfer_setup(transfer, "Clinic")


def test_transfer_mapping_verifies_native_readback_and_rejects_stale_save(transfer):
    setup = settings.transfer_setup(transfer, "Clinic")
    payload = dict(company="Clinic", revision=setup["revision"], action="set_default",
                   destination="West - Synthetic")
    assert settings.save_transfer_setup(transfer, "Clinic", payload)["default_destination"] == "West - Synthetic"
    with pytest.raises(settings.StaleSettings):
        settings.save_transfer_setup(transfer, "Clinic", payload)
    assert transfer.frappe.writes == ["save"]


def test_create_transfer_group_ledger_bank_and_link_without_changing_default(transfer):
    def save(action, **fields):
        previous = settings.transfer_setup(transfer, "Clinic")
        return settings.save_transfer_setup(
            transfer, "Clinic", dict(company="Clinic", revision=previous["revision"], action=action, **fields),
        )
    assert "Deposits - C" in save("create_group", account_name="Deposits", parent="Bank Group")["groups"]
    assert {"name": "North - C", "parent": "Deposits - C"} in save(
        "create_ledger", account_name="North", parent="Deposits - C",
    )["ledgers"]
    assert "Synthetic Other" in save("create_bank", bank_name="Synthetic Other")["banks"]
    linked = save("create_destination", account="North - C", bank="Synthetic Other", account_name="North")
    assert linked["default_destination"] == "East - Synthetic"
    assert any(item["name"] == "North - Synthetic Other" for item in linked["destinations"])
    assert transfer.frappe.writes == ["insert", "insert", "insert", "insert"]


def test_bank_account_write_changes_only_nondefault_destination(transfer):
    setup = settings.transfer_setup(transfer, "Clinic")
    payload = dict(company="Clinic", revision=setup["revision"], action="set_destination_enabled", enabled=False)
    with pytest.raises(ValueError):
        settings.save_transfer_setup(transfer, "Clinic", dict(payload, destination="East - Synthetic"))
    assert transfer.frappe.writes == []
    result = settings.save_transfer_setup(transfer, "Clinic", dict(payload, destination="West - Synthetic"))
    assert result["default_destination"] == "East - Synthetic"
    assert result["destinations"][1]["enabled"] is False


def test_transfer_resolver_rechecks_choice_under_native_locks(transfer):
    from clinic_ui.runtime import transfer_destinations

    options = transfer_destinations.destinations(transfer, "Clinic")
    assert [row["name"] for row in options] == ["East - Synthetic", "West - Synthetic"]
    assert all(set(row) == {"name", "label", "revision"} for row in options)
    assert "123456789" not in str(options)
    selected = options[1]
    native = transfer_destinations.resolve_destination(transfer, "Clinic", selected["name"], selected["revision"])
    assert (native.name, native.account) == ("West - Synthetic", "West")
    assert ("Bank Account", selected["name"]) in transfer.frappe.locked
    assert ("Bank Account", {"company": "Clinic", "name": selected["name"]}) in transfer.frappe.permission_locks
    assert (MODE, {"name": "Wire Transfer"}) in transfer.frappe.locked
    assert (CHILD, {"parent": "Wire Transfer", "parenttype": MODE,
                    "parentfield": "accounts", "company": "Clinic"}) in transfer.frappe.locked
    transfer.frappe.docs[MODE, "Wire Transfer"].accounts[0].default_account = "West"
    with pytest.raises(transfer_destinations.FinanceTargetNotEligible):
        transfer_destinations.resolve_destination(transfer, "Clinic", selected["name"], selected["revision"])


def test_cas_native_select_is_enough_without_broad_master_reads(transfer):
    from clinic_ui.runtime import transfer_destinations

    transfer.frappe.denied.update((table, "read", None) for table in ("Bank Account", "Bank", "Account", MODE))
    options = transfer_destinations.destinations(transfer, "Clinic")
    assert len(options) == 2
    choice = options[0]
    assert transfer_destinations.resolve_destination(transfer, "Clinic", choice["name"], choice["revision"]).name == choice["name"]


def test_cas_native_select_without_explicit_scope_cannot_offer_or_resolve(transfer):
    from clinic_ui.runtime import transfer_destinations

    frappe = transfer.frappe
    choice = transfer_destinations.destinations(transfer, "Clinic")[0]
    del frappe.docs["User Permission", "Scope East"]
    del frappe.docs["User Permission", "Scope West"]
    # Native selection remains available when strict User Permissions is off.
    assert transfer_destinations.destinations(transfer, "Clinic") == []
    with pytest.raises(transfer_destinations.FinanceTargetNotEligible):
        transfer_destinations.resolve_destination(transfer, "Clinic", choice["name"], choice["revision"])


def test_cas_scope_must_match_account_and_bank_account_doctype(transfer):
    from clinic_ui.runtime import transfer_destinations

    frappe = transfer.frappe
    east, west = transfer_destinations.destinations(transfer, "Clinic")
    frappe.docs["User Permission", "Scope East"].applicable_for = "Bank Account"
    frappe.docs["User Permission", "Scope West"].applicable_for = "Payment Entry"
    frappe.add("User Permission", "Other cashier scope", user="other@example.test", allow="Bank Account",
               for_value=west["name"], applicable_for=None)
    assert transfer_destinations.destinations(transfer, "Clinic") == [east]
    with pytest.raises(transfer_destinations.FinanceTargetNotEligible):
        transfer_destinations.resolve_destination(transfer, "Clinic", west["name"], west["revision"])


def test_cas_resolver_refuses_deleted_rule_despite_warm_native_permission_cache(transfer):
    from clinic_ui.runtime import transfer_destinations

    frappe = transfer.frappe
    choice = transfer_destinations.destinations(transfer, "Clinic")[0]
    cached = frappe.permissions.get_user_permissions(frappe.session.user)
    frappe.permissions.get_user_permissions = lambda user: cached
    del frappe.docs["User Permission", "Scope East"]
    assert all(row["name"] != choice["name"] for row in transfer_destinations.destinations(transfer, "Clinic"))
    with pytest.raises(transfer_destinations.FinanceTargetNotEligible):
        transfer_destinations.resolve_destination(transfer, "Clinic", choice["name"], choice["revision"])
    assert ("User Permission", {"user": frappe.session.user, "allow": "Bank Account",
                                 "for_value": choice["name"]}) in frappe.locked


@pytest.mark.parametrize("other_select", [False, True])
def test_cas_declines_revoked_selector_role_even_with_inherited_access(transfer, other_select):
    from clinic_ui.runtime import transfer_destinations

    frappe = transfer.frappe
    choice = transfer_destinations.destinations(transfer, "Clinic")[0]
    del frappe.docs["Has Role", "Cashier selector"]
    # Retain another role's read, and optionally its Select, after revocation.
    if not other_select:
        frappe.denied.add(("Bank Account", "select", None))
    assert transfer_destinations.destinations(transfer, "Clinic") == []
    with pytest.raises(transfer_destinations.FinanceTargetNotEligible):
        transfer_destinations.resolve_destination(transfer, "Clinic", choice["name"], choice["revision"])
    assert ("Has Role", {"parent": frappe.session.user, "parenttype": "User", "parentfield": "roles",
                           "role": "Clinic Cashier Bank Selector"}) in frappe.locked


def test_cas_requires_direct_user_role_not_role_profile_membership(transfer):
    from clinic_ui.runtime import transfer_destinations

    transfer.frappe.docs["Has Role", "Cashier selector"].parenttype = "Role Profile"
    assert transfer_destinations.destinations(transfer, "Clinic") == []


def test_cas_select_must_be_explicit_despite_native_read_to_select_fallback(transfer):
    from clinic_ui.runtime import transfer_destinations

    choice = transfer_destinations.destinations(transfer, "Clinic")[0]
    # has_permission("select") can still be true because native Read implies
    # Select; the native raw document flags reveal no explicit Select grant.
    transfer.frappe.permissions.get_doc_permissions = lambda *a, **kw: {"read": 1, "select": 0}
    assert transfer_destinations.destinations(transfer, "Clinic") == []
    with pytest.raises(transfer_destinations.FinanceTargetNotEligible):
        transfer_destinations.resolve_destination(transfer, "Clinic", choice["name"], choice["revision"])


@pytest.mark.parametrize("case", ["no_default", "duplicate", "card", "foreign", "frozen", "permission", "query", "numeric"])
def test_transfer_choices_fail_closed_for_ineligible_bank_account(transfer, case):
    from clinic_ui.runtime import transfer_destinations

    frappe = transfer.frappe
    if case == "no_default":
        frappe.docs[MODE, "Wire Transfer"].accounts.clear()
    elif case == "duplicate":
        frappe.add("Bank Account", "Duplicate", **{
            key: val for key, val in frappe.docs["Bank Account", "West - Synthetic"].items()
            if key not in ("doctype", "name")
        })
        frappe.hidden.add("Duplicate")
    elif case == "card":
        frappe.docs[MODE, "Credit Card"].accounts[0].default_account = "West"
    elif case == "foreign":
        frappe.docs["Account", "West"].company = "Another"
    elif case == "frozen":
        frappe.docs["Account", "West"].freeze_account = "Yes"
    elif case == "permission":
        frappe.denied.update({("Bank Account", right, "West - Synthetic") for right in ("read", "select")})
    elif case == "query":
        frappe.hidden.add("West - Synthetic")
    else:
        frappe.docs["Bank Account", "West - Synthetic"].account_name = "123456789"
    options = transfer_destinations.destinations(transfer, "Clinic")
    assert [row["name"] for row in options] == ([] if case in ("no_default", "card") else ["East - Synthetic"])
