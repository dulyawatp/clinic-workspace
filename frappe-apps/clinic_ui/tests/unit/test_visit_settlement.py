import sys
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock

from clinic_ui.core import finance_contract
from clinic_ui.endpoints import finance_write, session
from clinic_ui.runtime import doctor_billing_handoff_source
from clinic_ui.runtime.frappe_gateway import Gateway

from .fake_gateway import Denied
from .test_endpoints_finance_write import CSRF, gateway, payment_body


class VisitSettlementTests(unittest.TestCase):
    def setUp(self):
        self.g = gateway(site="ordinary.example.test")
        self.g._settings["clinic_ui_production_read_enabled"] = True
        self.actor = self.g.current_session.user
        self.trace = []
        self.g.frappe = SimpleNamespace(
            local=SimpleNamespace(request=SimpleNamespace(
                headers={}, cookies={"sid": self.g.current_session.sid},
            )),
            session=SimpleNamespace(user=self.actor, sid=self.g.current_session.sid, data={}),
            permissions=SimpleNamespace(get_roles=lambda *_args, **_kwargs: ("Cashier",)),
            db=SimpleNamespace(get_value=self.get_value, get_values=self.get_values),
            get_doc=self.get_doc,
            has_permission=self.permitted,
            DoesNotExistError=KeyError,
            logger=mock.Mock(),
        )
        self.view = self.g.current_session
        self.auth = self.patch(finance_write.production_read, "authorize_if_selected",
                               return_value=(None, self.view, "CAS", ("Cashier",)))
        self.patch(doctor_billing_handoff_source, "authorize_shared_handoff_scope",
                   return_value={"company": "Clinic"})
        self.patch(finance_write, "invoice_review_transaction", side_effect=self.review_transaction)
        self.g._linked_fields = mock.Mock()
        self.g.frappe.get_meta = lambda dt: SimpleNamespace(
            get_masked_fields=lambda *, parenttype: [],
        )
        self.g._fields_readable = lambda meta, fields, *, parenttype: parenttype not in self.child_unreadable
        self.g._finance_mode_of_payment = mock.Mock(
            side_effect=lambda mode, company: {"exists": True, "accepted": True, "account": mode + " THB"},
        )
        self.g.reset_native_read_snapshot = lambda: self.trace.append("reset")
        self.g.commit = lambda: self.trace.append("commit")
        self.g.rollback = lambda: self.trace.append("rollback")
        self.g.site_today = lambda: "2026-12-22"
        self.g.native_doctype_can_read = lambda dt: dt not in ("GL Entry", "Payment Ledger Entry")
        self.g.create_native_payment_entry = self.post
        self.g.is_native_permission_denial = lambda exc: isinstance(exc, Denied)
        self.invoice = SimpleNamespace(
            doctype="Sales Invoice", name="SINV-1", docstatus=1, status="Unpaid",
            company="Clinic", customer="Cust-1", patient="Patient-1", debit_to="Debtors THB",
            currency="THB", party_account_currency="THB", conversion_rate=1,
            update_stock=0, is_return=0, return_against=None, is_pos=0, write_off_amount=0,
            amended_from=None,
            grand_total=20, rounded_total=20, outstanding_amount=20, advances=[], payments=[],
            items=[SimpleNamespace(
                doctype="Sales Invoice Item", name="ROW-1", docstatus=1,
                parent="SINV-1", parenttype="Sales Invoice", parentfield="items",
                reference_dt="Patient Appointment", reference_dn="Visit-1",
            )],
        )
        self.appointment = {
            "name": "Visit-1", "patient": "Patient-1", "company": "Clinic",
            "ref_sales_invoice": "SINV-1", "docstatus": 0, "invoiced": 1, "paid_amount": 0,
        }
        self.customer = {"name": "Cust-1", "disabled": 0, "customer_type": "Individual"}
        self.customer_after_payment = {}
        self.history = set()
        self.balance_after = 0
        self.allocation_after = 20
        self.reference_balance_after = 0
        self.doc_read_denied = set()
        self.child_unreadable = set()
        self.frozen_account = None
        self.in_review = False
        self.payment_after_post = {}

    @contextmanager
    def review_transaction(self, frappe):
        self.assertIs(frappe, self.g.frappe)
        self.assertIn(("invoice", True), self.trace)
        self.in_review = True
        try:
            yield
        finally:
            self.in_review = False

    def patch(self, owner, name, **kwargs):
        patcher = mock.patch.object(owner, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def get_doc(self, dt, name, *, for_update=False):
        if dt == "Sales Invoice":
            self.trace.append(("invoice", for_update))
            return self.invoice
        if dt == "Payment Entry" and name == "PAY-1":
            self.trace.append(("payment", for_update))
            return self.payment
        if dt == "Company":
            return SimpleNamespace(doctype=dt, name=name, default_currency="THB")
        if dt == "Customer":
            return SimpleNamespace(doctype=dt, name=name)
        raise AssertionError(dt)

    def permitted(self, dt, *, ptype, doc, user):
        self.assertEqual(user, self.actor)
        self.assertNotIn(dt, ("Patient", "Patient Appointment", "GL Entry", "Payment Ledger Entry"))
        return dt not in self.doc_read_denied

    def get_value(self, dt, name, fields, *, as_dict, cache):
        if dt == "Patient Appointment":
            return self.appointment
        if dt == "Patient":
            return {"name": "Patient-1", "customer": "Cust-1"}
        if dt == "Customer":
            return self.customer
        if dt == "Account":
            return {"name": name, "company": "Clinic", "account_currency": "THB", "is_group": 0,
                    "disabled": 0, "freeze_account": "Yes" if name == self.frozen_account else "No",
                    "account_type": {"Debtors THB": "Receivable",
                                                   "Cash THB": "Cash", "Credit Card THB": "Bank"}[name]}
        raise AssertionError(dt)

    def get_values(self, dt, filters, fields, **kwargs):
        self.assertNotIn(dt, ("GL Entry", "Payment Ledger Entry"))
        self.assertTrue(self.in_review)
        if dt == "Mode of Payment Account":
            return [{"default_account": filters["parent"] + " THB"}]
        if dt == "Sales Invoice":
            self.assertEqual(filters["return_against"], "SINV-1")
        if dt == "Payment Entry Reference":
            self.assertEqual(filters["reference_name"], "SINV-1")
            self.assertNotIn("docstatus", filters)
        return [{"name": "hidden"}] if dt in self.history else []

    def post(self, prepared):
        self.assertFalse(self.in_review)
        self.trace.append("post")
        self.assertEqual(prepared["party"], "Cust-1")
        self.assertEqual(prepared["company"], "Clinic")
        self.assertEqual(prepared["paid_from"], "Debtors THB")
        self.assertEqual(prepared["paid_amount"], 20)
        self.assertEqual(prepared["received_amount"], 20)
        self.assertEqual(prepared["references"], [{
            "reference_doctype": "Sales Invoice", "reference_name": "SINV-1",
            "allocated_amount": 20, "outstanding_amount": 20, "total_amount": 20,
        }])
        self.payment = SimpleNamespace(
            **{k: v for k, v in prepared.items() if k != "references"},
            doctype="Payment Entry", name="PAY-1", docstatus=1, owner=self.actor,
            paid_from_account_currency="THB", paid_to_account_currency="THB",
            unallocated_amount=0, difference_amount=0,
            references=[SimpleNamespace(
                doctype="Payment Entry Reference", name="REF-1", docstatus=1, parent="PAY-1",
                parenttype="Payment Entry", parentfield="references", reference_doctype="Sales Invoice",
                reference_name="SINV-1", allocated_amount=self.allocation_after,
                outstanding_amount=self.reference_balance_after, total_amount=20,
            )],
        )
        vars(self.payment).update(self.payment_after_post)
        self.invoice.outstanding_amount = self.balance_after
        self.invoice.status = "Paid"
        self.customer.update(self.customer_after_payment)
        self.prepared = prepared
        return "PAY-1"

    def receive(self, body=None):
        return finance_write.receive_payment(self.g, body or payment_body(), CSRF)

    def assert_failure_event(self, stage, category):
        logger = self.g.frappe.logger
        self.assertEqual(logger.mock_calls, [
            mock.call("clinic_ui_payment", with_more_info=False, allow_site=False),
            mock.call().error("stage=%s category=%s", stage, category),
        ])

    def assert_uncertain(self, body=None):
        self.assertEqual(self.receive(body), {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(self.g.write_responses, [(409, {"code": "WRITE_UNCERTAIN"})])

    def fail_at(self, stage, error):
        def fail(*_args):
            self.trace.append(stage)
            raise error

        return fail

    def use_native_payment_gateway(self, *, insert_error=None, submit_error=None):
        def get_doc(dt, *args, **kwargs):
            if not isinstance(dt, dict):
                return self.get_doc(dt, *args, **kwargs)
            return SimpleNamespace(
                name="PAY-1",
                insert=self.fail_at("insert", insert_error) if insert_error
                else lambda: self.trace.append("insert"),
                submit=self.fail_at("submit", submit_error) if submit_error
                else lambda: self.post({key: value for key, value in dt.items() if key != "doctype"}),
            )

        self.g.frappe.get_doc = get_doc
        self.g.create_native_payment_entry = Gateway(self.g.frappe).create_native_payment_entry

    def test_uncertain_review_logs_unknown_without_formatting_hostile_exception(self):
        format_error = mock.Mock(side_effect=AssertionError("exception formatted"))
        error_type = type("SyntheticPatientIdentifier", (TimeoutError,), {
            "__str__": format_error, "__repr__": format_error,
        })
        self.g.reset_native_read_snapshot = self.fail_at("reset", error_type("synthetic private data"))
        self.assert_uncertain()
        self.assertEqual(self.trace, ["reset", "rollback"])
        self.assert_failure_event("review", "unknown")
        format_error.assert_not_called()

    def test_uncertain_wire_destination_logs_destination(self):
        self.wire_resolver(ConnectionError("synthetic private reference"))
        self.assert_uncertain(self.wire_body())
        self.assertEqual(self.trace, ["reset", ("invoice", True), "resolve", "rollback"])
        self.assert_failure_event("destination", "connection")

    def test_failed_native_insert_logs_insert_and_never_submits(self):
        self.use_native_payment_gateway(insert_error=TimeoutError("synthetic private account"))
        self.assert_uncertain()
        self.assertEqual(self.trace, ["reset", ("invoice", True), "insert", "rollback"])
        self.assert_failure_event("insert", "timeout")

    def test_failed_native_submit_logs_submit_and_never_verifies(self):
        fake_timeout = type("TimeoutError", (Exception,), {})
        self.use_native_payment_gateway(submit_error=fake_timeout("synthetic private amount"))
        self.assert_uncertain()
        self.assertEqual(self.trace, ["reset", ("invoice", True), "insert", "submit", "rollback"])
        self.assert_failure_event("submit", "unknown")

    def test_failed_readback_logs_verification_and_never_commits(self):
        self.use_native_payment_gateway()
        self.allocation_after = 19
        self.assert_uncertain()
        self.assertEqual(self.trace, [
            "reset", ("invoice", True), "insert", "post", ("payment", True), "rollback",
        ])
        self.assert_failure_event("verification", "write_uncertain")

    def test_failed_commit_logs_commit_after_verification(self):
        self.use_native_payment_gateway()
        self.g.commit = self.fail_at("commit", TimeoutError("synthetic private payment"))
        self.assert_uncertain()
        self.assertEqual(self.trace, [
            "reset", ("invoice", True), "insert", "post", ("payment", True), ("invoice", True),
            "commit", "rollback",
        ])
        self.assert_failure_event("commit", "timeout")

    def test_failed_post_commit_response_logs_without_rollback(self):
        respond = self.g.respond_write

        def fail_success(status, payload):
            if status == 200:
                self.trace.append("respond")
                raise RuntimeError("synthetic private invoice")
            return respond(status, payload)

        self.g.respond_write = fail_success
        self.assert_uncertain()
        self.assertEqual(self.trace, [
            "reset", ("invoice", True), "post", ("payment", True), ("invoice", True), "commit", "respond",
        ])
        self.assert_failure_event("post_commit_response", "unknown")

    def test_broken_logger_does_not_replace_uncertain_response_or_retry(self):
        self.use_native_payment_gateway(insert_error=TimeoutError("synthetic private payment"))
        self.g.frappe.logger.side_effect = RuntimeError("logger unavailable")
        self.assert_uncertain()
        self.assertEqual(self.trace, ["reset", ("invoice", True), "insert", "rollback"])
        self.g.frappe.logger.assert_called_once_with(
            "clinic_ui_payment", with_more_info=False, allow_site=False,
        )

    def test_failed_rollback_escapes_even_when_logging_fails(self):
        self.use_native_payment_gateway(insert_error=TimeoutError("synthetic private payment"))
        rollback_error = ConnectionError("synthetic private rollback detail")
        self.g.rollback = self.fail_at("rollback", rollback_error)
        self.g.frappe.logger.return_value.error.side_effect = RuntimeError("logger unavailable")
        with self.assertRaises(finance_write.RollbackFailed) as caught:
            self.receive()
        self.assertIs(caught.exception.__cause__, rollback_error)
        self.assertEqual(self.g.write_responses, [])
        self.assertEqual(self.trace, ["reset", ("invoice", True), "insert", "rollback"])
        self.assert_failure_event("rollback", "connection")

    def test_collects_full_cash_visit_without_gl_or_ple_read(self):
        self.assertEqual(self.receive(), {
            "status": "received", "payment": "PAY-1", "invoice": "SINV-1", "outstanding": 0,
        })
        self.assertEqual(self.trace, [
            "reset", ("invoice", True), "post", ("payment", True), ("invoice", True), "commit",
        ])
        self.assertEqual(self.prepared["paid_to"], "Cash THB")
        self.g.frappe.logger.assert_not_called()

    def test_card_requires_reference_and_uses_bank_account(self):
        body = payment_body(mode_of_payment="Credit Card")
        self.assertEqual(self.receive(body), {"code": "VALIDATION"})
        self.assertNotIn("post", self.trace)
        result = self.receive({**body, "reference_no": "terminal-ref"})
        self.assertEqual(result["payment"], "PAY-1")
        self.assertEqual(self.prepared["paid_to"], "Credit Card THB")
        self.assertEqual(self.prepared["reference_no"], "terminal-ref")

    def wire_body(self, **overrides):
        return payment_body(**{
            "mode_of_payment": "Wire Transfer", "destination": "Secondary Bank",
            "destination_revision": "reviewed", "reference_no": "BANK-REF-1",
            "reference_date": "2026-12-21", **overrides,
        })

    def wire_resolver(self, error=None):
        def resolve(gateway, company, name, revision):
            self.assertIs(gateway, self.g)
            self.assertEqual((company, name, revision), ("Clinic", "Secondary Bank", "reviewed"))
            self.assertFalse(self.in_review)
            self.assertEqual(self.trace[-1], ("invoice", True))
            self.trace.append("resolve")
            if error:
                raise error
            return SimpleNamespace(name="Secondary Bank", account="Secondary Ledger THB")

        patcher = mock.patch.dict(sys.modules, {
            "clinic_ui.runtime.transfer_destinations": SimpleNamespace(resolve_destination=resolve),
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_wire_uses_reviewed_nondefault_bank_and_cannot_post_twice(self):
        self.wire_resolver()
        body = self.wire_body()
        self.assertEqual(self.receive(body), {
            "status": "received", "payment": "PAY-1", "invoice": "SINV-1", "outstanding": 0,
        })
        self.assertEqual(self.prepared["paid_to"], "Secondary Ledger THB")
        self.assertEqual(self.prepared["bank_account"], "Secondary Bank")
        self.assertEqual(self.prepared["reference_no"], "BANK-REF-1")
        self.assertEqual(self.prepared["reference_date"], "2026-12-21")
        self.assertEqual(self.prepared["posting_date"], "2026-12-22")
        self.assertEqual(self.receive(body), {"code": "VALIDATION"})
        self.assertEqual(self.trace.count("post"), 1)
        self.assertEqual(self.trace.count("commit"), 1)

    def test_wire_with_future_reference_date_never_posts(self):
        self.wire_resolver()
        self.assertEqual(self.receive(self.wire_body(reference_date="2026-12-23")), {"code": "VALIDATION"})
        self.assertEqual(self.trace, ["reset", ("invoice", True), "rollback"])

    def test_stale_wire_destination_never_falls_back(self):
        self.wire_resolver(finance_contract.FinanceTargetNotEligible())
        self.assertEqual(self.receive(self.wire_body()), {"code": "VALIDATION"})
        self.assertEqual(self.trace, ["reset", ("invoice", True), "resolve", "rollback"])
        self.g.frappe.logger.assert_not_called()

    def test_wire_destination_permission_denial_never_posts(self):
        self.wire_resolver(Denied())
        with self.assertRaises(Denied):
            self.receive(self.wire_body())
        self.assertEqual(self.trace, ["reset", ("invoice", True), "resolve", "rollback"])
        self.g.frappe.logger.assert_not_called()

    def test_wire_readback_mismatch_rolls_back_as_uncertain(self):
        self.wire_resolver()
        for field, value in (
            ("bank_account", "Other Bank"), ("paid_to", "Other Ledger THB"),
            ("mode_of_payment", "Cash"), ("reference_no", "DIFFERENT"),
            ("reference_date", "2026-12-20"), ("posting_date", "2026-12-21"),
            ("paid_amount", 19), ("received_amount", 19),
        ):
            with self.subTest(field=field):
                self.invoice.outstanding_amount = 20
                self.invoice.status = "Unpaid"
                self.payment_after_post = {field: value}
                self.assertEqual(self.receive(self.wire_body()), {"code": "WRITE_UNCERTAIN"})
                self.assertEqual(self.trace[-1], "rollback")
        self.assertEqual(self.trace.count("post"), 8)
        self.assertNotIn("commit", self.trace)

    def test_refuses_inexact_native_inputs(self):
        for name, value in (("company", "Other"), ("docstatus", 0), ("update_stock", 1),
                            ("is_return", 1), ("currency", "USD"), ("outstanding_amount", 15)):
            with self.subTest(name=name):
                before = getattr(self.invoice, name)
                setattr(self.invoice, name, value)
                self.assertEqual(self.receive(), {"code": "VALIDATION"})
                setattr(self.invoice, name, before)
        self.appointment["ref_sales_invoice"] = "another-si"
        self.assertEqual(self.receive(), {"code": "VALIDATION"})
        self.assertNotIn("post", self.trace)

    def test_refuses_hidden_competing_documents_of_any_status(self):
        for dt in ("Payment Entry Reference", "Sales Invoice", "Journal Entry Account"):
            with self.subTest(dt=dt):
                self.history = {dt}
                self.assertEqual(self.receive(), {"code": "VALIDATION"})
        self.assertNotIn("post", self.trace)

    def test_wrong_allocation_or_remaining_outstanding_rolls_back_as_uncertain(self):
        for self.allocation_after, self.balance_after, self.reference_balance_after in (
            (19, 0, 0), (20, 1, 0), (20, 0, 1),
        ):
            with self.subTest(balance=self.balance_after):
                self.invoice.outstanding_amount = 20
                self.invoice.status = "Unpaid"
                self.assertEqual(self.receive(), {"code": "WRITE_UNCERTAIN"})
        self.assertNotIn("commit", self.trace)
        self.assertEqual(self.trace.count("rollback"), 3)

    def test_frozen_accounts_cannot_be_used(self):
        for self.frozen_account in ("Debtors THB", "Cash THB"):
            with self.subTest(account=self.frozen_account):
                self.assertEqual(self.receive(), {"code": "VALIDATION"})
        self.assertNotIn("post", self.trace)

    def test_unreadable_child_fields_prevent_post_or_commit(self):
        self.child_unreadable = {"Sales Invoice"}
        self.assertEqual(self.receive(), {"code": "VALIDATION"})
        self.assertNotIn("post", self.trace)
        self.child_unreadable = {"Payment Entry"}
        self.assertEqual(self.receive(), {"code": "WRITE_UNCERTAIN"})
        self.assertNotIn("commit", self.trace)

    def test_enrolled_ledger_reader_keeps_legacy_nonvisit_dispatch_without_fallback(self):
        self.g.native_doctype_can_read = lambda _doctype: True
        established = self.patch(finance_write, "_receive_native_payment",
                                 return_value={"code": "WRITE_UNCERTAIN"})
        ordinary = self.patch(finance_write, "_receive_visit_payment")
        body = payment_body(invoice="NONVISIT", allocations=[{"invoice": "NONVISIT", "amount": 20}])
        self.assertEqual(self.receive(body), {"code": "WRITE_UNCERTAIN"})
        established.assert_called_once_with(self.g, body, CSRF)
        ordinary.assert_not_called()
        self.g.frappe.logger.assert_not_called()

    def test_authority_and_epoch_rechecked_before_dispatch(self):
        self.auth.side_effect = [(None, self.view, "CAS", ("Cashier",)), Denied()]
        with self.assertRaises(Denied):
            self.receive()
        self.assertNotIn("post", self.trace)
        self.assertIn("rollback", self.trace)
        for entry in self.auth.call_args_list:
            self.assertTrue(entry.kwargs["strict_selection"])

    def test_audit_user_denied_on_initial_authority_and_reauthorization(self):
        data = self.g.frappe.session.data
        data["audit_user"] = "audit@example.test"
        with self.assertRaises(Denied):
            self.receive()
        self.assertEqual(self.trace, [])
        del data["audit_user"]

        def change_session(**kwargs):
            if kwargs["current_actor"]:
                data["audit_user"] = "audit@example.test"
            return self.auth.return_value

        self.auth.side_effect = lambda *_args, **kwargs: change_session(**kwargs)
        with self.assertRaises(Denied):
            self.receive()
        self.assertEqual(self.trace, ["reset", ("invoice", True), "rollback"])

    def test_customer_must_be_exact_enabled_and_individual(self):
        for field, invalid in (("disabled", 1), ("customer_type", "Company"), ("name", "CUST-1")):
            with self.subTest(field=field):
                original = self.customer[field]
                self.customer[field] = invalid
                self.assertEqual(self.receive(), {"code": "VALIDATION"})
                self.customer[field] = original
        self.assertNotIn("post", self.trace)

    def test_customer_drift_after_post_rolls_back(self):
        self.customer_after_payment = {"disabled": 1}
        self.assertEqual(self.receive(), {"code": "WRITE_UNCERTAIN"})
        self.assertIn("post", self.trace)
        self.assertIn("rollback", self.trace)
        self.assertNotIn("commit", self.trace)

    def test_refuses_customer_or_invoice_without_native_access(self):
        for dt in ("Customer", "Sales Invoice"):
            with self.subTest(dt=dt):
                self.doc_read_denied = {dt}
                with self.assertRaises(Denied):
                    self.receive()
        self.assertNotIn("post", self.trace)

    def test_repeat_payment_cannot_dispatch_again(self):
        self.assertEqual(self.receive()["status"], "received")
        self.assertEqual(self.receive(), {"code": "VALIDATION"})
        self.assertEqual(self.trace.count("post"), 1)

    def test_capability_only_drops_ledger_gates_for_enrolled_non_sit(self):
        self.assertEqual(session._finance_write_flags(
            self.g, None, "CAS", self.actor, production=True,
        ), (False, True))
        self.g.site = "marley-sit.local"
        self.assertEqual(session._finance_write_flags(
            self.g, None, "CAS", self.actor, production=True,
        ), (False, False))
