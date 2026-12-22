"""Issue one native invoice for an already-authorized shared visit."""

from clinic_ui.runtime import cashier_posting_guard as guard
from clinic_ui.runtime.cashier_estimate import _money
from clinic_ui.runtime.cashier_estimate_sources import _exists, _reference_filters
from clinic_ui.runtime.cashier_review_transaction import invoice_review_transaction
from clinic_ui.runtime.cashier_visit_review import prepare_review
from clinic_ui.runtime.doctor_billing_handoff_source import _identifier, _revision_timestamp


_APPOINTMENT = "Patient Appointment"
_ENCOUNTER = "Patient Encounter"
_ORDERS = ("Service Request", "Medication Request")
_LINKS = ("company", "patient", "practitioner")
_SALES_LINKS = ("sales_order", "so_detail", "delivery_note", "dn_detail")
_COMMON = ("docstatus", "modified", *_LINKS)
_FIELDS = {
    _APPOINTMENT: (*_COMMON, "status", "invoiced", "paid_amount", "ref_sales_invoice"),
    _ENCOUNTER: (*_COMMON, "appointment", "invoiced"),
    **{kind: (*_COMMON, "order_group", "quantity", "billing_status", "qty_invoiced") for kind in _ORDERS},
}


def _deny():
    raise guard.PostingDenied("cashier visit issue could not be verified")


def _source(db, kind, name, *, lock):
    if not _identifier(name):
        _deny()
    row = db.get_value(kind, name, ["name", *_FIELDS[kind]],
                       as_dict=True, cache=False, for_update=lock)
    if not row or row["name"] != name or _revision_timestamp(row["modified"]) is None:
        _deny()
    return row


def _lock_sources(db, evidence):
    appointment_name = evidence.appointment
    # Snapshot lookup supplies only a name, before any locks. Verify its row
    # by primary key and the actual membership in the post-lock fresh review.
    encounter_name = db.get_value(_ENCOUNTER, {"appointment": appointment_name}, "name", cache=False)
    appointment = _source(db, _APPOINTMENT, appointment_name, lock=True)
    if (
        appointment["company"] != evidence.company or appointment["patient"] != evidence.patient
        or appointment["docstatus"] != 0 or appointment["status"] != "Closed"
        or appointment["invoiced"] != 0 or appointment["paid_amount"] != 0
        or appointment["ref_sales_invoice"]
    ):
        _deny()
    encounter = _source(db, _ENCOUNTER, encounter_name, lock=True)
    if (
        encounter["appointment"] != appointment_name or encounter["docstatus"] != 1
        or encounter["invoiced"] != 0 or any(encounter[key] != appointment[key] for key in _LINKS)
    ):
        _deny()
    sources = {(_APPOINTMENT, appointment_name): appointment, (_ENCOUNTER, encounter_name): encounter}
    for kind in _ORDERS:
        for line in sorted(
            (line for line in evidence.invoice_lines if line.reference_type == kind),
            key=lambda line: line.reference,
        ):
            name = line.reference
            order = _source(db, kind, name, lock=True)
            if (
                order["order_group"] != encounter_name or order["docstatus"] != 1
                or order["qty_invoiced"] != 0 or order["billing_status"] != "Pending"
                or order["quantity"] != line.qty or any(order[key] != encounter[key] for key in _LINKS)
            ):
                _deny()
            sources[kind, name] = order
    return encounter_name, sources


def _invoice_shape(doc):
    return (
        guard._invoice_signature(
            doc, posting_date=guard._canonical_posting_date(doc.posting_date),
            discount_amount=0, additional_discount_percentage=0,
        ),
        tuple(getattr(doc, field, None) for field in (
            "selling_price_list", "price_list_currency", "plc_conversion_rate",
            "total", "base_total", "net_total", "base_net_total", "rounded_total", "base_rounded_total",
            "rounding_adjustment", "base_rounding_adjustment", "total_taxes_and_charges",
            "base_total_taxes_and_charges",
        )),
        tuple(tuple(getattr(row, field, None) for field in (
            "uom", "stock_uom", "stock_qty", "net_rate", "base_net_rate", "net_amount", "base_net_amount",
            "sales_order", "so_detail", "delivery_note", "dn_detail", "is_free_item",
        )) for row in doc.items),
    )


def _check_sales_links(doc):
    if any(getattr(row, field, None) not in (None, "") for row in doc.items for field in _SALES_LINKS):
        _deny()


def _child_identity(doc, name):
    _check_sales_links(doc)
    seen = set()
    result = []
    for idx, row in enumerate(doc.items, 1):
        if (
            not _identifier(row.name) or row.name in seen
            or (row.parent, row.parenttype, row.parentfield, row.idx) != (name, "Sales Invoice", "items", idx)
        ):
            _deny()
        seen.add(row.name)
        result.append((row.name, row.reference_dt, row.reference_dn))
    return tuple(result)


def _fresh_review(gateway, handoff, evidence, invoice, digest, encounter, sources):
    frappe = gateway.frappe
    with invoice_review_transaction(frappe):
        db = frappe.db
        names = db.get_values(_ENCOUNTER, {"appointment": evidence.appointment}, ["name"],
                              as_dict=True, cache=False, order_by=None, limit=2)
        if [row["name"] for row in names] != [encounter] or any(
            _source(db, kind, name, lock=False) != locked for (kind, name), locked in sources.items()
        ):
            _deny()
        # Read all reference states, including draft, without locking an
        # unindexed range. Exact original locks serialize this Clinic path only.
        labs, meds = ([name for doctype, name in sources if doctype == kind] for kind in _ORDERS)
        if _exists(db, "Sales Invoice Item", _reference_filters(evidence.appointment, encounter, labs, meds)):
            _deny()
        # Reuses native source membership, exact publisher revision and price
        # checks. Never persist this temporary connection's document.
        fresh = prepare_review(gateway, handoff)
        if fresh is None or fresh[2] != digest or _invoice_shape(fresh[1]) != _invoice_shape(invoice):
            _deny()


def _verify_submitted(frappe, db, invoice, name, evidence, children):
    posted = frappe.get_doc("Sales Invoice", name, for_update=True, check_permission="read")
    total = _money(evidence.grand_total)
    if (
        posted.name != name or posted.docstatus != 1
        or not total or _money(posted.grand_total) != total or _money(posted.outstanding_amount) != total
        or posted.discount_amount not in (None, 0) or posted.additional_discount_percentage not in (None, 0)
        or _child_identity(posted, name) != children
        or _invoice_shape(posted) != _invoice_shape(invoice)
    ):
        _deny()
    appointment = _source(db, _APPOINTMENT, evidence.appointment, lock=True)
    if (
        appointment["ref_sales_invoice"] != name or appointment["invoiced"] != 1
        or appointment["paid_amount"] != 0
    ):
        _deny()
    for line in evidence.invoice_lines:
        if line.reference_type in _ORDERS:
            source = _source(db, line.reference_type, line.reference, lock=True)
            if source["billing_status"] != "Invoiced" or source["qty_invoiced"] != line.qty:
                _deny()
    return name, total


def issue_visit(gateway, handoff, issue_review):
    """Return exact submitted invoice name and reviewed total; caller owns rollback."""
    frappe = gateway.frappe
    db = frappe.db
    conn = db._conn

    def live_scope():
        if frappe.db is not db or conn is None or db._conn is not conn:
            _deny()
        return dict(
            gateway=gateway, actor=frappe.session.user, site=gateway.site, company=handoff.company,
            request=frappe.local.request, transaction=db,
        )

    pair = prepare_review(gateway, handoff)
    if pair is None or pair[2] != issue_review:
        _deny()
    evidence, invoice, digest = pair
    if evidence.appointment != handoff.appointment_number or invoice.name:
        _deny()
    context = guard.posting_context(operation="issue", evidence=evidence, **live_scope())
    encounter, sources = _lock_sources(db, evidence)
    _fresh_review(gateway, handoff, evidence, invoice, digest, encounter, sources)
    with context:
        context.allow_invoice(invoice, **live_scope())
        _check_sales_links(invoice)
        invoice.insert()
        if invoice.docstatus != 0 or not _identifier(invoice.name):
            _deny()
        name = invoice.name
        context.record_invoice(invoice, name, **live_scope())
        # Marley reloads the document during submit. Do not trust mutated
        # child objects as the baseline for the final persisted readback.
        children = _child_identity(invoice, name)
        invoice.submit()
        context.allow_invoice(invoice, **live_scope())
        if invoice.docstatus != 1 or _child_identity(invoice, name) != children:
            _deny()
        result = _verify_submitted(frappe, db, invoice, name, evidence, children)
        context.allow_invoice(invoice, **live_scope())
        return result
