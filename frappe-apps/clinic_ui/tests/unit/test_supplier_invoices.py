"""Exact native purchase invoice draft and reconciliation boundary."""

import importlib
import sys
from copy import deepcopy
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from clinic_ui.endpoints import production_read
from clinic_ui.runtime.frappe_gateway import Gateway

from .test_po_receipts import Denied, Invalid, Missing, Row, RowDoc

SOURCE = {"receipt": "PR-1", "receipt_modified": "2026-12-17 09:00:00.123456"}
FACTS = dict(receipt_item="PRI-1", company="Clinic", supplier="SUP-1",
             item_code="MED-1", currency="THB", qty=3, rate=10, grand_total=30)
REVIEW = {**SOURCE, **FACTS, "bill_no": "BILL-1", "bill_date": "2026-12-16"}
MULTI_REVIEW = {
    **SOURCE, "company": "Clinic", "supplier": "SUP-1", "currency": "THB", "grand_total": 84,
    "bill_no": "BILL-1", "bill_date": "2026-12-16",
    "items": [
        {"receipt_item": "PRI-1", "item_code": "MED-1", "uom": "Box", "qty": 5, "rate": 10},
        {"receipt_item": "PRI-0", "item_code": "MED-1", "uom": "Each", "qty": 1.5, "rate": 20},
    ],
}
BILL_KEY = {key: REVIEW[key] for key in ("company", "supplier", "bill_no")}
PI = "Purchase Invoice"
PR = "Purchase Receipt"
PO = "Purchase Order"
MAPPER = "erpnext.stock.doctype.purchase_receipt.purchase_receipt.make_purchase_invoice"


@pytest.fixture
def lane(monkeypatch):
    from clinic_ui.endpoints import supplier_invoices

    frappe = Mock(PermissionError=Denied, ValidationError=Invalid, DoesNotExistError=Missing)
    frappe.local = SimpleNamespace(response={}, response_headers={}, flags=SimpleNamespace(),
                                  message_log=[])
    frappe.session.user = "pharmacy@example.test"
    frappe.throw.side_effect = lambda message, kind: (_ for _ in ()).throw(kind(message))
    frappe.has_permission.return_value = True
    frappe.permissions.has_user_permission.return_value = True
    frappe.permissions.get_user_permissions.return_value = {}
    frappe.permissions.get_role_permissions.return_value = {"read": 1, "if_owner": {}}
    frappe.get_hooks.return_value = {}
    frappe.db.exists.return_value = False
    frappe.db.get_single_value.return_value = 0

    pr_line = RowDoc(name="PRI-1", doctype=f"{PR} Item", parent="PR-1", parenttype=PR,
                     parentfield="items", docstatus=1, item_code="MED-1", uom="Box",
                     qty=5, rate=10, purchase_order="PO-1", purchase_order_item="POI-1")
    pr = RowDoc(name="PR-1", doctype=PR, company="Clinic", supplier="SUP-1", currency="THB",
                docstatus=1, status="To Bill", modified=datetime.fromisoformat(SOURCE["receipt_modified"]),
                owner="another-actor@example.test", items=[pr_line])
    po_line = RowDoc(name="POI-1", doctype=f"{PO} Item", parent="PO-1", parenttype=PO,
                     parentfield="items", docstatus=1, item_code="MED-1", uom="Box", rate=10)
    po = RowDoc(name="PO-1", doctype=PO, company="Clinic", supplier="SUP-1", currency="THB",
                docstatus=1, items=[po_line])
    mapped = RowDoc(doctype=PI, company="Clinic", supplier="SUP-1", currency="THB",
                    docstatus=0, update_stock=0, is_paid=0, grand_total=30,
                    items=[RowDoc(doctype=f"{PI} Item", item_code="MED-1", uom="Box",
                                  qty=3, rate=10, purchase_receipt="PR-1", pr_detail="PRI-1",
                                  purchase_order="PO-1", po_detail="POI-1")])
    docs = {(PR, "PR-1"): pr, (f"{PR} Item", "PRI-1"): pr_line, (PO, "PO-1"): po,
            (f"{PO} Item", "POI-1"): po_line}
    events, matches, masks, effects, hidden = [], [], {}, {}, set()
    changes = Mock()
    po_required = Mock(side_effect=lambda: events.append(("po_required",)))

    def get_list(dt, filters, **kw):
        if dt == PI:
            events.append(("visible bills", filters, False))
            return [Row(name=name) for name in matches if name not in hidden]
        return [Row(name=filters["name"])]

    def get_doc(dt, name, *, for_update=False):
        events.append((dt, name, for_update))
        try:
            return docs[dt, name]
        except KeyError:
            raise Missing() from None

    def get_value(dt, key, field, *, for_update=False):
        events.append((dt, key, for_update))
        if dt == "Supplier":
            return key
        if dt == "Payment Terms Template":
            return 1
        raise AssertionError(dt)

    def get_values(dt, key, *fields, for_update=False, **kw):
        events.append((dt, key, for_update))
        return list(matches) if dt == PI else effects.get(dt, [])

    def meta(dt):
        return SimpleNamespace(
            get_masked_fields=lambda parenttype=None: [Row(fieldname=f) for f in masks.get(dt, ())],
            get_field=lambda field: Row(permlevel=0),
        )

    def make(*args, **kwargs):
        events.append(("map", args, kwargs))
        draft = deepcopy(mapped)
        draft.insert = Mock(side_effect=lambda: insert(draft))
        draft.submit = Mock(side_effect=AssertionError("draft was posted"))
        draft.validate = Mock(side_effect=AssertionError("unexpected full validation"))
        draft.po_required = po_required
        return draft

    def insert(doc):
        events.append(("insert", doc["bill_no"]))
        doc.update(name="PI-1")
        fresh = deepcopy(RowDoc({k: v for k, v in doc.items()
                                 if k not in ("insert", "submit", "validate", "po_required")}))
        fresh.update(modified="v-pi", owner=frappe.session.user,
                     bill_date=date.fromisoformat(doc["bill_date"]))
        for i, line in enumerate(fresh["items"], 1):
            line.update(name=f"PII-{i}", parent="PI-1", parenttype=PI, parentfield="items", docstatus=0)
        changes(fresh)
        docs[PI, "PI-1"] = fresh
        matches.append("PI-1")

    frappe.get_doc.side_effect = get_doc
    frappe.get_list.side_effect = get_list
    frappe.get_meta.side_effect = meta
    frappe.get_attr.return_value = make
    frappe.db.get_value.side_effect = get_value
    frappe.db.get_values.side_effect = get_values
    frappe.db.exists.side_effect = lambda dt, key, **kw: bool(effects.get(dt))
    gateway = Gateway(frappe)
    gateway.setting = Mock(side_effect=AssertionError("unexpected site flag"))
    gateway.csrf_token_valid = lambda token: token == "token"
    auth = Mock(return_value=(None, Row(user=frappe.session.user), "PHA"))
    monkeypatch.setattr(production_read, "authorize_if_selected", auth)
    return SimpleNamespace(ep=supplier_invoices, gateway=gateway, frappe=frappe,
                           mapped=mapped, docs=docs, events=events, auth=auth, pr=pr,
                           po=po, pr_line=pr_line, po_line=po_line, matches=matches,
                           masks=masks, changes=changes, effects=effects, hidden=hidden,
                           po_required=po_required)


@pytest.fixture
def standalone(lane):
    lane.pr_line.update(purchase_order=None, purchase_order_item="")
    lane.mapped["items"][0].update(purchase_order="", po_detail=None)
    return lane


@pytest.fixture
def multi(standalone):
    s = standalone
    s.mapped["items"][0]["qty"] = s.pr_line["qty"]
    s.pr["items"].append(RowDoc(s.pr_line, name="PRI-0", uom="Each", qty=1.5, rate=20))
    s.mapped["items"].append(RowDoc(s.mapped["items"][0], pr_detail="PRI-0", uom="Each", qty=1.5, rate=20))
    s.mapped["grand_total"] = MULTI_REVIEW["grand_total"]
    return s


def invoke(lane, action, body=None, token="token"):
    return getattr(lane.ep, "save_draft" if action == "save" else action)(
        lane.gateway, body if body is not None else dict(SOURCE if action == "preview" else REVIEW), token,
    )


def test_preview_only_maps_exact_native_child_and_preserves_remaining_qty(lane):
    assert invoke(lane, "preview") == {
        **SOURCE, **FACTS, "uom": "Box", "bill_no": None, "bill_date": None,
        "name": None, "modified": None, "docstatus": 0,
    }
    lane.frappe.get_attr.assert_called_once_with(MAPPER)
    assert lane.events[-1] == ("map", ("PR-1",), {"args": {"filtered_children": ["PRI-1"]}})
    lane.auth.assert_called_once_with(lane.gateway, ("PHA",), begun=True,
                                      strict_selection=True, current_actor=True)
    assert not any(event[0] == "insert" for event in lane.events)
    lane.po_required.assert_not_called()


def test_standalone_preview_and_save_check_native_policy_without_fetching_order(standalone):
    s = standalone
    assert invoke(s, "preview") == {
        **SOURCE, **FACTS, "uom": "Box", "bill_no": None, "bill_date": None,
        "name": None, "modified": None, "docstatus": 0,
    }
    s.po_required.assert_called_once_with()
    assert not s.matches
    s.changes.side_effect = lambda doc: doc["items"][0].update(purchase_order=None, po_detail="")
    assert invoke(s, "save") == {
        **REVIEW, "uom": "Box", "name": "PI-1", "modified": "v-pi", "docstatus": 0,
    }
    line = s.docs[PI, "PI-1"]["items"][0]
    assert (line["purchase_receipt"], line["pr_detail"]) == ("PR-1", "PRI-1")
    assert s.po_required.call_count == 2
    insert = s.events.index(("insert", "BILL-1"))
    assert s.events[insert - 1] == ("po_required",)
    assert not any(event[0] in (PO, f"{PO} Item") for event in s.events)


def test_standalone_native_refusal_propagates_in_preview_and_after_policy_change(standalone):
    s = standalone
    rejection = Invalid("Purchase Order Required for item MED-1")
    s.po_required.side_effect = rejection
    with pytest.raises(Invalid) as refused:
        invoke(s, "preview")
    assert refused.value is rejection

    s.po_required.side_effect = None
    invoke(s, "preview")
    s.po_required.side_effect = rejection
    with pytest.raises(Invalid) as refused:
        invoke(s, "save")
    assert refused.value is rejection
    assert not s.matches
    assert s.po_required.call_count == 3


@pytest.mark.parametrize("pair", [("PO-1", None), ("", "POI-1"), (" ", ""), (False, None), (None, 0)])
@pytest.mark.parametrize("stage", ["receipt", "mapped", "readback"])
def test_standalone_rejects_malformed_po_pairs(standalone, stage, pair):
    s = standalone
    if stage == "receipt":
        s.pr_line.update(purchase_order=pair[0], purchase_order_item=pair[1])
    elif stage == "mapped":
        s.mapped["items"][0].update(purchase_order=pair[0], po_detail=pair[1])
    else:
        s.changes.side_effect = lambda doc: doc["items"][0].update(purchase_order=pair[0], po_detail=pair[1])
    with pytest.raises(Invalid):
        invoke(s, "save" if stage == "readback" else "preview")
    assert bool(s.matches) == (stage == "readback")
    assert s.po_required.call_count == (stage == "readback")
    if stage == "receipt":
        s.frappe.get_attr.assert_not_called()
    assert not any(event[0] in (PO, f"{PO} Item") for event in s.events)


@pytest.mark.parametrize("dt,field", [(f"{PR} Item", "purchase_order_item"), (f"{PI} Item", "po_detail")])
def test_standalone_still_requires_po_field_visibility(standalone, dt, field):
    standalone.masks[dt] = {field}
    with pytest.raises(Denied):
        invoke(standalone, "preview")
    standalone.po_required.assert_not_called()


def test_standalone_stale_duplicate_and_posted_recovery_skip_remapping(standalone):
    s = standalone
    saved = invoke(s, "save")
    s.frappe.get_attr.reset_mock()
    s.po_required.reset_mock(side_effect=True)
    s.po_required.side_effect = AssertionError("unexpected policy check")
    assert invoke(s, "save") == {"code": "OPERATION_CONFLICT"}
    s.pr["modified"] = "changed-by-native-post"
    assert invoke(s, "save") == {"code": "STALE_VERSION"}
    posted = s.docs[PI, "PI-1"]
    posted.update(docstatus=1, modified="posted")
    posted["items"][0].update(docstatus=1, purchase_order=None, po_detail="")
    assert invoke(s, "status") == {**saved, "docstatus": 1, "modified": "posted"}
    posted["items"][0].update(purchase_order="PO-1", po_detail="POI-1")
    assert invoke(s, "status") == {"code": "OPERATION_CONFLICT"}
    s.frappe.get_attr.assert_not_called()
    s.po_required.assert_not_called()


def test_multi_preview_and_save_map_once_and_return_canonical_full_lines(multi):
    s = multi
    s.mapped["items"].reverse()
    assert invoke(s, "preview") == {**MULTI_REVIEW, "bill_no": None, "bill_date": None,
                                    "name": None, "modified": None, "docstatus": 0}
    expected_map = ("map", ("PR-1",), {"args": {"filtered_children": ["PRI-1", "PRI-0"]}})
    assert s.events.count(expected_map) == 1
    s.po_required.assert_called_once_with()
    assert not s.matches

    s.events.clear()
    s.po_required.reset_mock()
    assert invoke(s, "save", MULTI_REVIEW) == {**MULTI_REVIEW, "name": "PI-1",
                                               "modified": "v-pi", "docstatus": 0}
    s.po_required.assert_called_once_with()
    assert s.events.count(expected_map) == 1
    assert s.events.count(("insert", "BILL-1")) == 1
    assert (s.events.index(("Supplier", "SUP-1", True)) < s.events.index((PR, "PR-1", True))
            < s.events.index((PI, BILL_KEY, True)) < s.events.index(expected_map)
            < s.events.index(("insert", "BILL-1")) < s.events.index((PI, "PI-1", True)))
    assert not any(event[0] in (PO, f"{PO} Item") for event in s.events)
    s.frappe.db.commit.assert_not_called()


@pytest.mark.parametrize("mutate", [
    lambda items: items.pop(),
    lambda items: items[1].pop("uom"),
    lambda items: items[1].update(extra=1),
    lambda items: items[1].update(qty=True),
    lambda items: items[1].update(rate=float("nan")),
    lambda items: items[1].update(receipt_item="PRI-1"),
])
@pytest.mark.parametrize("action", ["save", "status"])
def test_multi_review_payload_requires_exact_nested_schema(multi, mutate, action):
    body = deepcopy(MULTI_REVIEW)
    mutate(body["items"])
    with pytest.raises(Invalid):
        invoke(multi, action, body)
    assert multi.events == []


@pytest.mark.parametrize("mutate", [
    lambda items: items.reverse(),
    lambda items: items[1].update(receipt_item="PRI-2"),
    lambda items: items[1].update(item_code="OTHER"),
    lambda items: items[1].update(uom="Box"),
    lambda items: items[1].update(qty=1),
    lambda items: items[1].update(rate=21),
])
def test_multi_changed_review_does_not_insert(multi, mutate):
    body = deepcopy(MULTI_REVIEW)
    mutate(body["items"])
    with pytest.raises(Invalid):
        invoke(multi, "save", body)
    assert not multi.matches


@pytest.mark.parametrize("mutate", [
    lambda items: items[1].update(name="PRI-1"),
    lambda items: items[1].update(parent="PR-2"),
    lambda items: items[1].update(docstatus=0),
    lambda items: items[1].update(purchase_order="PO-1"),
    lambda items: items[1].update(purchase_order="PO-1", purchase_order_item="POI-1"),
    lambda items: [row.update(purchase_order="PO-1", purchase_order_item="POI-1") for row in items],
])
def test_multi_rejects_invalid_duplicate_and_po_linked_source_rows(multi, mutate):
    mutate(multi.pr["items"])
    with pytest.raises(Invalid):
        invoke(multi, "preview")
    multi.frappe.get_attr.assert_not_called()
    assert not any(event[0] in (PO, f"{PO} Item") for event in multi.events)


@pytest.mark.parametrize("mutate", [
    lambda items: items.pop(),
    lambda items: items.append(RowDoc(items[1], pr_detail="PRI-9")),
    lambda items: items[1].update(pr_detail="PRI-1"),
    lambda items: items[1].update(purchase_receipt="PR-2"),
    lambda items: items[1].update(purchase_order="PO-1", po_detail="POI-1"),
    lambda items: items[1].update(qty=1),
    lambda items: items[1].update(qty=2),
    lambda items: items[1].update(rate=21),
    lambda items: items[1].update(uom="Box"),
])
@pytest.mark.parametrize("stage", ["mapping", "readback"])
def test_multi_rejects_off_binding_or_not_full_lines(multi, mutate, stage):
    if stage == "mapping":
        mutate(multi.mapped["items"])
    else:
        multi.changes.side_effect = lambda doc: mutate(doc["items"])
    with pytest.raises(Invalid):
        invoke(multi, "save", MULTI_REVIEW)
    assert bool(multi.matches) == (stage == "readback")
    assert multi.po_required.call_count == (stage == "readback")
    multi.frappe.db.commit.assert_not_called()


def test_multi_checks_second_receipt_and_invoice_row_permissions(multi):
    s = multi
    s.frappe.permissions.has_user_permission.side_effect = (
        lambda doc, **kw: doc.get("name") != "PRI-0"
    )
    with pytest.raises(Denied):
        invoke(s, "preview")
    s.frappe.get_attr.assert_not_called()

    s.frappe.permissions.has_user_permission.side_effect = (
        lambda doc, **kw: doc.get("name") != "PII-2"
    )
    with pytest.raises(Denied):
        invoke(s, "save", MULTI_REVIEW)
    assert s.matches == ["PI-1"]
    assert invoke(s, "status", MULTI_REVIEW) is None


def test_multi_stale_hidden_duplicate_and_posted_recovery_never_remap(multi):
    s = multi
    s.matches.append("HIDDEN")
    s.hidden.add("HIDDEN")
    assert invoke(s, "status", MULTI_REVIEW) is None
    assert invoke(s, "save", MULTI_REVIEW) == {"code": "OPERATION_CONFLICT"}
    s.frappe.get_attr.assert_not_called()
    s.matches.clear()
    saved = invoke(s, "save", MULTI_REVIEW)
    s.frappe.get_attr.reset_mock()
    s.po_required.reset_mock()
    s.pr.update(modified="changed-by-native-post", status="Closed")
    assert invoke(s, "save", MULTI_REVIEW) == {"code": "STALE_VERSION"}
    fresh = s.docs[PI, "PI-1"]
    fresh.update(docstatus=1, modified="posted", outstanding_amount=84)
    for line in fresh["items"]:
        line.update(docstatus=1)
    assert invoke(s, "status", MULTI_REVIEW) == {**saved, "docstatus": 1, "modified": "posted"}
    fresh["items"][1]["name"] = fresh["items"][0]["name"]
    assert invoke(s, "status", MULTI_REVIEW) == {"code": "OPERATION_CONFLICT"}
    s.po_required.assert_not_called()
    s.frappe.get_attr.assert_not_called()


def test_multi_save_policy_change_propagates_before_insert(multi):
    invoke(multi, "preview")
    rejection = Invalid("native requires a purchase order")
    multi.po_required.side_effect = rejection
    with pytest.raises(Invalid) as refused:
        invoke(multi, "save", MULTI_REVIEW)
    assert refused.value is rejection
    assert not multi.matches


@pytest.mark.parametrize("action", ["preview", "save", "status"])
def test_enrollment_workspace_and_csrf_are_checked_first(lane, action):
    with pytest.raises(Denied):
        invoke(lane, action, token="invalid")
    lane.auth.return_value = (None, None, "MGR")
    with pytest.raises(Denied):
        invoke(lane, action)
    lane.auth.return_value = None
    with pytest.raises(Denied):
        invoke(lane, action)
    assert lane.events == []


@pytest.mark.parametrize("field,value", [
    ("qty", True), ("rate", "10"), ("grand_total", float("inf")),
    ("bill_no", " BILL-1"), ("bill_date", "20261216"), ("bill_date", "2026-02-29"),
    ("receipt_item", []), ("name", "PI-1"),
])
def test_save_rejects_inexact_or_invalid_payload(lane, field, value):
    with pytest.raises(Invalid):
        invoke(lane, "save", {**REVIEW, field: value})
    assert lane.events == []


@pytest.mark.parametrize("mutate", [
    lambda l: l.pr.update(docstatus=0),
    lambda l: l.pr.update(is_return=1),
    lambda l: l.pr["items"].append(Row(l.pr_line, name="PRI-2")),
    lambda l: l.pr_line.update(parent="PR-2"),
    lambda l: l.po_line.update(parent="PO-2"),
    lambda l: l.po.update(currency="USD"),
    lambda l: l.mapped["items"][0].update(purchase_receipt="PR-2"),
    lambda l: l.mapped["items"][0].update(pr_detail="PRI-2"),
    lambda l: l.mapped["items"][0].update(purchase_order="PO-2"),
    lambda l: l.mapped["items"][0].update(po_detail="POI-2"),
    lambda l: l.mapped["items"][0].update(rate=11),
    lambda l: l.mapped.update(supplier="Unexpected"),
    lambda l: l.mapped.update(update_stock=1),
    lambda l: l.mapped.update(is_paid=1),
    lambda l: l.mapped.update(advances=[{"allocated_amount": 1}]),
    lambda l: l.mapped.update(payment_terms_template="Allocate by Term"),
    lambda l: l.mapped.update(items=[]),
])
def test_preview_rejects_unsupported_or_unbound_native_mapping(lane, mutate):
    mutate(lane)
    with pytest.raises(Invalid):
        invoke(lane, "preview")


@pytest.mark.parametrize("doctype,field", [
    (PR, "supplier"), (PR, "return_against"), (f"{PR} Item", "purchase_order_item"),
    (PO, "currency"), (f"{PO} Item", "item_code"),
    (PI, "grand_total"), (f"{PI} Item", "rate"),
])
def test_preview_never_reads_masked_fields_into_review(lane, doctype, field):
    lane.masks[doctype] = {field}
    with pytest.raises(Denied):
        invoke(lane, "preview")


def test_price_writes_are_not_allowed_through_native_mapper(lane):
    lane.frappe.db.get_single_value.return_value = 1
    with pytest.raises(Invalid):
        invoke(lane, "preview")
    lane.frappe.get_attr.assert_not_called()


def test_save_checks_doc_create_and_never_bypasses_native_permissions(lane):
    lane.frappe.has_permission.side_effect = (
        lambda dt, ptype, doc=None: not (dt == PI and ptype == "create" and doc is not None)
    )
    with pytest.raises(Denied):
        invoke(lane, "save")
    assert not any(event[0] == "insert" for event in lane.events)


def test_stale_save_refuses_at_locked_receipt_before_mapping(lane):
    lane.pr["modified"] = "changed"
    assert invoke(lane, "save") == {"code": "STALE_VERSION"}
    assert lane.frappe.local.response["http_status_code"] == 409
    assert lane.frappe.local.flags.clinic_ui_write_error_code == "STALE_VERSION"
    assert (PR, "PR-1", True) in lane.events
    lane.frappe.get_attr.assert_not_called()


def test_save_refuses_when_mapper_snapshot_predates_locked_receipt(lane):
    initial = deepcopy(lane.pr)
    initial["modified"] = "old-snapshot"
    get_doc = lane.frappe.get_doc.side_effect
    lane.frappe.get_doc.side_effect = lambda dt, name, for_update=False: (
        initial if dt == PR and not for_update else get_doc(dt, name, for_update=for_update)
    )
    assert invoke(lane, "save") == {"code": "STALE_VERSION"}
    assert (PR, "PR-1", True) in lane.events
    lane.frappe.get_attr.assert_not_called()


def test_save_locks_supplier_then_exact_receipt_and_inserts_one_native_draft(lane):
    assert invoke(lane, "save") == {
        **REVIEW, "uom": "Box", "name": "PI-1", "modified": "v-pi", "docstatus": 0,
    }
    events = lane.events
    assert events.index(("Supplier", "SUP-1", True)) < events.index((PR, "PR-1", True))
    assert events.index((PI, BILL_KEY, True)) < events.index(("insert", "BILL-1"))
    assert events.count(("insert", "BILL-1")) == 1
    assert events.index(("insert", "BILL-1")) < events.index((PI, "PI-1", True))
    assert (PR, "PR-1", True) in events
    lane.frappe.db.commit.assert_not_called()


@pytest.mark.parametrize("field,value", [
    ("owner", "Other"), ("docstatus", 1), ("grand_total", 31), ("update_stock", 1),
    ("update_stock", None), ("bill_no", "OTHER"), ("is_paid", 1),
])
def test_fresh_readback_mismatch_escapes_after_insert(lane, field, value):
    lane.changes.side_effect = lambda doc: doc.update({field: value})
    with pytest.raises(Invalid):
        invoke(lane, "save")
    assert lane.matches == ["PI-1"]
    lane.frappe.db.commit.assert_not_called()


@pytest.mark.parametrize("doctype", ["GL Entry", "Stock Ledger Entry", "Payment Ledger Entry",
                                     "Payment Entry Reference", "Serial and Batch Bundle"])
def test_fresh_draft_effect_must_rollback(lane, doctype):
    lane.effects[doctype] = ["unexpected"]
    with pytest.raises((Invalid, ValueError)):
        invoke(lane, "save")
    assert lane.matches == ["PI-1"]
    lane.frappe.db.commit.assert_not_called()


@pytest.mark.parametrize("field,value", [("qty", 4), ("grand_total", 31),
                                        ("rate", 11), ("receipt_item", "PRI-2")])
def test_changed_review_does_not_insert(lane, field, value):
    with pytest.raises(Invalid):
        invoke(lane, "save", {**REVIEW, field: value})
    assert lane.matches == []


def test_hidden_collision_does_not_insert_or_disclose_invoice(lane):
    lane.matches.append("HIDDEN")
    lane.hidden.add("HIDDEN")
    assert invoke(lane, "status") is None
    assert (PI, "HIDDEN", False) not in lane.events
    assert ("visible bills", BILL_KEY, False) in lane.events
    assert invoke(lane, "save") == {"code": "OPERATION_CONFLICT"}
    assert lane.frappe.local.response["http_status_code"] == 409
    assert lane.frappe.local.flags.clinic_ui_write_error_code == "OPERATION_CONFLICT"
    assert (PI, BILL_KEY, True) in lane.events
    lane.frappe.get_attr.assert_not_called()
    assert not any(event[0] == "insert" for event in lane.events)


@pytest.mark.parametrize("denial", ["doc", "field", "list"])
def test_status_cannot_distinguish_native_denial_from_absence(lane, denial):
    invoke(lane, "save")
    if denial == "doc":
        lane.frappe.permissions.has_user_permission.side_effect = (
            lambda doc, **kw: doc.get("name") != "PI-1"
        )
    elif denial == "field":
        lane.masks[PI] = {"bill_no"}
    else:
        lane.frappe.get_list.side_effect = Denied()
    assert invoke(lane, "status") is None
    assert lane.frappe.local.response == {}


def test_status_counts_only_readable_collisions_and_does_not_require_owner(lane):
    saved = invoke(lane, "save")
    visible = lane.docs[PI, "PI-1"]
    visible["owner"] = "another-actor"
    other = deepcopy(visible)
    other["name"] = other["items"][0]["parent"] = "PI-2"
    lane.docs[PI, "PI-2"] = other
    lane.matches.insert(0, "PI-2")
    lane.frappe.permissions.has_user_permission.side_effect = (
        lambda doc, **kw: doc.get("name") != "PI-2"
    )
    assert invoke(lane, "status") == saved
    lane.frappe.permissions.has_user_permission.side_effect = None
    assert invoke(lane, "status") == {"code": "OPERATION_CONFLICT"}


def test_status_absent_never_remaps_or_locks(lane):
    lane.pr["modified"] = "changed"
    assert invoke(lane, "status") is None
    lane.frappe.get_attr.assert_not_called()
    assert not any(event[-1] is True for event in lane.events)


@pytest.mark.parametrize("outstanding", [30, 12, 0])
def test_status_reconciles_exact_posted_invoice_without_remapping_after_source_version_change(lane, outstanding):
    saved = invoke(lane, "save")
    lane.frappe.get_attr.reset_mock()
    lane.pr["modified"] = "changed-by-native-post"
    posted = lane.docs[PI, "PI-1"]
    posted.update(docstatus=1, modified="posted", outstanding_amount=outstanding)
    posted["items"][0]["docstatus"] = 1
    assert invoke(lane, "status") == {**saved, "docstatus": 1, "modified": "posted"}
    lane.masks[PI] = {"outstanding_amount", "rounded_total"}
    assert invoke(lane, "status") == {**saved, "docstatus": 1, "modified": "posted"}
    assert invoke(lane, "status", {**REVIEW, "grand_total": 31}) == {"code": "OPERATION_CONFLICT"}
    lane.frappe.get_attr.assert_not_called()


def test_api_status_empty_sets_explicit_frappe_message(monkeypatch, lane):
    registered = {}

    def whitelist(**options):
        def decorator(func):
            registered[func.__name__] = options
            return func

        return decorator

    fake = SimpleNamespace(whitelist=whitelist, local=lane.frappe.local)
    monkeypatch.setitem(sys.modules, "frappe", fake)
    monkeypatch.setitem(sys.modules, "clinic_ui.api.patients", SimpleNamespace(
        _body=lambda kwargs: {k: v for k, v in kwargs.items() if k != "csrf_token"},
        _csrf_token=lambda kwargs: kwargs.get("csrf_token"),
    ))
    api = importlib.import_module("clinic_ui.api.supplier_invoices")
    try:
        monkeypatch.setattr(api, "Gateway", lambda: lane.gateway)
        assert api.status(**REVIEW, csrf_token="token") is None
        assert fake.local.response == {"message": None}
        assert registered == {action: {"methods": ["POST"]} for action in ("preview", "save", "status")}
    finally:
        sys.modules.pop(api.__name__, None)
