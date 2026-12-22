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
        if doctype == MODE:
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

    def get_list(self, doctype, *, filters, fields, order_by, limit_start, limit_page_length):
        assert doctype == "Account" and order_by == "name asc"
        rows = [{field: doc.get(field) for field in fields}
                for (table, name), doc in sorted(self.docs.items())
                if table == doctype and name not in self.hidden
                and all(str(doc.get(key)).casefold() == str(value).casefold()
                        for key, value in filters.items())]
        return rows[limit_start:limit_start + limit_page_length]

    def _insert(self, doc):
        self.writes.append("insert")
        doc.name = f"{doc.account_name} - C"
        self.docs["Account", doc.name] = Doc(doc, root_type="Asset")
        return doc

    def _save(self, doc):
        self.writes.append("save")
        assert (MODE, doc.name) in self.locked
        doc.modified = datetime.fromisoformat(SAVED)
        persisted = deepcopy(doc)
        if self.discard_mapping:
            persisted.accounts = self.docs[MODE, doc.name].accounts
        self.docs[MODE, doc.name] = persisted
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
