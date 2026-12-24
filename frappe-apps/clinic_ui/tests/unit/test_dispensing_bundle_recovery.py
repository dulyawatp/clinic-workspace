from copy import deepcopy
import sys
from types import SimpleNamespace

import pytest


PICK = "Pick List"
ROW = "Pick List Item"
BUNDLE = "Serial and Batch Bundle"


@pytest.fixture
def bundle_recovery(monkeypatch):
    from clinic_ui.runtime import dispensing_bundle_recovery as recovery

    row = SimpleNamespace(
        doctype=ROW, name="ROW", parent="PICK", parenttype=PICK, parentfield="locations", docstatus=1,
        serial_and_batch_bundle="BUNDLE", batch_no="LOT", picked_qty=4,
    )
    pick = SimpleNamespace(doctype=PICK, name="PICK", docstatus=1, status="Open", locations=[row])
    bundle = SimpleNamespace(
        doctype=BUNDLE, name="BUNDLE", docstatus=1, is_cancelled=0,
        voucher_type=PICK, voucher_no=pick.name, voucher_detail_no=row.name,
        amended_from=None, returned_against=None,
    )
    docs = {(doc.doctype, doc.name): doc for doc in (pick, row, bundle)}
    reads = []
    state = SimpleNamespace(
        pick=pick, row=row, bundle=bundle, records=[], checked=[], invalid_bundle=False,
        extra_links=[], extra_dynamic=[], reads=reads, docs=docs,
    )

    def get_doc(doctype, name):
        return deepcopy(docs[doctype, name])

    def get_values(doctype, filters, fields, *, as_dict, cache, order_by, limit):
        assert as_dict and not cache and order_by is None and limit in (1, 2)
        reads.append((doctype, filters.copy()))
        rows = [vars(doc) for (dt, _), doc in docs.items() if doctype == dt]
        rows += [values for dt, values in state.records if dt == doctype]
        return [
            {key: values[key] for key in fields} for values in rows
            if all(values.get(key) == value for key, value in filters.items())
        ][:limit]

    def link(doc, doctype, name):
        return dict(doc=doc.name, reference_doctype=doctype, reference_docname=name)

    def static(doc, method="Delete"):
        assert method == "Delete"
        return (
            [link(doc, PICK, pick.name)] if doc.doctype == BUNDLE and row.serial_and_batch_bundle == bundle.name else []
        ) + [link(doc, dt, name) for target, dt, name in state.extra_links if target == doc.doctype]

    def dynamic(doc, method="Delete"):
        assert method == "Delete"
        return (
            [link(doc, BUNDLE, bundle.name) | {"at_position": ""}]
            if doc.doctype == PICK and bundle.voucher_no == pick.name else []
        ) + [
            link(doc, dt, name) | {"at_position": ""}
            for target, dt, name in state.extra_dynamic if target == doc.doctype
        ]

    def verify_outward_bundle(gateway, doc, child, batch, quantity):
        assert gateway is state.gateway and doc.name == pick.name and child.name == row.name
        state.checked.append((batch, quantity))
        if state.invalid_bundle:
            raise ValueError("unverified allocation")

    monkeypatch.setitem(sys.modules, "frappe.model.delete_doc", SimpleNamespace(
        get_linked_docs=static, get_dynamic_linked_docs=dynamic,
    ))
    monkeypatch.setitem(sys.modules, "clinic_ui.runtime.dispensing_bundles", SimpleNamespace(
        verify_outward_bundle=verify_outward_bundle,
    ))
    state.gateway = SimpleNamespace(frappe=SimpleNamespace(get_doc=get_doc, db=SimpleNamespace(get_values=get_values)))
    state.release = lambda: recovery.verify_bundle_release(state.gateway, deepcopy(pick))
    state.cancelled = lambda: recovery.verify_bundle_cancelled(state.gateway, deepcopy(pick), "BUNDLE")

    def simulate_cancel():
        pick.docstatus = row.docstatus = bundle.docstatus = 2
        pick.status = "Cancelled"
        row.serial_and_batch_bundle = None
        bundle.is_cancelled = 1
        bundle.voucher_no = ""

    state.simulate_cancel = simulate_cancel
    return state


def test_verified_reciprocal_links_allow_release_and_persisted_cancellation(bundle_recovery):
    state = bundle_recovery
    assert state.release() is None
    assert state.checked == [("LOT", 4)]
    state.simulate_cancel()
    assert state.cancelled() is None


def test_release_requires_verified_outward_allocation(bundle_recovery):
    bundle_recovery.invalid_bundle = True
    with pytest.raises(ValueError):
        bundle_recovery.release()


@pytest.mark.parametrize(("target", "field", "value"), [
    ("pick", "docstatus", 0), ("pick", "status", "Draft"), ("pick", "locations", []),
    ("row", "parentfield", "other"), ("row", "docstatus", 2),
    ("row", "batch_no", None), ("row", "picked_qty", 0), ("bundle", "docstatus", 0),
    ("bundle", "voucher_type", "Stock Entry"), ("bundle", "voucher_no", "OTHER"),
    ("bundle", "voucher_detail_no", "OTHER"), ("bundle", "is_cancelled", 1),
])
def test_release_rejects_inexact_reciprocal_bundle(bundle_recovery, target, field, value):
    setattr(getattr(bundle_recovery, target), field, value)
    with pytest.raises(ValueError):
        bundle_recovery.release()


@pytest.mark.parametrize(("doctype", "record"), [
    (ROW, dict(name="OTHER", parent="OTHER-PICK", serial_and_batch_bundle="BUNDLE", docstatus=2)),
    (ROW, dict(name="OTHER", parent="PICK", serial_and_batch_bundle="BUNDLE", docstatus=0)),
    ("Stock Ledger Entry", dict(name="SLE", serial_and_batch_bundle="BUNDLE",
                                voucher_type="Stock Entry", is_cancelled=1)),
    ("Stock Ledger Entry", dict(name="SLE", voucher_type=PICK, voucher_no="PICK")),
    ("Delivery Note Item", dict(name="DN", pick_list_item="ROW", docstatus=0)),
    ("Delivery Note Item", dict(name="DN", against_pick_list="PICK", docstatus=0)),
    ("Delivery Note Item", dict(name="DN", serial_and_batch_bundle="BUNDLE", docstatus=0)),
    ("Stock Reservation Entry", dict(name="SRE", from_voucher_type=PICK, from_voucher_no="PICK", docstatus=0)),
    ("Stock Reservation Entry", dict(name="SRE", voucher_detail_no="ROW", docstatus=2)),
    (BUNDLE, dict(name="OTHER", voucher_detail_no="ROW", voucher_no="", docstatus=2)),
])
@pytest.mark.parametrize("after", [False, True])
def test_recovery_rejects_stock_and_sharing_evidence_before_and_after(bundle_recovery, doctype, record, after):
    state = bundle_recovery
    state.records.append((doctype, record))
    if after:
        state.simulate_cancel()
    with pytest.raises(ValueError):
        (state.cancelled if after else state.release)()


@pytest.mark.parametrize(("links", "target", "doctype", "name"), [
    ("extra_links", PICK, "Custom", "OTHER"),
    ("extra_links", ROW, "Custom", "OTHER"),
    ("extra_links", BUNDLE, PICK, "PICK"),
    ("extra_dynamic", PICK, BUNDLE, "BUNDLE"),
    ("extra_dynamic", ROW, "Custom", "OTHER"),
    ("extra_dynamic", BUNDLE, "Custom", "OTHER"),
])
def test_release_rejects_unexpected_or_duplicate_native_backlinks(bundle_recovery, links, target, doctype, name):
    getattr(bundle_recovery, links).append((target, doctype, name))
    with pytest.raises(ValueError):
        bundle_recovery.release()


@pytest.mark.parametrize(("target", "field", "value"), [
    ("pick", "docstatus", 1), ("pick", "status", "Open"),
    ("row", "serial_and_batch_bundle", "BUNDLE"), ("row", "docstatus", 1),
    ("bundle", "docstatus", 1), ("bundle", "is_cancelled", 0),
    ("bundle", "voucher_no", "OTHER"), ("bundle", "voucher_detail_no", "OTHER"),
])
def test_readback_requires_cancelled_pick_and_exact_detached_bundle(bundle_recovery, target, field, value):
    state = bundle_recovery
    state.simulate_cancel()
    setattr(getattr(state, target), field, value)
    with pytest.raises(ValueError):
        state.cancelled()


def test_readback_uses_persisted_pick_not_in_memory_cancellation(bundle_recovery):
    from clinic_ui.runtime.dispensing_bundle_recovery import verify_bundle_cancelled

    state = bundle_recovery
    apparent = deepcopy(state.pick)
    apparent.docstatus = apparent.locations[0].docstatus = 2
    apparent.status = "Cancelled"
    apparent.locations[0].serial_and_batch_bundle = None
    with pytest.raises(ValueError):
        verify_bundle_cancelled(state.gateway, apparent, "BUNDLE")
