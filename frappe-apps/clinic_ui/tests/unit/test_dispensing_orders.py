import json
import sqlite3
from types import SimpleNamespace

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_orders
from clinic_ui.runtime.dispensing_release_facts import release_marker

from .test_dispensing_history import ACTOR, OTHER, history, share


FIELD = "custom_dispensing_release"
PRIOR = "2026-12-20 08:04:03"
VERSION = "2026-12-20 08:05:00"
QUEUE_ROW = {
    "request": "MR-B", "version": VERSION, "company": "A", "medication": "MED-B", "item_code": "ITEM-A",
}


@pytest.fixture
def orders(history, monkeypatch):
    state = history
    frappe = state.gateway.frappe
    group = SimpleNamespace(
        doctype="User Group", name="PHA A",
        user_group_members=[SimpleNamespace(user=ACTOR), SimpleNamespace(user="new@example.test")],
    )
    state.docs["User Group", "PHA A"] = state.group = group
    state.docs["Item", "ITEM-A"] = state.item = SimpleNamespace(
        doctype="Item", name="ITEM-A", stock_uom="Box", description="private Item field",
    )
    state.permitted.update({
        FIELD, "patient", "patient_name", "order_group", "practitioner", "quantity", "qty_invoiced",
        "dosage", "dosage_form", "period", "comment",
    })
    state.denied_fields = set()
    state.native_shares, state.versions, state.link_checks = {}, {}, []
    state.link_error = False
    base_permission = frappe.permissions.has_permission
    base_meta = frappe.get_meta

    def has_permission(doctype, *, ptype, doc, user, print_logs):
        if doctype in ("User Group", "Item"):
            assert ptype == "read" and user == ACTOR and not print_logs
            return (doctype, ptype) not in state.denied
        return base_permission(doctype, ptype=ptype, doc=doc, user=user, print_logs=print_logs)

    def fields_readable(meta, fields, *, parenttype=None):
        assert (meta, tuple(fields), parenttype) in (
            ("User Group", ("user_group_members",), None),
            ("User Group Member", ("user",), "User Group"),
            ("Item", ("stock_uom",), None),
        )
        return not state.denied_fields.intersection(fields)

    frappe.get_meta = lambda doctype: base_meta(doctype) if doctype == "Medication Request" else doctype
    frappe.permissions.has_permission = has_permission
    state.gateway._fields_readable = fields_readable

    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.executescript(
            "CREATE TABLE `tabDocShare` (user TEXT COLLATE NOCASE, share_doctype TEXT COLLATE NOCASE, "
            "share_name TEXT COLLATE NOCASE, read INTEGER, write INTEGER, submit INTEGER, share INTEGER, "
            "everyone INTEGER, notify_by_email INTEGER, name TEXT, owner TEXT, creation TEXT, modified TEXT);"
            "CREATE TABLE `tabDelivery Note Item` (custom_medication_request TEXT COLLATE NOCASE, "
            "parent TEXT, docstatus INTEGER, kind TEXT);"
        )

        def seed(query, values):
            db.execute("PRAGMA query_only = OFF")
            db.execute(query, values)
            db.execute("PRAGMA query_only = ON")

        def add_share(row):
            seed("INSERT INTO `tabDocShare` VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", tuple(row.values()))

        def add_link(request_name, docstatus, kind):
            seed(
                "INSERT INTO `tabDelivery Note Item` VALUES (?, ?, ?, ?)",
                (request_name, "DN-invisible", docstatus, kind),
            )

        def sql(query, params, *, as_dict=False):
            assert isinstance(params, tuple)
            if "`tabDelivery Note Item`" in query:
                state.link_checks.append(params)
                normalized = " ".join(query.split())
                assert normalized == (
                    "SELECT 1 FROM `tabDelivery Note Item` WHERE custom_medication_request = %s LIMIT 1"
                )
                if state.link_error:
                    raise RuntimeError("private missing link column")
            else:
                assert "`tabDocShare`" in query and as_dict
                state.share_reads.append(params)
            rows = db.execute(query.replace("%s", "?"), params)
            return [dict(row) if as_dict else tuple(row) for row in rows]

        def build(request_name, *, released, encounter="ENC-private"):
            request = state.docs.get(("Medication Request", request_name))
            if request is None:
                request = state.docs["Medication Request", request_name] = SimpleNamespace(
                    name=request_name, docstatus=1, company="A", medication="MED-B", medication_item="ITEM-A",
                )
            vars(request).update(
                doctype="Medication Request", status="active-Medication Request Status", modified=VERSION,
                owner="doc@example.test", modified_by="doc@example.test", order_group=encounter,
                practitioner="DOC-private", patient="PAT-synthetic", patient_name="Patient Synthetic",
                quantity=4, qty_invoiced=0.0, dosage="DOS-A", dosage_form="FORM-A", period="PER-A",
                comment="  preserve instructions\n", phone="private phone", dob="private birth date",
            )
            scoped = [
                dict(
                    share(user, request_name), name=f"SH-{request_name}-{i}", owner=request.owner,
                    creation="2026-12-20 08:04:04", modified="2026-12-20 08:04:04",
                )
                for i, user in enumerate((ACTOR, OTHER))
            ]
            for row in scoped:
                add_share(row)
            state.native_shares[request_name] = scoped
            marker = release_marker(request, scoped, PRIOR) if released else None
            request.custom_dispensing_release = marker
            state.versions[request_name] = [{
                "name": f"VER-{request_name}", "creation": VERSION, "owner": request.owner,
                "data": json.dumps({
                    "changed": [[FIELD, None, marker]], "added": [], "removed": [], "row_changed": [],
                }),
            }] if released else []
            return request

        def docinfo(native, request):
            assert native is frappe and request is state.docs["Medication Request", request.name]
            return state.native_shares[request.name], state.versions[request.name]

        frappe.db.sql = sql
        monkeypatch.setattr(dispensing_orders, "release_docinfo", docinfo)
        state.add_share, state.add_link, state.build = add_share, add_link, build
        build("MR-A", released=False)
        build("MR-B", released=True)
        yield state


def queue(orders, offset=0):
    return dispensing_orders.authorized_orders(orders.gateway, offset)


def detail(orders, request="MR-B", version=VERSION):
    return dispensing_orders.review_order(orders.gateway, request, version)


@pytest.fixture
def billed(orders, monkeypatch):
    from clinic_ui.runtime import dispensing_handover

    frappe = orders.gateway.frappe
    request = orders.request
    request.modified = "2026-12-20 08:06:00"
    request.modified_by = "cashier@example.test"
    request.billing_status = "Invoiced"
    request.qty_invoiced = 4.0
    orders.permitted.add("billing_status")
    orders.versions[request.name].insert(0, dict(
        name="VER-billing", owner=request.modified_by, creation=request.modified,
        data=json.dumps(dict(
            changed=[["billing_status", "Pending", "Invoiced"], ["qty_invoiced", 0.0, "4"]],
            added=[], removed=[], row_changed=[],
        )),
    ))

    invoice = SimpleNamespace(
        doctype="Sales Invoice", name="SI-1", docstatus=1, status="Unpaid", is_return=0,
        return_against=None, update_stock=0, patient=request.patient, company=request.company,
        owner=request.modified_by,
    )
    appointment = SimpleNamespace(
        doctype="Sales Invoice Item", name="SII-APT", parent=invoice.name, parenttype=invoice.doctype,
        parentfield="items", docstatus=1, reference_dt="Patient Appointment", reference_dn="APT-1",
    )
    line = SimpleNamespace(
        doctype=appointment.doctype, name="SII-MR", modified=VERSION, parent=invoice.name, parenttype=invoice.doctype,
        parentfield="items", docstatus=1, reference_dt=request.doctype, reference_dn=request.name,
        qty=4.0, stock_qty=4.0, conversion_factor=1, uom="Box", stock_uom="Box", item_code="ITEM-A",
        delivered_qty=0.0, delivery_note=None, dn_detail=None, sales_order=None, so_detail=None,
    )
    invoice.items = [appointment, line]
    encounter = SimpleNamespace(
        doctype="Patient Encounter", name=request.order_group, appointment=appointment.reference_dn,
        patient=request.patient, company=request.company, docstatus=1,
    )
    rows = [invoice, line, appointment, encounter]
    locks = []
    base_doc, base_meta = frappe.get_doc, frappe.get_meta
    base_permission, base_fields = frappe.permissions.has_permission, orders.gateway._fields_readable

    def get_doc(doctype, name, *, for_update=False):
        if (doctype, name) == (invoice.doctype, invoice.name):
            if for_update:
                locks.append((doctype, name))
            return invoice
        if for_update:
            return base_doc(doctype, name, for_update=True)
        return base_doc(doctype, name)

    def get_meta(doctype, **kwargs):
        if doctype not in (invoice.doctype, line.doctype):
            return base_meta(doctype, **kwargs)
        schema = {
            "items": ("Table", line.doctype), "reference_dt": ("Link", "DocType"),
            "reference_dn": ("Dynamic Link", "reference_dt"),
        }
        return SimpleNamespace(
            get_field=lambda name: SimpleNamespace(fieldtype=schema[name][0], options=schema[name][1]),
            get_masked_fields=lambda **kwargs: [],
        )

    def has_permission(doctype, *, ptype, user, **kwargs):
        if doctype in (invoice.doctype, line.doctype):
            return ptype == "read" and user == ACTOR and (doctype, ptype) not in orders.denied
        return base_permission(doctype, ptype=ptype, user=user, **kwargs)

    def fields_readable(meta, fields, *, parenttype=None, **kwargs):
        if isinstance(meta, SimpleNamespace) and not hasattr(meta, "get_permlevel_access"):
            return not orders.denied_fields.intersection(fields)
        return base_fields(meta, fields, parenttype=parenttype, **kwargs)

    def matches(actual, expected):
        if isinstance(expected, list):
            assert expected[0] == "!="
            return not matches(actual, expected[1])
        if isinstance(actual, str) and isinstance(expected, str):
            return actual.casefold() == expected.casefold()
        return actual == expected

    def get_values(doctype, filters, fields, *, as_dict, cache, order_by=None, limit):
        assert as_dict and not cache
        return [
            {field: getattr(row, field) for field in fields}
            for row in rows if row.doctype == doctype
            and all(matches(getattr(row, key, None), value) for key, value in filters.items())
        ][:limit]

    frappe.get_doc, frappe.get_meta = get_doc, get_meta
    frappe.has_permission = frappe.permissions.has_permission = has_permission
    orders.gateway._fields_readable = fields_readable
    frappe.db.get_values = get_values
    frappe.db.get_value = lambda doctype, name, fields, **kw: next(
        iter(get_values(doctype, {"name": name}, fields, limit=1, **kw)), None,
    )
    monkeypatch.setattr(dispensing_handover, "release_docinfo", dispensing_orders.release_docinfo)
    return SimpleNamespace(
        orders=orders, request=request, invoice=invoice, line=line, encounter=encounter, rows=rows, locks=locks,
    )


def test_unpaid_billed_order_admits_exact_released_request_for_prep(billed):
    expected = {**QUEUE_ROW, "version": billed.request.modified}
    assert queue(billed.orders) == {"items": [expected], "has_more": False, "manual_review": False}
    review = detail(billed.orders, version=billed.request.modified)
    assert review == {
        **expected, "patient": "PAT-synthetic", "patient_name": "Patient Synthetic", "quantity": 4,
        "dosage": "DOS-A", "dosage_form": "FORM-A", "period": "PER-A",
        "comment": "  preserve instructions\n", "stock_uom": "Box",
    }
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        detail(billed.orders)
    assert not billed.locks


def test_billed_prep_helper_locks_only_the_matching_invoice(billed):
    from clinic_ui.runtime.dispensing_billed_prep import matching_billed_invoice

    gateway = billed.orders.gateway
    assert matching_billed_invoice(gateway, billed.request, ACTOR, for_update=True) is billed.invoice
    assert billed.locks == [("Sales Invoice", "SI-1")]
    assert matching_billed_invoice(gateway, billed.orders.docs["Medication Request", "MR-A"], ACTOR,
                                   for_update=True) is None
    assert billed.locks == [("Sales Invoice", "SI-1")]


@pytest.mark.parametrize("defect", ["different-uom", "unreadable-item", "inexact-item", "masked-item-uom"])
def test_billed_prep_requires_exact_readable_current_item_uom(billed, defect, monkeypatch):
    state = billed.orders
    if defect == "different-uom":
        assert billed.line.uom == billed.line.stock_uom == "Box"
        state.item.stock_uom = "Nos"
    elif defect == "unreadable-item":
        state.denied.add(("Item", "read"))
    elif defect == "inexact-item":
        state.item.name = "item-a"
    else:
        readable = state.gateway._fields_readable

        def fields_readable(meta, fields, *, parenttype=None):
            return meta != "Item" and readable(meta, fields, parenttype=parenttype)

        monkeypatch.setattr(state.gateway, "_fields_readable", fields_readable)
    assert queue(state) == {"items": [], "has_more": False, "manual_review": True}
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        detail(state, version=billed.request.modified)


@pytest.mark.parametrize("defect", [
    "draft", "wrong-patient", "wrong-encounter", "unreadable-invoice", "unreadable-line", "masked-line",
    "collated-reference", "duplicate-reference", "wrong-quantity", "wrong-item", "damaged-release",
    "return", "returned", "stock-updated", "delivered", "linked-delivery", "invoice-line-delivery",
])
def test_billed_order_rejects_unverifiable_or_delivered_prescription(billed, defect):
    state, invoice, line = billed.orders, billed.invoice, billed.line
    if defect == "draft":
        invoice.docstatus = 0
    elif defect == "wrong-patient":
        invoice.patient = "different-patient"
    elif defect == "wrong-encounter":
        billed.encounter.appointment = "different-appointment"
    elif defect in ("unreadable-invoice", "unreadable-line"):
        state.denied.add(((invoice if defect == "unreadable-invoice" else line).doctype, "read"))
    elif defect == "masked-line":
        state.denied_fields.add("delivered_qty")
    elif defect == "collated-reference":
        line.reference_dn = line.reference_dn.lower()
    elif defect == "duplicate-reference":
        billed.rows.append(SimpleNamespace(**(vars(line) | {"name": "SII-unreadable", "parent": "SI-other"})))
    elif defect == "wrong-quantity":
        line.qty = 3
    elif defect == "wrong-item":
        line.item_code = "ITEM-other"
    elif defect == "damaged-release":
        state.versions[line.reference_dn].pop()
    elif defect == "return":
        invoice.is_return = 1
    elif defect == "returned":
        billed.rows.append(SimpleNamespace(doctype=invoice.doctype, name="SI-return", return_against=invoice.name))
    elif defect == "stock-updated":
        invoice.update_stock = 1
    elif defect == "delivered":
        line.delivered_qty = 4
    elif defect == "invoice-line-delivery":
        billed.rows.append(SimpleNamespace(doctype="Delivery Note Item", name="DNI-1", si_detail=line.name))
    else:
        state.add_link(line.reference_dn, 1, "submitted")
    assert queue(state) == {"items": [], "has_more": False, "manual_review": True}
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        detail(state, version=billed.request.modified)


def test_queue_minimizes_projection_and_distinguishes_same_sku_orders(orders):
    assert queue(orders) == {"items": [QUEUE_ROW], "has_more": False, "manual_review": False}
    assert orders.enrollment_checks == ["site.local"]
    assert orders.link_checks == [("MR-B",)]
    assert ("Item", "ITEM-A") not in orders.loaded_names
    assert {doctype for doctype, _ in orders.loaded_names} == {"Medication Request", "Company", "User Group"}


def test_detail_reads_exact_item_only_and_projects_current_authorized_prescription(orders):
    assert detail(orders) == {
        **QUEUE_ROW, "patient": "PAT-synthetic", "patient_name": "Patient Synthetic", "quantity": 4,
        "dosage": "DOS-A", "dosage_form": "FORM-A", "period": "PER-A",
        "comment": "  preserve instructions\n", "stock_uom": "Box",
    }
    assert orders.loaded_names.count(("Item", "ITEM-A")) == 1
    assert {doctype for doctype, _ in orders.loaded_names} == {"Medication Request", "Company", "User Group", "Item"}


@pytest.mark.parametrize(("request_name", "version"), [
    ("MR-A", VERSION), ("MR-B", "stale"), (" MR-B", VERSION), ("mr-b", VERSION),
])
def test_detail_denies_unreleased_stale_or_inexact_request_without_loading_item(orders, request_name, version):
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        detail(orders, request_name, version)
    assert ("Item", "ITEM-A") not in orders.loaded_names


@pytest.mark.parametrize(("docstatus", "kind"), [
    (0, "draft"), (1, "submitted"), (2, "canceled"), (1, "return"), (1, "conflict"),
])
def test_any_exact_link_suppresses_order_without_reading_delivery_document(orders, docstatus, kind):
    orders.add_link("MR-B", docstatus, kind)
    if kind == "conflict":
        orders.add_link("mr-b", 2, "collision")
    assert queue(orders) == {"items": [], "has_more": False, "manual_review": True}
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        detail(orders)
    assert not any(doctype in {"Delivery Note", "Delivery Note Item", "Item"} for doctype, _ in orders.loaded_names)


def test_other_medication_request_link_does_not_match_same_item(orders):
    orders.add_link("MR-A", 1, "submitted")
    assert queue(orders)["items"] == [QUEUE_ROW]


@pytest.mark.parametrize("defect", [
    "share-duplicate", "collated-share-duplicate", "wrong-native-recipient", "wrong-share-identity",
    "marker-changed", "missing-version", "malformed-version", "unavailable-link",
    "unreadable-group", "duplicate-member", "wrong-group", "masked-table", "masked-member",
    "masked-marker", "masked-patient", "unreadable-instructions", "invalid-invoiced",
])
def test_unverifiable_candidates_are_not_false_empty(orders, defect):
    if defect in {"share-duplicate", "collated-share-duplicate"}:
        row = orders.native_shares["MR-B"][0]
        orders.add_share(dict(row, name="duplicate", user=ACTOR.upper() if defect.startswith("collated") else ACTOR))
    elif defect == "wrong-native-recipient":
        orders.native_shares["MR-B"][0]["user"] = "wrong@example.test"
    elif defect == "wrong-share-identity":
        orders.native_shares["MR-B"][0]["name"] = "different-share"
        orders.request.custom_dispensing_release = release_marker(orders.request, orders.native_shares["MR-B"], PRIOR)
        data = json.loads(orders.versions["MR-B"][0]["data"])
        data["changed"][0][2] = orders.request.custom_dispensing_release
        orders.versions["MR-B"][0]["data"] = json.dumps(data)
    elif defect == "marker-changed":
        orders.request.custom_dispensing_release += "x"
    elif defect == "missing-version":
        orders.versions["MR-B"].clear()
    elif defect == "malformed-version":
        orders.versions["MR-B"][0]["data"] = "private unparseable data"
    elif defect == "unavailable-link":
        orders.link_error = True
    elif defect == "unreadable-group":
        orders.denied.add(("User Group", "read"))
    elif defect == "duplicate-member":
        orders.group.user_group_members.append(SimpleNamespace(user=ACTOR))
    elif defect == "wrong-group":
        orders.group.name = "PHA other"
    elif defect in {"masked-table", "masked-member"}:
        orders.denied_fields.add("user_group_members" if defect == "masked-table" else "user")
    elif defect in {"masked-marker", "masked-patient"}:
        orders.masked.append(FIELD if defect == "masked-marker" else "patient")
    elif defect == "unreadable-instructions":
        orders.permitted.remove("comment")
    else:
        orders.request.qty_invoiced = -1
    assert queue(orders) == {"items": [], "has_more": False, "manual_review": True}
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        detail(orders)
    assert ("Item", "ITEM-A") not in orders.loaded_names


def test_former_member_is_omitted_without_revoking_retained_access(orders):
    orders.group.user_group_members[:] = [SimpleNamespace(user=OTHER)]
    before = list(orders.native_shares["MR-B"])
    assert queue(orders) == {"items": [], "has_more": False, "manual_review": False}
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        detail(orders)
    assert orders.native_shares["MR-B"] == before


@pytest.mark.parametrize("invoiced", [0.5, 4, 5, -1, float("nan"), False, "0"])
def test_unresolved_invoiced_quantity_never_proves_delivery(orders, invoiced):
    orders.request.qty_invoiced = invoiced
    assert queue(orders) == {"items": [], "has_more": False, "manual_review": True}
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        detail(orders)
    assert ("Item", "ITEM-A") not in orders.loaded_names


@pytest.mark.parametrize("defect", ["masked-uom", "unreadable-item", "inexact-item", "masked-patient-name"])
def test_detail_field_authority_cannot_be_inferred_from_queue_visibility(orders, defect):
    if defect == "masked-uom":
        orders.denied_fields.add("stock_uom")
    elif defect == "unreadable-item":
        orders.denied.add(("Item", "read"))
    elif defect == "inexact-item":
        orders.item.name = "item-a"
    else:
        orders.masked.append("patient_name")
    assert queue(orders)["items"] == [QUEUE_ROW]
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        detail(orders)


def test_queue_offsets_count_candidates_not_authorizations(orders):
    for i in range(20):
        orders.build(f"MR-{i:02d}", released=False)
    assert queue(orders) == {"items": [], "has_more": True, "manual_review": False}
    assert queue(orders, 20) == {"items": [QUEUE_ROW], "has_more": False, "manual_review": False}
    assert orders.enrollment_checks == ["site.local", "site.local"]


@pytest.mark.parametrize("invalid", [True, -1, "0", 0.0, None])
def test_invalid_candidate_offset_is_denied_before_reads(orders, invalid):
    with pytest.raises(LinkedEncounterError, match="^dispensing orders unavailable$"):
        queue(orders, invalid)
    assert not orders.share_reads


def test_requires_current_nonimpersonated_pharmacy_workspace(orders):
    orders.gateway.frappe.session.data["impersonated_by"] = OTHER
    with pytest.raises(LinkedEncounterError, match="^dispensing orders unavailable$"):
        queue(orders)
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        detail(orders)
    assert not orders.share_reads
