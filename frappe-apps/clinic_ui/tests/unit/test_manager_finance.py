from collections import defaultdict
from copy import deepcopy
from types import SimpleNamespace

import pytest


SI = "Sales Invoice"
PE = "Payment Entry"
REF = "Payment Entry Reference"
ITEM = "Sales Invoice Item"
DATE = "2026-12-22"
EARLIER = "2026-12-21"
COMPANY = "Clinic"
MARLEY_SI_EXTENSION = "healthcare.healthcare.custom_doctype.sales_invoice.SalesInvoiceMixin"


class Meta:
    istable = False
    issingle = False
    is_virtual = False

    def __init__(self, name):
        self.name = name
        self.istable = name in (REF, ITEM)
        self.links = {"company": "Company"} if name in (SI, PE) else {}
        if name == PE:
            self.links["mode_of_payment"] = "Mode of Payment"
            self.links.update(paid_to="Account", bank_account="Bank Account")
        self.tables = {"items": ITEM} if name == SI else {"references": REF} if name == PE else {}

    def get_field(self, field):
        return SimpleNamespace(
            fieldtype="Table" if field in self.tables else "Link" if field in self.links else "Data",
            options=self.tables.get(field) or self.links.get(field),
            fieldname=field, permlevel=0, is_virtual=0, ignore_user_permissions=0,
        )

    def get_link_fields(self):
        return [self.get_field(field) for field in self.links]

    def get_table_fields(self, include_computed=False):
        return [self.get_field(field) for field in self.tables]


class Native:
    class PermissionError(Exception):
        pass

    class DoesNotExistError(Exception):
        pass

    def __init__(self):
        self.session = SimpleNamespace(user="cashier")
        self.flags = SimpleNamespace(mute_messages=False)
        self.permissions = self
        self.db = self
        self.client_cache = self
        self.docs = defaultdict(dict)
        self.metas = {}
        self.roles = {}
        self.denied = set()
        self.doc_denied = set()
        self.field_denied = {}
        self.user_rules = {}
        self.hooks = {}
        self.scripts = set()
        self.cached_scripts = None
        self.list_calls = []
        self.doc_calls = []
        self.add("Company", COMPANY, is_group=0, default_currency="THB")

    def add(self, doctype, name, **fields):
        doc = dict(doctype=doctype, name=name, **fields)
        self.docs[doctype][name] = doc
        return doc

    def get_meta(self, doctype):
        return self.metas.setdefault(doctype, Meta(doctype))

    def get_role_permissions(self, meta, *, user, is_owner):
        assert user == self.session.user and is_owner is False
        return self.roles.get(meta.name, {"read": 1, "if_owner": {}})

    def get_user_permissions(self, user):
        assert user == self.session.user
        return self.user_rules

    def get_allowed_docs_for_doctype(self, rules, doctype):
        return [rule.get("doc") for rule in rules
                if not rule.get("applicable_for") or rule["applicable_for"] == doctype]

    def get_hooks(self, key, default=None):
        return self.hooks.get(key, default)

    def get_doc_hooks(self):
        return self.hooks.get("doc_events", {})

    def get_value(self, key):
        assert key == "server_script_map"
        return self.cached_scripts

    def exists(self, doctype, filters):
        assert doctype == "Server Script" and filters["disabled"] == 0
        return (filters["reference_doctype"], filters["script_type"], filters.get("doctype_event")) in self.scripts

    def has_permission(self, doctype, *, ptype, user, ignore_share_permissions, doc=None):
        assert ptype == "read" and user == self.session.user and ignore_share_permissions
        return doctype not in self.denied and (doctype, doc and doc["name"]) not in self.doc_denied

    def get_doc(self, doctype, name):
        self.doc_calls.append((doctype, name))
        try:
            return deepcopy(self.docs[doctype][name])
        except KeyError:
            raise self.DoesNotExistError from None

    def get_list(self, doctype, *, filters, pluck, order_by, limit_page_length):
        assert doctype in (SI, PE) and pluck == "name" and order_by == "name asc"
        self.list_calls.append((doctype, filters.copy()))

        def matches(doc, key, value):
            if isinstance(value, list):
                op, operand = value
                return operand[0] <= doc[key] <= operand[1] if op == "between" else doc[key] > operand
            return doc[key] == value

        return sorted(name for name, doc in self.docs[doctype].items() if all(
            matches(doc, key, value) for key, value in filters.items()
        ))[:limit_page_length]

    def _fields_readable(self, meta, fields, parenttype=None):
        assert parenttype == (PE if meta.name == REF else SI if meta.name == ITEM else None)
        return not set(fields).intersection(self.field_denied.get(meta.name, ()))


def child(doctype, parenttype, parent, parentfield, **fields):
    return dict(doctype=doctype, parenttype=parenttype, parent=parent, parentfield=parentfield,
                docstatus=1, **fields)


def invoice(native, name="inv", day=DATE, amount="10.10", outstanding="0", **kwargs):
    return native.add(SI, name, **dict(
        dict(company=COMPANY, posting_date=day, docstatus=1, currency="THB", party_account_currency="THB",
             conversion_rate=1, grand_total=amount, rounded_total=amount, outstanding_amount=outstanding,
             is_opening="No",
             items=[child(ITEM, SI, name, "items", reference_dt="Patient Appointment",
                          reference_dn="private-appointment", amount=amount)]), **kwargs))


def payment(native, name="receipt", day=DATE, allocations=(("inv", "10.10"),), **kwargs):
    return native.add(PE, name, **dict(
        dict(company=COMPANY, posting_date=day, docstatus=1, payment_type="Receive", party_type="Customer",
             mode_of_payment="Cash", paid_from_account_currency="THB", paid_to_account_currency="THB",
             source_exchange_rate=1, target_exchange_rate=1, paid_amount="10.10", received_amount="10.10",
             is_opening="No",
             references=[child(REF, PE, name, "references", reference_doctype=SI,
                               reference_name=inv, allocated_amount=amount) for inv, amount in allocations]),
        **kwargs))


def collect(native, start=DATE, end=DATE, company=COMPANY):
    from clinic_ui.runtime.manager_finance import collect_summary

    return collect_summary(SimpleNamespace(frappe=native, _fields_readable=native._fields_readable),
                           company, start, end, label_secret=b"opaque revision secret")


@pytest.mark.parametrize("restriction", [
    "share_only", "owner_only", "native_read", "document", "field", "child_field", "actor",
    "user_permission", "company_permission", "other_company_link", "child_company_link",
    "query_hook", "document_hook", "wildcard_hook", "extra_extension", "live_script", "cached_script",
])
def test_restricted_publisher_cannot_publish_company_totals(restriction):
    from clinic_ui.runtime.manager_finance import FinanceSummaryUnavailable

    native = Native()
    invoice(native)
    payment(native)
    if restriction == "share_only":
        native.roles[SI] = {"read": 0, "if_owner": {}}
    elif restriction == "owner_only":
        native.roles[SI] = {"read": 1, "if_owner": {"read": 0}}
    elif restriction == "native_read":
        native.denied.add(PE)
    elif restriction == "document":
        native.doc_denied.add((SI, "inv"))
    elif restriction == "field":
        native.field_denied[PE] = {"mode_of_payment"}
    elif restriction == "child_field":
        native.field_denied[REF] = {"reference_name"}
    elif restriction == "actor":
        native.session.user = "Administrator"
    elif restriction == "user_permission":
        native.user_rules = {"Customer": [{"doc": "one", "applicable_for": SI}]}
    elif restriction == "company_permission":
        native.user_rules = {"Company": [{"doc": "Other", "applicable_for": None}]}
    elif restriction in ("other_company_link", "child_company_link"):
        native.user_rules = {"Company": [{"doc": COMPANY, "applicable_for": None}]}
        native.get_meta(SI if restriction == "other_company_link" else ITEM).links["other_company"] = "Company"
    elif restriction == "query_hook":
        native.hooks["permission_query_conditions"] = {SI: ["restrict"]}
    elif restriction == "document_hook":
        native.hooks["doc_events"] = {SI: {"onload": ["restrict"]}}
    elif restriction == "wildcard_hook":
        native.hooks["has_permission"] = {"*": ["restrict"]}
    elif restriction == "extra_extension":
        native.hooks["extend_doctype_class"] = {SI: [MARLEY_SI_EXTENSION, "unreviewed.Restrict"]}
    elif restriction == "live_script":
        native.scripts.add((PE, "Permission Query", None))
    elif restriction == "cached_script":
        native.cached_scripts = {"permission_query": {PE: "restrict"}}
    with pytest.raises(FinanceSummaryUnavailable, match="Financial summary unavailable"):
        collect(native)
    if restriction != "document":
        assert native.list_calls == []


@pytest.mark.parametrize("changed", ["reference", "company", "group", "currency", "child_parent"])
def test_mixed_scope_rejected(changed):
    from clinic_ui.runtime.manager_finance import FinanceSummaryUnavailable

    native = Native()
    inv = invoice(native, day=EARLIER)
    receipt = payment(native)
    if changed == "reference":
        inv["company"] = "Other"
    elif changed == "company":
        native.docs["Company"][COMPANY]["name"] = "Other"
    elif changed == "group":
        native.docs["Company"][COMPANY]["is_group"] = 1
    elif changed == "currency":
        native.docs["Company"][COMPANY]["default_currency"] = "USD"
    else:
        receipt["references"][0]["parent"] = "Other"
    with pytest.raises(FinanceSummaryUnavailable):
        collect(native)


def test_reads_all_pages_counts_split_payment_once_and_keeps_posting_dates(monkeypatch):
    from clinic_ui.runtime import manager_finance

    monkeypatch.setattr(manager_finance, "_PAGE_SIZE", 1)
    native = Native()
    native.user_rules = {"Company": [{"doc": COMPANY, "applicable_for": None}]}
    invoice(native, "older", EARLIER, amount="6.01")
    inv = invoice(native, "inv", DATE, amount="5.09", outstanding="1.00")
    inv["items"][0]["reference_dt"] = "Service Request"
    payment(native, allocations=(("older", "6.01"), ("inv", "4.09")))
    payment(native, "supplier", party_type="Supplier", payment_type="Pay")
    payment(native, "draft", docstatus=0)
    payment(native, "cancelled", docstatus=2)
    native.hooks["doc_events"] = {"*": {"validate": ["irrelevant_save_hook"]}}

    assert collect(native, EARLIER) == {
        "company": COMPANY, "start": EARLIER, "end": DATE, "currency": "THB", "days": [
            {"date": EARLIER, "invoiced": "6.01", "invoiced_count": 1, "received": "0", "received_count": 0,
              "outstanding": "0", "outstanding_count": 0, "channels": [],
              "transfer_accounts": [],
             "categories": [{"category": "consultation", "amount": "6.01", "count": 1}]},
            {"date": DATE, "invoiced": "5.09", "invoiced_count": 1, "received": "10.10", "received_count": 1,
             "outstanding": "1.00", "outstanding_count": 1,
              "channels": [{"mode": "Cash", "amount": "10.10", "count": 1}],
              "transfer_accounts": [],
             "categories": [{"category": "service", "amount": "5.09", "count": 1}]},
        ],
    }
    assert not any(doctype == "Mode of Payment" for doctype, _ in native.doc_calls)


def test_groups_verified_posted_ledgers_with_distinct_safe_company_labels():
    native = Native()
    ledger_a, ledger_b = "Same Bank 1234567890 - A", "Same Bank 9876543210 - B"
    mode = native.add("Mode of Payment", "Wire Transfer", default_account=ledger_a)
    inv = invoice(native, amount="30.30")
    receipts = [
        payment(native, f"private-receipt-{index}", mode_of_payment="Wire Transfer",
                paid_to=account, bank_account="private-bank-link", reference_no="private-bank-reference",
                party="private-patient")
        for index, account in enumerate((ledger_a, ledger_a, ledger_b))
    ]
    payment(native, "draft-transfer", mode_of_payment="Wire Transfer", paid_to="unposted", docstatus=0)
    payment(native, "cancelled-transfer", mode_of_payment="Wire Transfer", paid_to="unposted", docstatus=2)
    payment(native, "supplier-transfer", mode_of_payment="Wire Transfer", paid_to="supplier", party_type="Supplier")

    day, = collect(native)["days"]
    accounts = day["transfer_accounts"]
    assert sorted((row["count"], row["amount"]) for row in accounts) == [(1, "10.10"), (2, "20.20")]
    assert len({row["label"] for row in accounts}) == 2
    assert all(set(row) == {"label", "count", "amount"} for row in accounts)
    assert day["channels"] == [{"mode": "Wire Transfer", "count": 3, "amount": "30.30"}]
    assert not any(value in repr(day) for value in (
        "private-", "1234567890", "9876543210", ledger_a, ledger_b, "paid_to", "bank_account", "reference_no",
    ))
    mode["default_account"] = "Some newly configured default"
    assert collect(native)["days"] == [day]
    assert {doctype for doctype, _ in native.doc_calls} == {"Company", SI, PE}

    native.add("Company", "Other", is_group=0, default_currency="THB")
    for doc in (inv, *receipts):
        doc["company"] = "Other"
    other, = collect(native, company="Other")["days"]
    assert {row["label"] for row in accounts}.isdisjoint(row["label"] for row in other["transfer_accounts"])


@pytest.mark.parametrize("missing", ["paid_to", "bank_account", "field_permission", "link_schema"])
def test_missing_wire_destination_detail_preserves_channel_but_not_partial_account_totals(missing):
    native = Native()
    native.user_rules = {"Bank Account": [{"doc": "Bank A", "applicable_for": "Bank Account"}]}
    invoice(native, amount="30.30")
    payment(native, "verified", mode_of_payment="Wire Transfer", paid_to="Ledger A", bank_account="Bank A")
    receipt = payment(native, "unverifiable", mode_of_payment="Wire Transfer",
                      paid_to="Ledger B", bank_account="Bank B")
    payment(native, "ordinary-cash", paid_to="Cash ledger")
    if missing == "field_permission":
        native.field_denied[PE] = {"paid_to"}
    elif missing == "link_schema":
        native.get_meta(PE).links["bank_account"] = "Not Bank Account"
    else:
        del receipt[missing]
    day, = collect(native)["days"]
    assert day["transfer_accounts"] is None
    assert day["received"] == "30.30"
    assert day["channels"] == [
        {"mode": "Cash", "count": 1, "amount": "10.10"},
        {"mode": "Wire Transfer", "count": 2, "amount": "20.20"},
    ]


def test_delayed_receipt_does_not_rebucket_older_invoice():
    native = Native()
    invoice(native, day=EARLIER)
    payment(native)
    day, = collect(native)["days"]
    assert (day["invoiced"], day["received"], day["outstanding"], day["categories"]) == ("0", "10.10", "0", [])
    assert any(doctype == SI and filters.get("name") == "inv" for doctype, filters in native.list_calls)


@pytest.mark.parametrize("effect", [
    "return", "advance", "pos", "credit", "refund", "part_allocated", "unsupported_ref",
    "foreign_currency", "deduction", "invoice_write_off", "payment_tax", "missing_amount",
    "pre_invoice_receipt", "overallocated", "freeform_mode",
])
def test_unsupported_effect_blocks_publication(effect):
    from clinic_ui.runtime.manager_finance import FinanceSummaryUnavailable

    native = Native()
    inv = invoice(native)
    receipt = payment(native)
    if effect == "return":
        inv["is_return"] = 1
    elif effect == "advance":
        receipt["unallocated_amount"] = "1"
    elif effect == "pos":
        inv["is_pos"] = 1
    elif effect == "credit":
        inv["grand_total"] = "-10.10"
    elif effect == "refund":
        receipt["payment_type"] = "Pay"
    elif effect == "part_allocated":
        receipt["references"][0]["allocated_amount"] = "9"
    elif effect == "unsupported_ref":
        receipt["references"][0]["reference_doctype"] = "Sales Order"
    elif effect == "foreign_currency":
        receipt["paid_from_account_currency"] = "USD"
    elif effect == "deduction":
        receipt["deductions"] = [{}]
    elif effect == "invoice_write_off":
        inv["write_off_amount"] = "0.10"
    elif effect == "payment_tax":
        receipt["taxes"] = [{}]
    elif effect == "pre_invoice_receipt":
        inv["posting_date"] = "2026-12-23"
    elif effect == "overallocated":
        inv["grand_total"] = inv["rounded_total"] = "10"
    elif effect == "freeform_mode":
        del native.get_meta(PE).links["mode_of_payment"]
    else:
        inv["outstanding_amount"] = None
    with pytest.raises(FinanceSummaryUnavailable):
        collect(native)


@pytest.mark.parametrize("problem", ["hidden", "unknown", "missing_ref", "tax", "discount", "mismatch", "wrong_parent"])
def test_unverifiable_categories_unavailable_without_hiding_totals(problem):
    native = Native()
    inv = invoice(native)
    invoice(native, name="another")
    if problem == "hidden":
        native.field_denied[ITEM] = {"reference_dt"}
    elif problem == "unknown":
        inv["items"][0]["reference_dt"] = "Unknown Private Doctype"
    elif problem == "missing_ref":
        inv["items"][0]["reference_dn"] = None
    elif problem == "tax":
        inv["total_taxes_and_charges"] = "1"
    elif problem == "discount":
        inv["items"][0]["discount_amount"] = "1"
    elif problem == "wrong_parent":
        inv["items"][0]["parent"] = "Other"
    else:
        inv["items"][0]["amount"] = "0.01"
    day, = collect(native)["days"]
    assert day["invoiced"] == "20.20" and day["categories"] is None


def test_ordinary_cashier_can_collect_verified_zero():
    native = Native()
    day, = collect(native)["days"]
    assert day == {
        "date": DATE, "invoiced": "0", "invoiced_count": 0, "received": "0", "received_count": 0,
        "outstanding": "0", "outstanding_count": 0, "channels": [], "categories": [], "transfer_accounts": [],
    }


@pytest.mark.parametrize("target", [{}, {"applicable_for": None}, {"applicable_for": ""}, {"applicable_for": SI}])
def test_valid_company_scope_with_bank_selection(target):
    native = Native()
    native.user_rules = {
        "Company": [{"doc": COMPANY, **target}],
        "Bank Account": [{"doc": "East", "applicable_for": "Bank Account"}],
    }
    invoice(native)
    payment(native)
    day, = collect(native)["days"]
    assert (day["invoiced"], day["received"]) == ("10.10", "10.10")


def test_reviewed_marley_invoice_extension_does_not_restrict_reads():
    native = Native()
    native.hooks["extend_doctype_class"] = {SI: [MARLEY_SI_EXTENSION]}
    invoice(native)
    day, = collect(native)["days"]
    assert day["invoiced"] == "10.10"


def test_zero_does_not_grant_unreadable_categories():
    native = Native()
    native.field_denied[ITEM] = {"reference_dt"}
    day, = collect(native)["days"]
    assert day["invoiced"] == "0" and day["categories"] is None


def test_native_lookup_failure_does_not_expose_source_reference(monkeypatch):
    from clinic_ui.runtime.manager_finance import FinanceSummaryUnavailable

    native = Native()
    invoice(native)
    original = native.get_doc
    messages = []

    def failed_lookup(doctype, name):
        if doctype == SI:
            if not native.flags.mute_messages:
                messages.append("private native document reference")
            raise RuntimeError("private native document reference")
        return original(doctype, name)

    monkeypatch.setattr(native, "get_doc", failed_lookup)
    with pytest.raises(FinanceSummaryUnavailable, match="^Financial summary unavailable$"):
        collect(native)
    assert messages == [] and native.flags.mute_messages is False
