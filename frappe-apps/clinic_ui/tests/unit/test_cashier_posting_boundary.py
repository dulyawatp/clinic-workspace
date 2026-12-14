import unittest
from types import SimpleNamespace

from clinic_ui.runtime import cashier_posting_boundary as boundary
from clinic_ui.runtime import cashier_posting_guard as guard
from clinic_ui.runtime.cashier_issue_admission import _IssueAdmission
from tests.unit.test_cashier_posting_guard import (
    issue_evidence, invoice, payment, posted_evidence, row,
)


class CashierPostingBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.connection = object()
        self.scope = dict(
            gateway=row(frappe=row(db=row(_conn=self.connection))),
            actor="cashier@example.test", site="clinic.test",
            company="Co-1", request=row(), transaction=object(),
        )
        self.doc = dict(invoice().__dict__)
        self.doc.update(__islocal=True, owner=self.scope["actor"], modified_by=self.scope["actor"])
        self.calls = []
        self.auth = None

    def live(self):
        return dict(self.scope)

    def admit_document(self):
        # Keep legacy native-edge cases isolated from lock orchestration.
        self.auth._issue_admission = _IssueAdmission(
            self.auth, self.auth.evidence, self.connection, self.live, self.doc,
        )

    def boundary(self, *, admit=True):
        self.auth = guard.posting_context(
            operation="issue", evidence=issue_evidence(self.scope), **self.scope
        )
        self.auth.__enter__()
        if admit:
            self.admit_document()
        return boundary.CashierPostingBoundary(
            self.doc, actor=self.scope["actor"], live_scope=self.live,
            check_authority=lambda doc, actor: True,
            read_persisted_document=lambda: {
                "doctype": "Sales Invoice", "name": self.doc.get("name"),
                "owner": self.scope["actor"], "docstatus": 0,
            },
        )

    def test_issue_without_admission_never_forwards_insert(self):
        bridge = self.boundary(admit=False)
        with self.assertRaises(guard.PostingDenied):
            self.inserted(bridge)
        self.assertEqual(self.calls, [])

    def new_request_scope(self):
        self.auth.__exit__(None, None, None)
        self.scope["request"] = row()
        return self.boundary()

    def tearDown(self):
        if self.auth is not None and self.auth._active:
            self.auth.__exit__(None, None, None)

    def inserted(self, bridge):
        def insert(doc):
            self.calls.append("insert")
            doc["name"] = "SI-1"
            doc["__islocal"] = False
        bridge.insert(insert)

    def test_named_draft_insert_then_submit_update(self):
        bridge = self.boundary()
        self.inserted(bridge)
        del self.doc["__islocal"]
        self.doc["docstatus"] = 1
        self.doc["_action"] = "submit"
        bridge.update(lambda doc: self.calls.append("update"))
        self.assertEqual(self.calls, ["insert", "update"])

    def test_rejects_wrong_update_action_without_forwarding(self):
        bridge = self.boundary()
        self.inserted(bridge)
        self.doc["docstatus"] = 1
        self.doc["_action"] = "update_after_submit"
        with self.assertRaises(guard.PostingDenied):
            bridge.update(lambda doc: self.calls.append("update"))
        self.assertEqual(self.calls, ["insert"])

    def test_rejects_non_draft_persisted_predecessor(self):
        bridge = self.boundary()
        self.inserted(bridge)
        self.doc["docstatus"] = 1
        self.doc["_action"] = "submit"
        bridge.read_persisted_document = lambda: {
            "doctype": "Sales Invoice", "name": "SI-1",
            "owner": self.scope["actor"], "docstatus": 1,
        }
        with self.assertRaises(guard.PostingDenied):
            bridge.update(lambda doc: self.calls.append("update"))
        self.assertEqual(self.calls, ["insert"])

    def test_receive_requires_fresh_posted_invoice_and_completes_both_writes(self):
        self.auth = guard.posting_context(
            operation="receive", evidence=posted_evidence(self.scope), **self.scope
        )
        self.auth.__enter__()
        doc = dict(payment().__dict__)
        doc.update(__islocal=True, owner=self.scope["actor"], modified_by=self.scope["actor"])
        bridge = boundary.CashierPostingBoundary(
            doc, actor=self.scope["actor"], live_scope=self.live,
            check_authority=lambda bound, actor: True,
            read_invoice=lambda: invoice(posted=True),
            read_persisted_document=lambda: {
                "doctype": "Payment Entry", "name": doc.get("name"),
                "owner": self.scope["actor"], "docstatus": 0,
            },
        )
        bridge.insert(lambda value: (self.calls.append("insert"), value.update(name="PE-1", __islocal=False)))
        del doc["__islocal"]
        doc.update(docstatus=1, _action="submit")
        bridge.update(lambda value: self.calls.append("update"))
        self.assertEqual(self.calls, ["insert", "update"])

    def test_receive_denies_stale_invoice_readback_without_forwarding(self):
        self.auth = guard.posting_context(
            operation="receive", evidence=posted_evidence(self.scope), **self.scope
        )
        self.auth.__enter__()
        doc = dict(payment().__dict__)
        doc.update(__islocal=True, owner=self.scope["actor"], modified_by=self.scope["actor"])
        stale = invoice(posted=True)
        stale.outstanding_amount = 0
        bridge = boundary.CashierPostingBoundary(
            doc, actor=self.scope["actor"], live_scope=self.live,
            check_authority=lambda bound, actor: True,
            read_invoice=lambda: stale,
            read_persisted_document=lambda: {},
        )
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda value: self.calls.append("insert"))
        self.assertEqual(self.calls, [])

    def test_stale_scope_and_denied_authority_do_not_forward(self):
        bridge = self.boundary()
        bridge.live_scope = lambda: {**self.scope, "actor": "other"}
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda value: self.calls.append("insert"))
        self.assertEqual(self.calls, [])

        bridge = self.new_request_scope()
        bridge.check_authority = lambda doc, actor: False
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda value: self.calls.append("insert"))
        self.assertEqual(self.calls, [])

    def test_identity_and_attribution_mutation_after_insert_are_rejected(self):
        bridge = self.boundary()
        def mutate(doc):
            doc.update(name="SI-1", __islocal=False, owner="forged")
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(mutate)
        self.assertEqual(bridge.stage, "new")

    def test_reentry_and_failed_insert_cannot_be_replayed(self):
        bridge = self.boundary()
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda doc: bridge.insert(lambda nested: self.calls.append("nested")))
        self.assertEqual(self.calls, [])

        bridge = self.new_request_scope()
        def fail(doc):
            self.calls.append("insert")
            raise RuntimeError("native write failed")
        with self.assertRaisesRegex(RuntimeError, "native write failed"):
            bridge.insert(fail)
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda doc: self.calls.append("replay"))
        self.assertEqual(self.calls, ["insert"])

    def test_insert_rejects_missing_generated_name(self):
        self.doc["name"] = None
        with self.assertRaises(guard.PostingDenied):
            self.boundary()
        self.assertEqual(self.calls, [])

    def test_insert_rejects_whitespace_name_before_writer(self):
        self.doc["name"] = "  "
        with self.assertRaises(guard.PostingDenied):
            self.boundary()
        self.assertEqual(self.calls, [])

    def test_constructor_actor_must_match_active_scope_actor(self):
        self.auth = guard.posting_context(
            operation="issue", evidence=issue_evidence(self.scope), **self.scope
        )
        self.auth.__enter__()
        self.doc["owner"] = self.doc["modified_by"] = "other"
        with self.assertRaises(guard.PostingDenied):
            boundary.CashierPostingBoundary(
                self.doc, actor="other", live_scope=self.live,
                check_authority=lambda doc, actor: True,
                read_persisted_document=lambda: {},
            )
        self.assertEqual(self.calls, [])

    def test_failed_write_permanently_consumes_context_binding(self):
        bridge = self.boundary()
        with self.assertRaisesRegex(RuntimeError, "write failed"):
            bridge.insert(lambda doc: (_ for _ in ()).throw(RuntimeError("write failed")))
        with self.assertRaises(guard.PostingDenied):
            boundary.CashierPostingBoundary(
                self.doc, actor=self.scope["actor"], live_scope=self.live,
                check_authority=lambda doc, actor: True,
                read_persisted_document=lambda: {},
            )

    def test_document_reference_cannot_be_swapped_before_admission(self):
        bridge = self.boundary()
        bridge.doc = dict(self.doc)
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda doc: self.calls.append("insert"))
        self.assertEqual(self.calls, [])

    def test_rejects_duplicate_suppression_flag_without_forwarding(self):
        bridge = self.boundary()
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda doc: self.calls.append("insert"), ignore_if_duplicate=1)
        self.assertEqual(self.calls, [])

    def test_caught_reentry_invalidates_outer_attempt(self):
        bridge = self.boundary()
        def catch_reentry(doc):
            self.calls.append("outer")
            try:
                boundary.CashierPostingBoundary(
                    doc, actor=self.scope["actor"], live_scope=self.live,
                    check_authority=lambda bound, actor: True,
                    read_persisted_document=lambda: {},
                )
            except guard.PostingDenied:
                pass
            doc["name"] = "SI-1"
            doc["__islocal"] = False
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(catch_reentry)
        self.assertEqual(self.calls, ["outer"])

    def test_scope_is_checked_before_authority_or_receive_read(self):
        bridge = self.boundary()
        counts = {"authority": 0}
        bridge.live_scope = lambda: {**self.scope, "actor": "stale"}
        bridge.check_authority = lambda doc, actor: counts.update(authority=counts["authority"] + 1) or True
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda doc: self.calls.append("insert"))
        self.assertEqual(counts["authority"], 0)
        self.assertEqual(self.calls, [])

    def test_caught_reentry_inside_authority_invalidates_before_forward(self):
        bridge = self.boundary()
        def authority(doc, actor):
            try:
                bridge.insert(lambda nested: self.calls.append("nested"))
            except guard.PostingDenied:
                pass
            return True
        bridge.check_authority = authority
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda doc: self.calls.append("insert"))
        self.assertEqual(self.calls, [])

    def test_receive_stale_scope_does_not_read_invoice_or_check_authority(self):
        self.auth = guard.posting_context(
            operation="receive", evidence=posted_evidence(self.scope), **self.scope
        )
        self.auth.__enter__()
        doc = dict(payment().__dict__)
        doc.update(__islocal=True, owner=self.scope["actor"], modified_by=self.scope["actor"])
        reads = []
        authorities = []
        bridge = boundary.CashierPostingBoundary(
            doc, actor=self.scope["actor"], live_scope=self.live,
            check_authority=lambda bound, actor: authorities.append("check") or True,
            read_invoice=lambda: reads.append("invoice") or invoice(posted=True),
            read_persisted_document=lambda: {},
        )
        bridge.live_scope = lambda: {**self.scope, "actor": "stale"}
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda value: self.calls.append("insert"))
        self.assertEqual(reads, [])
        self.assertEqual(authorities, [])
        self.assertEqual(self.calls, [])

    def test_receive_denied_authority_does_not_read_invoice_or_forward(self):
        self.auth = guard.posting_context(
            operation="receive", evidence=posted_evidence(self.scope), **self.scope
        )
        self.auth.__enter__()
        doc = dict(payment().__dict__)
        doc.update(__islocal=True, owner=self.scope["actor"], modified_by=self.scope["actor"])
        reads = []
        bridge = boundary.CashierPostingBoundary(
            doc, actor=self.scope["actor"], live_scope=self.live,
            check_authority=lambda bound, actor: False,
            read_invoice=lambda: reads.append("invoice") or invoice(posted=True),
            read_persisted_document=lambda: {},
        )
        with self.assertRaises(guard.PostingDenied):
            bridge.insert(lambda value: self.calls.append("insert"))
        self.assertEqual(reads, [])
        self.assertEqual(self.calls, [])

    def test_submit_rejects_nonliteral_false_local_values_before_writer(self):
        bridge = self.boundary()
        self.inserted(bridge)
        self.doc["__islocal"] = 1
        self.doc["docstatus"] = 1
        self.doc["_action"] = "submit"
        before = list(self.calls)
        with self.assertRaises(guard.PostingDenied):
            bridge.update(lambda value: self.calls.append("update"))
        self.assertEqual(self.calls, before)

    def test_last_authority_callback_cannot_change_submit_action(self):
        bridge = self.boundary()
        self.inserted(bridge)
        self.doc.pop("__islocal", None)
        self.doc["docstatus"] = 1
        self.doc["_action"] = "submit"
        count = 0
        def authority(doc, actor):
            nonlocal count
            count += 1
            if count == 2:
                doc["_action"] = "update_after_submit"
            return True
        bridge.check_authority = authority
        with self.assertRaises(guard.PostingDenied):
            bridge.update(lambda doc: self.calls.append("update"))
        self.assertEqual(self.calls, ["insert"])
        self.assertTrue(bridge.failed)

    def test_post_writer_authority_callback_cannot_change_submit_action(self):
        bridge = self.boundary()
        self.inserted(bridge)
        self.doc.pop("__islocal", None)
        self.doc["docstatus"] = 1
        self.doc["_action"] = "submit"
        count = 0

        def authority(doc, actor):
            nonlocal count
            count += 1
            if count == 3:
                doc["_action"] = "update_after_submit"
            return True

        bridge.check_authority = authority
        with self.assertRaises(guard.PostingDenied):
            bridge.update(lambda doc: self.calls.append("update"))
        self.assertEqual(self.calls, ["insert", "update"])
        self.assertEqual(bridge.stage, "inserted")
        self.assertTrue(bridge.failed)
        with self.assertRaises(guard.PostingDenied):
            bridge.update(lambda doc: self.calls.append("retry"))
        self.assertEqual(self.calls, ["insert", "update"])
