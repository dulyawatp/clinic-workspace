from copy import deepcopy
import sys
from types import ModuleType, SimpleNamespace

import pytest


class Doc(SimpleNamespace):
    def as_dict(self):
        return vars(self).copy()

    def is_new(self):
        return self.name is None


@pytest.fixture
def native(monkeypatch):
    actor = "pharmacist@example.test"
    mr = Doc(doctype="Medication Request", name="MR-1", docstatus=1, company="Clinic",
             patient="PAT-1", medication_item="Med", quantity=2)
    quantity = dict(item_code="Med", qty=2, stock_qty=2, uom="Unit",
                    stock_uom="Unit", conversion_factor=1)
    invoice_item = Doc(doctype="Sales Invoice Item", name="SI-L1", parent="SI-1",
                       parenttype="Sales Invoice", parentfield="items", docstatus=1, idx=1,
                       reference_dt=mr.doctype, reference_dn=mr.name, delivered_qty=0,
                       rate=50, amount=100, modified="before", modified_by="cashier", **quantity)
    service = Doc(**{**vars(invoice_item), "name": "SI-L2", "idx": 2, "item_code": "Service",
                     "reference_dt": "Service Request", "reference_dn": "SR-1"})
    invoice = Doc(doctype="Sales Invoice", name="SI-1", docstatus=1, company=mr.company,
                  customer="Customer", patient=mr.patient, currency="THB", owner="cashier",
                  update_stock=0, status="Paid", outstanding_amount=0, items=[invoice_item, service])
    payment = Doc(doctype="Payment Entry", name="PE-1", docstatus=1, company=mr.company,
                  party=invoice.customer, references=[Doc(reference_doctype=invoice.doctype,
                                                          reference_name=invoice.name)])
    picked = Doc(doctype="Pick List Item", name="PICK-L1", parent="PICK-1",
                 parenttype="Pick List", parentfield="locations", docstatus=1, idx=1,
                 custom_medication_request=mr.name, picked_qty=2, delivered_qty=0,
                 warehouse="Pharmacy", **quantity)
    pick = Doc(doctype="Pick List", name=picked.parent, docstatus=1, company=mr.company,
               purpose="Delivery", pick_manually=1, locations=[picked],
               delivery_status="Not Delivered", per_delivered=0)
    item = Doc(doctype="Item", name="Med", is_stock_item=1, has_batch_no=0,
               has_serial_no=0, disabled=0, stock_uom="Unit")
    warehouse = Doc(doctype="Warehouse", name=picked.warehouse, company=mr.company,
                    disabled=0, is_group=0)
    balance = Doc(doctype="Bin", name="BIN-1", company=mr.company, item_code="Med",
                  warehouse=picked.warehouse, stock_uom="Unit", actual_qty=7)
    line = Doc(doctype="Delivery Note Item", name=None, docstatus=0, parent=None,
               parenttype="Delivery Note", parentfield="items", idx=1,
               against_sales_invoice=invoice.name, si_detail=invoice_item.name,
               warehouse="Invoice warehouse", rate=50, amount=100, billed_amt=0, returned_qty=0, **quantity)
    draft = Doc(doctype="Delivery Note", name=None, owner=actor, docstatus=0, company=mr.company,
                customer=invoice.customer, currency=invoice.currency, is_return=0,
                issue_credit_note=0, is_internal_customer=0, items=[line], packed_items=[])
    docs = {(doc.doctype, doc.name): deepcopy(doc) for doc in
            (invoice, payment, mr, pick, item, warehouse, balance)}
    leaves = {"Sales Invoice Item": ("Sales Invoice", "items"),
              "Delivery Note Item": ("Delivery Note", "items"),
              "Pick List Item": ("Pick List", "locations")}
    state = Doc(actor=actor, docs=docs, draft=draft, invoice=invoice, payment=payment, mr=mr,
                pick=pick, item=item, flags={"selected_children": {"items": ["old"]}},
                writes=[], locks=[], deny=set(), level_two=True, map_error=False, after_insert=lambda: None,
                after_submit=lambda: None, shared=True, paid=True, hidden=[])

    def stored_rows(doctype):
        if doctype not in leaves:
            return [doc for (kind, _), doc in docs.items() if kind == doctype]
        kind, table = leaves[doctype]
        return [row for (dt, _), doc in docs.items() if dt == kind for row in getattr(doc, table)]

    def values(doctype, filters, fields, **kwargs):
        source = stored_rows(doctype)
        if doctype == "Delivery Note Item":
            source = [*source, *state.hidden]
        return [{f: getattr(row, f, None) for f in fields} for row in source if all(
            getattr(row, k, None) == v for k, v in filters.items()
        )][:kwargs.get("limit")]

    def value(doctype, name, fields, **kwargs):
        found = values(doctype, {"name": name}, fields, limit=1)
        return found[0] if found else None

    def get_doc(doctype, name, **kwargs):
        if kwargs.get("for_update"):
            state.locks.append((doctype, name))
        return deepcopy(docs[(doctype, name)])

    def get_meta(doctype, **kwargs):
        return Doc(get_field=lambda key: Doc(permlevel=2 if doctype == line.doctype and
                                             key == "custom_medication_request" else 0),
                   get_permlevel_access=lambda *args, **kwargs: [0, 2] if state.level_two else [0])

    frappe = Doc(session=Doc(user=actor), flags=state.flags, get_doc=get_doc, get_meta=get_meta,
                 permissions=Doc(has_permission=lambda doctype, *, ptype, **kw:
                                 (doctype, ptype) not in state.deny),
                 db=Doc(get_value=value, get_values=values))
    state.gateway = Doc(frappe=frappe)

    def mapped(name):
        assert name == invoice.name
        assert frappe.flags["selected_children"] == {"items": [invoice_item.name]}
        if state.map_error:
            raise RuntimeError("mapper failed")
        return draft

    def insert():
        state.writes.append("insert")
        draft.name, line.name = "DN-1", "DN-L1"
        line.parent = draft.name
        docs[(draft.doctype, draft.name)] = deepcopy(draft)
        state.after_insert()
        return draft

    def submit():
        state.writes.append("submit")
        draft.docstatus = line.docstatus = 1
        line.billed_amt = line.amount
        docs[(draft.doctype, draft.name)] = deepcopy(draft)
        stored_invoice_item = docs[(invoice.doctype, invoice.name)].items[0]
        stored_invoice_item.delivered_qty = 2
        stored_invoice_item.modified, stored_invoice_item.modified_by = "after", actor
        stored_pick = docs[(pick.doctype, pick.name)]
        stored_pick.locations[0].delivered_qty = 2
        stored_pick.delivery_status, stored_pick.per_delivered = "Fully Delivered", 100
        docs[(balance.doctype, balance.name)].actual_qty -= 2
        state.after_submit()
        # Simulate native billing reload replacing the original child object.
        draft.items = [deepcopy(by_name(draft.doctype, draft.name).items[0])]
        return draft

    def by_name(doctype, name):
        return docs[(doctype, name)]

    def prepare(gateway, invoice_name, request_name, token):
        assert (gateway, invoice_name, request_name, token) == (
            state.gateway, invoice.name, mr.name, "a" * 64,
        )
        return invoice, payment, invoice_item, mr, pick

    def paid(gateway, name):
        if not state.paid:
            raise ValueError()
        return get_doc(invoice.doctype, name), get_doc(payment.doctype, payment.name)

    def shared(*args, **kwargs):
        if not state.shared:
            raise ValueError()
        return {}, mr, {}, {"patient", "quantity"}, "PHA-Clinic"

    for path, attr, function in (
        ("erpnext.accounts.doctype.sales_invoice.sales_invoice", "make_delivery_note", mapped),
        ("clinic_ui.runtime.dispensing_handover", "prepare_handover", prepare),
    ):
        module = ModuleType(path)
        setattr(module, attr, function)
        monkeypatch.setitem(sys.modules, path, module)

    from clinic_ui.runtime import dispensing_delivery as runtime

    monkeypatch.setattr(runtime.dispensing_history, "_require_pharmacy_actor", lambda gateway: actor)
    monkeypatch.setattr(runtime.dispensing_history, "_project_shared_request", shared)
    monkeypatch.setattr(runtime.dispensing_orders, "_is_current_member", lambda *args: True)
    monkeypatch.setattr(runtime, "paid_visit", paid)
    monkeypatch.setattr(runtime, "_require_fields", lambda *args, **kwargs: None)
    draft.insert, draft.submit = insert, submit
    state.preflight = lambda: runtime.preflight_delivery(state.gateway, invoice, payment, invoice_item, mr, pick)
    state.submit = lambda: runtime.submit_handover(state.gateway, invoice.name, mr.name, "a" * 64)
    state.status = lambda: runtime.handover_status(state.gateway, invoice.name, mr.name)
    return state


def test_native_mapper_posts_exact_whole_line_and_restores_selection(native):
    assert native.submit() == "DN-1"
    assert native.flags == {"selected_children": {"items": ["old"]}}
    note = native.docs[("Delivery Note", "DN-1")]
    row, = note.items
    assert (row.against_sales_invoice, row.si_detail, row.against_pick_list, row.pick_list_item,
            row.custom_medication_request, row.warehouse) == (
                "SI-1", "SI-L1", "PICK-1", "PICK-L1", "MR-1", "Pharmacy",
    )
    assert native.writes == ["insert", "submit"]
    assert native.docs[("Bin", "BIN-1")].actual_qty == 5


def test_mapper_failure_restores_absent_selection(native):
    native.flags.clear()
    native.map_error = True
    with pytest.raises(RuntimeError, match="mapper failed"):
        native.submit()
    assert native.flags == {}
    assert native.writes == []


@pytest.mark.parametrize("writable", [True, False])
def test_read_only_preflight_checks_level_two_without_inserting(native, writable):
    native.level_two = writable
    before = deepcopy(native.docs)
    if writable:
        note, _, _, _ = native.preflight()
        assert note.is_new()
        row, = note.items
        assert (row.si_detail, row.pick_list_item, row.custom_medication_request, row.warehouse) == (
            "SI-L1", "PICK-L1", "MR-1", "Pharmacy",
        )
    else:
        with pytest.raises(ValueError, match="Delivery unavailable"):
            native.preflight()
    assert native.flags == {"selected_children": {"items": ["old"]}}
    assert native.docs == before
    assert native.writes == []
    assert native.locks == []


@pytest.mark.parametrize("problem", ["extra", "wrong-child", "warehouse-transfer", "serial", "level",
                                     "no-submit", "changed-draft", "nonstock"])
def test_bad_mapping_or_permissions_cannot_submit(native, problem):
    row = native.draft.items[0]
    if problem == "extra":
        native.draft.items.append(deepcopy(row))
    elif problem == "wrong-child":
        row.si_detail = "SI-L2"
    elif problem == "warehouse-transfer":
        row.target_warehouse = "Other"
    elif problem == "serial":
        row.serial_no = "SER-1"
    elif problem == "level":
        native.level_two = False
    elif problem == "no-submit":
        native.deny.add(("Delivery Note", "submit"))
    elif problem == "nonstock":
        native.docs[("Item", "Med")].is_stock_item = 0
    else:
        native.after_insert = lambda: setattr(native.docs[("Delivery Note", "DN-1")].items[0],
                                              "pick_list_item", "WRONG")
    with pytest.raises(ValueError):
        native.submit()
    assert native.writes == (["insert"] if problem == "changed-draft" else [])


@pytest.mark.parametrize(("doctype", "name", "child", "field", "value"), [
    ("Delivery Note", "DN-1", 0, "name", "REPLACED"),
    ("Delivery Note", "DN-1", 0, "billed_amt", 0),
    ("Sales Invoice", "SI-1", 0, "delivered_qty", 1),
    ("Sales Invoice", "SI-1", 1, "delivered_qty", 2),
    ("Sales Invoice", "SI-1", 1, "item_code", "Other"),
    ("Sales Invoice", "SI-1", 1, "modified_by", "unexpected"),
    ("Pick List", "PICK-1", 0, "stock_qty", 3),
    ("Pick List", "PICK-1", 0, "delivered_qty", 1),
    ("Bin", "BIN-1", None, "actual_qty", 4),
])
def test_post_submit_drift_never_returns_success(native, doctype, name, child, field, value):
    def drift():
        doc = native.docs[(doctype, name)]
        if child is not None:
            doc = (doc.locations if doctype == "Pick List" else doc.items)[child]
        setattr(doc, field, value)

    native.after_submit = drift
    with pytest.raises(ValueError):
        native.submit()
    assert native.writes == ["insert", "submit"]


@pytest.mark.parametrize("problem", [None, "other-owner", "not-shared", "not-paid", "unreadable",
                                     "competing-child", "wrong-row", "wrong-child-parent"])
def test_status_only_returns_exact_owned_authorized_native_note_without_writes(native, problem):
    assert native.status() is None
    assert native.submit() == "DN-1"
    note = native.docs[("Delivery Note", "DN-1")]
    if problem == "other-owner":
        note.owner = "other"
    elif problem == "not-shared":
        native.shared = False
    elif problem == "not-paid":
        native.paid = False
    elif problem == "unreadable":
        native.deny.add(("Delivery Note", "read"))
    elif problem == "competing-child":
        native.hidden.append(Doc(name="HIDDEN", parent="DN-HIDDEN", si_detail="SI-L1"))
    elif problem == "wrong-row":
        note.items[0].si_detail = "SI-L2"
    elif problem == "wrong-child-parent":
        note.items[0].parentfield = "other"
    assert native.status() == ("DN-1" if problem is None else None)
    assert native.writes == ["insert", "submit"]


def test_submit_rejects_changed_settled_invoice_customer(native):
    def drift():
        native.docs[("Sales Invoice", "SI-1")].customer = "Other customer"
        native.docs[("Payment Entry", "PE-1")].party = "Other customer"

    native.after_submit = drift
    with pytest.raises(ValueError):
        native.submit()
