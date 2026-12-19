import unittest
from contextvars import copy_context
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from clinic_ui.runtime import cashier_posting_guard as guard


class StringSubclass(str):
    pass


def row(**values):
    return SimpleNamespace(**values)


def issue_evidence(scope, **changes):
    values = dict(
        appointment="A-1", customer="C-1", patient="P-1", company="Co-1",
        currency="USD", grand_total=20, debit_to="Debtors - Co",
        cost_center="Clinic - Co", posting_date="2026-12-12",
        invoice_lines=(
            guard.ReviewedLine("CONSULT", "Patient Appointment", "A-1", 1, 10, 10, "Income - Co", "Clinic - Co"),
            guard.ReviewedLine("LAB", "Service Request", "SR-1", 2, 5, 10, "Income - Co", "Clinic - Co"),
        ), scope=guard.review_scope(**scope),
    )
    values.update(changes)
    return guard.ReviewedPosting(**values)


def invoice(*, posted=False):
    return row(
        doctype="Sales Invoice", name="SI-1", customer="C-1", company="Co-1",
        currency="USD", patient="P-1", is_return=0,
        return_against=None, discount_amount=0, apply_discount_on="Grand Total",
        additional_discount_percentage=0, update_stock=0, is_pos=0,
        posting_date="2026-12-12", cost_center="Clinic - Co",
        write_off_amount=0, advances=[], payments=[], docstatus=1 if posted else 0,
        grand_total=20, base_grand_total=20, debit_to="Debtors - Co",
        conversion_rate=1,
        flags=row(in_insert=True),
        outstanding_amount=20, taxes=[],
        items=[
            row(item_code="CONSULT", qty=1, rate=10, amount=10,
                reference_dt="Patient Appointment", reference_dn="A-1",
                income_account="Income - Co", cost_center="Clinic - Co",
                conversion_factor=1, base_rate=10, base_amount=10),
            row(item_code="LAB", qty=2, rate=5, amount=10,
                reference_dt="Service Request", reference_dn="SR-1",
                income_account="Income - Co", cost_center="Clinic - Co",
                conversion_factor=1, base_rate=5, base_amount=10),
        ],
    )


def posted_evidence(scope, **changes):
    values = dict(
        invoice_id="SI-1", customer="C-1", currency="USD", outstanding=20,
        company="Co-1", appointment="A-1", paid_from="Debtors - Co",
        paid_to="Cash - Co", mode_of_payment="Cash",
        base_paid_amount=20, base_received_amount=20,
        grand_total=20, base_grand_total=20, debit_to="Debtors - Co",
        cost_center="Clinic - Co", posting_date="2026-12-12",
        receipt_posting_date="2026-12-14",
        invoice_lines=(
            guard.ReviewedLine("CONSULT", "Patient Appointment", "A-1", 1, 10, 10, "Income - Co", "Clinic - Co"),
            guard.ReviewedLine("LAB", "Service Request", "SR-1", 2, 5, 10, "Income - Co", "Clinic - Co"),
        ),
        scope=guard.review_scope(**scope),
    )
    values.update(changes)
    return guard.PostedInvoice(**values)


def payment():
    return row(
        doctype="Payment Entry", name="PE-1", payment_type="Receive",
        party_type="Customer", party="C-1", company="Co-1",
        paid_from="Debtors - Co", paid_to="Cash - Co", mode_of_payment="Cash",
        paid_amount=20, received_amount=20, paid_from_account_currency="USD",
        paid_to_account_currency="USD", docstatus=0,
        posting_date="2026-12-14",
        source_exchange_rate=1, target_exchange_rate=1,
        base_paid_amount=20, base_received_amount=20,
        write_off_amount=0, difference_amount=0, unallocated_amount=0,
        flags=row(in_insert=True),
        references=[row(reference_doctype="Sales Invoice", reference_name="SI-1",
                        allocated_amount=20)], deductions=[], taxes=[],
    )


class CashierPostingGuardTests(unittest.TestCase):
    def setUp(self):
        self.scope = dict(
            gateway=object(), actor="cashier@example.test", site="clinic.test",
            company="Co-1", request=row(), transaction=object(),
        )

    def context(self, operation, evidence):
        return guard.posting_context(operation=operation, evidence=evidence, **self.scope)

    def live_check(self, context):
        return dict(self.scope)

    def test_issue_is_one_operation_and_allows_native_insert_flags_lifecycle(self):
        doc = invoice()
        with self.context("issue", issue_evidence(self.scope)) as auth:
            auth.allow_invoice(doc, **self.live_check(auth))
            doc.name = "SI-1"
            auth.record_invoice(doc, "SI-1", **self.live_check(auth))
            doc.docstatus = 1
            auth.allow_invoice(doc, **self.live_check(auth))
            doc.name = "SI-OTHER"
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(doc, **self.live_check(auth))
            with self.assertRaises(guard.PostingDenied):
                auth.allow_payment(payment(), invoice(posted=True), **self.live_check(auth))

    def test_first_submitted_invoice_is_denied_and_does_not_bind_identity(self):
        with self.context("issue", issue_evidence(self.scope)) as auth:
            submitted = invoice(posted=True)
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(submitted, **self.live_check(auth))
            draft = invoice()
            auth.allow_invoice(draft, **self.live_check(auth))
            draft.docstatus = 1
            auth.allow_invoice(draft, **self.live_check(auth))

    def test_issue_keeps_same_day_through_named_draft_and_submit(self):
        for initial, reloaded in (
            ("2026-12-12", date(2026, 12, 12)),
            (date(2026, 12, 12), "2026-12-12"),
        ):
            with self.subTest(initial=initial):
                self.scope["request"] = row()
                doc = invoice()
                doc.name = None
                doc.posting_date = initial
                with self.context("issue", issue_evidence(self.scope)) as auth:
                    auth.allow_invoice(doc, **self.live_check(auth))
                    doc.name = "SI-GENERATED"
                    doc.posting_date = reloaded
                    auth.record_invoice(doc, doc.name, **self.live_check(auth))
                    doc.docstatus = 1
                    doc.posting_date = initial
                    auth.allow_invoice(doc, **self.live_check(auth))

    def test_issue_rejects_invalid_or_changed_posting_date_at_submit(self):
        with self.context("issue", issue_evidence(self.scope)) as auth:
            doc = invoice()
            auth.allow_invoice(doc, **self.live_check(auth))
            auth.record_invoice(doc, doc.name, **self.live_check(auth))
            doc.docstatus = 1
            for value in (date(2026, 12, 13), StringSubclass("2026-12-12"),
                          datetime(2026, 12, 12), "20261212", None):
                with self.subTest(value=value), self.assertRaises(guard.PostingDenied):
                    doc.posting_date = value
                    auth.allow_invoice(doc, **self.live_check(auth))
            del doc.posting_date
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(doc, **self.live_check(auth))

    def test_issue_requires_canonical_iso_evidence_date(self):
        for value in (date(2026, 12, 12), StringSubclass("2026-12-12"), "20261212"):
            with self.subTest(value=value), self.assertRaises(guard.PostingDenied):
                self.context("issue", issue_evidence(self.scope, posting_date=value))

    def test_issue_keeps_nullable_header_discounts_through_named_draft_and_submit(self):
        zero = (0.0, Decimal("0.00"))
        null = (None, None)
        for initial, reloaded in ((null, zero), (zero, null)):
            with self.subTest(initial=initial):
                self.scope["request"] = row()
                doc = invoice()
                doc.name = None
                doc.discount_amount, doc.additional_discount_percentage = initial
                with self.context("issue", issue_evidence(self.scope)) as auth:
                    auth.allow_invoice(doc, **self.live_check(auth))
                    self.assertIs(doc.discount_amount, initial[0])
                    self.assertIs(doc.additional_discount_percentage, initial[1])
                    doc.name = "SI-GENERATED"
                    doc.discount_amount, doc.additional_discount_percentage = reloaded
                    auth.record_invoice(doc, doc.name, **self.live_check(auth))
                    self.assertIs(doc.discount_amount, reloaded[0])
                    self.assertIs(doc.additional_discount_percentage, reloaded[1])
                    doc.docstatus = 1
                    doc.discount_amount, doc.additional_discount_percentage = initial
                    auth.allow_invoice(doc, **self.live_check(auth))
                    self.assertIs(doc.discount_amount, initial[0])
                    self.assertIs(doc.additional_discount_percentage, initial[1])

    def test_issue_rejects_invalid_header_discounts_at_draft_and_submit(self):
        with self.context("issue", issue_evidence(self.scope)) as auth:
            doc = invoice()
            for docstatus in (0, 1):
                doc.docstatus = docstatus
                for field in ("discount_amount", "additional_discount_percentage"):
                    for value in (False, True, "", "0", "invalid", Decimal("NaN"),
                                  Decimal("1E-400"), Decimal("-1E-400")):
                        with self.subTest(docstatus=docstatus, field=field, value=value):
                            setattr(doc, field, value)
                            with self.assertRaises(guard.PostingDenied):
                                auth.allow_invoice(doc, **self.live_check(auth))
                    with self.subTest(docstatus=docstatus, field=field, missing=True):
                        delattr(doc, field)
                        with self.assertRaises(guard.PostingDenied):
                            auth.allow_invoice(doc, **self.live_check(auth))
                    setattr(doc, field, 0)
                auth.allow_invoice(doc, **self.live_check(auth))

    def test_issue_still_rejects_null_line_discount(self):
        with self.context("issue", issue_evidence(self.scope)) as auth:
            doc = invoice()
            doc.items[0].discount_amount = None
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(doc, **self.live_check(auth))

    def test_failed_invoice_draft_does_not_advance_lifecycle(self):
        with self.context("issue", issue_evidence(self.scope)) as auth:
            failed = invoice()
            failed.currency = "EUR"
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(failed, **self.live_check(auth))
            failed.currency = "USD"
            failed.docstatus = 1
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(failed, **self.live_check(auth))
            fresh_draft = invoice()
            auth.allow_invoice(fresh_draft, **self.live_check(auth))

    def test_invoice_without_record_callback_binds_name_only_on_submitted_check(self):
        doc = invoice()
        doc.name = None
        with self.context("issue", issue_evidence(self.scope)) as auth:
            auth.allow_invoice(doc, **self.live_check(auth))
            doc.docstatus = 1
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(doc, **self.live_check(auth))
            doc.name = "SI-GENERATED"
            auth.allow_invoice(doc, **self.live_check(auth))
            doc.name = "SI-CHANGED"
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(doc, **self.live_check(auth))

    def test_first_submitted_payment_is_denied_and_does_not_bind_identity(self):
        with self.context("receive", posted_evidence(self.scope)) as auth:
            submitted = payment()
            submitted.docstatus = 1
            with self.assertRaises(guard.PostingDenied):
                auth.allow_payment(submitted, invoice(posted=True), **self.live_check(auth))
            draft = payment()
            auth.allow_payment(draft, invoice(posted=True), **self.live_check(auth))
            draft.docstatus = 1
            auth.allow_payment(draft, invoice(posted=True), **self.live_check(auth))

    def test_receive_still_rejects_native_dates_against_iso_evidence(self):
        with self.context("receive", posted_evidence(self.scope)) as auth:
            posted = invoice(posted=True)
            posted.posting_date = date(2026, 12, 12)
            with self.assertRaises(guard.PostingDenied):
                auth.allow_payment(payment(), posted, **self.live_check(auth))
            posted.posting_date = "2026-12-12"
            receipt = payment()
            receipt.posting_date = date(2026, 12, 14)
            with self.assertRaises(guard.PostingDenied):
                auth.allow_payment(receipt, posted, **self.live_check(auth))

    def test_receive_keeps_raw_header_discount_checks_and_signature(self):
        with self.context("receive", posted_evidence(self.scope)) as auth:
            posted = invoice(posted=True)
            receipt = payment()
            for field in ("discount_amount", "additional_discount_percentage"):
                setattr(posted, field, None)
                with self.assertRaises(guard.PostingDenied):
                    auth.allow_payment(receipt, posted, **self.live_check(auth))
                setattr(posted, field, 0)
            auth.allow_payment(receipt, posted, **self.live_check(auth))
            receipt.docstatus = 1
            for field in ("discount_amount", "additional_discount_percentage"):
                setattr(posted, field, "0")
                with self.assertRaisesRegex(guard.PostingDenied, "posted invoice changed"):
                    auth.allow_payment(receipt, posted, **self.live_check(auth))
                setattr(posted, field, 0)
            auth.allow_payment(receipt, posted, **self.live_check(auth))

    def test_receive_is_separate_and_uses_fresh_posted_invoice_evidence(self):
        self.scope["request"] = row()
        pay = payment()
        posted = invoice(posted=True)
        with self.context("receive", posted_evidence(self.scope)) as auth:
            auth.allow_payment(pay, posted, **self.live_check(auth))
            pay.docstatus = 1
            auth.allow_payment(pay, posted, **self.live_check(auth))

    def test_issue_and_receive_cannot_share_one_request(self):
        doc = invoice()
        with self.context("issue", issue_evidence(self.scope)) as auth:
            auth.allow_invoice(doc, **self.live_check(auth))
            auth.record_invoice(doc, "SI-1", **self.live_check(auth))
        with self.assertRaises(guard.PostingDenied):
            with self.context("receive", posted_evidence(self.scope)):
                pass

    def test_context_entry_reserves_both_operation_orders(self):
        for first, second in (("issue", "receive"), ("receive", "issue")):
            self.scope["request"] = row()
            first_evidence = issue_evidence(self.scope) if first == "issue" else posted_evidence(self.scope)
            second_evidence = issue_evidence(self.scope) if second == "issue" else posted_evidence(self.scope)
            prepared = self.context(first, first_evidence)
            later = self.context(second, second_evidence)
            with prepared:
                pass
            with self.assertRaises(guard.PostingDenied):
                with later:
                    pass

    def test_context_entry_reservation_is_spent_on_exception_and_same_operation_replay(self):
        request = row()
        self.scope["request"] = request
        first = self.context("issue", issue_evidence(self.scope))
        replay = self.context("issue", issue_evidence(self.scope))
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with first:
                raise RuntimeError("abort")
        with self.assertRaises(guard.PostingDenied):
            with replay:
                pass

    def test_issue_allows_exact_absent_header_cost_center(self):
        for absent in (None, ""):
            doc = invoice()
            doc.cost_center = absent
            self.scope["request"] = row()
            with self.subTest(cost_center=absent):
                with self.context("issue", issue_evidence(self.scope, cost_center=absent)) as auth:
                    auth.allow_invoice(doc, **self.live_check(auth))
                    doc.docstatus = 1
                    auth.allow_invoice(doc, **self.live_check(auth))

    def test_issue_rejects_mismatched_absent_header_cost_center(self):
        for reviewed, actual in (
            (None, ""), ("", None), (None, "Clinic - Co"), ("Clinic - Co", None),
            ("", "Clinic - Co"),
        ):
            doc = invoice()
            doc.cost_center = actual
            self.scope["request"] = row()
            with self.subTest(reviewed=reviewed, actual=actual):
                with self.context("issue", issue_evidence(self.scope, cost_center=reviewed)) as auth:
                    with self.assertRaises(guard.PostingDenied):
                        auth.allow_invoice(doc, **self.live_check(auth))

    def test_issue_denies_absent_header_cost_center_changed_at_persistence(self):
        doc = invoice()
        doc.cost_center = None
        with self.context("issue", issue_evidence(self.scope, cost_center=None)) as auth:
            auth.allow_invoice(doc, **self.live_check(auth))
            doc.cost_center = ""
            doc.docstatus = 1
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(doc, **self.live_check(auth))

    def test_issue_rejects_malformed_header_cost_center(self):
        for malformed in (0, False, " ", ["Clinic - Co"]):
            self.scope["request"] = row()
            with self.subTest(cost_center=malformed):
                with self.assertRaises(guard.PostingDenied):
                    self.context("issue", issue_evidence(self.scope, cost_center=malformed))

    def test_issue_requires_line_accounts_and_cost_centers(self):
        consult = guard.ReviewedLine(
            "CONSULT", "Patient Appointment", "A-1", 1, 10, 10, "Income - Co", "Clinic - Co",
        )
        lab = guard.ReviewedLine("LAB", "Service Request", "SR-1", 2, 5, 10, "Income - Co", "Clinic - Co")
        for field in ("income_account", "cost_center"):
            for absent in (None, ""):
                self.scope["request"] = row()
                with self.subTest(field=field, absent=absent), self.assertRaises(guard.PostingDenied):
                    self.context("issue", issue_evidence(
                        self.scope, invoice_lines=(consult, replace(lab, **{field: absent})),
                    ))

    def test_invoice_requires_exact_appointment_source_and_total(self):
        for mutate in (
            lambda doc: setattr(doc.items[0], "reference_dn", "A-OTHER"),
            lambda doc: setattr(doc, "grand_total", 19),
            lambda doc: setattr(doc, "currency", "EUR"),
            lambda doc: setattr(doc, "debit_to", "Other - Co"),
            lambda doc: setattr(doc, "cost_center", "Other Cost Center"),
            lambda doc: setattr(doc.items[1], "cost_center", "Other Cost Center"),
            lambda doc: setattr(doc, "base_grand_total", 19),
            lambda doc: setattr(doc, "conversion_rate", 1.2),
            lambda doc: setattr(doc, "posting_date", "2026-12-13"),
            lambda doc: setattr(doc.items[1], "income_account", "Other Income - Co"),
            lambda doc: setattr(doc.items[1], "amount", 11),
            lambda doc: setattr(doc.items[1], "reference_dn", None),
            lambda doc: doc.items.append(doc.items[0]),
            lambda doc: setattr(doc, "write_off_amount", 1),
            lambda doc: setattr(doc, "advances", [row(allocated_amount=1)]),
            lambda doc: setattr(doc, "payments", [row(amount=1)]),
        ):
            doc = invoice()
            mutate(doc)
            self.scope["request"] = row()
            with self.context("issue", issue_evidence(self.scope)) as auth:
                with self.assertRaises(guard.PostingDenied):
                    auth.allow_invoice(doc, **self.live_check(auth))

    def test_native_invoice_and_payment_names_are_bound_once_without_regression(self):
        doc = invoice()
        doc.name = None
        pay = payment()
        pay.name = None
        self.scope["request"] = row()
        with self.context("issue", issue_evidence(self.scope)) as auth:
            auth.allow_invoice(doc, **self.live_check(auth))
            doc.name = "SI-1"
            auth.record_invoice(doc, "SI-1", **self.live_check(auth))
            doc.docstatus = 1
            auth.allow_invoice(doc, **self.live_check(auth))
        self.scope["request"] = row()
        with self.context("receive", posted_evidence(self.scope)) as auth:
            auth.allow_payment(pay, invoice(posted=True), **self.live_check(auth))
            pay.name = "PE-1"
            pay.docstatus = 1
            auth.allow_payment(pay, invoice(posted=True), **self.live_check(auth))
            pay.name = "PE-OTHER"
            with self.assertRaises(guard.PostingDenied):
                auth.allow_payment(pay, invoice(posted=True), **self.live_check(auth))
            pay.name = "PE-1"
            pay.docstatus = 0
            with self.assertRaises(guard.PostingDenied):
                auth.allow_payment(pay, invoice(posted=True), **self.live_check(auth))

    def test_missing_or_cross_request_scope_is_denied(self):
        auth = self.context("issue", issue_evidence(self.scope))
        with auth:
            with self.assertRaises(TypeError):
                auth.allow_invoice(invoice())
            wrong = self.live_check(auth)
            wrong["actor"] = "another@example.test"
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(invoice(), **wrong)

    def test_evidence_cannot_be_reused_for_another_live_scope(self):
        evidence = issue_evidence(self.scope)
        for key, value in (
            ("gateway", object()), ("actor", "different@example.test"),
            ("site", "other.test"), ("company", "Other Co"),
            ("request", row()), ("transaction", object()),
        ):
            other = dict(self.scope)
            other[key] = value
            with self.subTest(scope=key), self.assertRaises(guard.PostingDenied):
                guard.posting_context(operation="issue", evidence=evidence, **other)

    def test_receive_rejects_wrong_invoice_scope_payment_type_and_writeoffs(self):
        changed_invoice = invoice(posted=True)
        changed_invoice.grand_total = 19
        wrong_cost_center = invoice(posted=True)
        wrong_cost_center.cost_center = "Wrong - Co"
        wrong_line_cost_center = invoice(posted=True)
        wrong_line_cost_center.items[0].cost_center = "Wrong - Co"
        wrong_amount = payment()
        wrong_amount.received_amount = 19
        wrong_fx = payment()
        wrong_fx.source_exchange_rate = 1.2
        wrong_base = payment()
        wrong_base.base_paid_amount = 19
        no_reference = payment()
        no_reference.references = []
        wrong_from = payment()
        wrong_from.paid_from = "Cash - Co"
        wrong_to = payment()
        wrong_to.paid_to = "Debtors - Co"
        wrong_date = payment()
        wrong_date.posting_date = "2026-12-15"
        variants = [
            (posted_evidence(self.scope, invoice_id="OTHER"), payment(), invoice(posted=True)),
            (posted_evidence(self.scope), row(**{**payment().__dict__, "payment_type": "Pay"}),
             invoice(posted=True)),
            (posted_evidence(self.scope), row(**{**payment().__dict__, "write_off_amount": 1}),
             invoice(posted=True)),
            (posted_evidence(self.scope), wrong_amount, invoice(posted=True)),
            (posted_evidence(self.scope), wrong_fx, invoice(posted=True)),
            (posted_evidence(self.scope), wrong_base, invoice(posted=True)),
            (posted_evidence(self.scope), no_reference, invoice(posted=True)),
            (posted_evidence(self.scope), wrong_from, invoice(posted=True)),
            (posted_evidence(self.scope), wrong_to, invoice(posted=True)),
            (posted_evidence(self.scope), wrong_date, invoice(posted=True)),
            (posted_evidence(self.scope), payment(), changed_invoice),
            (posted_evidence(self.scope), payment(), wrong_cost_center),
            (posted_evidence(self.scope), payment(), wrong_line_cost_center),
        ]
        for evidence, pay, posted in variants:
            self.scope["request"] = row()
            evidence = posted_evidence(self.scope, **{
                key: value for key, value in evidence.__dict__.items()
                if key not in {"scope"}
            })
            with self.subTest(evidence=evidence, pay=pay):
                with self.context("receive", evidence) as auth:
                    with self.assertRaises(guard.PostingDenied):
                        auth.allow_payment(pay, posted, **self.live_check(auth))

    def test_rejects_paid_from_shared_by_payment_and_evidence_but_not_invoice_debit_to(self):
        self.scope["request"] = row()
        evidence = posted_evidence(
            self.scope, paid_from="Holding - Co", paid_to="Cash - Co",
        )
        pay = payment()
        pay.paid_from = evidence.paid_from
        pay.paid_to = evidence.paid_to
        self.assertEqual(pay.paid_from, evidence.paid_from)
        self.assertNotEqual(evidence.paid_from, evidence.debit_to)
        self.assertNotEqual(evidence.paid_from, evidence.paid_to)
        with self.assertRaises(guard.PostingDenied):
            self.context("receive", evidence)

    def test_rejects_bypass_flags_but_not_native_in_insert(self):
        doc = invoice()
        doc.flags = row(ignore_permissions=True, in_insert=True)
        with self.context("issue", issue_evidence(self.scope)) as auth:
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(doc, **self.live_check(auth))
        doc = invoice()
        doc.flags = row(ignore_permissions=1, in_insert=True)
        self.scope["request"] = row()
        with self.context("issue", issue_evidence(self.scope)) as auth:
            with self.assertRaises(guard.PostingDenied):
                auth.allow_invoice(doc, **self.live_check(auth))

    def test_context_cleanup_revokes_copied_context_and_blocks_replay(self):
        context = self.context("issue", issue_evidence(self.scope))
        with context:
            copied = copy_context()
        with self.assertRaises(guard.PostingDenied):
            copied.run(guard.current_context)
        with self.assertRaises(guard.PostingDenied):
            context.__enter__()


if __name__ == "__main__":
    unittest.main()
