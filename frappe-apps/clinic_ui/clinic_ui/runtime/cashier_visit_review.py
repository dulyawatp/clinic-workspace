"""Private native review for an already-authorized shared cashier handoff."""

import json
from hashlib import sha256

from clinic_ui.core.cashier_billing_handoff import BillingHandoffError, validate_handoff
from clinic_ui.runtime.cashier_estimate import _invoice_evidence_pair, _mapped_issue_pair, _money, _quantity
from clinic_ui.runtime.cashier_estimate_sources import _exists, _one
from clinic_ui.runtime.cashier_posted_charges import (
    APPOINTMENT, INVOICE, INVOICE_ITEM, MEDICATION_REQUEST, SERVICE_REQUEST,
    _fields_readable, _invoice_items, _read_exact, _submitted,
)
from clinic_ui.runtime.cashier_posting_guard import PostingDenied, _canonical_posting_date, review_scope
from clinic_ui.runtime.doctor_billing_handoff_source import _identifier


_INVOICE_PERMISSIONS = ("read", "create", "write", "submit")
_STATUS_HEADER_FIELDS = (
    "items", "company", "patient", "customer", "currency", "grand_total", "debit_to",
    "cost_center", "posting_date", "is_return", "return_against", "update_stock", "selling_price_list",
)
_STATUS_ITEM_FIELDS = (
    "item_code", "qty", "rate", "amount", "income_account", "cost_center",
    "sales_order", "so_detail", "delivery_note", "dn_detail",
)
_SOURCE_TYPES = {
    "consultation": APPOINTMENT, "lab": SERVICE_REQUEST,
    "medication": MEDICATION_REQUEST, "procedure": SERVICE_REQUEST,
}


def _invoice_authority(frappe, actor, doc=None):
    # Check via Frappe itself: Document.has_permission honors ignore_permissions.
    # A share on some existing invoice is not authority for this new invoice.
    return all(
        frappe.has_permission(
            "Sales Invoice", ptype=access, doc=doc, user=actor, ignore_share_permissions=True,
        ) is True
        for access in _INVOICE_PERMISSIONS
    )


def _quantity_text(quantity):
    text = format(quantity, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _fingerprint(handoff, evidence):
    payload = {
        "payload_fingerprint": handoff.payload_fingerprint,
        "site": evidence.scope.site,
        "actor": evidence.scope.actor,
        "company": evidence.company,
        "appointment": evidence.appointment,
        "customer": evidence.customer,
        "patient": evidence.patient,
        "currency": evidence.currency,
        "selling_price_list": evidence.selling_price_list,
        "grand_total": _money(evidence.grand_total),
        "debit_to": evidence.debit_to,
        "cost_center": evidence.cost_center,
        "posting_date": evidence.posting_date,
        "lines": [
            {
                "item_code": line.item_code,
                "reference_type": line.reference_type,
                "reference": line.reference,
                "qty": _quantity_text(line.qty),
                "rate": _money(line.rate),
                "amount": _money(line.amount),
                "income_account": line.income_account,
                "cost_center": line.cost_center,
                "stock_uom": line.stock_uom,
            }
            for line in evidence.invoice_lines
        ],
    }
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def prepare_review(gateway, handoff):
    """Return internal evidence, its exact unsaved invoice, and an opaque review fingerprint."""
    try:
        validate_handoff(handoff)
        if handoff.recipient_role_code != "CAS_SHARED" or handoff.site != gateway.site:
            return None
        frappe = gateway.frappe
        actor = frappe.session.user
        scope = review_scope(
            gateway=gateway, actor=actor, site=gateway.site, company=handoff.company,
            request=getattr(frappe.local, "request", None), transaction=frappe.db,
        )
    except (BillingHandoffError, PostingDenied):
        return None

    try:
        if not _invoice_authority(frappe, actor):
            return None
        pair = _mapped_issue_pair(gateway, handoff, scope=scope)
        if pair is None:
            return None
        evidence, doc = pair
        if not _invoice_authority(frappe, actor, doc=doc):
            return None
    except Exception as exc:
        if gateway.is_native_permission_denial(exc):
            return None
        raise
    return evidence, doc, _fingerprint(handoff, evidence)


def prices_match(evidence, prices, total):
    """Compare native review evidence to the ordered canonical THB preview strings."""
    return (
        evidence.currency == "THB"
        and isinstance(total, str) and total == _money(evidence.grand_total)
        and prices == tuple((_money(line.rate), _money(line.amount)) for line in evidence.invoice_lines)
    )


def _status_sources(db, invoice, items, handoff):
    if len(items) != len(handoff.rows):
        return False
    references = {}
    for idx, (line, source) in enumerate(zip(items, handoff.rows), 1):
        doctype = _SOURCE_TYPES.get(source.kind)
        quantity = _quantity(source.quantity)
        if (
            doctype is None or not quantity or not _identifier(source.item_ref)
            or not _identifier(source.source_ref)
            or (line.idx, line.reference_dt, line.reference_dn, line.item_code, _quantity(line.qty))
            != (idx, doctype, source.source_ref, source.item_ref, quantity)
            or any(getattr(line, field, None) not in (None, "") for field in (
                "sales_order", "so_detail", "delivery_note", "dn_detail",
            ))
            or (doctype == MEDICATION_REQUEST and (
                source.state == "no_charge" or line.stock_uom != source.stock_uom
            ))
            or (source.kind == "procedure" and (
                quantity != 1 or source.state != "snapshot" or source.billing_status_at_snapshot != "Pending"
            ))
        ):
            return False
        references.setdefault(doctype, []).append(source.source_ref)
    if references.get(APPOINTMENT) != [handoff.appointment_number]:
        return False
    # Do not hide conflicts merely because the other invoice is not readable.
    return not any(_exists(db, INVOICE_ITEM, [
        ["parent", "!=", invoice.name],
        ["reference_dt", "=", doctype],
        ["reference_dn", "in", refs],
    ]) for doctype, refs in references.items())


def read_issue_status(gateway, handoff, issue_review):
    """Reconcile an authorized visit against its exact submitted invoice; never retry issue."""
    try:
        frappe = gateway.frappe
        db = frappe.db
        scope = review_scope(
            gateway=gateway, actor=frappe.session.user, site=gateway.site, company=handoff.company,
            request=getattr(frappe.local, "request", None), transaction=db,
        )
        appointment = _one(db, APPOINTMENT, handoff.appointment_number, (
            "company", "patient", "ref_sales_invoice",
        ), exact=True)
        if (
            not appointment or appointment["company"] != handoff.company
            or not _identifier(appointment["patient"]) or not _identifier(appointment["ref_sales_invoice"])
        ):
            return None
        name = appointment["ref_sales_invoice"]
        invoice = _read_exact(gateway, INVOICE, name, _STATUS_HEADER_FIELDS)
        if (
            not _submitted(invoice) or invoice.owner != scope.actor
            or invoice.company != handoff.company or invoice.patient != appointment["patient"]
            or invoice.currency != "THB" or type(invoice.update_stock) is not int or invoice.update_stock != 0
            or type(invoice.is_return) is not int or invoice.is_return != 0
            or invoice.return_against not in (None, "")
        ):
            return None
        meta = frappe.get_meta(INVOICE)
        appointment_links = [
            field.fieldname for field in meta.fields
            if field.fieldtype == "Link" and field.options == APPOINTMENT
        ]
        if not _fields_readable(gateway, meta, appointment_links) or any(
            getattr(invoice, field, None) not in (None, "", handoff.appointment_number)
            for field in appointment_links
        ):
            return None
        mixed = any(row.kind == "medication" for row in handoff.rows)
        mixed_fields = ("stock_uom", "stock_qty", "price_list_rate") if mixed else ()
        items = _invoice_items(gateway, invoice, (*_STATUS_ITEM_FIELDS, *mixed_fields))
        if not items or not _status_sources(db, invoice, items, handoff):
            return None
        posting_date, total = _canonical_posting_date(invoice.posting_date), _money(invoice.grand_total)
        if not posting_date or not total:
            return None
        pair = _invoice_evidence_pair(invoice, posting_date, total, mixed, scope)
        if pair is not None and _fingerprint(handoff, pair[0]) == issue_review:
            return name, total
    except Exception:
        # Ambiguous readback is not proof of issue or permission to retry.
        return None
    return None
