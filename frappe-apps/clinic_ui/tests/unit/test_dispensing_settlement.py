import unittest
from types import SimpleNamespace

from clinic_ui.runtime.dispensing_settlement import paid_visit


class PaidVisitTests(unittest.TestCase):
    def setUp(self):
        self.invoice = SimpleNamespace(
            doctype="Sales Invoice", name="SINV-1", docstatus=1, status="Paid",
            company="Clinic", customer="Cust-1", patient="Patient-1", debit_to="Debtors THB",
            currency="THB", party_account_currency="THB", conversion_rate=1,
            update_stock=0, is_return=0, return_against=None, is_pos=0, amended_from=None,
            is_opening="No", is_internal_customer=0, inter_company_invoice_reference=None,
            write_off_amount=0, base_write_off_amount=0, total_advance=0,
            grand_total=20.40, rounded_total=20, base_grand_total=20.40, base_rounded_total=20,
            outstanding_amount=0, advances=[], payments=[],
            items=[SimpleNamespace(
                doctype="Sales Invoice Item", name="ROW-1", docstatus=1,
                parent="SINV-1", parenttype="Sales Invoice", parentfield="items",
                reference_dt="Patient Appointment", reference_dn="Visit-1",
            )],
        )
        self.payment = SimpleNamespace(
            doctype="Payment Entry", name="PAY-1", docstatus=1, status="Submitted",
            company="Clinic", party_type="Customer", party="Cust-1", payment_type="Receive",
            paid_from="Debtors THB", paid_to="Till THB",
            paid_from_account_currency="THB", paid_to_account_currency="THB",
            source_exchange_rate=1, target_exchange_rate=1, paid_amount=20, received_amount=20,
            base_paid_amount=20, base_received_amount=20, total_allocated_amount=20,
            base_total_allocated_amount=20, difference_amount=0, unallocated_amount=0,
            amended_from=None, is_opening="No", deductions=[], taxes=[], tax_withholding_entries=[],
            book_advance_payments_in_separate_party_account=0,
            references=[SimpleNamespace(
                doctype="Payment Entry Reference", name="REF-1", docstatus=1,
                parent="PAY-1", parenttype="Payment Entry", parentfield="references",
                reference_doctype="Sales Invoice", reference_name="SINV-1",
                allocated_amount=20, total_amount=20, outstanding_amount=0,
                exchange_rate=1, exchange_gain_loss=0, advance_voucher_type=None, advance_voucher_no=None,
            )],
        )
        self.company = SimpleNamespace(doctype="Company", name="Clinic", default_currency="THB")
        customer = SimpleNamespace(doctype="Customer", name="Cust-1")
        self.native_docs = {
            (doc.doctype, doc.name): doc for doc in (self.invoice, self.payment, self.company, customer)
        }
        self.internal_docs = {
            ("Patient Appointment", "Visit-1"): dict(
                name="Visit-1", patient="Patient-1", company="Clinic",
                ref_sales_invoice="SINV-1", docstatus=0, invoiced=1, paid_amount=0,
            ),
            ("Patient", "Patient-1"): {"name": "Patient-1", "customer": "Cust-1"},
            ("Customer", "Cust-1"): {"name": "Cust-1", "disabled": 0, "customer_type": "Individual"},
        }
        self.internal_rows = {"Payment Entry Reference": [vars(self.payment.references[0]).copy()]}
        self.denied = set()
        self.unreadable = set()
        self.locks = []
        self.frappe = SimpleNamespace(
            session=SimpleNamespace(user="pharmacist"),
            db=SimpleNamespace(get_value=self.get_value, get_values=self.get_values),
            get_doc=self.get_doc, get_meta=self.get_meta, has_permission=self.permitted,
            permissions=SimpleNamespace(has_permission=self.permitted),
        )
        self.gateway = SimpleNamespace(
            frappe=self.frappe, _linked_fields=self.linked_fields, _fields_readable=self.fields_readable,
            suppress_traceback=lambda: None,
        )

    def get_doc(self, doctype, name, *, for_update=False):
        if for_update:
            self.locks.append((doctype, name))
        return self.native_docs[doctype, name]

    def get_meta(self, doctype):
        return SimpleNamespace(name=doctype, get_masked_fields=lambda *, parenttype: [])

    def permitted(self, doctype, *, ptype, doc, user, print_logs=True):
        self.assertEqual((user, doctype), ("pharmacist", doc.doctype))
        self.assertIn(ptype, ("read", "select") if doctype == "Customer" else ("read",))
        return doctype not in self.denied

    def linked_fields(self, doctype, fields):
        if any((doctype, field) in self.unreadable for field in fields):
            raise PermissionError("private")

    def fields_readable(self, meta, fields, *, parenttype):
        return all((meta.name, field) not in self.unreadable for field in fields)

    def get_value(self, doctype, name, fields, *, as_dict, cache):
        self.assertTrue(as_dict)
        self.assertFalse(cache)
        return {field: self.internal_docs[doctype, name][field] for field in fields}

    def get_values(self, doctype, filters, fields, *, as_dict, cache, order_by, limit):
        self.assertNotIn(doctype, ("GL Entry", "Payment Ledger Entry", "Advance Payment Ledger Entry"))
        self.assertTrue(as_dict)
        self.assertFalse(cache)
        self.assertIn(limit, (1, 2))
        return [
            {field: row[field] for field in fields}
            for row in self.internal_rows.get(doctype, ())
            if all(row.get(field) == value for field, value in filters.items())
        ][:limit]

    def paid_visit(self, name="SINV-1", *, for_update=False):
        return paid_visit(self.gateway, name, for_update=for_update)

    def test_exact_native_documents_and_lock_scope(self):
        self.assertEqual(self.paid_visit(), (self.invoice, self.payment))
        self.assertEqual(self.locks, [])
        self.assertEqual(self.paid_visit(for_update=True), (self.invoice, self.payment))
        self.assertEqual(self.locks, [("Sales Invoice", "SINV-1"), ("Payment Entry", "PAY-1")])

    def test_rejects_corporate_customer_despite_full_payment(self):
        self.assertEqual(self.paid_visit(), (self.invoice, self.payment))
        self.internal_docs["Customer", "Cust-1"]["customer_type"] = "Company"
        with self.assertRaises(ValueError):
            self.paid_visit()

    def test_requires_native_read_on_company_invoice_payment_and_children(self):
        for doctype in ("Company", "Sales Invoice", "Payment Entry", "Sales Invoice Item", "Payment Entry Reference"):
            with self.subTest(doctype=doctype):
                self.denied = {doctype}
                with self.assertRaises(ValueError):
                    self.paid_visit()

    def test_requires_readable_evidence_fields(self):
        for field in (
            ("Company", "default_currency"), ("Sales Invoice", "company"), ("Sales Invoice", "total_advance"),
            ("Sales Invoice Item", "reference_dt"), ("Payment Entry", "difference_amount"),
            ("Payment Entry Reference", "allocated_amount"),
        ):
            with self.subTest(field=field):
                self.unreadable = {field}
                with self.assertRaises(ValueError):
                    self.paid_visit()

    def test_rejects_nonstandard_or_inexact_invoice_and_company(self):
        for doc, field, value in (
            (self.invoice, "name", "sinv-1"), (self.invoice, "company", "clinic"),
            (self.company, "name", "clinic"), (self.company, "default_currency", "USD"),
            (self.invoice, "docstatus", 2), (self.invoice, "status", "Unpaid"),
            (self.invoice, "outstanding_amount", 0.01), (self.invoice, "grand_total", 0),
            (self.invoice, "rounded_total", float("nan")), (self.invoice, "update_stock", 1),
            (self.invoice, "currency", "USD"), (self.invoice, "conversion_rate", 1.1),
            (self.invoice, "is_pos", 1), (self.invoice, "is_return", 1),
            (self.invoice, "return_against", "Return"), (self.invoice, "amended_from", "Old"),
            (self.invoice, "write_off_amount", 1), (self.invoice, "base_write_off_amount", 1),
            (self.invoice, "total_advance", 1), (self.invoice, "advances", [object()]),
            (self.invoice, "payments", [object()]), (self.invoice, "is_opening", "Yes"),
            (self.invoice, "patient", "Another"),
        ):
            with self.subTest(field=field):
                previous = getattr(doc, field)
                setattr(doc, field, value)
                try:
                    with self.assertRaises(ValueError):
                        self.paid_visit()
                finally:
                    setattr(doc, field, previous)

    def test_requires_full_native_payment_and_one_exact_reference(self):
        ref = self.payment.references[0]
        for doc, field, value in (
            (self.payment, "name", "pay-1"), (self.payment, "docstatus", 2),
            (self.payment, "status", "Cancelled"), (self.payment, "amended_from", "Old"),
            (self.payment, "company", "Another"), (self.payment, "party", "Another"),
            (self.payment, "party_type", "Supplier"), (self.payment, "payment_type", "Pay"),
            (self.payment, "paid_from", "Another"), (self.payment, "paid_to", "Debtors THB"),
            (self.payment, "paid_from_account_currency", "USD"), (self.payment, "paid_to_account_currency", "USD"),
            (self.payment, "source_exchange_rate", 2), (self.payment, "received_amount", 21),
            (self.payment, "paid_amount", 19), (self.payment, "difference_amount", 1),
            (self.payment, "unallocated_amount", 1), (self.payment, "total_allocated_amount", 19),
            (self.payment, "deductions", [object()]), (self.payment, "taxes", [object()]),
            (self.payment, "book_advance_payments_in_separate_party_account", 1),
            (self.payment, "references", [ref, object()]), (self.payment, "references", []),
            (ref, "name", "REF-2"), (ref, "parent", "PAY-2"), (ref, "parentfield", "other"),
            (ref, "reference_doctype", "Sales Order"), (ref, "reference_name", "sinv-1"),
            (ref, "allocated_amount", 19), (ref, "total_amount", 19), (ref, "outstanding_amount", 1),
            (ref, "exchange_gain_loss", 1), (ref, "advance_voucher_no", "Another"),
        ):
            with self.subTest(field=field):
                previous = getattr(doc, field)
                setattr(doc, field, value)
                try:
                    with self.assertRaises(ValueError):
                        self.paid_visit()
                finally:
                    setattr(doc, field, previous)

    def test_rejects_hidden_history_without_opening_conflicting_documents(self):
        for doctype, fields in (
            ("Sales Invoice", {"return_against": "SINV-1"}),
            ("Sales Invoice", {"amended_from": "SINV-1"}),
            ("Payment Entry Reference", {
                "parent": "HIDDEN-PE", "reference_doctype": "Sales Invoice", "reference_name": "SINV-1",
            }),
            ("Payment Entry Reference", {
                "parent": "HIDDEN-PE", "reference_doctype": "Payment Entry", "reference_name": "PAY-1",
            }),
            ("Payment Entry", {"amended_from": "PAY-1"}),
            ("Journal Entry Account", {
                "parenttype": "Journal Entry", "parentfield": "accounts",
                "reference_type": "Sales Invoice", "reference_name": "SINV-1",
            }),
            ("Journal Entry Account", {
                "parenttype": "Journal Entry", "parentfield": "accounts",
                "reference_type": "Payment Entry", "reference_name": "PAY-1",
            }),
            ("Sales Invoice Advance", {
                "parenttype": "Sales Invoice", "parentfield": "advances",
                "reference_type": "Payment Entry", "reference_name": "PAY-1",
            }),
            ("Unreconcile Payment", {"voucher_type": "Payment Entry", "voucher_no": "PAY-1"}),
            ("Unreconcile Payment Entries", {
                "parenttype": "Unreconcile Payment", "parentfield": "allocations",
                "reference_doctype": "Sales Invoice", "reference_name": "SINV-1",
            }),
        ):
            with self.subTest(doctype=doctype, fields=fields):
                rows = self.internal_rows.setdefault(doctype, [])
                rows.append({"name": "hidden", "docstatus": 0, **fields})
                try:
                    with self.assertRaises(ValueError) as error:
                        self.paid_visit(for_update=True)
                    self.assertNotIn("hidden", str(error.exception))
                    self.assertTrue(set(self.locks) <= {("Sales Invoice", "SINV-1"), ("Payment Entry", "PAY-1")})
                finally:
                    rows.pop()

    def test_missing_payment_is_not_proven_by_zero_balance(self):
        self.internal_rows.clear()
        with self.assertRaises(ValueError):
            self.paid_visit()

    def test_orphan_reference_does_not_prove_payment(self):
        self.native_docs.pop(("Payment Entry", "PAY-1"))
        with self.assertRaises(ValueError):
            self.paid_visit()

    def test_rejects_hidden_allocation_of_payment_as_advance(self):
        for doctype, fields in (
            ("Payment Entry Reference", {}),
            ("Journal Entry Account", {"parenttype": "Journal Entry", "parentfield": "accounts"}),
        ):
            with self.subTest(doctype=doctype):
                rows = self.internal_rows.setdefault(doctype, [])
                rows.append({
                    "name": "hidden", "advance_voucher_type": "Payment Entry", "advance_voucher_no": "PAY-1", **fields,
                })
                try:
                    with self.assertRaises(ValueError):
                        self.paid_visit()
                finally:
                    rows.pop()
