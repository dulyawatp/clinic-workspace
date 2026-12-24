import json
import sys
from contextlib import contextmanager
from types import SimpleNamespace as Doc
from unittest.mock import Mock

import pytest

from clinic_ui.runtime import dispensing_delivery, dispensing_history, dispensing_settlement
from clinic_ui.runtime.dispensing_release_facts import release_marker


@pytest.fixture
def visit(monkeypatch):
    import clinic_ui.runtime.dispensing_handover as handover

    actor = "pharmacist"
    events = []
    documents = {}
    rows = {}

    def add(doctype, name, **values):
        doc = Doc(doctype=doctype, name=name, modified="2026-12-22 09:00:03", **values)
        documents[doctype, name] = doc
        return doc

    request = add(
        "Medication Request", "MR-1", patient="PAT-1", patient_name="Patient One",
        company="Clinic", medication="Medicine", medication_item="ITEM", order_group="ENC-1",
        quantity=1, dosage="One", dosage_form="Tablet", period="Once", comment=None,
        status="active-Medication Request Status", docstatus=1, owner="doctor",
        modified_by="cashier", billing_status="Invoiced", qty_invoiced=0.0,
        practitioner="Doctor",
    )
    def delta(name, owner, creation, changed):
        return dict(name=name, owner=owner, creation=creation,
                    data=json.dumps(dict(changed=changed, added=[], removed=[], row_changed=[])))

    evidence = {}

    def release_and_bill(request):
        share = dict(
            name=f"SH-{request.name}", user=actor, share_doctype=request.doctype, share_name=request.name,
            owner="doctor", read=1, write=0, share=0, submit=0, everyone=0,
            creation="2026-12-22 09:00:01", modified="2026-12-22 09:00:01",
        )
        marker = release_marker(request, [share], "2026-12-22 09:00:00")
        request.custom_dispensing_release = marker
        request.qty_invoiced = 1.0
        versions = [
            delta(f"{request.name}-VER-2", "cashier", "2026-12-22 09:00:04",
                  [["billing_status", "Pending", "Invoiced"], ["qty_invoiced", 0.0, "1"]]),
            delta(f"{request.name}-VER-1", "doctor", "2026-12-22 09:00:02",
                  [["custom_dispensing_release", None, marker]]),
        ]
        evidence[request.name] = ([share], versions)

    release_and_bill(request)

    def clone(doc, name, **changes):
        values = {key: value for key, value in vars(doc).items() if key not in ("doctype", "name", "modified")}
        return add(doc.doctype, name, **(values | changes))

    invoice = add("Sales Invoice", "SI-1", owner="cashier", patient=request.patient,
                  company=request.company, items=[])
    payment = add("Payment Entry", "PE-1", references=[add("Payment Entry Reference", "PR-1")])
    appointment = add("Sales Invoice Item", "SII-0", reference_dt="Patient Appointment", reference_dn="APT-1",
                      docstatus=1, parent=invoice.name, parenttype=invoice.doctype, parentfield="items")
    line = add("Sales Invoice Item", "SII-1", reference_dt=request.doctype, reference_dn=request.name,
               item_code="ITEM", qty=1.0, stock_qty=1.0, delivered_qty=0.0, conversion_factor=1.0,
               stock_uom="Nos", uom="Nos", sales_order=None, so_detail=None, delivery_note=None,
               dn_detail=None, batch_no=None, serial_no=None, serial_and_batch_bundle=None,
               docstatus=1, parent=invoice.name, parenttype=invoice.doctype, parentfield="items")
    invoice.items[:] = [appointment, line]
    add("Patient Encounter", "ENC-1", patient=request.patient, company=request.company,
        appointment="APT-1", docstatus=1)
    pick_row = add(
        "Pick List Item", "PLI-1", parent="PL-1", parenttype="Pick List", parentfield="locations",
        custom_medication_request=request.name, item_code="ITEM", qty=1.0, stock_qty=1.0,
        picked_qty=1.0, conversion_factor=1.0, uom="Nos", stock_uom="Nos", warehouse="Stores",
        delivered_qty=0.0, docstatus=1, batch_no=None, serial_no=None, serial_and_batch_bundle=None,
        sales_order=None, sales_order_item=None, material_request=None, material_request_item=None,
        product_bundle_item=None, transferred_qty=0.0, stock_reserved_qty=0.0,
    )
    pick = add("Pick List", "PL-1", locations=[pick_row], company=request.company, purpose="Delivery",
               pick_manually=1, status="Open", docstatus=1, per_delivered=0.0, delivery_status="Not Delivered",
               owner=actor, customer=None, customer_name=None, parent_warehouse=None, material_request=None,
               work_order=None, amended_from=None)
    balance = add("Bin", "BIN-1", item_code="ITEM", warehouse="Stores", company=request.company,
                  stock_uom="Nos", actual_qty=1.0)
    add("Warehouse", "Stores", company=request.company, is_group=0, disabled=0)
    stock_item = add("Item", "ITEM", stock_uom="Nos", is_stock_item=1, has_batch_no=0, has_serial_no=0, disabled=0)

    def equivalents(a, b):
        return a.casefold() == b.casefold() if isinstance(a, str) and isinstance(b, str) else a == b

    def matches(row, field, value):
        if isinstance(value, list):
            op, operand = value
            if op == "in":
                return any(equivalents(row.get(field), item) for item in operand)
            if op == ">":
                return row[field].casefold() > operand.casefold()
            assert op == "!="
            return not equivalents(row.get(field), operand)
        return equivalents(row.get(field), value)

    def get_values(doctype, filters, fields, *, limit=None, **kwargs):
        values = [vars(doc) for (kind, _), doc in documents.items() if kind == doctype] + rows.get(doctype, [])
        if kwargs.get("order_by") == "name asc":
            values.sort(key=lambda row: row["name"].casefold())
        return [{field: row[field] for field in fields} for row in values
                if all(matches(row, field, value) for field, value in filters.items())][:limit]

    def get_doc(doctype, name, *, for_update=False):
        if for_update:
            events.append((doctype, name))
        return documents[doctype, name]

    def sql(query, args):
        assert "WHERE name = %s LIMIT 2" in query and "FOR UPDATE" not in query
        row = documents["Pick List Item", args[0]]
        return [(row.name, row.parent, row.parenttype, row.parentfield, row.custom_medication_request)]

    db = Doc(get_values=get_values, sql=sql)
    db.get_value = lambda doctype, name, fields, **kw: next(
        iter(get_values(doctype, {"name": name}, fields, limit=1)), None,
    )
    denied = set()

    def permitted(doctype, *, ptype, doc=None, **kwargs):
        return (doctype, ptype, getattr(doc, "name", None)) not in denied

    frappe = Doc(db=db, get_doc=get_doc, session=Doc(user=actor),
                 permissions=Doc(has_permission=permitted), has_permission=permitted, get_meta=lambda kind: kind)
    gateway = Doc(frappe=frappe, site="site.test")
    fields = set(vars(request))
    member = [True]
    monkeypatch.setattr(dispensing_history, "_require_pharmacy_actor", lambda gateway: frappe.session.user)

    def project(gateway, name, user, **kwargs):
        doc = documents["Medication Request", name]
        share, = evidence[name][0]
        return (dict(request=doc.name, company=doc.company, item_code=doc.medication_item,
                     medication=doc.medication, version=str(doc.modified)), doc, share, fields, "Pharmacy")

    monkeypatch.setattr(dispensing_history, "_project_shared_request", project)
    monkeypatch.setattr(handover, "_is_current_member", lambda gateway, group, user: member[0])
    monkeypatch.setattr(handover, "release_docinfo", lambda frappe, request: evidence[request.name])
    monkeypatch.setattr(handover, "_require_fields", lambda *args, **kwargs: None)
    from clinic_ui.runtime import dispensing_pick, dispensing_preparation
    monkeypatch.setattr(dispensing_preparation, "_require_fields", lambda *args, **kwargs: None)
    monkeypatch.setattr(dispensing_pick, "_require_fields", lambda *args, **kwargs: None)

    def paid(gateway, invoice_name, *, for_update=False):
        return (get_doc("Sales Invoice", invoice_name, for_update=for_update),
                get_doc("Payment Entry", payment.name, for_update=for_update))

    monkeypatch.setattr(dispensing_settlement, "paid_visit", paid)
    during_refresh = []
    after_refresh = []
    preflight = Mock()
    monkeypatch.setattr(dispensing_delivery, "preflight_delivery", preflight, raising=False)

    @contextmanager
    def refresh(frappe):
        events.append("fresh")
        for action in during_refresh:
            action()
        yield
        for action in after_refresh:
            action()

    monkeypatch.setattr(handover, "invoice_review_transaction", refresh)
    return Doc(handover=handover, gateway=gateway, actor=actor, events=events, rows=rows,
               request=request, invoice=invoice, payment=payment, line=line, pick=pick, pick_row=pick_row,
               balance=balance, during_refresh=during_refresh, after_refresh=after_refresh, preflight=preflight,
               stock_item=stock_item, versions=evidence[request.name][1],
               fields=fields, member=member, denied=denied, documents=documents,
               add=add, clone=clone, release_and_bill=release_and_bill)


def review(visit):
    return visit.handover.review_handover(visit.gateway, "SI-1")


def confirm(visit, token, request="MR-1"):
    return visit.handover.prepare_handover(visit.gateway, "SI-1", request, token)


@pytest.fixture
def sibling(visit):
    request = visit.clone(visit.request, "MR-2", qty_invoiced=0.0)
    visit.release_and_bill(request)
    line = visit.clone(visit.line, "SII-2", reference_dn=request.name)
    visit.invoice.items.append(line)
    visit.balance.actual_qty = 2.0
    return Doc(request=request, line=line)


@pytest.fixture
def picked_sibling(visit, sibling):
    sibling.pick_row = visit.clone(
        visit.pick_row, "PLI-2", parent="PL-2", custom_medication_request=sibling.request.name,
    )
    sibling.pick = visit.clone(visit.pick, "PL-2", locations=[sibling.pick_row])
    return sibling


@pytest.fixture
def tracked(visit, monkeypatch):
    from clinic_ui.runtime import dispensing_bundles

    monkeypatch.setattr(dispensing_bundles, "_require_fields", lambda *args, **kwargs: None)
    monkeypatch.setitem(sys.modules, "frappe.utils", Doc(today=lambda: "2026-12-24"))
    amounts = {"LOT-A": 1, "LOT-B": 1}
    quantity = Mock(side_effect=lambda *, batch_no, warehouse, item_code: amounts[batch_no])
    monkeypatch.setitem(sys.modules, "erpnext.stock.doctype.batch.batch", Doc(get_batch_qty=quantity))
    batch = visit.add("Batch", "LOT-A", item="ITEM", disabled=0, expiry_date="2026-12-24")
    visit.add("Batch", "LOT-B", item="ITEM", disabled=0, expiry_date=None)
    visit.stock_item.has_batch_no = 1
    roles = ["Pharmacy Workspace", "Clinic Pharmacy Batch Reader"]
    visit.gateway.fresh_user_roles = Mock(return_value=roles)
    visit.gateway.frappe.get_roles = Mock(return_value=[*roles, "All", "Desk User"])

    def attach(pick, row, lot):
        row.batch_no, row.serial_and_batch_bundle, row.use_serial_batch_fields = lot, f"BUNDLE-{pick.name}", 1
        fields = dispensing_bundles._outward_fields(
            row.serial_and_batch_bundle, pick.doctype, pick.name, row.name, pick.company, row.item_code, row.warehouse, 1,
        )
        name = fields.pop("name")
        entry = visit.add(
            "Serial and Batch Entry", f"ENTRY-{row.name}", batch_no=lot, serial_no=None, qty=-row.stock_qty,
            parent=name, parenttype="Serial and Batch Bundle", parentfield="entries",
            **{key: fields[key] for key in (
                "voucher_type", "voucher_no", "voucher_detail_no", "type_of_transaction", "item_code",
                "warehouse", "docstatus", "is_cancelled",
            )},
        )
        visit.add("Serial and Batch Bundle", name, **fields, entries=[entry], total_qty=-row.stock_qty)
        return entry

    entry = attach(visit.pick, visit.pick_row, batch.name)
    return Doc(batch=batch, entry=entry, attach=attach, amounts=amounts, quantity=quantity)


def test_tracked_handover_projects_only_lot_and_expiry(visit, tracked):
    row, = review(visit)
    assert row == {
        "request": "MR-1", "patient_name": "Patient One", "medication": "Medicine", "item_code": "ITEM",
        "quantity": 1, "stock_uom": "Nos", "warehouse": "Stores",
        "batch_no": "LOT-A", "expiry_date": "2026-12-24", "review_token": row["review_token"],
    }
    visit.preflight.assert_called_once_with(
        visit.gateway, visit.invoice, visit.payment, visit.line, visit.request, visit.pick,
    )
    tracked.quantity.assert_called_once_with(batch_no="LOT-A", warehouse="Stores", item_code="ITEM")
    assert confirm(visit, row["review_token"])[-1] is visit.pick


def test_tracked_confirmation_denies_revoked_batch_reader_before_fresh_lot_read(visit, tracked):
    row, = review(visit)
    tracked.quantity.reset_mock()

    def revoke():
        visit.gateway.fresh_user_roles.return_value.remove("Clinic Pharmacy Batch Reader")
        assert visit.gateway.fresh_user_roles.return_value == ["Pharmacy Workspace"]
        assert "Clinic Pharmacy Batch Reader" in visit.gateway.frappe.get_roles.return_value
        assert visit.gateway.frappe.permissions.has_permission("Batch", ptype="read", doc=tracked.batch)

    visit.during_refresh.append(revoke)
    with pytest.raises(ValueError, match="^Handover unavailable$"):
        confirm(visit, row["review_token"])
    assert visit.events[-1] == "fresh"
    visit.gateway.fresh_user_roles.assert_called_once_with(visit.actor)
    visit.gateway.frappe.get_roles.assert_called_once_with(visit.actor)
    tracked.quantity.assert_called_once_with(batch_no="LOT-A", warehouse="Stores", item_code="ITEM")


@pytest.mark.parametrize("invalid", ["bundle", "stored-row", "batch", "serial", "shortage", "expired"])
def test_tracked_handover_requires_exact_readable_selected_allocation(visit, tracked, monkeypatch, invalid):
    assert len(review(visit)) == 1
    if invalid == "bundle":
        tracked.entry.batch_no = "LOT-B"
    elif invalid == "stored-row":
        db = visit.gateway.frappe.db
        original = db.get_values

        def get_values(doctype, filters, fields, **kwargs):
            rows = original(doctype, filters, fields, **kwargs)
            if doctype == "Pick List Item" and "use_serial_batch_fields" in fields:
                rows[0]["batch_no"] = "LOT-B"
            return rows

        monkeypatch.setattr(db, "get_values", get_values)
    elif invalid == "batch":
        visit.denied.add(("Batch", "read", "LOT-A"))
    elif invalid == "serial":
        visit.stock_item.has_serial_no = 1
    elif invalid == "shortage":
        tracked.amounts["LOT-A"] = 0.5
    else:
        tracked.batch.expiry_date = "2026-12-23"
    visit.preflight.reset_mock()
    assert review(visit) == []
    visit.preflight.assert_not_called()


@pytest.mark.parametrize("changed", ["revision", "expiry", "quantity", "competing"])
def test_tracked_confirmation_rechecks_lot_and_competing_stock_after_locks(visit, tracked, changed):
    visit.balance.actual_qty = tracked.amounts["LOT-A"] = 3
    row, = review(visit)

    def mutate():
        if changed == "revision":
            tracked.batch.modified = "2026-12-22 10:00:00"
        elif changed == "expiry":
            tracked.batch.expiry_date = None
        elif changed == "quantity":
            tracked.amounts["LOT-A"] = 2
        else:
            parent = visit.clone(visit.pick, "PL-HIDDEN", docstatus=0)
            visit.clone(visit.pick_row, "PLI-HIDDEN", parent=parent.name, custom_medication_request="MR-HIDDEN",
                        docstatus=0, serial_and_batch_bundle=None)
            visit.denied.add(("Pick List", "read", parent.name))

    visit.during_refresh.append(mutate)
    with pytest.raises(ValueError, match="^Handover unavailable$"):
        confirm(visit, row["review_token"])
    assert visit.events[-1] == "fresh"
    visit.during_refresh.clear()
    changed_review, = review(visit)
    assert changed_review["review_token"] != row["review_token"]


@pytest.mark.parametrize("sibling_lot", ["LOT-A", "LOT-B"])
def test_tracked_group_checks_aggregate_with_exact_exclusions_in_fresh_scope(
    visit, tracked, picked_sibling, monkeypatch, sibling_lot,
):
    from clinic_ui.runtime import dispensing_stock

    tracked.attach(picked_sibling.pick, picked_sibling.pick_row, sibling_lot)
    tracked.amounts[sibling_lot] += int(sibling_lot == "LOT-A")
    rows = [{"request": row["request"], "review_token": row["review_token"]} for row in review(visit)]
    assert len(rows) == 2
    outstanding = dispensing_stock.outstanding_quantities
    scanned = []
    block_aggregate = False

    def scan(db, order, excluded, *, tracked):
        if len(excluded) == 2:
            assert visit.events[-1] == "fresh"
            scanned.append(excluded)
            if block_aggregate:
                return 1, {}
        return outstanding(db, order, excluded, tracked=tracked)

    monkeypatch.setattr(dispensing_stock, "outstanding_quantities", scan)
    prepared = visit.handover.prepare_handovers(visit.gateway, visit.invoice.name, rows[::-1])
    assert [docs[-1] for docs in prepared] == [visit.pick, picked_sibling.pick]
    block_aggregate = True
    with pytest.raises(ValueError, match="^Handover unavailable$"):
        visit.handover.prepare_handovers(visit.gateway, visit.invoice.name, rows)
    assert scanned == [{"PLI-1", "PLI-2"}] * 2


def test_group_locks_one_visit_and_rechecks_both_before_delivery(visit, picked_sibling):
    from clinic_ui.runtime import dispensing_handover as handover

    rows = [{"request": r["request"], "review_token": r["review_token"]} for r in review(visit)]
    visit.events.clear()
    locked = handover.prepare_handovers(visit.gateway, visit.invoice.name, rows[::-1])
    assert [docs[2].name for docs in locked] == [visit.line.name, picked_sibling.line.name]
    assert visit.events.count(("Sales Invoice", visit.invoice.name)) == 1
    assert visit.events.count(("Payment Entry", visit.payment.name)) == 1
    assert visit.events.count(("Bin", visit.balance.name)) == 1
    assert visit.events[-2] == ("Bin", visit.balance.name)
    assert visit.events.count("fresh") == 1 and visit.events[-1] == "fresh"
    for invalid in ([rows[0]] * 2, [rows[0], dict(rows[1], review_token=rows[0]["review_token"])]):
        with pytest.raises(ValueError, match="Handover unavailable"):
            handover.prepare_handovers(visit.gateway, visit.invoice.name, invalid)


def test_two_ready_same_sku_lines_only_prepare_with_their_own_tokens(visit, picked_sibling):
    first, second = review(visit)
    assert (first["request"], second["request"]) == (visit.request.name, picked_sibling.request.name)
    assert first["item_code"] == second["item_code"] == "ITEM"
    assert first["review_token"] != second["review_token"]
    for row, own, other in ((first, visit, picked_sibling), (second, picked_sibling, visit)):
        with pytest.raises(ValueError, match="Handover unavailable"):
            confirm(visit, row["review_token"], other.request.name)
        locked = confirm(visit, row["review_token"], own.request.name)
        assert locked == (visit.invoice, visit.payment, own.line, own.request, own.pick)


def test_unpicked_same_sku_sibling_never_borrows_first_lines_pick(visit, sibling):
    ready, = review(visit)
    assert ready["request"] == visit.request.name
    with pytest.raises(ValueError, match="Handover unavailable"):
        confirm(visit, ready["review_token"], sibling.request.name)


def test_first_delivery_leaves_second_line_ready_but_invalidates_its_prior_review(visit, picked_sibling):
    first, second = review(visit)
    assert confirm(visit, first["review_token"], first["request"])[2:] == (visit.line, visit.request, visit.pick)

    # Native boundary readback after the first line issues one unit.
    visit.rows["Delivery Note Item"] = [dict(
        name="DNI-1", docstatus=1, against_sales_invoice=visit.invoice.name, si_detail=visit.line.name,
        custom_medication_request=visit.request.name, against_pick_list=visit.pick.name,
        pick_list_item=visit.pick_row.name,
    )]
    visit.line.delivered_qty = visit.pick_row.delivered_qty = 1.0
    visit.pick.status = "Completed"
    visit.pick.delivery_status = "Fully Delivered"
    visit.pick.per_delivered = 100.0
    visit.balance.actual_qty = 1.0
    for doc in (visit.invoice, visit.line, visit.pick, visit.pick_row, visit.balance):
        doc.modified = "2026-12-22 09:01:00"

    with pytest.raises(ValueError, match="Handover unavailable"):
        confirm(visit, second["review_token"], second["request"])
    remaining, = review(visit)
    assert remaining["request"] == picked_sibling.request.name
    assert remaining["review_token"] != second["review_token"]
    assert confirm(visit, remaining["review_token"], remaining["request"])[2:] == (
        picked_sibling.line, picked_sibling.request, picked_sibling.pick,
    )


def test_reviews_only_public_whole_line_and_confirms_exact_docs_after_locks(visit):
    def check_preflight(gateway, *documents):
        assert visit.events[-1] == "fresh"
        assert all(actual is expected for actual, expected in zip(documents, (
            visit.invoice, visit.payment, visit.line, visit.request, visit.pick,
        ), strict=True))
        assert gateway is visit.gateway
        return False  # Only a raised error denies a row.

    visit.preflight.side_effect = check_preflight
    row, = review(visit)
    assert visit.events == ["fresh"]
    visit.preflight.assert_called_once()
    assert row == {
        "request": "MR-1", "patient_name": "Patient One", "medication": "Medicine", "item_code": "ITEM",
        "quantity": 1, "stock_uom": "Nos", "warehouse": "Stores", "review_token": row["review_token"],
    }
    assert type(row["quantity"]) is int
    assert len(row["review_token"]) == 64 and int(row["review_token"], 16) >= 0
    assert review(visit) == [row]
    visit.events.clear()
    assert confirm(visit, row["review_token"]) == (visit.invoice, visit.payment, visit.line, visit.request, visit.pick)
    assert visit.events == [
        ("Sales Invoice", "SI-1"), ("Payment Entry", "PE-1"), ("Medication Request", "MR-1"),
        ("Pick List", "PL-1"), ("Bin", "BIN-1"), "fresh",
    ]


def test_denied_delivery_preflight_removes_readiness(visit):
    visit.preflight.side_effect = ValueError("Mapper denied")
    assert review(visit) == []
    visit.preflight.assert_called_once()


@pytest.mark.parametrize("mapper_denied", [False, True])
def test_transaction_failure_denies_review_even_if_preflight_denied(visit, mapper_denied):
    def fail_restore():
        raise RuntimeError("Database connection changed")

    if mapper_denied:
        visit.preflight.side_effect = ValueError("Mapper denied")
    visit.after_refresh.append(fail_restore)
    with pytest.raises(ValueError, match="Handover unavailable"):
        review(visit)


@pytest.mark.parametrize(("link", "value"), [
    ("custom_medication_request", "mr-1"), ("si_detail", "SII-1"), ("pick_list_item", "PLI-1"),
    ("against_pick_list", "PL-1"),
])
def test_any_draft_delivery_reference_denies_even_without_other_links(visit, link, value):
    visit.rows["Delivery Note Item"] = [dict(name="hidden", docstatus=0, **{link: value})]
    assert review(visit) == []


def test_delivered_other_invoice_child_does_not_block_ready_line(visit):
    visit.rows["Delivery Note Item"] = [
        dict(name="sibling", docstatus=1, against_sales_invoice="SI-1", si_detail="SII-OTHER"),
    ]
    assert len(review(visit)) == 1


def test_stored_invoice_child_must_have_exact_parent_identity(visit, monkeypatch):
    db = visit.gateway.frappe.db
    get_value = db.get_value

    def stored(doctype, name, fields, **kwargs):
        row = get_value(doctype, name, fields, **kwargs)
        if doctype == "Sales Invoice Item" and name == "SII-1":
            row["parentfield"] = "wrong_table"
        return row

    monkeypatch.setattr(db, "get_value", stored)
    assert review(visit) == []


def test_another_invoice_child_for_same_request_is_a_conflict(visit):
    visit.rows["Sales Invoice Item"] = [
        dict(name="SII-OTHER", reference_dt="Medication Request", reference_dn="mr-1", parent="SI-OTHER"),
    ]
    assert review(visit) == []


@pytest.mark.parametrize(("target", "field", "value"), [
    ("request", "patient", "OTHER"), ("request", "order_group", "OTHER"),
    ("request", "company", "OTHER"), ("line", "stock_qty", 2.0),
    ("line", "delivered_qty", 0.5), ("line", "conversion_factor", 2.0),
    ("pick_row", "picked_qty", 0.5), ("stock_item", "has_batch_no", 1),
    ("stock_item", "has_serial_no", 1), ("balance", "actual_qty", 0.5),
])
def test_nonmatching_or_unready_line_not_visible(visit, target, field, value):
    setattr(getattr(visit, target), field, value)
    assert review(visit) == []


def test_other_pick_requires_surplus_stock(visit):
    visit.rows["Pick List Item"] = [dict(
        vars(visit.pick_row), name="PLI-2", parent="PL-2", custom_medication_request="MR-2",
    )]
    visit.documents["Pick List", "PL-2"] = Doc(**dict(vars(visit.pick), name="PL-2"))
    assert review(visit) == []
    visit.balance.actual_qty = 2.0
    assert len(review(visit)) == 1


def cancelled_history(visit):
    row = visit.clone(visit.pick_row, "HISTORY-ROW", parent="HISTORY", docstatus=2)
    parent = visit.clone(visit.pick, "HISTORY", locations=[row], docstatus=2, status="Cancelled")
    return parent, row


def test_verified_cancelled_history_does_not_hide_active_handover(visit):
    parent, _ = cancelled_history(visit)
    visit.denied.add(("Pick List", "read", parent.name))
    ready, = review(visit)
    assert confirm(visit, ready["review_token"])[-1] is visit.pick


@pytest.mark.parametrize("conflict", ["unverified-history", "hidden-duplicate", "malformed-link", "hidden-active"])
def test_cancelled_history_does_not_clear_handover_conflicts(visit, conflict):
    parent, row = cancelled_history(visit)
    if conflict == "unverified-history":
        parent.docstatus = 1
    elif conflict == "hidden-duplicate":
        row.docstatus = parent.docstatus = 1
        parent.status = "Open"
        visit.denied.add(("Pick List", "read", parent.name))
    elif conflict == "malformed-link":
        row.custom_medication_request = "mr-1"
    else:
        visit.denied.add(("Pick List", "read", visit.pick.name))
    assert review(visit) == []


def test_completed_history_does_not_hide_ready_siblings_or_late_active_pick(visit, picked_sibling):
    for i in range(25):
        parent = visit.clone(visit.pick, f"DONE-{i}", status="Completed", per_delivered=100)
        visit.clone(visit.pick_row, f"DONE-ROW-{i}", parent=parent.name, delivered_qty=1,
                    custom_medication_request=f"DONE-REQUEST-{i}")
    assert len(review(visit)) == 2
    parent = visit.clone(visit.pick, "Z-ACTIVE")
    visit.clone(visit.pick_row, "Z-ROW", parent=parent.name, custom_medication_request="Z-REQUEST")
    assert review(visit) == []


def test_rechecks_new_hidden_delivery_after_locking(visit):
    token = review(visit)[0]["review_token"]
    visit.during_refresh.append(lambda: visit.rows.update(**{
        "Delivery Note Item": [dict(name="hidden", pick_list_item="PLI-1", docstatus=0)],
    }))
    with pytest.raises(ValueError, match="Handover unavailable"):
        confirm(visit, token)
    assert visit.events[-1] == "fresh"


@pytest.mark.parametrize("target", ["invoice", "payment", "request", "line", "pick", "pick_row", "balance"])
def test_confirmation_rejects_changed_versions(visit, target):
    token = review(visit)[0]["review_token"]
    getattr(visit, target).modified = "2026-12-22 09:00:03.1"
    with pytest.raises(ValueError, match="Handover unavailable"):
        confirm(visit, token)


def test_requires_current_membership_exact_bill_delta_and_readable_fields(visit):
    visit.member[0] = False
    assert review(visit) == []
    visit.member[0] = True
    visit.fields.remove("patient_name")
    assert review(visit) == []
    visit.fields.add("patient_name")
    visit.versions[0]["data"] = visit.versions[0]["data"].replace('"1"', '"2"')
    assert review(visit) == []


@pytest.mark.parametrize(("doctype", "name"), [("Pick List", "PL-1"), ("Item", "ITEM"), ("Bin", "BIN-1")])
def test_unreadable_stock_evidence_does_not_project_line(visit, doctype, name):
    visit.denied.add((doctype, "read", name))
    assert review(visit) == []


def test_actor_reauthorized_after_locks(visit):
    token = review(visit)[0]["review_token"]
    visit.during_refresh.append(lambda: setattr(visit.gateway.frappe.session, "user", "other"))
    with pytest.raises(ValueError, match="Handover unavailable"):
        confirm(visit, token)
