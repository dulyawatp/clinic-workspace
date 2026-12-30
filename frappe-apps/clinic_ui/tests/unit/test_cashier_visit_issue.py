from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from clinic_ui.runtime import cashier_posting_guard as guard
from tests.unit.test_cashier_posting_guard import (
    mixed_evidence, mixed_invoice, mixed_item, mixed_line,
)


class ReadDenied(Exception):
    pass


def _reference_groups(filters):
    assert isinstance(filters, list) and filters and len(filters) % 2 == 1
    groups = []
    for index, entry in enumerate(filters):
        if index % 2:
            assert entry == "or"
            continue
        assert isinstance(entry, list) and len(entry) == 3
        doctype_clause, conjunction, refs_clause = entry
        assert conjunction == "and"
        assert isinstance(doctype_clause, list) and doctype_clause[:2] == ["reference_dt", "="]
        assert isinstance(refs_clause, list) and refs_clause[:2] == ["reference_dn", "in"]
        doctype, refs = doctype_clause[2], refs_clause[2]
        assert isinstance(doctype, str) and isinstance(refs, list)
        assert all(isinstance(ref, str) for ref in refs)
        groups.append((doctype, tuple(refs)))
    return tuple(groups)


class Database:
    def __init__(self, store, events, *, fresh=False, reference_groups):
        self.store, self.events, self.fresh = store, events, fresh
        self.reference_groups = reference_groups
        self._conn = object()

    def get_value(self, doctype, filters, fields, **options):
        if doctype == "Patient Encounter" and isinstance(filters, dict):
            return "ENC-1"
        name = filters
        if options.get("for_update"):
            assert not self.fresh and isinstance(name, str)
            self.events.append(("lock", doctype, name))
        else:
            assert self.fresh
        return {field: self.store[doctype, name][field] for field in fields}

    def get_values(self, doctype, filters, fields, **options):
        assert self.fresh and not options.get("for_update")
        if doctype == "Patient Encounter":
            return [{"name": "ENC-1"}]
        assert doctype == "Sales Invoice Item"
        assert _reference_groups(filters) == self.reference_groups
        return [{"name": "DRAFT-ROW"}] if self.store.get("draft") else []


@pytest.fixture
def visit(monkeypatch):
    from clinic_ui.runtime import cashier_visit_issue as issue

    def record(name, **fields):
        return dict(name=name, modified="2026-12-12 01:02:03", **fields)

    common = dict(patient="P-1", company="Co-1", practitioner="PR-1")
    store = {
        ("Patient Appointment", "A-1"): record(
            "A-1", docstatus=0, status="Closed", invoiced=0, paid_amount=0,
            ref_sales_invoice=None, **common,
        ),
        ("Patient Encounter", "ENC-1"): record("ENC-1", appointment="A-1", docstatus=1, invoiced=0, **common),
    }
    for doctype, name, qty in (
        ("Service Request", "SR-1", 1.5),
        ("Medication Request", "MR-1", 2),
        ("Medication Request", "MR-2", 1),
    ):
        store[doctype, name] = record(
            name, order_group="ENC-1", docstatus=1, qty_invoiced=0, quantity=qty,
            billing_status="Pending", **common,
        )
    mixed_references = (
        ("Patient Appointment", ("A-1",)),
        ("Patient Encounter", ("ENC-1",)),
        ("Service Request", ("SR-1",)),
        ("Medication Request", ("MR-1", "MR-2")),
    )
    events = []
    db = Database(store, events, reference_groups=mixed_references)
    fresh = Database(deepcopy(store), events, fresh=True, reference_groups=mixed_references)
    local = SimpleNamespace(request=SimpleNamespace(), site="clinic.test")
    frappe = SimpleNamespace(local=local, db=db, session=SimpleNamespace(user="cashier@example.test"))
    gateway = SimpleNamespace(frappe=frappe, site=local.site)
    handoff = SimpleNamespace(appointment_number="A-1", company="Co-1", site="clinic.test")
    scope = dict(
        gateway=gateway, actor=frappe.session.user, site=local.site, company=handoff.company,
        request=local.request, transaction=db,
    )
    invoice = mixed_invoice()
    invoice.name = None
    state = SimpleNamespace(
        issue=issue, gateway=gateway, handoff=handoff, review="review-1", fresh_review="review-1",
        events=events, db=db, fresh=fresh, mutate=None, persist=True, update_counters=True,
        invoice=invoice, mutate_insert=None, mutate_submit=None, deny_read=False,
        prepare_evidence=None,
    )

    def insert():
        assert frappe.db is db
        events.append("insert")
        invoice.name = "SI-POSTED"
        for idx, item in enumerate(invoice.items, 1):
            item.name = f"ROW-{idx}"
            item.parent, item.parentfield, item.parenttype, item.idx = invoice.name, "items", "Sales Invoice", idx
        if state.mutate_insert:
            state.mutate_insert(invoice)
        return invoice

    def submit():
        assert frappe.db is db
        events.append("submit")
        invoice.docstatus = 1
        if state.update_counters:
            store["Patient Appointment", "A-1"].update(invoiced=1, ref_sales_invoice=invoice.name)
            for item in invoice.items[1:]:
                store[item.reference_dt, item.reference_dn].update(qty_invoiced=item.qty, billing_status="Invoiced")
        if state.mutate_submit:
            state.mutate_submit(invoice)
        return invoice

    def get_doc(doctype, name, *, for_update, check_permission=None):
        assert (doctype, name, for_update) == ("Sales Invoice", "SI-POSTED", True)
        assert frappe.db is db
        if check_permission == "read" and state.deny_read:
            raise ReadDenied()
        posted = deepcopy(invoice)
        if not state.persist:
            posted.docstatus = 0
        if state.mutate:
            state.mutate(posted)
        return posted

    @contextmanager
    def read_only(frappe):
        assert frappe.db is db
        events.append("fresh")
        frappe.db = fresh
        try:
            yield
        finally:
            frappe.db = db

    def prepare(gateway, handoff):
        evidence = state.prepare_evidence or mixed_evidence
        if frappe.db is fresh:
            return (
                evidence({**scope, "transaction": fresh}),
                deepcopy(invoice),
                state.fresh_review,
            ) if state.fresh_review else None
        return evidence(scope), invoice, "review-1"

    invoice.insert, invoice.submit, frappe.get_doc = insert, submit, get_doc
    monkeypatch.setattr(issue, "invoice_review_transaction", read_only)
    monkeypatch.setattr(issue, "prepare_review", prepare)
    return state


def _issue(visit):
    return visit.issue.issue_visit(visit.gateway, visit.handoff, visit.review)


def test_issues_exact_original_native_document_after_current_checks(visit):
    assert _issue(visit) == ("SI-POSTED", "520.00")
    assert visit.events[:8] == [
        ("lock", "Patient Appointment", "A-1"),
        ("lock", "Patient Encounter", "ENC-1"),
        ("lock", "Service Request", "SR-1"),
        ("lock", "Medication Request", "MR-1"),
        ("lock", "Medication Request", "MR-2"),
        "fresh", "insert", "submit",
    ]


@pytest.fixture
def procedure_visit(visit):
    procedure_request = dict(
        template_dt="Clinical Procedure Template",
        template_dn="PROC-TPL-1",
        item_code="PROC-1",
        status="active-Request Status",
        docstatus=1,
        quantity=1,
        qty_invoiced=0,
        billing_status="Pending",
    )
    for store in (visit.db.store, visit.fresh.store):
        first = store["Service Request", "SR-1"]
        first.update(procedure_request)
        store["Service Request", "SR-2"] = dict(first, name="SR-2", template_dn="PROC-TPL-2")
    procedure_references = (
        ("Patient Appointment", ("A-1",)),
        ("Patient Encounter", ("ENC-1",)),
        ("Service Request", ("SR-1", "SR-2")),
    )
    visit.db.reference_groups = visit.fresh.reference_groups = procedure_references
    lines = (
        mixed_line("CONSULT", "Patient Appointment", "A-1", 1, 300, 300, "Unit"),
        mixed_line("PROC-1", "Service Request", "SR-1", 1, 60, 60, "Unit"),
        mixed_line("PROC-1", "Service Request", "SR-2", 1, 60, 60, "Unit"),
    )
    visit.prepare_evidence = lambda scope: mixed_evidence(
        scope, grand_total=Decimal("420.00"), invoice_lines=lines,
    )
    visit.invoice.items = [
        mixed_item("CONSULT", "Patient Appointment", "A-1", 1, 300, 300, "Unit"),
        mixed_item("PROC-1", "Service Request", "SR-1", 1, 60, 60, "Unit"),
        mixed_item("PROC-1", "Service Request", "SR-2", 1, 60, 60, "Unit"),
    ]
    for field in (
        "total", "net_total", "base_total", "base_net_total",
        "grand_total", "base_grand_total", "outstanding_amount",
    ):
        setattr(visit.invoice, field, 420)
    return visit


def test_procedure_reference_survives_issue(procedure_visit):
    """Supply reviewed evidence directly to pin posting and exact readback."""
    visit = procedure_visit
    assert visit.invoice.name is None
    assert visit.events == []

    assert _issue(visit) == ("SI-POSTED", "420.00")
    assert [(line.item_code, line.reference_dt, line.reference_dn) for line in visit.invoice.items[1:]] == [
        ("PROC-1", "Service Request", "SR-1"), ("PROC-1", "Service Request", "SR-2"),
    ]
    assert visit.invoice.update_stock == 0
    assert visit.events[:7] == [
        ("lock", "Patient Appointment", "A-1"),
        ("lock", "Patient Encounter", "ENC-1"),
        ("lock", "Service Request", "SR-1"),
        ("lock", "Service Request", "SR-2"),
        "fresh", "insert", "submit",
    ]
    for name in ("SR-1", "SR-2"):
        request = visit.db.store["Service Request", name]
        assert (request["qty_invoiced"], request["billing_status"]) == (1, "Invoiced")

    # Even a new unsaved mapping with the old digest cannot post again.
    visit.invoice.name = None
    visit.invoice.docstatus = 0
    with pytest.raises(guard.PostingDenied):
        _issue(visit)
    assert visit.events.count("insert") == 1
    assert visit.events.count("submit") == 1


@pytest.mark.parametrize("change", ["price", "quantity", "authorization"])
def test_stale_review_never_posts(procedure_visit, change):
    visit = procedure_visit
    if change == "price":
        visit.fresh_review = "updated-price-digest"
    if change == "quantity":
        visit.fresh.store["Service Request", "SR-2"]["quantity"] = 2
    if change == "authorization":
        visit.fresh_review = None
    with pytest.raises(guard.PostingDenied):
        _issue(visit)
    assert "fresh" in visit.events
    assert "insert" not in visit.events
    assert "submit" not in visit.events


@pytest.mark.parametrize("change", ["stale-review", "fresh-digest", "missing-membership", "draft", "revision", "billed"])
def test_never_inserts_when_confirmation_or_current_sources_disagree(visit, change):
    if change == "stale-review":
        visit.review = "other-client-review"
    if change == "fresh-digest":
        visit.fresh_review = "new-review"
    if change == "missing-membership":
        visit.fresh_review = None
    if change == "draft":
        visit.fresh.store["draft"] = True
    if change == "revision":
        visit.db.store["Medication Request", "MR-1"]["modified"] = "2026-12-12 01:03:04"
    if change == "billed":
        visit.db.store["Medication Request", "MR-1"]["qty_invoiced"] = 1
    with pytest.raises(guard.PostingDenied):
        _issue(visit)
    assert "insert" not in visit.events


@pytest.mark.parametrize("change", ["draft", "header", "line", "due", "name", "counters"])
def test_rejects_unverified_persistence_after_submit(visit, change):
    if change == "draft":
        visit.persist = False
    if change == "header":
        visit.mutate = lambda doc: setattr(doc, "customer", "WRONG")
    if change == "line":
        visit.mutate = lambda doc: setattr(doc.items[-1], "reference_dn", "WRONG")
    if change == "due":
        visit.mutate = lambda doc: setattr(doc, "outstanding_amount", 510)
    if change == "name":
        visit.mutate = lambda doc: setattr(doc, "name", "WRONG")
    if change == "counters":
        visit.update_counters = False
    with pytest.raises(guard.PostingDenied):
        _issue(visit)
    assert "submit" in visit.events


def test_rejects_replaced_child_after_submit_reload_even_if_persisted_copy_agrees(visit):
    def reload_swapped_child(doc):
        doc.items[-1] = deepcopy(doc.items[-1])
        doc.items[-1].name = "ROW-REPLACEMENT"

    visit.mutate_submit = reload_swapped_child
    with pytest.raises(guard.PostingDenied):
        _issue(visit)
    assert "submit" in visit.events


def test_propagates_native_read_denial_on_exact_submitted_invoice(visit):
    visit.deny_read = True
    with pytest.raises(ReadDenied):
        _issue(visit)
    assert "submit" in visit.events


@pytest.mark.parametrize(("stage", "field"), [
    ("prepared", "sales_order"),
    ("inserted", "so_detail"),
    ("reloaded", "delivery_note"),
    ("persisted", "dn_detail"),
])
def test_never_accepts_order_or_delivery_links(visit, stage, field):
    def add_link(doc):
        setattr(doc.items[-1], field, "FOREIGN")

    if stage == "prepared":
        add_link(visit.invoice)
    elif stage == "inserted":
        visit.mutate_insert = add_link
    elif stage == "reloaded":
        visit.mutate_submit = add_link
    else:
        visit.mutate = add_link
    with pytest.raises(guard.PostingDenied):
        _issue(visit)
    assert ("insert" in visit.events) == (stage != "prepared")
    assert ("submit" in visit.events) == (stage in ("reloaded", "persisted"))
