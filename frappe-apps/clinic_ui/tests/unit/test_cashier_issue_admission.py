import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from clinic_ui.runtime import cashier_billing_handoff_store as store
from clinic_ui.runtime import cashier_estimate as pricing
from clinic_ui.runtime import cashier_issue_admission as admission
from clinic_ui.runtime import cashier_posting_boundary as boundary
from clinic_ui.runtime import cashier_posting_guard as guard
from tests.unit.test_cashier_billing_handoff_store import make_handoff
from tests.unit.test_cashier_invoice_review_rows import InvoiceMappingFixture
from tests.unit.test_cashier_posting_guard import issue_evidence, invoice, row


class CashierIssueAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.handoff = make_handoff(recipient_user="Clinic", recipient_role_code="CAS_SHARED")
        self.cursor = Mock(rowcount=1)
        self.cursor.execute.side_effect = lambda sql, args: self.calls.append("read")
        h = self.handoff
        self.cursor.fetchall.return_value = [(
            h.idempotency_key, h.idempotency_key, h.site, h.company,
            h.appointment_number, h.source_revision, h.event_id, h.source_event,
            h.producer_user, h.recipient_user, h.recipient_role_code,
            h.payload_fingerprint, store._canonical_payload(h), store._binding_key(h),
        )]
        self.connection = Mock()
        self.connection.cursor.return_value = self.cursor
        self.db = row(_conn=self.connection)
        self.scope = dict(
            gateway=row(frappe=row(db=self.db)), actor="cashier@example.test",
            site=h.site, company=h.company, request=row(), transaction=object(),
        )
        base = issue_evidence(self.scope)
        self.evidence = replace(
            base, company=h.company, appointment=h.appointment_number,
            invoice_lines=(
                replace(base.invoice_lines[0], reference=h.appointment_number),
                base.invoice_lines[1],
            ),
        )
        native = invoice()
        native.company = h.company
        native.items[0].reference_dn = h.appointment_number
        actor = self.scope["actor"]
        self.doc = dict(native.__dict__, __islocal=True, owner=actor, modified_by=actor)
        self.recipient = {
            "user": actor, "site": h.site, "company": h.company,
            "role_code": "CAS", "authorized": True,
        }
        self.authorizer = self.enterContext(patch(
            "clinic_ui.runtime.doctor_billing_handoff_source.authorize_shared_handoff_scope",
            side_effect=lambda *args: self.calls.append("recipient") or self.recipient,
        ))
        self.lock = self.enterContext(patch(
            "clinic_ui.runtime.cashier_source_locks.lock_visit_sources",
            side_effect=lambda *args: self.calls.append("locks"),
        ))

    def live_scope(self):
        return dict(self.scope)

    def review(self, handoff):
        self.calls.append("review")
        return replace(self.evidence)

    def prepare(self, review):
        self.calls.append("prepare")
        return self.doc

    def authority(self, doc, actor):
        self.calls.append("site authority" if doc is None else "document authority")
        return actor == self.recipient["user"]

    def posting(self):
        return guard.posting_context(operation="issue", evidence=self.evidence, **self.scope)

    def new_request(self):
        self.scope["request"] = row()
        self.evidence = replace(self.evidence, scope=guard.review_scope(**self.scope))

    def admit(self, **overrides):
        from clinic_ui.runtime.cashier_issue_admission import _issue_admission

        args = dict(
            live_scope=self.live_scope, check_authority=self.authority,
            handoff_fingerprint=self.handoff.payload_fingerprint, encounter="ENC-1",
            lab_children={"SR-1": "LAB-1"}, rereview=self.review, prepare_document=self.prepare,
        )
        return _issue_admission(**{**args, **overrides})

    def bridge(self, doc):
        return boundary.CashierPostingBoundary(
            doc, actor=self.recipient["user"], live_scope=self.live_scope,
            check_authority=self.authority,
            read_persisted_document=lambda: {
                "doctype": "Sales Invoice", "name": "SI-1",
                "owner": self.recipient["user"], "docstatus": 0,
            },
        )

    def insert(self, doc):
        self.calls.append("insert")
        doc["__islocal"] = False

    def mixed_evidence(self):
        consultation, service = self.evidence.invoice_lines
        return replace(
            self.evidence, currency="THB", invoice_lines=(
                replace(consultation, stock_uom="Unit"),
                replace(service, item_code="MED", reference_type="Medication Request",
                        reference="MR-1", stock_uom="Nos"),
            ),
        )

    def test_mixed_evidence_cannot_enter_service_only_issue_admission(self):
        self.evidence = self.mixed_evidence()
        with self.posting():
            with self.assertRaises(guard.PostingDenied):
                with self.admit():
                    self.fail("mixed evidence must not reach a native write")
        self.assertEqual(self.calls, [])
        self.connection.cursor.assert_not_called()
        self.lock.assert_not_called()

    def test_replacing_mixed_evidence_cannot_unlock_service_admission(self):
        service_only = self.evidence
        self.evidence = self.mixed_evidence()
        with self.posting() as context:
            self.evidence = context.evidence = service_only
            with self.assertRaises(guard.PostingDenied), self.admit():
                self.fail("a mixed operation cannot become service-only")
        self.assertEqual(self.calls, [])
        self.connection.cursor.assert_not_called()
        self.lock.assert_not_called()

    def test_locks_before_fresh_review_and_preparation_then_allows_both_writes(self):
        with self.posting(), self.admit() as doc:
            self.assertIs(doc, self.doc)
            self.assertEqual(self.calls, [
                "site authority", "recipient", "read", "locks", "review", "prepare",
            ])
            self.lock.assert_called_once_with(
                self.connection, self.handoff, self.evidence, "ENC-1", {"SR-1": "LAB-1"},
            )
            self.assertEqual(self.cursor.execute.call_args.args[1], (
                self.handoff.site, self.handoff.company,
                self.handoff.appointment_number, self.handoff.company,
            ))
            bridge = self.bridge(doc)
            bridge.insert(self.insert)
            doc.update(docstatus=1, _action="submit")
            bridge.update(lambda value: self.calls.append("update"))
        self.assertEqual([c for c in self.calls if c in ("locks", "insert", "update")],
                         ["locks", "insert", "update"])

    def test_wrong_fingerprint_and_pre_read_authority_denial_do_not_lock(self):
        for overrides, expected in (
            ({"check_authority": lambda *args: False}, []),
            ({"handoff_fingerprint": "other"}, ["site authority", "recipient", "read"]),
        ):
            with self.subTest(overrides=overrides):
                self.calls.clear()
                self.new_request()
                with self.posting(), self.assertRaises(guard.PostingDenied), self.admit(**overrides):
                    self.fail("invalid admission yielded a document")
                self.assertEqual(self.calls, expected)
        self.lock.assert_not_called()

    def test_database_or_connection_is_not_a_transaction_token(self):
        for token in (self.db, self.connection):
            with self.subTest(token=token):
                self.scope["transaction"] = token
                self.new_request()
                with self.posting(), self.assertRaises(guard.PostingDenied), self.admit():
                    self.fail("database identity accepted as transaction identity")
        self.assertEqual(self.calls, [])

    def test_changed_date_amount_or_nonfresh_review_does_not_prepare_or_allow_retry(self):
        for changes in ({"posting_date": "2026-12-13"}, {"grand_total": 21}, {}):
            with self.subTest(changes=changes):
                self.calls.clear()
                self.new_request()
                review = replace(self.evidence, **changes) if changes else self.evidence
                with self.posting():
                    with self.assertRaises(guard.PostingDenied), self.admit(rereview=lambda h: review):
                        self.fail("invalid review yielded a document")
                    with self.assertRaises(guard.PostingDenied), self.admit():
                        self.fail("locked issue retried after denial")
                    with self.assertRaises(guard.PostingDenied):
                        self.bridge(self.doc).insert(self.insert)
                self.assertEqual(self.calls, ["site authority", "recipient", "read", "locks"])

    def test_actor_or_transaction_change_mid_review_cannot_prepare(self):
        for field, changed in (("actor", "other"), ("transaction", object())):
            with self.subTest(field=field):
                original = self.scope[field]
                self.new_request()
                self.calls.clear()

                def stale(handoff):
                    self.scope[field] = changed
                    return self.review(handoff)

                with self.posting(), self.assertRaises(guard.PostingDenied), self.admit(rereview=stale):
                    self.fail("stale review yielded a document")
                self.scope[field] = original
                self.assertEqual(self.calls, ["site authority", "recipient", "read", "locks", "review"])

    def test_caught_admission_reentry_cancels_outer_attempt(self):
        def reenter(handoff):
            with self.assertRaises(guard.PostingDenied), self.admit():
                self.fail("nested admission yielded a document")
            return self.review(handoff)

        with self.posting(), self.assertRaises(guard.PostingDenied), self.admit(rereview=reenter):
            self.fail("outer admission survived reentry")
        self.assertEqual(self.calls, ["site authority", "recipient", "read", "locks", "review"])

    def test_admission_exit_revokes_before_submit_even_inside_posting_context(self):
        with self.posting():
            with self.assertRaises(guard.PostingDenied), self.admit() as doc:
                bridge = self.bridge(doc)
                bridge.insert(self.insert)
            doc.update(docstatus=1, _action="submit")
            with self.assertRaises(guard.PostingDenied):
                bridge.update(lambda value: self.calls.append("update"))
            with self.assertRaises(guard.PostingDenied), self.admit():
                self.fail("expired admission was reused")
        with self.assertRaises(guard.PostingDenied), self.admit():
            self.fail("admission worked outside the posting context")
        self.assertNotIn("update", self.calls)

    def test_swallowed_update_denial_still_aborts_normal_exit(self):
        with self.posting(), self.assertRaises(guard.PostingDenied), self.admit() as doc:
            bridge = self.bridge(doc)
            bridge.insert(self.insert)
            doc.update(docstatus=1, _action="update_after_submit")
            with self.assertRaises(guard.PostingDenied):
                bridge.update(lambda value: self.calls.append("update"))
        self.assertIn("insert", self.calls)
        self.assertNotIn("update", self.calls)

    def test_item_changed_after_native_submit_aborts_normal_exit(self):
        with self.posting(), self.assertRaises(guard.PostingDenied), self.admit() as doc:
            bridge = self.bridge(doc)
            bridge.insert(self.insert)
            doc.update(docstatus=1, _action="submit")
            bridge.update(lambda value: self.calls.append("update"))
            doc["items"][0].item_code = "UNREVIEWED"
        self.assertEqual(self.calls[-2:], ["update", "document authority"])

    def test_final_live_scope_callback_mutating_amount_aborts_normal_exit(self):
        exiting = False

        def live_scope():
            if exiting:
                self.doc["grand_total"] = 21
            return self.live_scope()

        with self.posting(), self.assertRaises(guard.PostingDenied), self.admit(live_scope=live_scope) as doc:
            bridge = self.bridge(doc)
            bridge.insert(self.insert)
            doc.update(docstatus=1, _action="submit")
            bridge.update(lambda value: self.calls.append("update"))
            exiting = True
        self.assertTrue(exiting)
        self.assertEqual(self.doc["grand_total"], 21)

    def test_substituted_document_cannot_write(self):
        with self.posting(), self.assertRaises(guard.PostingDenied), self.admit() as doc:
            with self.assertRaises(guard.PostingDenied):
                self.bridge(dict(doc)).insert(self.insert)
        self.assertNotIn("insert", self.calls)

    def test_denied_native_binding_cannot_retry_with_corrected_document(self):
        with self.posting(), self.assertRaises(guard.PostingDenied), self.admit() as doc:
            doc["name"] = None
            with self.assertRaises(guard.PostingDenied):
                self.bridge(doc)
            doc["name"] = "SI-1"
            with self.assertRaises(guard.PostingDenied):
                self.bridge(doc).insert(self.insert)
        self.assertNotIn("insert", self.calls)

    def test_connection_or_transaction_change_during_write_authority_denies_insert(self):
        for field in ("connection", "transaction"):
            with self.subTest(field=field):
                self.new_request()
                original_transaction = self.scope["transaction"]

                def stale(doc, actor):
                    if field == "connection":
                        self.db._conn = object()
                    else:
                        self.scope["transaction"] = object()
                    return True

                with self.posting(), self.assertRaises(guard.PostingDenied), self.admit() as doc:
                    bridge = self.bridge(doc)
                    bridge.check_authority = stale
                    with self.assertRaises(guard.PostingDenied):
                        bridge.insert(self.insert)
                    self.db._conn = self.connection
                    self.scope["transaction"] = original_transaction
                    bridge.check_authority = self.authority
                    with self.assertRaises(guard.PostingDenied):
                        bridge.insert(self.insert)
        self.assertNotIn("insert", self.calls)


class MappedIssueAdmissionTests(InvoiceMappingFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.handoff.payload_fingerprint = "fixture-fingerprint"
        self.db._conn = object()
        self.scope = dict(
            gateway=self.gateway, actor="cashier@example.test", site=self.handoff.site,
            company=self.handoff.company, request=row(), transaction=object(),
        )
        self.gateway.map_cashier_invoice.side_effect = lambda **_: self.accounted()
        self.evidence = pricing.mapped_evidence(
            self.gateway, self.handoff, scope=guard.review_scope(**self.scope),
        )
        self.calls = []
        self.fresh_doc = self.accounted()
        self.sources.side_effect = lambda *_: self.calls.append("sources") or self.sources.return_value
        self.gateway.map_cashier_invoice.side_effect = self.map_invoice
        self.gateway.map_cashier_invoice.reset_mock()
        self.db.reset_mock()
        self.db.rollback.side_effect = self.rollback
        self.enterContext(patch(
            "clinic_ui.runtime.doctor_billing_handoff_source.authorize_shared_handoff_scope",
            return_value=dict(user=self.scope["actor"], site=self.scope["site"], company=self.scope["company"]),
        ))
        self.enterContext(patch.object(store.BillingHandoffStore, "read_shared_visit", return_value=self.handoff))
        self.enterContext(patch(
            "clinic_ui.runtime.cashier_source_locks.lock_visit_sources",
            side_effect=lambda *_: self.calls.append("locks"),
        ))

    def map_invoice(self, **_):
        self.calls.append("map")
        return self.fresh_doc

    def rollback(self, *, save_point):
        self.calls.append("rollback")
        self.db.transaction_writes = 0

    def posting(self):
        return guard.posting_context(operation="issue", evidence=self.evidence, **self.scope)

    def admit(self):
        return admission._mapped_issue_admission(
            live_scope=lambda: dict(self.scope), check_authority=lambda *_: True,
            handoff_fingerprint=self.handoff.payload_fingerprint, encounter="ENC",
            lab_children={"SR": "LAB"},
        )

    def test_service_evidence_cannot_admit_handoff_containing_medication(self):
        self.handoff.rows += (row(kind="medication", source_ref="MR-1"),)
        with self.posting(), self.assertRaises(guard.PostingDenied), self.admit():
            self.fail("service-only admission must reject the mixed handoff")
        self.assertEqual(self.calls, [])
        self.gateway.map_cashier_invoice.assert_not_called()

    def test_maps_once_after_locks_and_yields_exact_native_document(self):
        with self.posting(), self.assertRaisesRegex(guard.PostingDenied, "must complete native insert and submit"):
            with self.admit() as doc:
                self.assertIs(doc, self.fresh_doc)
                self.assertEqual(self.calls, ["locks", "sources", "map", "rollback"])
                self.assertEqual(self.db.transaction_writes, 0)
        self.gateway.map_cashier_invoice.assert_called_once()
        self.db.commit.assert_not_called()

    def test_mapping_with_changed_native_account_does_not_yield_document(self):
        self.fresh_doc.items[1].income_account = "Other - C"
        with self.posting(), self.assertRaisesRegex(guard.PostingDenied, "fresh native issue review changed"):
            with self.admit():
                self.fail("stale review yielded a document")
        self.assertEqual(self.calls, ["locks", "sources", "map", "rollback"])

    def test_scope_change_during_mapping_does_not_yield_document(self):
        def map_stale(**kwargs):
            self.scope["transaction"] = object()
            return self.map_invoice(**kwargs)

        self.gateway.map_cashier_invoice.side_effect = map_stale
        with self.posting(), self.assertRaisesRegex(guard.PostingDenied, "issue admission scope changed"):
            with self.admit():
                self.fail("expired scope yielded a document")
        self.assertEqual(self.calls, ["locks", "sources", "map", "rollback"])

    def test_mapping_write_is_rolled_back_and_does_not_yield_document(self):
        def map_write(**kwargs):
            self.db.transaction_writes += 1
            return self.map_invoice(**kwargs)

        self.gateway.map_cashier_invoice.side_effect = map_write
        with self.posting(), self.assertRaises(guard.PostingDenied), self.admit():
            self.fail("mapping write yielded a document")
        self.assertEqual(self.calls, ["locks", "sources", "map", "rollback"])
        self.assertEqual(self.db.transaction_writes, 0)
        self.db.commit.assert_not_called()

    def test_dirty_writer_is_rejected_without_resetting_prior_work(self):
        self.db.transaction_writes = 2
        with self.posting(), self.assertRaises(guard.PostingDenied), self.admit():
            self.fail("dirty transaction yielded a document")
        self.assertNotIn("sources", self.calls)
        self.gateway.map_cashier_invoice.assert_not_called()
        self.db.savepoint.assert_not_called()
        self.db.rollback.assert_not_called()
        self.db.commit.assert_not_called()
        self.assertEqual(self.db.transaction_writes, 2)
