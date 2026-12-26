"""Native supplier invoice settlement details and named submission."""

import importlib
from copy import deepcopy

import pytest

from .test_supplier_invoices import MULTI_REVIEW, PI, PO, PR, REVIEW, lane, multi, standalone
from .test_po_receipts import Denied, Invalid


@pytest.fixture
def settlement(lane):
    return prepare(lane)


def prepare(lane, review=REVIEW):
    module = importlib.import_module("clinic_ui.endpoints.supplier_settlement")
    saved = lane.ep.save_draft(lane.gateway, review, "token")
    lane.invoice = lane.docs[PI, saved["name"]]
    lane.invoice["owner"] = "different-actor"
    lane.events.clear()
    lane.settlement = module
    lane.expected = {
        **{key: review[key] for key in review if key != "receipt_modified"},
        "invoice": saved["name"], "modified": saved["modified"], "docstatus": 0,
        "uom": "Box", "outstanding": None, "can_pay": False, "can_submit": True,
    }
    if "items" in review:
        del lane.expected["uom"]
    return lane


def detail(s, payload=None, token="token"):
    return s.settlement.detail(s.gateway, {"invoice": "PI-1"} if payload is None else payload, token)


def submit(s, **kwargs):
    return s.settlement.submit_invoice(s.gateway, {"invoice": "PI-1", "modified": "v-pi", **kwargs}, "token")


def post(s, doc, outstanding):
    result = deepcopy(doc)
    result.update(docstatus=1, modified="v-posted", outstanding_amount=outstanding)
    for line in result["items"]:
        line.update(docstatus=1)
    s.docs[PI, "PI-1"] = result
    return result


def test_draft_detail_is_exact_and_does_not_require_owner(settlement):
    s = settlement
    assert detail(s) == s.expected
    assert not any(event[-1] is True for event in s.events)


@pytest.mark.parametrize("outstanding", [0, 12.5, 30])
def test_posted_detail_reports_native_outstanding(settlement, outstanding):
    s = settlement
    post(s, s.invoice, outstanding).update(is_paid=1, paid_amount=30, write_off_amount=1)
    s.masks[PI] = {"paid_amount", "write_off_amount", "cash_bank_account"}
    assert detail(s) == {**s.expected, "docstatus": 1, "modified": "v-posted",
                         "outstanding": outstanding, "can_submit": False, "can_pay": outstanding > 0}


def test_native_permission_controls_available_actions(settlement):
    s = settlement
    s.frappe.has_permission.side_effect = lambda dt, ptype, **_: ptype not in ("submit", "create")
    assert not detail(s)["can_submit"]
    with pytest.raises(Denied):
        submit(s)
    post(s, s.invoice, 10)
    assert not detail(s)["can_pay"]


@pytest.mark.parametrize("embedded", [
    {"is_paid": 1, "cash_bank_account": "Bank", "paid_amount": 30},
    {"paid_amount": 30}, {"base_paid_amount": 30},
    {"advances": [{"allocated_amount": 5}]}, {"total_advance": 5},
    {"allocate_advances_automatically": 1},
    {"write_off_amount": 1}, {"base_write_off_amount": 1},
])
def test_unpaid_submission_refuses_embedded_settlement_even_when_fields_are_hidden(settlement, embedded):
    s = settlement
    s.invoice.update(embedded)
    s.masks[PI] = set(embedded)
    s.gateway.submit_supplier_invoice = lambda _: pytest.fail("embedded settlement dispatched")
    assert detail(s) == {**s.expected, "can_submit": False}
    with pytest.raises(Denied):
        submit(s)


def test_detail_authorization_and_exact_payload(settlement):
    s = settlement
    with pytest.raises(Denied):
        detail(s, token="invalid")
    with pytest.raises(Invalid):
        detail(s, {"invoice": "PI-1", "docstatus": 1})
    with pytest.raises(Invalid):
        submit(s, doc={"doctype": PI})
    assert not s.events


@pytest.mark.parametrize("dt,field", [(PI, "bill_no"), (f"{PI} Item", "po_detail"),
                                      (PR, "company"), (f"{PO} Item", "item_code")])
def test_linked_field_read_permissions(settlement, dt, field):
    s = settlement
    s.masks[dt] = {field}
    with pytest.raises(Denied):
        detail(s)


@pytest.mark.parametrize("mutate", [
    lambda s: s.invoice.update(update_stock=1),
    lambda s: s.invoice.update(is_return=1),
    lambda s: s.invoice.update(company="Wrong"),
    lambda s: s.invoice.update(supplier="Wrong"),
    lambda s: s.invoice.update(currency="USD"),
    lambda s: s.invoice["items"].append(deepcopy(s.invoice["items"][0])),
    lambda s: s.invoice["items"][0].update(pr_detail="Wrong"),
    lambda s: s.invoice["items"][0].update(po_detail="Wrong"),
    lambda s: s.invoice["items"][0].update(purchase_order="Wrong"),
    lambda s: s.invoice["items"][0].update(parent="Wrong"),
    lambda s: s.pr_line.update(parent="Wrong"),
    lambda s: s.po_line.update(parent="Wrong"),
])
def test_rejects_off_lane_invoice_or_crossed_links(settlement, mutate):
    mutate(settlement)
    with pytest.raises(Invalid):
        detail(settlement)


def test_submit_dispatches_locked_same_native_doc_and_checks_readback(settlement):
    s = settlement

    def dispatch(doc):
        assert doc is s.invoice
        assert (PI, "PI-1", True) in s.events
        s.events.append(("submit", doc["name"]))
        post(s, doc, 31)

    s.gateway.submit_supplier_invoice = dispatch
    assert submit(s) == {**s.expected, "docstatus": 1, "modified": "v-posted",
                         "outstanding": 31, "can_submit": False, "can_pay": True}
    assert s.events.count(("submit", "PI-1")) == 1
    assert (PI, "PI-1", True) in s.events[s.events.index(("submit", "PI-1")) + 1:]
    s.frappe.db.commit.assert_not_called()


def test_stale_and_posted_invoice_cannot_dispatch(settlement):
    s = settlement
    s.gateway.submit_supplier_invoice = lambda _: pytest.fail("unexpected dispatch")
    assert submit(s, modified="older") == {"code": "STALE_VERSION"}
    post(s, s.invoice, 20)
    assert submit(s, modified="v-posted") == {"code": "STALE_VERSION"}


@pytest.mark.parametrize("field,value", [("bill_no", "changed"), ("grand_total", 40),
                                         ("docstatus", 0), ("update_stock", 1), ("is_paid", 1)])
def test_readback_mismatch_raises_after_native_dispatch(settlement, field, value):
    s = settlement
    s.gateway.submit_supplier_invoice = lambda doc: post(s, doc, 30).update({field: value})
    with pytest.raises(Invalid):
        submit(s)
    s.frappe.db.commit.assert_not_called()


def test_native_submit_rejection_propagates(settlement):
    s = settlement

    def dispatch(doc):
        raise Invalid("native billed amount rejection")

    s.gateway.submit_supplier_invoice = dispatch
    with pytest.raises(Invalid, match="native billed amount rejection"):
        submit(s)


def test_standalone_submit_checks_fresh_links_without_rechecking_draft_policy(standalone):
    s = prepare(standalone)
    s.po_required.reset_mock()
    s.po_required.side_effect = AssertionError("unexpected policy check")
    s.frappe.get_attr.reset_mock()

    def dispatch(doc):
        assert doc is s.invoice
        line, = doc["items"]
        assert (line["purchase_receipt"], line["pr_detail"]) == ("PR-1", "PRI-1")
        fresh = post(s, doc, 30)
        fresh["items"][0].update(purchase_order=None, po_detail="")

    s.gateway.submit_supplier_invoice = dispatch
    assert detail(s) == s.expected
    assert submit(s) == {**s.expected, "docstatus": 1, "modified": "v-posted",
                         "outstanding": 30, "can_submit": False, "can_pay": True}
    assert s.events.count((PI, "PI-1", True)) == 2
    assert not any(event[0] == PO for event in s.events)
    s.frappe.get_attr.assert_not_called()
    s.po_required.assert_not_called()


@pytest.mark.parametrize("changed_links", [
    {"purchase_order": "PO-1", "po_detail": "POI-1"},
    {"purchase_order": "PO-1"},
    {"po_detail": " "},
    {"purchase_order": False, "po_detail": 0},
    {"purchase_receipt": "PR-2"},
    {"pr_detail": "PRI-2"},
])
def test_standalone_submit_rejects_changed_readback_links(standalone, changed_links):
    s = prepare(standalone)
    s.gateway.submit_supplier_invoice = lambda doc: post(s, doc, 30)["items"][0].update(changed_links)
    with pytest.raises((Denied, Invalid)):
        submit(s)
    assert s.docs[PI, "PI-1"]["docstatus"] == 1
    s.frappe.db.commit.assert_not_called()


def test_standalone_detail_still_denies_hidden_empty_po_fields(standalone):
    s = prepare(standalone)
    s.masks[f"{PI} Item"] = {"po_detail"}
    with pytest.raises(Denied):
        detail(s)


def test_multi_settlement_reads_and_submits_exact_canonical_full_lines(multi):
    s = prepare(multi, MULTI_REVIEW)
    s.frappe.get_attr.reset_mock()
    s.po_required.reset_mock()
    s.invoice["items"].reverse()
    assert detail(s) == s.expected
    assert not any(event[-1] is True for event in s.events)

    def dispatch(doc):
        assert doc is s.invoice
        assert (PI, "PI-1", True) in s.events
        assert [(row["purchase_receipt"], row["pr_detail"]) for row in doc["items"]] == [
            ("PR-1", "PRI-0"), ("PR-1", "PRI-1"),
        ]
        post(s, doc, 84)["items"].reverse()

    s.gateway.submit_supplier_invoice = dispatch
    expected = {**s.expected, "modified": "v-posted", "docstatus": 1,
                "outstanding": 84, "can_submit": False, "can_pay": True}
    assert submit(s) == expected
    assert detail(s) == expected
    assert s.events.count((PI, "PI-1", True)) == 2
    s.po_required.assert_not_called()
    s.frappe.get_attr.assert_not_called()
    s.frappe.db.commit.assert_not_called()


@pytest.mark.parametrize("mutate", [
    lambda items: items.pop(),
    lambda items: items[1].update(name="PII-1"),
    lambda items: items[1].update(pr_detail="PRI-1"),
    lambda items: items[1].update(purchase_receipt="PR-2"),
    lambda items: items[1].update(purchase_order="PO-1", po_detail="POI-1"),
    lambda items: items[1].update(qty=1),
    lambda items: items[1].update(rate=21),
    lambda items: items[1].update(uom="Box"),
])
def test_multi_settlement_rejects_off_binding_before_dispatch(multi, mutate):
    s = prepare(multi, MULTI_REVIEW)
    mutate(s.invoice["items"])
    s.gateway.submit_supplier_invoice = lambda _: pytest.fail("off-binding invoice submitted")
    with pytest.raises(Invalid):
        submit(s)


@pytest.mark.parametrize("changed", [{"qty": 1}, {"name": "PII-3"}, {"pr_detail": "PRI-1"}])
def test_multi_submit_requires_fresh_identity_and_full_quantity(multi, changed):
    s = prepare(multi, MULTI_REVIEW)
    s.gateway.submit_supplier_invoice = lambda doc: post(s, doc, 84)["items"][1].update(changed)
    with pytest.raises(Invalid):
        submit(s)
    assert s.docs[PI, "PI-1"]["docstatus"] == 1
    s.frappe.db.commit.assert_not_called()
