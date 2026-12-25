"""Doctor publication through storage and the private Cashier estimate boundary."""

import sqlite3
from sys import modules
from types import SimpleNamespace as NS
from unittest.mock import Mock

from clinic_ui.endpoints import cashier_billing_handoff as api
from clinic_ui.runtime import cashier_estimate, cashier_posting_guard as guard

from .test_cashier_estimate_sources import SourceDB
from .test_parallel_billing_publication import publication, visit


class EstimateDB(SourceDB):
    transaction_writes = 0

    def get_value(self, doctype, name, fields, **options):
        if doctype == "Company" and name == "A" and fields == "default_currency":
            return "THB"
        if doctype == "UOM" and name in ("Unit", "Nos"):
            return NS(name=name, enabled=1, must_be_whole_number=1)
        result = super().get_value(doctype, name, fields, **options)
        return NS(**result) if doctype in ("Item", "Price List") and result else result

    def get_values(self, doctype, filters, fields, **options):
        if doctype != "Item Price":
            return super().get_values(doctype, filters, fields, **options)
        assert options == dict(as_dict=True, cache=False, limit=2, order_by=None)
        assert set(fields) <= set(self.tables[doctype])
        args = []

        def predicate(condition):
            if isinstance(condition[0], list):
                parts = []
                for i, token in enumerate(condition):
                    if i % 2:
                        assert token in ("and", "or")
                        parts.append(token)
                    else:
                        parts.append(predicate(token))
                return "(" + " ".join(parts) + ")"
            key, op, value = condition
            assert key in self.tables[doctype]
            if op == "is":
                assert value == "not set"
                return f"`{key}` IS NULL" if key in ("valid_from", "valid_upto") else f"COALESCE(`{key}`, '') = ''"
            assert op in ("=", "<=", ">=")
            args.append(value)
            return f"`{key}` {op} ?"

        rows = self._select(
            f"SELECT {', '.join(fields)} FROM `tabItem Price` WHERE {predicate(filters)} LIMIT 2",
            args, as_dict=True,
        )
        return [NS(**row) for row in rows]

    def sql(self, *args, **kwargs):
        raise AssertionError("cashier pricing must not call raw SQL")

    def savepoint(self, point):
        self.connection.execute(f"SAVEPOINT {point}")

    def rollback(self, *, save_point):
        self.connection.execute(f"ROLLBACK TO {save_point}")

    def release_savepoint(self, point):
        self.connection.execute(f"RELEASE {point}")


def seed_visit(db, doctor, visit):
    # Populate the same records as the publication fixture, independently of
    # the resulting handoff. No cashier-side revision or event fabrication.
    insurance = dict(insurance_policy=None, insurance_payor=None, insurance_coverage=None)
    common = dict(company="A", patient="PAT-A", practitioner="DOC-A", invoiced=0, **insurance)
    db.add("Patient Appointment", "APT-A", **common, docstatus=0, status="Closed",
           paid_amount=0, ref_sales_invoice=None, modified=visit.appointment.modified)
    db.add("Patient Encounter", "ENC-A", **common, appointment="APT-A", docstatus=1,
           modified=visit.encounter.modified)
    doc = doctor.frappe.get_doc("Healthcare Practitioner", "DOC-A")
    db.add(doc.doctype, doc.name, status="Active", user_id=doc.user_id, modified=doc.modified,
           op_consulting_charge_item="CONSULT", op_consulting_charge=500, enable_free_follow_ups=0)
    db.add("Patient", "PAT-A", status="Active", customer="CUST-A")
    db.add("Customer", "CUST-A", disabled=0, customer_type="Individual")
    for doc in (visit.child, visit.request):
        db.add(doc.doctype, doc.name, **{key: getattr(doc, key) for key in db.tables[doc.doctype][1:]})
    db.add("Medication", "MED-A", modified="2026-12-21 09:00:00")
    db.add("Medication Linked Item", "LINK-A", parent="MED-A", parenttype="Medication",
           parentfield="linked_items", item="ITEM-A", is_billable=1, stock_uom="Nos")
    db.add("Price List", "Retail", selling=1, enabled=1, currency="THB", price_not_uom_dependent=0)
    db.add("Price List", "Special", selling=1, enabled=1, currency="THB", price_not_uom_dependent=0)
    for code, label, stock, unit, rate in (("CONSULT", "Consultation", 0, "Unit", 500),
                                         ("ITEM-A", "Tablet A", 1, "Nos", 10)):
        db.add("Item", code, item_code=code, item_name=label, disabled=0, is_sales_item=1,
               is_stock_item=stock, stock_uom=unit)
        db.add("Item Price", f"Price {code}", item_code=code, uom=unit, price_list="Retail",
               selling=1, currency="THB", price_list_rate=rate, packing_unit=0,
               batch_no=None, supplier=None, customer=None, valid_from=None, valid_upto=None)


def pricing_frappe(db, monkeypatch):
    def get_doc(doctype, name):
        assert doctype == "Customer"
        return NS(**db.get_value(doctype, name, ["name"], as_dict=True, cache=False))

    def has_permission(doctype, *, doc=None, ptype, **_):
        if doctype == "Sales Invoice":
            return ptype in ("read", "create", "write", "submit")
        assert doctype == "Customer"
        return doc.name == "CUST-A" and ptype == "read"

    def select_list(details, _party, _party_type, given, **_):
        details["selling_price_list"] = given

    monkeypatch.setitem(modules, "erpnext.accounts.party", NS(set_price_list=select_list))
    return NS(db=db, _dict=dict, utils=NS(nowdate=lambda: "2026-12-22"),
              get_doc=get_doc, has_permission=has_permission,
              only_has_select_perm=lambda _doctype: False)


def test_published_nonbillable_medication_stays_visible_without_price_or_issue(
    publication, visit, monkeypatch,
):
    doctor, cashier, store = publication
    visit.evidence_overrides["MR-A"] = {
        "request": "MR-A", "medication": "MED-A", "item_code": "ITEM-A",
        "billable": False, "stock_uom": "Nos", "medication_version": "2026-12-21 09:00:00",
    }
    body = {"appointment_number": "APT-A"}
    assert api.publish(doctor, body, "csrf")["outcome"] == "created"
    connection = sqlite3.connect(":memory:")
    try:
        db = EstimateDB(connection, 0)
        seed_visit(db, doctor, visit)
        db._conn = store
        db.update(("Medication Linked Item", "LINK-A"), "is_billable", 0)
        db.delete("Item Price", "Price ITEM-A")
        cashier.frappe = pricing_frappe(db, monkeypatch)
        cashier.cashier_default_selling_price_list = lambda: "Retail"
        cashier.new_cashier_estimate = Mock(side_effect=lambda **kw: NS(
            name=None, is_new=lambda: True, taxes=[], items=[NS(**row) for row in kw["lines"]],
        ))
        monkeypatch.setattr(cashier_estimate, "_native_rate", lambda ctx, item: {"CONSULT": 500}[item])

        def calculate(doc):
            consult, free = doc.items
            assert (free.reference_dn, free.qty, free.is_free_item, free.rate) == ("MR-A", 2, 1, 0)
            consult.amount, free.amount = 500, 0
            doc.total = doc.net_total = doc.grand_total = doc.base_grand_total = 500

        monkeypatch.setattr(cashier_estimate, "_calculate", calculate)
        result = api.estimate(cashier, body, "csrf")
        assert result["grand_total"] == "500.00"
        assert result["rows"][1] == {
            "kind": "medication", "service_display": "Tablet A", "quantity": 2, "stock_uom": "Nos",
            "billing_status_at_snapshot": "Pending", "state": "no_charge", "rate": "0.00", "amount": "0.00",
        }
        handoff = api._authorized_shared_handoff(cashier, body, "csrf")
        scope = guard.review_scope(gateway=cashier, actor="cashier@example.test", site=cashier.site,
                                   company="A", request=NS(), transaction=object())
        assert cashier_estimate._mapped_issue_pair(cashier, handoff, scope=scope) is None
        db.update(("Medication Linked Item", "LINK-A"), "is_billable", 1)
        assert api.estimate(cashier, body, "csrf") == {"state": "unavailable"}
        assert db.transaction_writes == 0
    finally:
        connection.close()


def test_published_visit_supports_private_mapping_and_complete_public_preview(
    publication, visit, monkeypatch,
):
    doctor, cashier, store_connection = publication
    body = {"appointment_number": "APT-A"}
    assert api.publish(doctor, body, "csrf")["outcome"] == "created"
    connection = sqlite3.connect(":memory:")
    try:
        db = EstimateDB(connection, 0)
        seed_visit(db, doctor, visit)
        for key, boundary in (("valid_from", "2026-12-23"), ("valid_upto", "2026-12-21"),
                              ("customer", "OTHER"), ("batch_no", "LOT"), ("supplier", "SUPPLIER")):
            db.add("Item Price", key, item_code="ITEM-A", price_list="Retail", selling=1, currency="THB",
                   uom="Nos", price_list_rate=99, packing_unit=1, **{key: boundary})
        db._conn = store_connection
        cashier.frappe = pricing_frappe(db, monkeypatch)
        cashier.cashier_default_selling_price_list = lambda: "Retail"
        cashier.new_cashier_estimate = Mock(side_effect=lambda **kw: NS(
            name=None, is_new=lambda: True, taxes=[], items=[NS(**row) for row in kw["lines"]],
        ))
        cashier.map_cashier_invoice = Mock(side_effect=AssertionError("must not map"))
        monkeypatch.setattr(cashier_estimate, "_native_rate", lambda ctx, item: {"CONSULT": 500, "ITEM-A": 10}[item])

        def calculate(doc):
            consultation, medication = doc.items
            assert (medication.reference_dt, medication.reference_dn) == ("Medication Request", "MR-A")
            consultation.amount, medication.amount = 500, 20
            doc.total = doc.net_total = doc.grand_total = doc.base_grand_total = 520

        monkeypatch.setattr(cashier_estimate, "_calculate", calculate)
        assert api.estimate(cashier, body, "csrf") == {
            "state": "ready", **body, "currency": "THB", "grand_total": "520.00",
            "rows": [
                {"kind": "consultation", "service_display": "Consultation", "quantity": 1,
                 "state": "unknown", "billing_status_at_snapshot": None,
                 "rate": "500.00", "amount": "500.00"},
                {"kind": "medication", "service_display": "Tablet A", "quantity": 2,
                 "state": "snapshot", "billing_status_at_snapshot": "Pending", "stock_uom": "Nos",
                 "rate": "10.00", "amount": "20.00"},
            ],
        }
        cashier.map_cashier_invoice.assert_not_called()
        db.add("Item Price", "Today", item_code="ITEM-A", price_list="Retail", selling=1, currency="THB",
               uom="Nos", price_list_rate=10, packing_unit=1, customer="CUST-A",
               valid_from="2026-12-22", valid_upto="2026-12-22")
        assert api.estimate(cashier, body, "csrf")["state"] == "unavailable"
        db.delete("Item Price", "Today")

        def prepared_draft(**visit_fields):
            # Model the required post-preparation fields, not Marley's initial defaults.
            items = [NS(**row) for row in visit_fields["lines"]]
            for item, amount in zip(items, (500, 20)):
                item.amount = item.net_amount = item.base_amount = item.base_net_amount = amount
                item.net_rate = item.base_rate = item.base_net_rate = item.rate
                item.stock_qty = item.qty
                item.income_account = "Income - A"
                item.cost_center = "Clinic - A"
            return NS(
                doctype="Sales Invoice", docstatus=0, name=None, is_new=lambda: True, update_stock=0,
                company="A", patient="PAT-A", customer="CUST-A", posting_date="2026-12-22",
                debit_to="Debtors - A", cost_center=None,
                is_return=0, return_against=None, is_pos=0, apply_discount_on="Grand Total",
                discount_amount=0, additional_discount_percentage=0, taxes=[], advances=[], payments=[],
                selling_price_list="Retail", currency="THB", price_list_currency="THB",
                conversion_rate=1, plc_conversion_rate=1, items=items,
                total=520, net_total=520, grand_total=520, base_grand_total=520,
                base_total=520, base_net_total=520,
            )

        cashier.map_cashier_invoice.side_effect = prepared_draft
        cashier.frappe.session = NS(user="cashier@example.test")
        cashier.frappe.local = NS(request=NS())
        preview = api.preview(cashier, body, "csrf")
        review = preview.pop("issue_review")
        assert len(review) == 64 and bytes.fromhex(review)
        assert api.preview(cashier, body, "csrf")["issue_review"] == review
        assert preview == {
            "state": "ready", "basis": "native_mapping", **body,
            "currency": "THB", "grand_total": "520.00",
            "rows": [
                {"kind": "consultation", "service_display": "Consultation", "quantity": 1,
                 "state": "unknown", "billing_status_at_snapshot": None,
                 "rate": "500.00", "amount": "500.00"},
                {"kind": "medication", "service_display": "Tablet A", "quantity": 2,
                 "state": "snapshot", "billing_status_at_snapshot": "Pending", "stock_uom": "Nos",
                 "rate": "10.00", "amount": "20.00"},
            ],
        }
        assert db.transaction_writes == 0
        handoff = api._authorized_shared_handoff(cashier, body, "csrf")
        assert cashier_estimate.review_invoice_rows(cashier, handoff) == (
            (("500.00", "500.00"), ("10.00", "20.00")), "520.00", "Retail",
        )
        scope = guard.review_scope(
            gateway=cashier, actor="cashier@example.test", site=cashier.site,
            company="A", request=NS(), transaction=object(),
        )
        pair = cashier_estimate._mapped_issue_pair(cashier, handoff, scope=scope)
        assert pair is not None
        evidence, draft = pair
        assert evidence.scope is scope and evidence.grand_total == 520
        assert evidence.debit_to == "Debtors - A" and evidence.cost_center is None
        assert draft.is_new() and not draft.name and draft.update_stock == 0
        assert [(line.reference_type, line.reference, line.qty, line.amount, line.stock_uom)
                for line in evidence.invoice_lines] == [
            ("Patient Appointment", "APT-A", 1, 500, "Unit"),
            ("Medication Request", "MR-A", 2, 20, "Nos"),
        ]
        with guard.posting_context(operation="issue", evidence=evidence, **vars(scope)) as context:
            context.allow_invoice(draft, **vars(scope))
            assert draft.is_new() and draft.docstatus == 0 and db.transaction_writes == 0
        # Each preview maps prices and independently prepares a draft for issue.
        assert cashier.map_cashier_invoice.call_count == 6
        cashier.map_cashier_invoice.reset_mock()
        db.update(("Medication Request", "MR-A"), "modified", "2026-12-22 09:00:00")
        assert cashier_estimate.mapped_evidence(cashier, handoff, scope=scope) is None
        assert api.estimate(cashier, body, "csrf") == {"state": "unavailable"}
        assert api.preview(cashier, body, "csrf") == {"state": "unavailable"}
        assert cashier_estimate.review_invoice_rows(cashier, handoff) is None
        cashier.new_cashier_estimate.assert_called_once()
        cashier.map_cashier_invoice.assert_not_called()
    finally:
        connection.close()
