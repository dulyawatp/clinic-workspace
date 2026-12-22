"""Read-only paid handover review and exact confirmation evidence."""

import json
import re
from hashlib import sha256
from hmac import compare_digest

from clinic_ui.runtime import dispensing_history, dispensing_settlement, dispensing_stock
from clinic_ui.runtime.cashier_estimate_sources import _exists, _one
from clinic_ui.runtime.cashier_posted_charges import (
    ENCOUNTER, INVOICE, INVOICE_ITEM, MEDICATION_REQUEST, _direct_appointment, _submitted,
)
from clinic_ui.runtime.cashier_review_transaction import invoice_review_transaction
from clinic_ui.runtime.dispensing_docinfo import release_docinfo
from clinic_ui.runtime.dispensing_orders import _FACT_FIELDS, _is_current_member
from clinic_ui.runtime.dispensing_pick import _BIN_FIELDS, _pick_facts, _version
from clinic_ui.runtime.dispensing_preparation import (
    _LINK, _LOCATION, _PICK, _check_pick, _flag, _read_doc, _require_fields, _require_pick_fields,
)
from clinic_ui.runtime.dispensing_release_facts import verify_billed_release_marker
from clinic_ui.runtime.production_linked import _identity
from clinic_ui.runtime.visit_settlement import _money


_ERROR = "Handover unavailable"
_DN = "Delivery Note"
_DN_ITEM = "Delivery Note Item"
_BIN = "Bin"
_MR_FIELDS = _FACT_FIELDS | {"patient_name", "billing_status", "qty_invoiced", "custom_dispensing_release"}
_SI_LINKS = ("sales_order", "so_detail", "delivery_note", "dn_detail")
_SI_QTYS = ("qty", "stock_qty")
_SI_FIELDS = (
    "reference_dt", "reference_dn", "item_code", "stock_uom", "uom", "conversion_factor",
    "delivered_qty", *_SI_QTYS, *_SI_LINKS,
)
_LOT_FIELDS = ("batch_no", "serial_no", "serial_and_batch_bundle")
_ITEM_FIELDS = ("stock_uom", "is_stock_item", "has_batch_no", "has_serial_no", "disabled")


def _stamp(doc):
    if not _identity(doc.name):
        raise ValueError()
    return doc.name, _version(doc.modified)


def _visit(gateway, invoice_name, actor, *, for_update=False):
    frappe = gateway.frappe
    if actor != frappe.session.user or not _identity(actor) or not _identity(invoice_name):
        raise ValueError()
    invoice, payment = dispensing_settlement.paid_visit(gateway, invoice_name, for_update=for_update)
    if not all(
        frappe.permissions.has_permission(_DN, ptype=access, user=actor, print_logs=False) is True
        for access in ("create", "write", "submit")
    ):
        raise ValueError()
    _require_fields(gateway, INVOICE_ITEM, _SI_FIELDS, parenttype=INVOICE)
    appointment = _direct_appointment(invoice.items)
    if appointment is None or not _identity(invoice.owner):
        raise ValueError()
    return invoice, payment, appointment


def _billed_request(gateway, invoice, appointment, request_name, actor, *, for_update):
    frappe = gateway.frappe
    projected, request, named_share, readable, group = dispensing_history._project_shared_request(
        gateway, request_name, actor, with_evidence=True,
    )
    if not _MR_FIELDS <= readable or not _is_current_member(gateway, group, actor):
        raise ValueError()
    if for_update:
        request = dispensing_settlement._exact_doc(frappe, MEDICATION_REQUEST, request_name, for_update=True)
    if (
        request.doctype != MEDICATION_REQUEST or request.name != request_name
        or _version(request.modified) != projected["version"]
        or request.company != invoice.company or request.patient != invoice.patient
        or request.medication != projected["medication"] or request.medication_item != projected["item_code"]
        or not all(map(_identity, (request.patient_name, request.medication, request.medication_item)))
    ):
        raise ValueError()
    encounter = _one(
        frappe.db, ENCOUNTER, request.order_group, ("appointment", "patient", "company", "docstatus"), exact=True,
    )
    if (
        not encounter or (encounter["appointment"], encounter["patient"], encounter["company"], encounter["docstatus"])
        != (appointment, invoice.patient, invoice.company, 1)
        or _exists(frappe.db, ENCOUNTER, {"appointment": appointment, "docstatus": 1,
                                         "name": ["!=", request.order_group]})
    ):
        raise ValueError()
    shares, versions = release_docinfo(frappe, request)
    if [share for share in shares if share["user"] == actor] != [named_share]:
        raise ValueError()
    verify_billed_release_marker(request, shares, versions, invoice_actor=invoice.owner)
    return request


def _pick(gateway, order, actor, *, for_update):
    frappe = gateway.frappe
    _require_fields(gateway, _PICK, ("locations",))
    _require_pick_fields(gateway)
    # Internal conflict lookup includes unreadable rows. Only a single exact,
    # native-readable parent can authorize use of the result.
    hit, = frappe.db.get_values(
        _LOCATION, {_LINK: order["request"]}, ["name", "parent", "parenttype", "parentfield", _LINK],
        as_dict=True, cache=False, order_by=None, limit=2,
    )
    if (
        (hit["parenttype"], hit["parentfield"], hit[_LINK]) != (_PICK, "locations", order["request"])
        or not _identity(hit["name"])
    ):
        raise ValueError()
    pick = dispensing_settlement._exact_doc(frappe, _PICK, hit["parent"], for_update=for_update)
    _check_pick(gateway, order, actor, pick)
    if not _submitted(pick) or pick.locations[0].name != hit["name"]:
        raise ValueError()
    return pick, _pick_facts(gateway, pick)


def _stock(gateway, order, pick_row):
    frappe = gateway.frappe
    keys = {"item_code": order["item_code"], "warehouse": order["warehouse"]}
    _require_fields(gateway, _BIN, _BIN_FIELDS)
    match, = frappe.db.get_values(
        _BIN, keys, ["name"], as_dict=True, cache=False, order_by=None, limit=2,
    )
    balance = dispensing_settlement._exact_doc(frappe, _BIN, match["name"])
    available = _money(balance.actual_qty)
    if available is None or any(getattr(balance, field) != order[field] for field in _BIN_FIELDS[:-1]):
        raise ValueError()

    available -= dispensing_stock.outstanding_quantity(frappe.db, order, {pick_row.name})
    if available < order["quantity"]:
        raise ValueError()
    return balance


def _proposal(gateway, visit, request_name, actor, *, for_update=False):
    invoice, payment, appointment = visit
    frappe = gateway.frappe
    if not _identity(request_name):
        raise ValueError()
    line, = (row for row in invoice.items if (row.reference_dt, row.reference_dn) == (MEDICATION_REQUEST, request_name))
    identity = dict(parent=invoice.name, parenttype=INVOICE, parentfield="items", docstatus=1,
                    reference_dt=MEDICATION_REQUEST, reference_dn=request_name)
    stored = _one(frappe.db, INVOICE_ITEM, line.name, tuple(identity), exact=True)
    if stored != {"name": line.name, **identity} or _exists(frappe.db, INVOICE_ITEM, {
        "reference_dt": MEDICATION_REQUEST, "reference_dn": request_name, "name": ["!=", line.name],
    }):
        raise ValueError()
    request = _billed_request(gateway, invoice, appointment, request_name, actor, for_update=for_update)
    _require_fields(gateway, "Item", _ITEM_FIELDS)
    item = _read_doc(frappe, "Item", request.medication_item, actor)
    quantity = request.quantity
    if (
        item is None or not _flag(item.is_stock_item, 1)
        or any(not _flag(getattr(item, field), 0) for field in ("has_batch_no", "has_serial_no", "disabled"))
        or not _identity(item.stock_uom)
        or line.item_code != item.name or line.uom != item.stock_uom or line.stock_uom != item.stock_uom
        or type(quantity) is not int or quantity <= 0
        or any(_money(getattr(line, field)) != quantity for field in _SI_QTYS)
        or _money(line.conversion_factor) != 1 or _money(line.delivered_qty) != 0
        or any(getattr(line, field, None) not in (None, "") for field in (*_SI_LINKS, *_LOT_FIELDS))
    ):
        raise ValueError()
    order = dict(request=request.name, company=request.company, item_code=item.name,
                 quantity=quantity, stock_uom=item.stock_uom)
    pick, pick_facts = _pick(gateway, order, actor, for_update=for_update)
    picked, = pick.locations
    # Any single competing reference is sufficient, including on draft
    # rows and regardless of the other references or parent permissions.
    if any(_exists(frappe.db, _DN_ITEM, {field: value}) for field, value in (
        (_LINK, request.name), ("si_detail", line.name), ("pick_list_item", picked.name), ("against_pick_list", pick.name),
    )):
        raise ValueError()
    balance = _stock(gateway, order | {"warehouse": picked.warehouse}, picked)
    public = dict(request=request.name, patient_name=request.patient_name, medication=request.medication,
                  item_code=item.name, quantity=quantity, stock_uom=item.stock_uom, warehouse=picked.warehouse)
    evidence = [
        "clinic-ui:dispensing-handover:v1", gateway.site, actor, invoice.owner, invoice.company,
        invoice.patient, appointment, request.order_group, request.custom_dispensing_release, public,
        _stamp(invoice), _stamp(payment), _stamp(payment.references[0]), _stamp(line), _stamp(request),
        pick_facts, _stamp(balance), str(_money(balance.actual_qty)),
    ]
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":"), allow_nan=False)
    public["review_token"] = sha256(encoded.encode()).hexdigest()
    return public, (invoice, payment, line, request, pick), balance


def review_handover(gateway, invoice_name):
    """Return only complete lines currently eligible for handover."""
    try:
        from clinic_ui.runtime.dispensing_delivery import preflight_delivery

        actor = dispensing_history._require_pharmacy_actor(gateway)
        visit = _visit(gateway, invoice_name, actor)
        ready = []
        for line in visit[0].items:
            if line.reference_dt == MEDICATION_REQUEST:
                try:
                    public, documents, _ = _proposal(gateway, visit, line.reference_dn, actor)
                except Exception:
                    continue
                with invoice_review_transaction(gateway.frappe):
                    try:
                        preflight_delivery(gateway, *documents)
                    except Exception:
                        # Exit normally so transaction checks still run after a mapper denial.
                        continue
                ready.append(public)
        return ready
    except Exception:
        raise ValueError(_ERROR) from None


def prepare_handover(gateway, invoice_name, request_name, review_token):
    return prepare_handovers(gateway, invoice_name, [{"request": request_name, "review_token": review_token}])[0]


def prepare_handovers(gateway, invoice_name, selections):
    """Lock one visit and return selected whole lines in native invoice order."""
    try:
        tokens = {row["request"]: row["review_token"] for row in selections}
        if not tokens or len(tokens) != len(selections) or not all(
            _identity(name) and isinstance(token, str) and re.fullmatch("[0-9a-f]{64}", token)
            for name, token in tokens.items()
        ):
            raise ValueError()
        frappe = gateway.frappe
        # Caller authenticated Pharmacy and reset the write connection's
        # snapshot. Start with the SI lock, before any non-locking reads.
        actor = frappe.session.user
        visit = _visit(gateway, invoice_name, actor, for_update=True)
        reviewed = {}
        documents = []
        balances = {}
        for line in visit[0].items:
            if line.reference_dt != MEDICATION_REQUEST or line.reference_dn not in tokens:
                continue
            name = line.reference_dn
            public, docs, balance = _proposal(gateway, visit, name, actor, for_update=True)
            balances[balance.name] = (_stamp(balance), _money(balance.actual_qty))
            if not compare_digest(public["review_token"], tokens[name]):
                raise ValueError()
            reviewed[name] = public
            documents.append(docs)
        if reviewed.keys() != tokens.keys():
            raise ValueError()
        # Match preparation's Bin order even when two invoices list items in reverse.
        for name in sorted(balances):
            locked = dispensing_settlement._exact_doc(frappe, _BIN, name, for_update=True)
            if (_stamp(locked), _money(locked.actual_qty)) != balances[name]:
                raise ValueError()

        # The write connection may hold an earlier read snapshot after a lock
        # wait. Reauthorize and check hidden conflicts from a fresh connection.
        with invoice_review_transaction(frappe):
            if dispensing_history._require_pharmacy_actor(gateway) != actor:
                raise ValueError()
            current = _visit(gateway, invoice_name, actor)
            for name, public in reviewed.items():
                fresh, _, _ = _proposal(gateway, current, name, actor)
                if fresh != public:
                    raise ValueError()
        return documents
    except Exception:
        raise ValueError(_ERROR) from None
