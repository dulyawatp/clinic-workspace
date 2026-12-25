from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, NonCallableMock

import pytest

from clinic_ui.core.write_fence import LATCH_ACTOR
from clinic_ui.endpoints import payment_history, payment_receipt_scope, production_read
from clinic_ui.runtime.frappe_gateway import LinkedFieldAccessError
from clinic_ui.runtime.sit_payment_slot import SITE as SIT_SITE

from .test_payment_evidence import rpc  # noqa: F401


ACTOR = "cashier@example.test"
SID = "signed-in-browser"
CSRF = "same-session-token"
DAY = "2026-12-26"
PAYLOAD = {"query": "", "date": "", "offset": 0}
FILTERS = {"docstatus": 1, "payment_type": "Receive", "party_type": "Customer"}


class Denied(Exception):
    pass


class Missing(Exception):
    pass


def receipt(payment, invoice, *, label="Straße Patient_%", customer="CUST-1",
            day=date(2026, 12, 26), mode="Cash", amount=Decimal("49.50"), currency="THB"):
    return (
        SimpleNamespace(name=payment, posting_date=day, mode_of_payment=mode, paid_amount=amount,
                        paid_from_account_currency=currency, owner="other-shift@example.test"),
        SimpleNamespace(name=invoice, customer_name=label, customer=customer),
    )


@pytest.fixture
def boundary(monkeypatch):
    def denied():
        raise Denied("Not permitted")

    gateway = NonCallableMock(spec_set=[
        "frappe", "site", "deny", "suppress_traceback", "mark_no_store",
        "csrf_token_valid", "_linked_fields", "strip_message_channels",
    ])
    gateway.site = "clinic.example.test"
    gateway.deny.side_effect = denied
    gateway.csrf_token_valid.side_effect = lambda token: token == CSRF
    request = SimpleNamespace(headers={}, cookies={"sid": SID})
    frappe = NonCallableMock(spec_set=[
        "PermissionError", "DoesNotExistError", "session", "local", "get_list", "has_permission",
        "permissions",
    ])
    frappe.PermissionError = Denied
    frappe.DoesNotExistError = Missing
    frappe.session = SimpleNamespace(user=ACTOR, sid=SID, data={})
    frappe.permissions = SimpleNamespace(get_roles=Mock(return_value=["Clinic Cashier"]))
    frappe.local = SimpleNamespace(request=request, message_log=[])
    gateway.strip_message_channels.side_effect = frappe.local.message_log.clear
    gateway.frappe = frappe
    view = SimpleNamespace(user=ACTOR, sid=SID)
    gate = Mock(return_value=(object(), view, "CAS", ("Clinic Cashier",)))
    gate.side_effect = lambda *args, include_roles=False, **kwargs: (
        gate.return_value if include_roles or gate.return_value is None else gate.return_value[:3]
    )
    monkeypatch.setattr(production_read, "authorize_if_selected", gate)
    records = {}
    candidates = []

    def get_list(doctype, *, filters, pluck, order_by, limit_start, limit_page_length):
        assert doctype == "Payment Entry"
        assert filters == FILTERS or filters == {**FILTERS, "posting_date": DAY}
        assert pluck == "name"
        assert order_by == "posting_date desc, name desc"
        assert 0 < limit_page_length < 1000
        return candidates[limit_start:limit_start + limit_page_length]

    def settled(gateway_arg, actor, payment, invoice=None, *, for_attachment=False, search_query):
        assert gateway_arg is gateway
        assert actor == ACTOR
        assert invoice is None and for_attachment is False
        result = records[payment]
        if isinstance(result, Exception):
            frappe.local.message_log.append(str(result))
            raise result
        return result

    frappe.get_list.side_effect = get_list
    frappe.has_permission.return_value = True
    proof = Mock(side_effect=settled)
    monkeypatch.setattr(payment_receipt_scope, "settled_receipt", proof)
    return SimpleNamespace(gateway=gateway, frappe=frappe, gate=gate, view=view,
                           proof=proof, records=records, candidates=candidates)


def run(boundary, **payload):
    return payment_history.history(boundary.gateway, {**PAYLOAD, **payload}, CSRF)


def test_pages_only_count_authorized_matches(boundary):
    hidden = [f"HIDDEN-{i:03}" for i in range(105)]
    visible = [f"PAY-{i:03}" for i in reversed(range(21))]
    boundary.candidates[:] = hidden + visible
    boundary.records.update({name: Denied(f"Private candidate {name}") for name in hidden})
    boundary.records[hidden[-1]] = Missing("Disappeared payment")
    boundary.records.update({name: receipt(name, "EXACT-INVOICE") for name in visible})

    first = run(boundary, query="exact-invoice", date=DAY)
    assert first == {
        "items": [
            {"payment": name, "invoice": "EXACT-INVOICE", "posting_date": DAY,
             "customer": "Straße Patient_%", "mode": "Cash", "amount": 49.5,
             "currency": "THB", "can_attach": True}
            for name in visible[:20]
        ],
        "has_more": True,
    }
    scans = [entry.kwargs for entry in boundary.frappe.get_list.call_args_list]
    assert len(scans) > 1
    assert scans[0]["limit_start"] == 0
    for previous, current in zip(scans, scans[1:]):
        assert current["limit_start"] == previous["limit_start"] + previous["limit_page_length"]
    assert all(scan["filters"] == {**FILTERS, "posting_date": DAY} for scan in scans)
    assert all(kwargs == {"search_query": "exact-invoice"} for _, kwargs in boundary.proof.call_args_list)
    assert boundary.frappe.local.message_log == []
    boundary.gate.assert_called_once_with(
        boundary.gateway, ("CAS",), begun=True, strict_selection=True, include_roles=True,
    )
    boundary.frappe.permissions.get_roles.assert_called_once_with(ACTOR, with_standard=False)
    boundary.gateway.suppress_traceback.assert_called_once_with()
    boundary.gateway.mark_no_store.assert_called_once_with()
    boundary.gateway.csrf_token_valid.assert_called_once_with(CSRF)

    last = run(boundary, query="exact-invoice", offset=20)
    assert [item["payment"] for item in last["items"]] == visible[20:]
    assert last["has_more"] is False
    boundary.candidates[:] = hidden
    assert run(boundary, query="hidden") == {"items": [], "has_more": False}


def test_denied_and_unmatched_tail_do_not_set_has_more(boundary):
    visible = [f"PAY-{i:02}" for i in reversed(range(20))]
    boundary.candidates[:] = visible + ["DENIED", "UNMATCHED"]
    boundary.records.update({name: receipt(name, name, label="Matching") for name in visible})
    boundary.records.update({
        "DENIED": Denied("Matching"),
        "UNMATCHED": None,
    })

    result = run(boundary, query="matching")
    assert [item["payment"] for item in result["items"]] == visible
    assert result["has_more"] is False
    assert boundary.frappe.local.message_log == []


@pytest.mark.parametrize("query,matches", [
    ("inv-1", True),
    ("pay-1", True),
    ("STRASSE PATIENT_%", True),
    ("cust-1", True),
    ("_%", True),
    ("atient_%x", False),
    ("wrong-invoice", False),
    ("other-shift", False),
])
def test_search_uses_only_verified_literal_fields(rpc, query, matches):
    rpc.db.get_all.return_value = ["Clinic Cashier"]
    rpc.frappe.get_list = Mock(return_value=[rpc.payment.name])
    rpc.payment.owner = "other-shift@example.test"
    rpc.invoice.customer_name = "Straße Patient_%"

    result = payment_history.history(rpc.gateway, {**PAYLOAD, "query": query}, CSRF)
    assert [item["payment"] for item in result["items"]] == (["PAY-1"] if matches else [])
    assert result["has_more"] is False
    checked_doctypes = [args[0] for args, kwargs in rpc.frappe.has_permission.call_args_list
                       if kwargs["ptype"] == "read" and kwargs["ignore_share_permissions"] is True]
    assert checked_doctypes[:2] == ["Payment Entry", "Sales Invoice"]
    clinical_reads = [args[0] for args, _ in rpc.db.get_value.call_args_list
                      if args[0] in ("Patient Appointment", "Patient")]
    assert clinical_reads == (["Patient Appointment", "Patient"] if matches else [])
    assert rpc.frappe.local.message_log == []


@pytest.mark.parametrize("payment_write,file_create,can_attach", [
    (True, True, True), (False, True, False), (True, False, False),
])
def test_attachment_hint_checks_nonshare_permission_without_writing(
    boundary, payment_write, file_create, can_attach,
):
    boundary.candidates.append("PAY-1")
    payment, _ = boundary.records["PAY-1"] = receipt("PAY-1", "INV-1")

    def permission(doctype, *, ptype, user, ignore_share_permissions, doc=None):
        assert user == ACTOR and ignore_share_permissions is True
        if doctype == "Payment Entry":
            assert ptype == "write" and doc is payment
            return payment_write
        assert doctype == "File" and ptype == "create" and doc is None
        return file_create

    boundary.frappe.has_permission.side_effect = permission
    assert run(boundary)["items"][0]["can_attach"] is can_attach
    boundary.proof.assert_called_once_with(boundary.gateway, ACTOR, "PAY-1", search_query="")
    assert {entry[0] for entry in boundary.frappe.mock_calls} == {"get_list", "has_permission"}


@pytest.mark.parametrize("doctype,field", [
    ("Sales Invoice", "customer_name"), ("Sales Invoice", "customer"),
    ("Payment Entry", "posting_date"), ("Payment Entry", "paid_amount"),
    ("Payment Entry", "paid_from_account_currency"), ("Payment Entry", "mode_of_payment"),
])
def test_unreadable_fields_are_not_used_for_output_or_matching(boundary, doctype, field):
    boundary.candidates.append("PAY-1")
    boundary.records["PAY-1"] = receipt("PAY-1", "INV-1")

    def check(checked_doctype, fields):
        if checked_doctype == doctype and field in fields:
            raise LinkedFieldAccessError("Private field")

    boundary.gateway._linked_fields.side_effect = check
    with pytest.raises(Denied, match="Not permitted"):
        run(boundary, query="strasse")
    boundary.frappe.get_list.assert_not_called()


@pytest.mark.parametrize("kind", [
    "csrf", "no-selection", "wrong-role", "latch", "audit", "impersonation",
    "cookie", "authorization", "different-user", "different-sid", "sit", "role-drift",
])
def test_gate_denies_before_native_discovery(boundary, kind):
    session = boundary.frappe.session
    request = boundary.frappe.local.request
    if kind == "no-selection":
        boundary.gate.return_value = None
    elif kind == "wrong-role":
        boundary.gate.return_value = (object(), boundary.view, "MGR", ("Clinic Manager",))
    elif kind == "latch":
        session.user = boundary.view.user = LATCH_ACTOR
    elif kind in ("audit", "impersonation"):
        session.data["audit_user" if kind == "audit" else "impersonated_by"] = "other"
    elif kind == "cookie":
        request.cookies = {"sid": "other"}
    elif kind == "authorization":
        request.headers["Authorization"] = "token not-browser"
    elif kind == "different-user":
        session.user = "other"
    elif kind == "different-sid":
        session.sid = "other"
    elif kind == "sit":
        boundary.gateway.site = SIT_SITE
    elif kind == "role-drift":
        boundary.frappe.permissions.get_roles.return_value = ["Clinic Cashier", "Unexpected Role"]

    with pytest.raises(Denied, match="Not permitted"):
        payment_history.history(boundary.gateway, PAYLOAD, None if kind == "csrf" else CSRF)
    boundary.gateway.mark_no_store.assert_called_once_with()
    boundary.frappe.get_list.assert_not_called()
    boundary.proof.assert_not_called()


@pytest.mark.parametrize("payload", [
    None, {}, {**PAYLOAD, "extra": 1}, {**PAYLOAD, "query": 1}, {**PAYLOAD, "date": None},
    {**PAYLOAD, "date": "20261226"}, {**PAYLOAD, "date": "2026-02-30"},
    {**PAYLOAD, "offset": -1}, {**PAYLOAD, "offset": 1.0}, {**PAYLOAD, "offset": True},
])
def test_rejects_invalid_page_request(boundary, payload):
    with pytest.raises(Denied, match="Not permitted"):
        payment_history.history(boundary.gateway, payload, CSRF)
    boundary.frappe.get_list.assert_not_called()


def test_shared_link_field_denial_is_not_a_match(boundary):
    boundary.candidates.append("PAY-1")
    boundary.records["PAY-1"] = LinkedFieldAccessError("Private linked field")
    assert run(boundary, query="PAY-1") == {"items": [], "has_more": False}
    assert boundary.frappe.local.message_log == []


def test_unexpected_native_error_is_not_an_empty_page(boundary):
    boundary.candidates.append("PAY-1")
    boundary.records["PAY-1"] = RuntimeError("DB unavailable")
    with pytest.raises(RuntimeError, match="DB unavailable"):
        run(boundary)
    assert boundary.frappe.local.message_log == []


@pytest.mark.parametrize("currency,linked,eligible", [
    ("THB", True, True),
    ("EUR", True, True),
    ("THB", False, False),
    ("euR", True, False),
    ("EURO", True, False),
])
def test_history_runs_shared_receipt_proof(rpc, currency, linked, eligible):
    rpc.db.get_all.return_value = ["Clinic Cashier"]
    rpc.frappe.get_list = Mock(return_value=[rpc.payment.name])
    rpc.payment.owner = "former-shift@example.test"
    rpc.customer.disabled = 1
    rpc.invoice.customer_name = "Authorized Patient"
    rpc.payment.paid_from_account_currency = rpc.payment.paid_to_account_currency = currency
    rpc.invoice.currency = rpc.invoice.party_account_currency = currency
    get_value = rpc.db.get_value.side_effect
    rpc.db.get_value.side_effect = (
        lambda *args, **kwargs: 1 if args == ("Currency", currency, "enabled") else get_value(*args, **kwargs)
    )
    if not linked:
        rpc.visit["ref_sales_invoice"] = "UNRELATED"

    result = payment_history.history(rpc.gateway, {**PAYLOAD, "query": "authorized"}, CSRF)

    assert result == {
        "items": [{
            "payment": "PAY-1", "invoice": "INV-1", "posting_date": "2026-12-21",
            "customer": "Authorized Patient", "mode": "Cash", "amount": 60,
            "currency": currency, "can_attach": True,
        }] if eligible else [],
        "has_more": False,
    }
    checked_documents = [args[0] for args, _ in rpc.frappe.get_doc.call_args_list]
    assert checked_documents == (
        ["Payment Entry", "Sales Invoice", "Customer", "Company"]
        if currency in ("THB", "EUR") else ["Payment Entry"]
    )
    assert all(not kwargs.get("for_update")
               for _, kwargs in rpc.db.get_value.call_args_list + rpc.frappe.get_doc.call_args_list)
    assert rpc.frappe.local.message_log == []
