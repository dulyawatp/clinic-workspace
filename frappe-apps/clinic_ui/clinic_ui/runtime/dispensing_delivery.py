"""Native issue of whole, paid, picked prescriptions."""

from copy import deepcopy

from clinic_ui.runtime import dispensing_history, dispensing_orders
from clinic_ui.runtime.dispensing_bundles import verify_outward_bundle
from clinic_ui.runtime.dispensing_delivery_lots import verify_delivery_lot, verify_draft_delivery_bundle
from clinic_ui.runtime.dispensing_preparation import _eligible_warehouse, _require_fields
from clinic_ui.runtime.dispensing_settlement import _exact_doc, paid_visit
from clinic_ui.runtime.production_linked import _identity
from clinic_ui.runtime.visit_settlement import _matches, _money


_NOTE, _LINE = "Delivery Note", "Delivery Note Item"
_INVOICE, _INVOICE_LINE = "Sales Invoice", "Sales Invoice Item"
_PICK, _PICK_LINE = "Pick List", "Pick List Item"
_REQUEST = "Medication Request"
_MR_LINK = "custom_medication_request"
_STOCK = ("item_code", "uom", "stock_uom", "qty", "stock_qty", "conversion_factor")
_BUNDLE_LINK = "serial_and_batch_bundle"
_LEGACY_BATCH_FIELDS = "use_serial_batch_fields"
_DIRECT_BATCH = ("batch_no", "serial_no")
_BATCH = (*_DIRECT_BATCH, _BUNDLE_LINK)
_NOTE_EMPTY = ("return_against", "amended_from", "inter_company_reference", "represents_company")
_LINE_EMPTY = (
    "against_sales_order", "so_detail", "dn_detail", "target_warehouse",
    "purchase_order", "purchase_order_item", "material_request", "material_request_item", *_DIRECT_BATCH,
)
_NOTE_FIELDS = ("company", "customer", "currency", "items", "packed_items",
                "is_return", "issue_credit_note", "is_internal_customer", *_NOTE_EMPTY)
_LINE_WRITE = ("against_sales_invoice", "si_detail", "against_pick_list", "pick_list_item",
               _MR_LINK, "warehouse", "rate", "amount", *_STOCK, *_LINE_EMPTY, _BUNDLE_LINK)
_CHILD_ID = ("name", "parent", "parenttype", "parentfield", "idx", "docstatus")
_INVOICE_ID = ("name", "owner", "company", "patient", "customer", "currency")


def _require(condition):
    if not condition:
        raise ValueError("Delivery unavailable")


def _empty(doc, fields):
    return all(getattr(doc, field, None) in (None, "") for field in fields)


def _selected_batch(location):
    return getattr(location, "batch_no", None) or None


def _status(doc, expected):
    return isinstance(doc.docstatus, int) and not isinstance(doc.docstatus, bool) and doc.docstatus == expected


def _stored_identity(frappe, row):
    # Hydration can replace parent fields. Verify the exact stored child row.
    expected = {field: getattr(row, field) for field in _CHILD_ID}
    stored = frappe.db.get_value(row.doctype, row.name, list(_CHILD_ID), as_dict=True, cache=False)
    _require(stored == expected)


def _child(parent, row, doctype, table, idx):
    _require(_identity(row.name) and _status(row, parent.docstatus) and _matches(row, {
        "doctype": doctype, "parent": parent.name, "parenttype": parent.doctype,
        "parentfield": table, "idx": idx,
    }))


def _invoice_line(invoice, request_name):
    _require(invoice.doctype == _INVOICE and _status(invoice, 1) and _money(invoice.update_stock) == 0)
    names = set()
    hits = []
    for idx, row in enumerate(invoice.items, 1):
        _child(invoice, row, _INVOICE_LINE, "items", idx)
        _require(row.name not in names)
        names.add(row.name)
        if (row.reference_dt, row.reference_dn) == (_REQUEST, request_name):
            hits.append(row)
    _require(len(hits) == 1)
    return hits[0]


def _source_fields(gateway):
    _require_fields(gateway, _INVOICE_LINE, (*_STOCK, *_BATCH, "rate", "amount", "delivered_qty",
                    "sales_order", "so_detail", "delivery_note", "dn_detail",
                    "reference_dt", "reference_dn"), parenttype=_INVOICE)
    _require_fields(gateway, _PICK, ("company", "purpose", "pick_manually", "locations",
                                     "per_delivered", "delivery_status"))
    _require_fields(gateway, _PICK_LINE, (*_STOCK, *_BATCH, _MR_LINK, "warehouse", "picked_qty",
                    "delivered_qty", "sales_order", "sales_order_item", "product_bundle_item",
                    "material_request", "material_request_item"), parenttype=_PICK)


def _whole_line(gateway, invoice, source, request, pick, *, delivered):
    frappe = gateway.frappe
    _require(
        request.doctype == _REQUEST and _status(request, 1)
        and request.company == invoice.company and request.patient == invoice.patient
        and request.medication_item == source.item_code
        and _empty(source, ("sales_order", "so_detail", "delivery_note", "dn_detail", *_BATCH))
        and pick.doctype == _PICK and _status(pick, 1) and pick.company == invoice.company
        and pick.purpose == "Delivery" and _money(pick.pick_manually) == 1 and len(pick.locations) == 1
        and pick.delivery_status == ("Fully Delivered" if delivered else "Not Delivered")
        and _money(pick.per_delivered) == (100 if delivered else 0)
    )
    location = pick.locations[0]
    _child(pick, location, _PICK_LINE, "locations", 1)
    _require(
        location.custom_medication_request == request.name
        and _identity(location.warehouse) and _identity(source.item_code) and _identity(source.stock_uom)
        and source.stock_uom == source.uom and _money(source.conversion_factor) == 1
        and _empty(location, ("sales_order", "sales_order_item", "product_bundle_item",
                              "material_request", "material_request_item"))
    )
    qty = _money(source.qty)
    _require(qty is not None and qty > 0 and qty == int(qty))
    _require(all(_money(value) == qty for value in (source.stock_qty, request.quantity, location.picked_qty)))
    _require(all(getattr(source, field) == getattr(location, field) for field in _STOCK))
    _require(_money(source.delivered_qty) == _money(location.delivered_qty) == (qty if delivered else 0))
    _stored_identity(frappe, source)
    _stored_identity(frappe, location)
    if not _empty(location, _BATCH):
        batch = _selected_batch(location)
        _require(_identity(batch) and _empty(location, ("serial_no",)))
        verify_outward_bundle(gateway, pick, location, batch, qty)
    return location, qty


def _unique_native_pick_bundle(db, pick, location):
    # Native selling controller selects on precisely these four fields, with no status filter.
    filters = {"voucher_type": _PICK, "voucher_no": pick.name, "voucher_detail_no": location.name,
               "item_code": location.item_code}
    bundles = db.get_values("Serial and Batch Bundle", filters, ["name"],
                            as_dict=True, cache=False, order_by=None, limit=2)
    _require(bundles == [{"name": location.serial_and_batch_bundle}])


def _verify_posted_lot(gateway, note, row, pick, location, qty):
    if batch := _selected_batch(location):
        _require(_money(getattr(row, _LEGACY_BATCH_FIELDS, None)) == 0)
        verify_delivery_lot(gateway, note, row, pick, location, batch, qty)
    else:
        _require(_empty(row, (_BUNDLE_LINK,)))


def _payment_matches(invoice, payment):
    _require(
        payment.doctype == "Payment Entry" and _identity(payment.name) and _status(payment, 1)
        and payment.company == invoice.company and payment.party == invoice.customer
        and len(payment.references) == 1 and _matches(payment.references[0], {
            "reference_doctype": _INVOICE, "reference_name": invoice.name,
        })
    )


def _note_rows(note, invoice, sources, docstatus):
    _require(
        _matches(note, {"doctype": _NOTE, "company": invoice.company, "customer": invoice.customer,
                        "currency": invoice.currency})
        and _status(note, docstatus) and _empty(note, _NOTE_EMPTY)
        and all(_money(getattr(note, field)) == 0 for field in
                ("is_return", "issue_credit_note", "is_internal_customer"))
        and note.packed_items == [] and len(note.items) == len(sources)
    )
    rows = {}
    for row in note.items:
        source = sources.get(row.si_detail)
        _require(source is not None and row.si_detail not in rows)
        _require(
            _matches(row, {"doctype": _LINE, "against_sales_invoice": invoice.name})
            and _empty(row, _LINE_EMPTY) and all(getattr(row, field) == getattr(source, field) for field in _STOCK)
            and all(_money(getattr(row, field)) == _money(getattr(source, field)) is not None
                    for field in ("rate", "amount"))
        )
        if docstatus == 1:
            _require(_money(row.billed_amt) == _money(row.amount) and _money(row.returned_qty) == 0)
        rows[row.si_detail] = row
    return rows


def _note_permissions(gateway, note, actor, *, writing=False, tracked=False):
    frappe = gateway.frappe
    parent = frappe.get_meta(_NOTE, cached=False)
    child = frappe.get_meta(_LINE, cached=False)
    _require_fields(gateway, _NOTE, _NOTE_FIELDS, meta=parent)
    line_write = (*_LINE_WRITE, _LEGACY_BATCH_FIELDS) if tracked else _LINE_WRITE
    _require_fields(gateway, _LINE, (*line_write, "billed_amt", "returned_qty"), parenttype=_NOTE, meta=child)
    rights = ("read", "create", "write", "submit") if writing else ("read",)
    for right in rights:
        _require(frappe.permissions.has_permission(_NOTE, ptype=right, doc=note, user=actor, print_logs=False))
    if writing:
        levels = parent.get_permlevel_access("write", user=actor)
        _require(all(meta.get_field(field).permlevel in levels
                     for meta, fields in ((parent, _NOTE_FIELDS), (child, line_write)) for field in fields))


def _bin(gateway, invoice, location, *, lock=False):
    frappe = gateway.frappe
    fields = {"company": invoice.company, "stock_uom": location.stock_uom,
              "item_code": location.item_code, "warehouse": location.warehouse}
    _require_fields(gateway, "Bin", (*fields, "actual_qty"))
    names = frappe.db.get_values("Bin", {"item_code": location.item_code, "warehouse": location.warehouse},
                                 ["name"], as_dict=True, cache=False, order_by=None, limit=2)
    _require(len(names) == 1)
    balance = _exact_doc(frappe, "Bin", names[0]["name"], for_update=lock)
    _require(_matches(balance, fields) and _money(balance.actual_qty) is not None)
    return balance.name, _money(balance.actual_qty)


def _invoice_rows(invoice, targets):
    rows = []
    for row in invoice.items:
        snapshot = deepcopy(row.as_dict())
        if row.name in targets:
            # Native status updater touches audit fields on the target child.
            for field in ("modified", "modified_by"):
                snapshot.pop(field, None)
        rows.append(snapshot)
    return rows


def _persisted_note(gateway, name, actor, invoice, sources, docstatus):
    frappe = gateway.frappe
    note = _exact_doc(frappe, _NOTE, name)
    _require(note.owner == actor)
    rows = _note_rows(note, invoice, sources, docstatus)
    _require(len({row.name for row in rows.values()}) == len(rows))
    for idx, row in enumerate(note.items, 1):
        _child(note, row, _LINE, "items", idx)
        _stored_identity(frappe, row)
    return note, rows


def preflight_delivery(gateway, invoice, payment, source, request, pick):
    """Map and authorize an unsaved draft without writes or locks."""
    note, picked = _preflight_deliveries(gateway, invoice, payment, [(source, request, pick)])
    return note, *picked[source.name]


def _preflight_deliveries(gateway, invoice, payment, lines):
    from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_delivery_note

    frappe = gateway.frappe
    actor = frappe.session.user
    _source_fields(gateway)
    _payment_matches(invoice, payment)
    _require_fields(gateway, "Warehouse", ("company", "is_group", "disabled"))
    _require_fields(gateway, "Item", ("is_stock_item", "has_batch_no", "has_serial_no", "disabled", "stock_uom"))
    sources, picked = {}, {}
    for source, request, pick in lines:
        _require(_invoice_line(invoice, request.name).as_dict() == source.as_dict()
                 and source.name not in sources and _identity(pick.name))
        location, qty = _whole_line(gateway, invoice, source, request, pick, delivered=False)
        tracked = _selected_batch(location) is not None
        _require(_eligible_warehouse(frappe, location.warehouse, invoice.company, actor))
        item = _exact_doc(frappe, "Item", source.item_code)
        _require(item.stock_uom == source.stock_uom and all(
            _money(getattr(item, field)) == value for field, value in
            (("is_stock_item", 1), ("has_batch_no", int(tracked)), ("has_serial_no", 0), ("disabled", 0))
        ))
        if tracked:
            _unique_native_pick_bundle(frappe.db, pick, location)
        links = {"against_pick_list": pick.name, "pick_list_item": location.name,
                 _MR_LINK: request.name, "warehouse": location.warehouse}
        sources[source.name] = source
        picked[source.name] = location, qty, links
    for field in ("against_pick_list", "pick_list_item"):
        _require(len({links[field] for _, _, links in picked.values()}) == len(lines))

    flags = frappe.flags
    previous = flags.get("selected_children")
    was_set = "selected_children" in flags
    flags["selected_children"] = {"items": list(sources)}
    try:
        note = make_delivery_note(invoice.name)
    finally:
        if was_set:
            flags["selected_children"] = previous
        else:
            flags.pop("selected_children", None)

    rows = _note_rows(note, invoice, sources, 0)
    _require(note.is_new())
    for key, row in rows.items():
        location, _, links = picked[key]
        _require(_empty(row, (_BUNDLE_LINK,)))
        if _selected_batch(location):
            _require(_money(getattr(row, _LEGACY_BATCH_FIELDS, None)) == 0)
        _require(all(getattr(row, field, None) in (None, "", value)
                     for field, value in links.items() if field != "warehouse"))
        for field, value in links.items():
            setattr(row, field, value)
    _note_permissions(gateway, note, actor, writing=True,
                      tracked=any(_selected_batch(location) for location, _, _ in picked.values()))
    return note, picked


def submit_handover(gateway, invoice_name, request_name, review_token):
    """Insert/submit once. Any failure belongs to the endpoint's rollback."""
    from clinic_ui.runtime.dispensing_handover import prepare_handover

    documents = prepare_handover(gateway, invoice_name, request_name, review_token)
    return _submit_deliveries(gateway, invoice_name, [request_name], [documents])


def submit_handovers(gateway, invoice_name, selections):
    """Submit one native Delivery Note for the exact selected prescriptions."""
    from clinic_ui.runtime.dispensing_handover import prepare_handovers

    documents = prepare_handovers(gateway, invoice_name, selections)
    return _submit_deliveries(gateway, invoice_name, [row["request"] for row in selections], documents)


def _submit_deliveries(gateway, invoice_name, requests, documents):
    _require(documents and len(documents) == len(requests) == len(set(requests))
             and {entry[3].name for entry in documents} == set(requests))
    frappe = gateway.frappe
    actor = frappe.session.user
    invoice, payment, *_ = documents[0]
    payment_name = payment.name
    invoice_identity = {field: getattr(invoice, field) for field in _INVOICE_ID}
    _require(invoice.name == invoice_name and all(_matches(doc, invoice_identity) and paid.name == payment_name
                                                for doc, paid, *_ in documents))
    lines = [entry[2:] for entry in documents]
    note, picked = _preflight_deliveries(gateway, invoice, payment, lines)
    sources = {source.name: source for source, _, _ in lines}
    invoice_rows = _invoice_rows(invoice, sources)
    demand = {}
    for key, (location, qty, _) in picked.items():
        invoice_rows[sources[key].idx - 1]["delivered_qty"] = qty
        bin_key = location.item_code, location.warehouse
        _, previous = demand.get(bin_key, (location, 0))
        demand[bin_key] = location, previous + qty

    expected_stock = []
    for key in sorted(demand):
        location, qty = demand[key]
        bin_name, stock_before = _bin(gateway, invoice, location, lock=True)
        _require(stock_before >= qty)
        expected_stock.append((location, bin_name, stock_before - qty))

    note.insert()
    name = note.name
    child_ids = [(row.si_detail, row.name) for row in note.items]
    inserted, rows = _persisted_note(gateway, name, actor, invoice, sources, 0)
    _require([(key, row.name) for key, row in rows.items()] == child_ids
             and all(_matches(row, picked[key][2]) for key, row in rows.items()))
    _note_permissions(gateway, inserted, actor, writing=True,
                      tracked=any(_selected_batch(location) for location, _, _ in picked.values()))
    for key, row in rows.items():
        location, qty, _ = picked[key]
        if _selected_batch(location):
            _require(_money(getattr(row, _LEGACY_BATCH_FIELDS, None)) == 0)
            verify_draft_delivery_bundle(gateway, inserted, row, location, qty)
        else:
            _require(_empty(row, (_BUNDLE_LINK,)))
    inserted.submit()

    # Native on_submit reloads the DN at billing. Never trust a retained
    # child object (or a name read back from the mutable post-submit object).
    posted_note, rows = _persisted_note(gateway, name, actor, invoice, sources, 1)
    _require([(key, row.name) for key, row in rows.items()] == child_ids
             and all(_matches(row, picked[key][2]) for key, row in rows.items()))
    paid_invoice, paid_payment = paid_visit(gateway, invoice_name)
    _require(_matches(paid_invoice, invoice_identity) and paid_payment.name == payment_name)
    _payment_matches(paid_invoice, paid_payment)
    _require(_invoice_rows(paid_invoice, sources) == invoice_rows)
    for source, request, pick in lines:
        paid_row = _invoice_line(paid_invoice, request.name)
        posted_pick = _exact_doc(frappe, _PICK, pick.name)
        posted_location, qty = _whole_line(gateway, paid_invoice, paid_row, request, posted_pick, delivered=True)
        location, _, links = picked[source.name]
        batch = _selected_batch(location)
        _require(posted_location.name == links["pick_list_item"] and posted_location.warehouse == links["warehouse"]
                 and _selected_batch(posted_location) == batch
                 and (batch is None or posted_location.serial_and_batch_bundle == location.serial_and_batch_bundle))
        _verify_posted_lot(gateway, posted_note, rows[source.name], posted_pick, posted_location, qty)
    for location, bin_name, stock_after in expected_stock:
        _require(_bin(gateway, invoice, location) == (bin_name, stock_after))
    return name


def _unique_note_line(db, field, value):
    _require(_identity(value))
    rows = db.get_values(_LINE, {field: value}, ["name", "parent", field],
                         as_dict=True, cache=False, order_by=None, limit=2)
    _require(len(rows) == 1 and rows[0][field] == value)
    return rows[0]["parent"], rows[0]["name"]


def handover_status(gateway, invoice_name, request_name):
    return handovers_status(gateway, invoice_name, [request_name])


def handovers_status(gateway, invoice_name, requests):
    """Resolve ambiguous response by exact readback, never by another write."""
    try:
        _require(isinstance(requests, list) and requests and all(map(_identity, requests))
                 and len(set(requests)) == len(requests))
        frappe = gateway.frappe
        actor = dispensing_history._require_pharmacy_actor(gateway)
        authorized = []
        for request_name in requests:
            _, request, _, readable, group = dispensing_history._project_shared_request(
                gateway, request_name, actor, with_evidence=True,
            )
            _require({"patient", "quantity"} <= readable and request.name == request_name
                     and dispensing_orders._is_current_member(gateway, group, actor))
            authorized.append(request)
        invoice, payment = paid_visit(gateway, invoice_name)
        _payment_matches(invoice, payment)
        _source_fields(gateway)
        sources, expected = {}, {}
        for request in authorized:
            source = _invoice_line(invoice, request.name)
            ref = _unique_note_line(frappe.db, _MR_LINK, request.name)
            _require(_unique_note_line(frappe.db, "si_detail", source.name) == ref)
            sources[source.name] = source
            expected[source.name] = request, ref
        name, = {parent for _, (parent, _) in expected.values()}
        note, rows = _persisted_note(gateway, name, actor, invoice, sources, 1)
        _note_permissions(gateway, note, actor,
                          tracked=any(not _empty(row, (_BUNDLE_LINK,)) for row in rows.values()))
        for key, row in rows.items():
            request, ref = expected[key]
            _require(row.name == ref[1] and row.custom_medication_request == request.name
                     and _unique_note_line(frappe.db, "pick_list_item", row.pick_list_item) == ref
                     and _unique_note_line(frappe.db, "against_pick_list", row.against_pick_list) == ref)
            pick = _exact_doc(frappe, _PICK, row.against_pick_list)
            location, qty = _whole_line(gateway, invoice, sources[key], request, pick, delivered=True)
            _require(row.pick_list_item == location.name and row.warehouse == location.warehouse)
            _verify_posted_lot(gateway, note, row, pick, location, qty)
        _require(not frappe.db.get_values(_NOTE, {"return_against": name}, ["name"],
                                          cache=False, order_by=None, limit=1))
        return name
    except Exception:
        return None
