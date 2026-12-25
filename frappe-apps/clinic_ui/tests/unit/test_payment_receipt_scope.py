import pytest

from .test_payment_evidence import ACTOR, Denied, rpc  # noqa: F401


def prove(rpc, payment="PAY-1", invoice=None, **kwargs):
    from clinic_ui.endpoints.payment_receipt_scope import settled_receipt

    return settled_receipt(rpc.gateway, ACTOR, payment, invoice, **kwargs)


def test_scope_returns_exact_documents_without_locks_or_clinical_permissions(rpc):
    # Today's Customer status is not part of the historical settlement.
    rpc.customer.disabled = 1
    rpc.customer.customer_type = "Company"
    rpc.payment.owner = "former-cashier@example.test"
    payment, invoice = prove(rpc)
    assert payment is rpc.payment and invoice is rpc.invoice
    assert all(not kw.get("for_update") for _, kw in rpc.frappe.get_doc.call_args_list)
    assert {args[0] for args, _ in rpc.frappe.has_permission.call_args_list} == {
        "Payment Entry", "Sales Invoice", "Customer", "Company",
    }
    assert all(kw["ignore_share_permissions"] is True and kw["user"] == ACTOR
               for _, kw in rpc.frappe.has_permission.call_args_list)


@pytest.mark.parametrize("payment,invoice", [
    ({"name": "PAY-1"}, None), (["PAY-1"], None), (" ../PAY-1", None),
    ("PAY-1", {"name": "INV-1"}), ("PAY-1", "INV/1"), ("PAY-1", "INV-1\n"),
])
def test_rejects_non_scalar_or_unsafe_lookup_before_document_load(rpc, payment, invoice):
    with pytest.raises(Denied):
        prove(rpc, payment, invoice)
    rpc.frappe.get_doc.assert_not_called()


@pytest.mark.parametrize("doc,field,value", [
    ("customer", "name", "CUST-2"), ("company", "name", "CLINIC-2"),
    ("payment", "party", {"name": "CUST-1"}), ("payment", "company", ["Clinic"]),
    ("reference", "reference_name", {"name": "INV-1"}),
    ("reference", "parentfield", "other"), ("reference", "docstatus", 0),
    ("invoice", "return_against", "INV-0"), ("invoice", "patient", "PAT-2"),
])
def test_exact_link_identity_is_required(rpc, doc, field, value):
    setattr(getattr(rpc, doc), field, value)
    with pytest.raises(Denied):
        prove(rpc)


@pytest.mark.parametrize("row,field,value", [
    ("visit", "ref_sales_invoice", "INV-2"), ("visit", "patient", "PAT-2"),
    ("visit", "name", "VISIT-2"), ("visit", "invoiced", 0),
    ("patient", "customer", "CUST-2"), ("patient", "name", "PAT-2"),
])
def test_internal_links_are_exact(rpc, row, field, value):
    getattr(rpc, row)[field] = value
    with pytest.raises(Denied):
        prove(rpc)


@pytest.mark.parametrize("disable_rounding,grand,rounded,allowed", [
    (1, 60, 0, True), (1, 59.99, 60, False),
    (0, 59.99, 60, True), (0, 60, 59, False),
])
def test_allocation_cannot_exceed_native_payable(rpc, disable_rounding, grand, rounded, allowed):
    rpc.invoice.disable_rounded_total = disable_rounding
    rpc.invoice.grand_total = grand
    rpc.invoice.rounded_total = rounded
    if allowed:
        assert prove(rpc) == (rpc.payment, rpc.invoice)
    else:
        with pytest.raises(Denied):
            prove(rpc)


def test_mismatched_explicit_invoice_is_denied(rpc):
    with pytest.raises(Denied):
        prove(rpc, invoice="INV-2", for_attachment=True)
    assert all(args[0] != "Sales Invoice" for args, _ in rpc.frappe.get_doc.call_args_list)


def test_nonmatching_search_avoids_company_customer_and_clinical_reads(rpc):
    assert prove(rpc, search_query=".*%") is None
    assert [args for args, _ in rpc.frappe.get_doc.call_args_list] == [
        ("Payment Entry", "PAY-1"), ("Sales Invoice", "INV-1"),
    ]
    assert [args[0] for args, _ in rpc.frappe.has_permission.call_args_list] == [
        "Payment Entry", "Sales Invoice",
    ]
    assert [args[0] for args, _ in rpc.db.get_value.call_args_list] == ["Currency"]


@pytest.mark.parametrize("query", ["pAy-1", "inv-1", "cust-1", "STRASSE", "[a]"])
def test_matching_search_is_literal_casefold_and_still_proves_settlement(rpc, query):
    assert prove(rpc, search_query=query) == (rpc.payment, rpc.invoice)
    rpc.patient["customer"] = "CUST-2"
    with pytest.raises(Denied):
        prove(rpc, search_query=query)


def test_search_matching_requires_native_invoice_read(rpc):
    rpc.frappe.has_permission.side_effect = lambda dt, **kw: dt != "Sales Invoice"
    with pytest.raises(Denied):
        prove(rpc, search_query="no match")


@pytest.mark.parametrize("case", [
    "enabled", "disabled", "unknown", "malformed", "different_paid_to",
    "different_invoice_currency", "different_party_account_currency",
])
def test_currency_must_be_enabled_and_identical_without_exchange(rpc, case):
    currency = "usd" if case == "malformed" else "USD"
    rpc.payment.paid_from_account_currency = currency
    rpc.payment.paid_to_account_currency = "THB" if case == "different_paid_to" else currency
    rpc.invoice.currency = "THB" if case == "different_invoice_currency" else currency
    rpc.invoice.party_account_currency = (
        "THB" if case == "different_party_account_currency" else currency
    )
    enabled = {"disabled": 0, "unknown": None}.get(case, 1)
    get_value = rpc.db.get_value.side_effect
    rpc.db.get_value.side_effect = lambda dt, name, field, **kw: (
        enabled if (dt, name, field) == ("Currency", currency, "enabled")
        else get_value(dt, name, field, **kw)
    )
    if case == "enabled":
        assert prove(rpc) == (rpc.payment, rpc.invoice)
        rpc.db.get_value.assert_any_call("Currency", "USD", "enabled")
    else:
        with pytest.raises(Denied):
            prove(rpc)
