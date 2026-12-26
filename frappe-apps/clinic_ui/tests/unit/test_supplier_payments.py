from datetime import datetime
from decimal import Decimal
from unittest.mock import Mock

import pytest

from clinic_ui.endpoints import supplier_invoices, supplier_payments, supplier_settlement

from .test_po_receipts import Invalid as InvalidInvoice
from .test_supplier_invoices import MULTI_REVIEW, PI, PO, lane, multi, standalone
from .test_supplier_settlement import post, prepare


REVIEWED = "2026-12-16 10:00:00.100000"
REQUEST = dict(invoice="PI-1", modified=REVIEWED, outstanding=100, method="Wire",
               account="Bank - C", amount=20.15, date="2026-12-16", reference="P-123")


class Invalid(Exception):
    pass


class Denied(Exception):
    pass


class Doc(dict):
    def set(self, field, value):
        self[field] = value


@pytest.fixture
def payments(monkeypatch):
    frappe = Mock(ValidationError=Invalid, PermissionError=Denied, DoesNotExistError=LookupError)
    gateway = Mock(frappe=frappe, deny=Mock(side_effect=Denied))
    gateway.respond_write.side_effect = lambda status, payload: (status, payload)

    def throw(message, exc):
        raise exc(message)

    frappe.throw.side_effect = throw
    frappe.get_meta.return_value.get_masked_fields.return_value = []
    monkeypatch.setattr(supplier_invoices, "_authorize", lambda gateway, csrf_token: gateway.frappe)
    monkeypatch.setattr(supplier_invoices, "_visible", Mock())
    invoice = dict(invoice="PI-1", modified=REVIEWED, outstanding=100, can_pay=True,
                   docstatus=1, company="C", supplier="S", currency="THB")
    locks = []

    def load_invoice(gateway, name, *, lock=False):
        locks.append(lock)
        assert name == "PI-1"
        return Doc(), invoice.copy()

    monkeypatch.setattr(supplier_payments, "_load_invoice", load_invoice)
    row = Doc(doctype="Payment Entry Reference", parenttype="Payment Entry",
              reference_doctype="Purchase Invoice", reference_name="PI-1", allocated_amount=100)
    draft = Doc(doctype="Payment Entry", payment_type="Pay", party_type="Supplier",
                company="C", party="S", paid_from="Bank - C",
                paid_from_account_currency="THB", paid_to_account_currency="THB",
                references=[row], paid_amount=100, received_amount=100)
    entries = {}

    def search_widget(*, doctype, txt, filters, reference_doctype, link_fieldname,
                      as_dict, start, page_length):
        assert txt == "" and reference_doctype == "Payment Entry" and as_dict is True
        if doctype == "Mode of Payment":
            assert filters["enabled"] == 1 and link_fieldname == "mode_of_payment"
            names = ["Unlinked " + str(i) for i in range(50)] + ["Hidden account", "Wire"]
            rows = [{"name": name} for name in names if filters.get("name", name) == name]
            return rows[start:start + page_length]
        assert doctype == "Account" and link_fieldname == "paid_from"
        assert filters["company"] == invoice["company"]
        return [{"name": "Bank - C"}] if filters["name"] == "Bank - C" else []

    def mapping(doctype, filters, field):
        assert doctype == "Mode of Payment Account" and field == "default_account"
        assert filters["company"] == invoice["company"] and filters["parenttype"] == "Mode of Payment"
        return {"Wire": "Bank - C", "Hidden account": "Hidden - C"}.get(filters["parent"])

    def candidates(doctype, filters, field, *, for_update, limit=None):
        assert for_update == locks[-1]
        if doctype == "Payment Entry Reference":
            assert field == "reference_name" and limit is None
            return [(row["reference_name"],) for row in entries[filters["parent"]]["references"]
                    if row.get("reference_doctype") == filters["reference_doctype"]
                    and row.get("reference_name") == filters["reference_name"]]
        assert field == ["name", "reference_no"] and doctype == "Payment Entry"
        return [(name, doc["reference_no"]) for name, doc in entries.items()
                if all(doc.get(key) == value for key, value in filters.items())]

    def make_entry(doctype, name, *, bank_account, reference_date):
        assert locks[-1] is True
        assert (doctype, name, bank_account, reference_date) == (
            "Purchase Invoice", "PI-1", "Bank - C", "2026-12-16",
        )
        return draft

    def post(doc):
        assert doc is draft
        doc.update(name="PE-1", docstatus=1, creation=datetime(2026, 12, 16, 10, 0, 0, 100001))
        entries["PE-1"] = doc
        invoice.update(modified="after", outstanding=79.85)

    frappe.db.get_value.side_effect = mapping
    frappe.db.get_values.side_effect = candidates
    frappe.get_doc.side_effect = lambda doctype, name, *, for_update: entries[name]
    frappe.get_attr.side_effect = {
        "frappe.desk.search.search_widget": search_widget,
        "erpnext.accounts.doctype.payment_entry.payment_entry.get_payment_entry": make_entry,
        "frappe.model.get_permitted_fields": Mock(return_value=["creation"]),
    }.__getitem__
    gateway.post_supplier_payment.side_effect = post
    return supplier_payments, gateway, invoice, draft, entries, locks


def test_methods_use_paginated_enabled_native_links_with_company_account(payments):
    api, gateway, _, _, _, locks = payments
    assert api.methods(gateway, {"invoice": "PI-1"}, "csrf") == [
        {"method": "Wire", "account": "Bank - C"},
    ]
    assert locks == [False]
    gateway.frappe.get_doc.assert_not_called()


def test_partial_payment_posts_single_native_allocation_and_returns_fresh_balance(payments):
    api, gateway, _, draft, _, locks = payments
    assert api.pay(gateway, REQUEST, "csrf") == {
        **REQUEST, "modified": "after", "outstanding": 79.85, "payment": "PE-1",
    }
    assert locks == [True, True]
    assert draft["paid_amount"] == draft["received_amount"] == 20.15
    assert draft["references"][0]["allocated_amount"] == 20.15
    assert draft["posting_date"] == draft["reference_date"] == "2026-12-16"
    assert draft["mode_of_payment"] == "Wire"
    assert draft["reference_no"] == "P-123"
    gateway.post_supplier_payment.assert_called_once()
    gateway.frappe.db.commit.assert_not_called()


@pytest.fixture
def standalone_payment_invoice(standalone, request):
    s = prepare(request.getfixturevalue("multi"), MULTI_REVIEW) if request.param else prepare(standalone)
    posted = post(s, s.invoice, s.invoice["grand_total"])
    posted["modified"] = REVIEWED
    return s, posted, supplier_invoices._visible


@pytest.mark.parametrize(("standalone_payment_invoice", "scenario", "remaining"), [
    (False, "partial", 9.85),
    (True, "partial", 63.85),
    (True, "full", 0),
    (True, "lost-response", 63.85),
    (True, "wrong-receipt", None),
    (True, "wrong-readback", None),
], indirect=["standalone_payment_invoice"])
def test_payment_and_recovery_load_exact_standalone_invoice(
    standalone_payment_invoice, payments, monkeypatch, scenario, remaining,
):
    s, posted, require_visible = standalone_payment_invoice
    s.po_required.reset_mock()
    s.po_required.side_effect = AssertionError("unexpected policy check")
    s.frappe.get_attr.reset_mock()

    api, gateway, native_invoice, draft, _, locks = payments
    outstanding = posted["outstanding_amount"]
    native_invoice.update(company=posted["company"], supplier=posted["supplier"], outstanding=outstanding)
    draft.update(company=posted["company"], party=posted["supplier"],
                 paid_amount=outstanding, received_amount=outstanding)
    draft["references"][0]["allocated_amount"] = outstanding

    def load_invoice(_gateway, name, *, lock=False):
        locks.append(lock)
        with monkeypatch.context() as scope:
            scope.setattr(supplier_invoices, "_visible", require_visible)
            return supplier_settlement.load_invoice(s.gateway, name, lock=lock)

    monkeypatch.setattr(api, "_load_invoice", load_invoice)
    post_payment = gateway.post_supplier_payment.side_effect

    def pay_native(doc):
        post_payment(doc)
        balance = float(Decimal(str(outstanding)) - Decimal(str(doc["paid_amount"])))
        native_invoice["outstanding"] = balance
        posted.update(modified=native_invoice["modified"], outstanding_amount=balance)
        if scenario == "wrong-readback":
            posted["items"][1]["qty"] = 1

    gateway.post_supplier_payment.side_effect = pay_native
    amount = outstanding if scenario == "full" else REQUEST["amount"]
    request = {**REQUEST, "outstanding": outstanding, "amount": amount}
    if scenario == "wrong-receipt":
        posted["items"][1]["purchase_receipt"] = "PR-2"
        with pytest.raises(InvalidInvoice):
            api.pay(gateway, request, "csrf")
        gateway.post_supplier_payment.assert_not_called()
        return
    if scenario == "wrong-readback":
        with pytest.raises(InvalidInvoice):
            api.pay(gateway, request, "csrf")
        gateway.post_supplier_payment.assert_called_once()
        gateway.frappe.db.commit.assert_not_called()
        return
    expected = {**request, "modified": "after", "outstanding": remaining, "payment": "PE-1"}
    result = api.pay(gateway, request, "csrf")
    if scenario != "lost-response":
        assert result == expected
    assert api.payment_status(gateway, request, "csrf") == expected
    ref, = draft["references"]
    assert (ref["reference_doctype"], ref["reference_name"], ref["allocated_amount"]) == (
        PI, "PI-1", amount,
    )
    assert locks == [True, True, False]
    assert [(event[1], event[2]) for event in s.events if event[0] == PI] == [
        ("PI-1", True), ("PI-1", True), ("PI-1", False),
    ]
    assert not any(event[0] == PO for event in s.events)
    s.frappe.get_attr.assert_not_called()
    s.po_required.assert_not_called()
    gateway.post_supplier_payment.assert_called_once()


@pytest.mark.parametrize("change", [
    {"amount": 101}, {"amount": True},
    {"amount": float("inf")}, {"date": "20261216"}, {"date": "2026-02-30"},
    {"unexpected": "field"}, {"method": "Unlinked"}, {"account": "Hidden - C"},
])
def test_invalid_payment_never_posts(payments, change):
    api, gateway, _, _, entries, _ = payments
    with pytest.raises(Invalid):
        api.pay(gateway, {**REQUEST, **change}, "csrf")
    assert entries == {}


@pytest.mark.parametrize("change", [{"modified": "old"}, {"outstanding": 99}])
def test_stale_payment_never_posts(payments, change):
    api, gateway, _, _, entries, _ = payments
    assert api.pay(gateway, {**REQUEST, **change}, "csrf") == (409, {"code": "STALE_VERSION"})
    assert entries == {}


@pytest.mark.parametrize("change", [
    {"paid_from": "Other - C"}, {"paid_to_account_currency": "USD"},
    {"payment_type": "Receive"}, {"references": []},
    {"references": [Doc(reference_doctype="Purchase Order", reference_name="PI-1")]},
    {"references": [Doc(reference_doctype="Purchase Invoice", reference_name="PI-1",
                        payment_term="Installment")]},
    {"deductions": [Doc(amount=5)]},
])
def test_incompatible_native_mapping_never_posts(payments, change):
    api, gateway, _, draft, entries, _ = payments
    draft.update(change)
    with pytest.raises(Invalid):
        api.pay(gateway, REQUEST, "csrf")
    assert entries == {}


def test_reference_cannot_be_reposted_against_same_invoice_at_fresh_version(payments):
    api, gateway, _, _, entries, _ = payments
    api.pay(gateway, REQUEST, "csrf")
    retry = {**REQUEST, "modified": "after", "outstanding": 79.85}
    assert api.pay(gateway, retry, "csrf") == (409, {"code": "OPERATION_CONFLICT"})
    assert list(entries) == ["PE-1"]
    gateway.post_supplier_payment.assert_called_once()


@pytest.mark.parametrize("field,value", [
    ("company", "Other"), ("party", "Other"),
    ("references", [Doc(reference_doctype="Purchase Invoice", reference_name="OTHER-PI")]),
])
def test_same_reference_outside_scope_does_not_block_pay(payments, field, value):
    api, gateway, _, _, entries, _ = payments
    entries["PE-other"] = Doc(payment_type="Pay", party_type="Supplier", party="S",
                              company="C", reference_no="P-123", references=[
                                  Doc(reference_doctype="Purchase Invoice", reference_name="PI-1"),
                              ])
    entries["PE-other"][field] = value
    assert api.pay(gateway, REQUEST, "csrf")["payment"] == "PE-1"


def test_status_recovers_exact_submitted_payment_without_reposting(payments):
    api, gateway, invoice, draft, _, locks = payments
    api.pay(gateway, REQUEST, "csrf")
    draft.update(paid_amount=Decimal("20.15"), received_amount=Decimal("20.15"))
    draft["references"][0]["allocated_amount"] = Decimal("20.15")
    invoice.update(modified="latest", outstanding=0, can_pay=False)
    assert api.payment_status(gateway, REQUEST, "csrf") == {
        **REQUEST, "modified": "latest", "outstanding": 0, "payment": "PE-1",
    }
    assert locks[-1] is False
    gateway.post_supplier_payment.assert_called_once()


@pytest.mark.parametrize("creation", [
    datetime(2026, 12, 16, 10),
    "2026-12-16T10:00:00.1",
    None,
    "2026-12-17",
    "corrupt timestamp",
])
def test_status_cannot_confirm_an_older_payment_or_unknown_creation(payments, creation):
    api, gateway, invoice, draft, _, _ = payments
    api.pay(gateway, REQUEST, "csrf")
    draft.update(creation=creation, modified="2026-12-17 10:00:00")
    invoice["modified"] = "2026-12-17 10:00:01"
    assert api.payment_status(gateway, REQUEST, "csrf") is None
    gateway.post_supplier_payment.assert_called_once()


def test_status_cannot_confirm_payment_with_unknown_review_time(payments):
    api, gateway, _, _, _, _ = payments
    api.pay(gateway, REQUEST, "csrf")
    assert api.payment_status(gateway, {**REQUEST, "modified": "unknown"}, "csrf") is None


def test_status_cannot_confirm_payment_when_creation_field_is_unreadable(payments):
    api, gateway, _, _, _, _ = payments
    api.pay(gateway, REQUEST, "csrf")
    permitted_fields = gateway.frappe.get_attr("frappe.model.get_permitted_fields")
    permitted_fields.return_value = ["name"]
    assert api.payment_status(gateway, REQUEST, "csrf") is None
    permitted_fields.assert_called_once_with("Payment Entry", permission_type="read")


@pytest.mark.parametrize("change", [
    {"amount": 19}, {"method": "Other"}, {"account": "Other - C"},
    {"date": "2026-12-17"}, {"reference": "P-124"},
])
def test_status_returns_null_for_nonmatching_attempt(payments, change):
    api, gateway, _, _, _, _ = payments
    api.pay(gateway, REQUEST, "csrf")
    assert api.payment_status(gateway, {**REQUEST, **change}, "csrf") is None
    gateway.post_supplier_payment.assert_called_once()


def test_status_does_not_return_unreadable_payment(payments):
    api, gateway, _, _, _, _ = payments
    api.pay(gateway, REQUEST, "csrf")
    gateway.frappe.has_permission.return_value = False
    assert api.payment_status(gateway, REQUEST, "csrf") is None


def test_native_submit_error_propagates_without_retry(payments):
    api, gateway, _, _, _, locks = payments
    gateway.post_supplier_payment.side_effect = Invalid("native rejection")
    with pytest.raises(Invalid, match="native rejection"):
        api.pay(gateway, REQUEST, "csrf")
    assert locks == [True]
    gateway.post_supplier_payment.assert_called_once()
    gateway.frappe.db.commit.assert_not_called()


def test_native_unallocated_advance_is_not_a_successful_invoice_payment(payments):
    api, gateway, _, draft, _, _ = payments
    original_post = gateway.post_supplier_payment.side_effect

    def post(doc):
        original_post(doc)
        draft["unallocated_amount"] = 1

    gateway.post_supplier_payment.side_effect = post
    with pytest.raises(Invalid):
        api.pay(gateway, REQUEST, "csrf")
    gateway.frappe.db.commit.assert_not_called()


@pytest.mark.parametrize("fresh_outstanding", [100, 101])
def test_submitted_payment_with_no_native_balance_reduction_is_not_success(payments, fresh_outstanding):
    api, gateway, invoice, _, _, _ = payments
    original_post = gateway.post_supplier_payment.side_effect

    def post(doc):
        original_post(doc)
        invoice["outstanding"] = fresh_outstanding

    gateway.post_supplier_payment.side_effect = post
    with pytest.raises(Invalid):
        api.pay(gateway, REQUEST, "csrf")
    gateway.frappe.db.commit.assert_not_called()


def test_payment_status_requires_read_permission_on_native_reference_row(payments):
    api, gateway, _, _, _, _ = payments
    api.pay(gateway, REQUEST, "csrf")

    def permit(doctype, *, ptype, doc):
        assert ptype == "read"
        return doctype != "Payment Entry Reference"

    gateway.frappe.has_permission.side_effect = permit
    assert api.payment_status(gateway, REQUEST, "csrf") is None
