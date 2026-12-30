"""Ordinary-session POST publish and exact-visit Cashier handoff reads."""

import sys
import types
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.endpoints import cashier_billing_handoff as endpoint
from .test_cashier_billing_handoff import mixed_inputs, produce


def gateway(user="doctor@example.test", csrf=True):
    value = Mock()
    value.site = "clinic.local"
    value.current_session = types.SimpleNamespace(user=user)
    value.frappe.db._conn = object()
    value.csrf_token_valid.return_value = csrf
    value.deny.side_effect = PermissionError("denied")
    value.is_native_permission_denial.return_value = False
    return value


class CashierBillingHandoffEndpointTests(unittest.TestCase):
    def test_queue_accepts_no_company_input_and_returns_bounded_contract(self):
        cashier = gateway("cashier@example.test")
        scope = {
            "user": "cashier@example.test", "role_code": "CAS",
            "site": "clinic.local", "company": "Clinic", "authorized": True,
        }
        store = Mock()
        store.read_shared_queue.return_value = ((), False)
        with patch.object(endpoint.common, "begin"), patch.object(
            endpoint.production_read, "authorize_if_selected",
            return_value=(object(), cashier.current_session, "CAS"),
        ), patch.object(
            endpoint.source, "authorize_shared_handoff_scope", return_value=scope
        ), patch.object(endpoint, "_store", return_value=store):
            response = endpoint.queue(cashier, {}, "csrf")
            with self.assertRaises(PermissionError):
                endpoint.queue(cashier, {"company": "Other Clinic"}, "csrf")
        self.assertEqual(response, {
            "state": "ready", "items": [], "limit": 50, "truncated": False
        })
        store.read_shared_queue.assert_called_once_with(scope)

    def test_doctor_publish_uses_exact_visit_and_company_shared_store_replay(self):
        doctor = gateway()
        handoff = types.SimpleNamespace(appointment_number="APT-1")
        store = Mock()
        store.create_or_replay.side_effect = [
            types.SimpleNamespace(outcome="created"),
            types.SimpleNamespace(outcome="replayed"),
        ]
        request = {"appointment_number": "APT-1"}
        with patch.object(endpoint.common, "begin"), patch.object(
            endpoint.source, "publish_shared_completed_encounter", return_value=handoff
        ) as authorize_source, patch.object(
            endpoint, "_store", return_value=store
        ):
            created = endpoint.publish(doctor, request, "csrf")
            replayed = endpoint.publish(doctor, request, "csrf")

        self.assertEqual(created, {
            "appointment_number": "APT-1", "state": "published", "outcome": "created"
        })
        self.assertEqual(replayed["outcome"], "replayed")
        self.assertNotIn("idempotency_key", repr(created))
        self.assertEqual(authorize_source.call_args_list, [
            unittest.mock.call(doctor, "APT-1"),
            unittest.mock.call(doctor, "APT-1"),
        ])
        self.assertEqual(store.create_or_replay.call_count, 2)

    def test_two_doctor_sessions_are_independently_bound_by_source_authorizer(self):
        doctor_a = gateway("doctor-a@example.test")
        doctor_b = gateway("doctor-b@example.test")
        calls = []

        def source_for_actor(actor_gateway, appointment):
            calls.append((actor_gateway.current_session.user, appointment))
            if (actor_gateway.current_session.user, appointment) != (
                "doctor-a@example.test", "APT-A"
            ):
                raise LinkedEncounterError("unavailable")
            return types.SimpleNamespace(appointment_number=appointment)

        store = Mock()
        store.create_or_replay.return_value = types.SimpleNamespace(outcome="created")
        with patch.object(endpoint.common, "begin"), patch.object(
            endpoint.source, "publish_shared_completed_encounter", side_effect=source_for_actor
        ), patch.object(endpoint, "_store", return_value=store):
            result = endpoint.publish(
                doctor_a,
                {"appointment_number": "APT-A"},
                "csrf",
            )
            with self.assertRaises(PermissionError):
                endpoint.publish(
                    doctor_b,
                    {"appointment_number": "APT-A"},
                    "csrf",
                )

        self.assertEqual(result["state"], "published")
        self.assertEqual(calls, [
            ("doctor-a@example.test", "APT-A"),
            ("doctor-b@example.test", "APT-A"),
        ])
        self.assertEqual(store.create_or_replay.call_count, 1)

    def test_publish_requires_csrf_and_exact_body_without_trusting_client_facts(self):
        doctor = gateway(csrf=False)
        with patch.object(endpoint.common, "begin"), patch.object(
            endpoint.source, "publish_shared_completed_encounter"
        ) as authorize_source:
            with self.assertRaises(PermissionError):
                endpoint.publish(
                    doctor,
                    {"appointment_number": "APT-1"},
                    "bad",
                )
            authorize_source.assert_not_called()

        doctor = gateway()
        with patch.object(endpoint.common, "begin"), patch.object(
            endpoint.source, "reproject_completed_encounter"
        ) as authorize_source:
            with self.assertRaises(PermissionError):
                endpoint.publish(
                    doctor,
                    {
                        "appointment_number": "APT-1",
                        "native_submit_succeeded": True,
                    },
                    "csrf",
                )
            authorize_source.assert_not_called()

    def test_uncertain_store_result_fails_closed_without_claiming_publish(self):
        doctor = gateway()
        handoff = types.SimpleNamespace(appointment_number="APT-1")
        store = Mock()
        store.create_or_replay.side_effect = RuntimeError("uncertain")
        with patch.object(endpoint.common, "begin"), patch.object(
            endpoint.source, "reproject_completed_encounter", return_value=handoff
        ), patch.object(endpoint, "_store", return_value=store):
            with self.assertRaises(PermissionError):
                endpoint.publish(
                    doctor,
                    {"appointment_number": "APT-1", "recipient_user": "cashier@example.test"},
                    "csrf",
                )

    def test_cashier_reads_by_exact_appointment_and_current_recipient_only(self):
        cashier = gateway("cashier@example.test")
        handoff = types.SimpleNamespace(
            site="clinic.local",
            company="Clinic",
            appointment_number="APT-1",
            recipient_user="Clinic",
            recipient_role_code="CAS_SHARED",
        )
        recipient = {
            "user": "cashier@example.test", "role_code": "CAS",
            "site": "clinic.local", "company": "Clinic", "authorized": True,
        }
        store = Mock()
        store.read_shared_visit.return_value = handoff
        sanitized = {
            "appointment_number": "APT-1",
            "rows": [{"kind": "lab", "service_display": "CBC", "quantity": 1,
                      "billing_status_at_snapshot": "Pending", "state": "snapshot"}],
        }
        with patch.object(endpoint.common, "begin"), patch.object(
            endpoint.production_read, "authorize_if_selected",
            return_value=(object(), cashier.current_session, "CAS"),
        ) as strict_session, patch.object(
            endpoint.source, "authorize_shared_handoff_scope", return_value=recipient
        ) as recipient_auth, patch.object(
            endpoint, "_store", return_value=store
        ), patch.object(endpoint, "_shared_projection", return_value=sanitized):
            response = endpoint.read(
                cashier, {"appointment_number": "APT-1"}, "csrf"
            )

        self.assertEqual(response, {
            "state": "ready",
            "appointment_number": "APT-1",
            "rows": [{"kind": "lab", "service_display": "CBC", "quantity": 1,
                      "billing_status_at_snapshot": "Pending", "state": "snapshot"}],
        })
        self.assertEqual(set(response), {"state", "appointment_number", "rows"})
        strict_session.assert_called_once()
        recipient_auth.assert_called_once_with(cashier, "cashier@example.test")
        store.read_shared_visit.assert_called_once_with(recipient, "APT-1")
        cashier.frappe.get_doc.assert_not_called()
        cashier.frappe.get_all.assert_not_called()

    def test_cashier_gets_unavailable_for_another_recipients_handoff(self):
        cashier = gateway("other@example.test")
        store = Mock()
        store.read_shared_visit.return_value = None
        with patch.object(endpoint.common, "begin"), patch.object(
            endpoint.production_read, "authorize_if_selected",
            return_value=(object(), cashier.current_session, "CAS"),
        ), patch.object(endpoint.source, "authorize_shared_handoff_scope",
                        return_value={"user": "other@example.test", "role_code": "CAS",
                                      "site": "clinic.local", "company": "Clinic",
                                      "authorized": True}), patch.object(endpoint, "_store", return_value=store):
            response = endpoint.read(
                cashier, {"appointment_number": "APT-1"}, "csrf"
            )
        self.assertEqual(response, {"state": "unavailable"})
        store.read_shared_visit.assert_called_once()
        cashier.frappe.get_doc.assert_not_called()
        cashier.frappe.get_all.assert_not_called()

    def test_cashier_rechecks_stored_company_before_projection(self):
        cashier = gateway("cashier@example.test")
        handoff = types.SimpleNamespace(
            site="clinic.local",
            company="Clinic",
            appointment_number="APT-1",
            recipient_user="Clinic",
            recipient_role_code="CAS_SHARED",
        )
        store = Mock()
        store.read_unique_visit_handoff.return_value = handoff
        wrong_company = {
            "user": "cashier@example.test", "role_code": "CAS",
            "site": "clinic.local", "company": "Other Clinic", "authorized": True,
        }
        with patch.object(endpoint.common, "begin"), patch.object(
            endpoint.production_read, "authorize_if_selected",
            return_value=(object(), cashier.current_session, "CAS"),
        ), patch.object(
            endpoint.source, "authorize_shared_handoff_scope",
            return_value=wrong_company,
        ), patch.object(endpoint, "_store", return_value=store), patch.object(
            endpoint, "_shared_projection"
        ) as project:
            with self.assertRaises(PermissionError):
                endpoint.read(cashier, {"appointment_number": "APT-1"}, "csrf")
        project.assert_not_called()

    def test_selected_read_unexpected_store_error_fails_closed(self):
        cashier = gateway("cashier@example.test")
        scope = {
            "user": "cashier@example.test", "role_code": "CAS",
            "site": "clinic.local", "company": "Clinic", "authorized": True,
        }
        store = Mock()
        store.read_shared_visit.side_effect = RuntimeError("private detail")
        with patch.object(endpoint.common, "begin"), patch.object(
            endpoint.production_read, "authorize_if_selected",
            return_value=(object(), cashier.current_session, "CAS"),
        ), patch.object(
            endpoint.source, "authorize_shared_handoff_scope", return_value=scope
        ), patch.object(endpoint, "_store", return_value=store):
            with self.assertRaises(PermissionError):
                endpoint.read(cashier, {"appointment_number": "APT-1"}, "csrf")


class CashierBillingHandoffEstimateTests(unittest.TestCase):
    def setUp(self):
        self.cashier = gateway("cashier@example.test")
        self.cashier.frappe.session.data = {}
        self.body = {"appointment_number": "APT-1"}
        self.scope = {
            "user": "cashier@example.test", "role_code": "CAS",
            "site": "clinic.local", "company": "Clinic", "authorized": True,
        }
        self.handoff = types.SimpleNamespace(
            site="clinic.local", company="Clinic", appointment_number="APT-1",
            recipient_user="Clinic", recipient_role_code="CAS_SHARED",
            rows=tuple(
                types.SimpleNamespace(
                    kind=kind, service_display=label, quantity=1,
                    billing_status_at_snapshot=status, state=state,
                    source_ref=f"private-{kind}",
                )
                for kind, label, status, state in (
                    ("consultation", "Consultation", None, "unknown"),
                    ("lab", "CBC", "Pending", "snapshot"),
                )
            ),
        )
        self.store = Mock()
        self.store.read_shared_visit.return_value = self.handoff
        self.selected = self.enterContext(patch.object(
            endpoint.production_read, "authorize_if_selected",
            return_value=(object(), self.cashier.current_session, "CAS"),
        ))
        self.recipient = self.enterContext(patch.object(
            endpoint.source, "authorize_shared_handoff_scope", return_value=self.scope,
        ))
        self.enterContext(patch.object(endpoint, "_store", return_value=self.store))
        self.price = Mock(return_value=((("5.00", "5.00"), ("0.50", "0.50")), "5.50"))
        self.review_price = Mock(return_value=((("7.00", "7.00"), ("2.00", "2.00")), "9.00", "Retail"))
        self.enterContext(patch.dict(sys.modules, {
            "clinic_ui.runtime.cashier_visit_review": types.SimpleNamespace(
                prepare_review=lambda *_: None, prices_match=lambda *_: False,
            ),
            "clinic_ui.runtime.cashier_estimate": types.SimpleNamespace(
                estimate_rows=self.price, review_invoice_rows=self.review_price,
            )
        }))

    def use_mixed_handoff(self):
        inputs = mixed_inputs()
        self.scope["site"] = self.cashier.site
        for facts in (*inputs, inputs[0]["catalogue"]):
            facts["site"] = self.cashier.site
        consultation = inputs[0]["sources"][1]
        consultation.update(source_ref="APT-1", state="unknown", billing_status=None)
        handoff = produce(*inputs)
        self.store.read_shared_visit.return_value = handoff
        self.store.read_shared_queue.return_value = ((handoff,), False)
        return handoff

    def test_mixed_read_and_queue_expose_exact_rows_without_private_or_price_fields(self):
        self.use_mixed_handoff()
        rows = [
            {"kind": "consultation", "service_display": "CBC", "quantity": 1,
             "billing_status_at_snapshot": None, "state": "unknown"},
            {"kind": "lab", "service_display": "CBC", "quantity": 1,
             "billing_status_at_snapshot": "Pending", "state": "snapshot"},
        ] + [
            {"kind": "medication", "service_display": "CBC", "quantity": quantity,
             "billing_status_at_snapshot": "Pending", "state": state, "stock_uom": "Tablet"}
            for quantity, state in ((2, "snapshot"), (1, "no_charge"))
        ]
        self.assertEqual(endpoint.read(self.cashier, self.body, "csrf"), {
            "state": "ready", "appointment_number": "APT-1", "rows": rows,
        })
        self.assertEqual(endpoint.queue(self.cashier, {}, "csrf"), {
            "state": "ready", "items": [{"appointment_number": "APT-1", "rows": rows}],
            "limit": 50, "truncated": False,
        })

    def test_mixed_estimate_and_preview_keep_no_charge_medication_in_order(self):
        handoff = self.use_mixed_handoff()
        pairs = (("500.00", "500.00"), ("20.00", "20.00"), ("10.00", "20.00"), ("0.00", "0.00"))
        for price, resolver, basis in (
            (endpoint.estimate, self.price, {}),
            (endpoint.preview, self.review_price, {"basis": "native_mapping"}),
        ):
            with self.subTest(endpoint=price.__name__):
                resolver.return_value = (pairs, "540.00", "Retail") if basis else (pairs, "540.00")
                self.assertEqual(price(self.cashier, self.body, "csrf"), {
                    "state": "ready", "appointment_number": "APT-1", "currency": "THB",
                    "grand_total": "540.00", **basis,
                    "rows": [
                        {"kind": "consultation", "service_display": "CBC", "quantity": 1,
                         "billing_status_at_snapshot": None, "state": "unknown",
                         "rate": "500.00", "amount": "500.00"},
                        {"kind": "lab", "service_display": "CBC", "quantity": 1,
                         "billing_status_at_snapshot": "Pending", "state": "snapshot",
                         "rate": "20.00", "amount": "20.00"},
                        {"kind": "medication", "service_display": "CBC", "quantity": 2,
                         "billing_status_at_snapshot": "Pending", "state": "snapshot",
                         "stock_uom": "Tablet", "rate": "10.00", "amount": "20.00"},
                        {"kind": "medication", "service_display": "CBC", "quantity": 1,
                         "billing_status_at_snapshot": "Pending", "state": "no_charge",
                         "stock_uom": "Tablet", "rate": "0.00", "amount": "0.00"},
                    ],
                })
                resolver.assert_called_once_with(self.cashier, handoff)

    def test_mixed_pricing_requires_exact_zero_only_for_no_charge_medication(self):
        self.use_mixed_handoff()
        priced = (("500.00", "500.00"), ("20.00", "20.00"), ("10.00", "20.00"))
        zero = ("0.00", "0.00")
        for price, resolver in (
            (endpoint.estimate, self.price),
            (endpoint.preview, self.review_price),
        ):
            suffix = ("Retail",) if price is endpoint.preview else ()
            for pair in (
                ("1.00", "1.00"), ("0.00", "1.00"), ("1.00", "0.00"),
                ("0.0", "0.00"), (0, 0), ["0.00", "0.00"], ("0.00",),
            ):
                with self.subTest(endpoint=price.__name__, pair=pair):
                    resolver.return_value = ((*priced, pair), "540.00", *suffix)
                    self.assertEqual(price(self.cashier, self.body, "csrf"), {"state": "unavailable"})
            for index in range(len(priced)):
                with self.subTest(endpoint=price.__name__, zero_row=index):
                    resolver.return_value = ((*priced[:index], zero, *priced[index + 1:], zero), "540.00", *suffix)
                    self.assertEqual(price(self.cashier, self.body, "csrf"), {"state": "unavailable"})
            with self.subTest(endpoint=price.__name__, zero_total=True):
                resolver.return_value = ((*priced, zero), "0.00")
                self.assertEqual(price(self.cashier, self.body, "csrf"), {"state": "unavailable"})

    def test_incomplete_mixed_rows_block_estimate_before_pricing(self):
        handoff = self.use_mixed_handoff()
        consultation, lab, medication, _ = handoff.rows
        for rows in (
            (replace(consultation, service_display=None), lab, medication),
            (replace(consultation, quantity=2), lab, medication),
            (replace(consultation, state="snapshot", billing_status_at_snapshot="Pending"), lab, medication),
            (lab, medication),
            (consultation, consultation, lab, medication),
            (consultation, replace(lab, state="unknown"), medication),
            (consultation, replace(lab, quantity=None), medication),
            (consultation, replace(lab, billing_status_at_snapshot="Invoiced"), medication),
            (consultation, lab, replace(medication, stock_uom=None)),
        ):
            with self.subTest(rows=rows):
                self.store.read_shared_visit.return_value = replace(handoff, rows=rows)
                self.assertEqual(endpoint.estimate(self.cashier, self.body, "csrf"), {"state": "unavailable"})
        self.price.assert_not_called()

    def test_complete_mixed_estimate_preserves_fractional_lab_quantity(self):
        handoff = self.use_mixed_handoff()
        consultation, lab, medication, _ = handoff.rows
        self.store.read_shared_visit.return_value = replace(
            handoff, rows=(consultation, replace(lab, quantity=0.5), medication),
        )
        self.price.return_value = (
            (("500.00", "500.00"), ("20.00", "10.00"), ("10.00", "20.00")), "530.00",
        )
        response = endpoint.estimate(self.cashier, self.body, "csrf")
        self.assertEqual(response["state"], "ready")
        self.assertEqual(response["rows"][1], {
            "kind": "lab", "service_display": "CBC", "quantity": 0.5,
            "billing_status_at_snapshot": "Pending", "state": "snapshot",
            "rate": "20.00", "amount": "10.00",
        })
        self.assertEqual(response["grand_total"], "530.00")

    def complete_mixed_handoff(self, *, lab_quantity=1):
        handoff = self.use_mixed_handoff()
        consultation, lab, medication, _ = handoff.rows
        complete = replace(
            handoff, rows=(consultation, replace(lab, quantity=lab_quantity), medication),
        )
        self.store.read_shared_visit.return_value = complete
        return complete

    def test_unknown_procedure_blocks_whole_visit_estimate_and_preview(self):
        procedure = types.SimpleNamespace(
            kind="procedure", service_display="ทำแผลที่แขน", quantity=1, billing_status_at_snapshot=None,
            state="unknown", source_ref="private-procedure",
        )
        self.handoff.rows += (procedure,)
        pairs = self.price.return_value[0] + (("3.00", "3.00"),)
        self.price.return_value = pairs, "8.50"
        self.review_price.return_value = pairs, "8.50", "Retail"
        self.assertEqual(endpoint.estimate(self.cashier, self.body, "csrf"), {"state": "unavailable"})
        self.assertEqual(endpoint.preview(self.cashier, self.body, "csrf"), {"state": "unavailable"})
        self.price.assert_not_called()
        self.review_price.assert_not_called()

    def test_mixed_preview_preserves_procedure_label_and_minimizes_fields(self):
        handoff = self.complete_mixed_handoff()
        procedure = replace(
            handoff.rows[1], kind="procedure", source_ref="private-procedure", service_display="ทำแผลที่แขน",
        )
        self.store.read_shared_visit.return_value = replace(handoff, rows=(*handoff.rows, procedure))
        self.review_price.return_value = (
            (("500.00", "500.00"), ("20.00", "20.00"), ("10.00", "20.00"), ("30.00", "30.00")),
            "570.00", "Retail",
        )
        response = endpoint.preview(self.cashier, self.body, "csrf")
        self.assertEqual(response["state"], "ready")
        self.assertEqual(response["grand_total"], "570.00")
        self.assertEqual([row["kind"] for row in response["rows"]], [
            "consultation", "lab", "medication", "procedure",
        ])
        self.assertEqual(response["rows"][-1], {
            "kind": "procedure", "service_display": "ทำแผลที่แขน", "quantity": 1,
            "billing_status_at_snapshot": "Pending", "state": "snapshot", "rate": "30.00", "amount": "30.00",
        })

    def test_issue_review_only_on_exact_native_preview(self):
        review = sys.modules["clinic_ui.runtime.cashier_visit_review"]
        evidence = types.SimpleNamespace(selling_price_list="Retail")
        review.prepare_review = Mock(return_value=(evidence, object(), "a" * 64))
        review.prices_match = Mock(side_effect=[False, True])
        self.assertNotIn("issue_review", endpoint.estimate(self.cashier, self.body, "csrf"))
        review.prepare_review.assert_not_called()
        self.assertNotIn("issue_review", endpoint.preview(self.cashier, self.body, "csrf"))
        result = endpoint.preview(self.cashier, self.body, "csrf")
        self.assertEqual(result.get("issue_review"), "a" * 64)
        review.prices_match.assert_called_with(evidence, *self.review_price.return_value[:2])

    def test_list_changed_between_preview_and_issue_review_with_equal_money(self):
        review = sys.modules["clinic_ui.runtime.cashier_visit_review"]
        evidence = types.SimpleNamespace(selling_price_list="Special")
        review.prepare_review = Mock(return_value=(evidence, object(), "a" * 64))
        review.prices_match = lambda *_: True
        result = endpoint.preview(self.cashier, self.body, "csrf")
        self.assertEqual(result["state"], "ready")
        self.assertNotIn("issue_review", result)
        self.assertNotIn("selling_price_list", result)

    def test_issue_only_passes_authorized_snapshot_and_review_to_writer(self):
        body = dict(self.body, issue_review="a" * 64)
        with patch.dict(sys.modules, {
            "clinic_ui.runtime.cashier_visit_issue": types.SimpleNamespace(
                issue_visit=Mock(return_value=("SI-1", "9.00")),
            ),
        }):
            from clinic_ui.runtime.cashier_visit_issue import issue_visit
            result = endpoint.issue(self.cashier, body, "csrf")
            self.assertEqual(result, dict(self.body, state="issued", invoice="SI-1",
                                          currency="THB", grand_total="9.00"))
            issue_visit.assert_called_once_with(self.cashier, self.handoff, "a" * 64)
            self.cashier.commit.assert_not_called()

    def test_issue_rejects_client_invoice_fields_or_unreviewed_request(self):
        body = dict(self.body, issue_review="a" * 64)
        for invalid in (self.body, dict(body, amount="1"), dict(body, customer="other"),
                        dict(body, issue_review=True), dict(body, issue_review="f" * 63)):
            with self.assertRaises(PermissionError):
                endpoint.issue(self.cashier, invalid, "csrf")
        self.cashier.csrf_token_valid.return_value = False
        with self.assertRaises(PermissionError):
            endpoint.issue(self.cashier, body, "bad")
        self.store.read_shared_visit.assert_not_called()

    def test_delegated_session_cannot_issue_or_reconcile(self):
        for key in ("audit_user", "impersonated_by"):
            self.cashier.frappe.session.data = {key: "other@example.test"}
            with self.assertRaises(PermissionError):
                endpoint._issue_handoff(self.cashier, dict(self.body, issue_review="a"*64), "csrf")
        self.store.read_shared_visit.assert_not_called()

    def test_issue_status_only_reconciles_same_authorized_visit_without_posting(self):
        review = sys.modules["clinic_ui.runtime.cashier_visit_review"]
        review.read_issue_status = Mock(side_effect=[None, ("SI-1", "9.00")])
        body = dict(self.body, issue_review="a" * 64)
        with self.assertRaises(PermissionError):
            endpoint.issue_status(self.cashier, dict(body, invoice="SI-1"), "csrf")
        review.read_issue_status.assert_not_called()
        self.assertEqual(endpoint.issue_status(self.cashier, body, "csrf"), {"state": "unavailable"})
        self.assertEqual(endpoint.issue_status(self.cashier, body, "csrf"), {
            **self.body, "state": "issued", "invoice": "SI-1", "currency": "THB", "grand_total": "9.00",
        })
        review.read_issue_status.assert_called_with(self.cashier, self.handoff, body["issue_review"])
        self.cashier.commit.assert_not_called()
        self.cashier.rollback.assert_not_called()

    def test_issue_failure_rolls_back_without_disclosing_details_or_replaying(self):
        writer = Mock(side_effect=RuntimeError("private"))
        self.cashier.respond_write.side_effect = lambda status, body: (status, body)
        with patch.dict(sys.modules, {
            "clinic_ui.runtime.cashier_visit_issue": types.SimpleNamespace(issue_visit=writer),
        }):
            result = endpoint.issue(self.cashier, dict(self.body, issue_review="a"*64), "csrf")
        self.assertEqual(result, (409, {"code": "WRITE_UNCERTAIN"}))
        writer.assert_called_once()
        self.cashier.rollback.assert_called_once()
        self.cashier.strip_message_channels.assert_called()

    def test_complete_mixed_snapshot_preview_returns_public_projection_with_native_basis(self):
        handoff = self.complete_mixed_handoff(lab_quantity=0.5)
        self.review_price.return_value = (
            (("500.00", "500.00"), ("20.00", "10.00"), ("10.00", "20.00")), "530.00", "Retail",
        )
        self.assertEqual(endpoint.preview(self.cashier, self.body, "csrf"), {
            "state": "ready", "basis": "native_mapping",
            "appointment_number": "APT-1", "currency": "THB",
            "rows": [
                {"kind": "consultation", "service_display": "CBC", "quantity": 1,
                 "billing_status_at_snapshot": None, "state": "unknown",
                 "rate": "500.00", "amount": "500.00"},
                {"kind": "lab", "service_display": "CBC", "quantity": 0.5,
                 "billing_status_at_snapshot": "Pending", "state": "snapshot",
                 "rate": "20.00", "amount": "10.00"},
                {"kind": "medication", "service_display": "CBC", "quantity": 2,
                 "billing_status_at_snapshot": "Pending", "state": "snapshot",
                 "stock_uom": "Tablet", "rate": "10.00", "amount": "20.00"},
            ],
            "grand_total": "530.00",
        })
        self.review_price.assert_called_once_with(self.cashier, handoff)
        self.price.assert_not_called()
        self.cashier.strip_message_channels.assert_called_once()

    def test_mixed_preview_blocks_incomplete_rows_before_mapping(self):
        handoff = self.use_mixed_handoff()
        consultation, lab, medication, no_charge = handoff.rows
        for rows in (
            (no_charge,),
            (replace(consultation, service_display=None), lab, medication),
            (replace(consultation, quantity=2), lab, medication),
            (replace(consultation, state="snapshot", billing_status_at_snapshot="Pending"), lab, medication),
            (lab, medication),
            (consultation, consultation, lab, medication),
            (consultation, replace(lab, state="unknown"), medication),
            (consultation, replace(lab, state="no_charge"), no_charge),
            (consultation, replace(lab, quantity=None), medication),
            (consultation, replace(lab, billing_status_at_snapshot="Invoiced"), medication),
            (consultation, lab, replace(medication, stock_uom=None)),
            (consultation, lab, replace(no_charge, billing_status_at_snapshot="Invoiced")),
            (consultation, lab, replace(medication, quantity=None)),
        ):
            with self.subTest(rows=rows):
                self.store.read_shared_visit.return_value = replace(handoff, rows=rows)
                self.assertEqual(endpoint.preview(self.cashier, self.body, "csrf"), {"state": "unavailable"})
        self.review_price.assert_not_called()
        self.price.assert_not_called()

    def test_mixed_preview_without_native_mapping_prices_is_unavailable(self):
        handoff = self.complete_mixed_handoff(lab_quantity=0.5)
        for result in (
            None,
            ((("500.00", "500.00"), ("20.00", "10.00")), "530.00", "Retail"),
            ((("500.00", "500.00"), ("20.00", "10.00"), ("10.00", "0.00")), "530.00", "Retail"),
        ):
            with self.subTest(result=result):
                self.review_price.return_value = result
                self.assertEqual(endpoint.preview(self.cashier, self.body, "csrf"), {
                    "state": "unavailable",
                })
        self.review_price.assert_called_with(self.cashier, handoff)
        self.price.assert_not_called()

    def test_estimate_returns_only_public_fields_in_exact_handoff_order(self):
        response = endpoint.estimate(self.cashier, self.body, "csrf")
        self.assertEqual(response, {
            "state": "ready", "appointment_number": "APT-1", "currency": "THB",
            "rows": [
                {"kind": "consultation", "service_display": "Consultation", "quantity": 1,
                 "billing_status_at_snapshot": None, "state": "unknown",
                 "rate": "5.00", "amount": "5.00"},
                {"kind": "lab", "service_display": "CBC", "quantity": 1,
                 "billing_status_at_snapshot": "Pending", "state": "snapshot",
                 "rate": "0.50", "amount": "0.50"},
            ],
            "grand_total": "5.50",
        })
        self.cashier.mark_no_store.assert_called_once()
        self.cashier.strip_message_channels.assert_called_once()
        self.cashier.csrf_token_valid.assert_called_once_with("csrf")
        self.selected.assert_called_once_with(
            self.cashier, frozenset({"CAS"}), begun=True, strict_selection=True
        )
        self.recipient.assert_called_once_with(self.cashier, "cashier@example.test")
        self.assertEqual(self.store.mock_calls, [
            unittest.mock.call.read_shared_visit(self.scope, "APT-1")
        ])
        self.price.assert_called_once_with(self.cashier, self.handoff)

    def test_pricing_rejects_bad_csrf_before_authorizing(self):
        self.cashier.csrf_token_valid.return_value = False
        for price in (endpoint.estimate, endpoint.preview):
            with self.subTest(endpoint=price.__name__), self.assertRaises(PermissionError):
                price(self.cashier, self.body, "bad")
        self.selected.assert_not_called()
        self.price.assert_not_called()
        self.review_price.assert_not_called()

    def test_estimate_rejects_price_or_scope_input(self):
        for extra in ("rate", "amount", "grand_total", "currency", "rows", "company"):
            with self.subTest(extra=extra), self.assertRaises(PermissionError):
                endpoint.estimate(self.cashier, {**self.body, extra: "injected"}, "csrf")
        self.selected.assert_not_called()
        self.price.assert_not_called()

    def test_estimate_requires_exact_appointment_number(self):
        for body in (None, {}, {"appointment_number": 1}, {"appointment_number": " APT-1"}):
            with self.subTest(body=body), self.assertRaises(PermissionError):
                endpoint.estimate(self.cashier, body, "csrf")
        self.selected.assert_not_called()
        self.price.assert_not_called()

    def test_pricing_rejects_wrong_workspace_before_lookup(self):
        doctor = gateway()
        self.selected.return_value = (object(), doctor.current_session, "DOC")
        for price in (endpoint.estimate, endpoint.preview):
            with self.subTest(endpoint=price.__name__), self.assertRaises(PermissionError):
                price(doctor, self.body, "csrf")
        self.recipient.assert_not_called()
        self.store.read_shared_visit.assert_not_called()
        self.price.assert_not_called()
        self.review_price.assert_not_called()

    def test_estimate_revalidates_company_and_exact_visit_before_pricing(self):
        for field, invalid in (
            ("company", "Other Clinic"), ("recipient_user", "Other Clinic"),
            ("site", "other.local"), ("appointment_number", "APT-2"),
            ("recipient_role_code", "CAS"),
        ):
            with self.subTest(field=field), self.assertRaises(PermissionError):
                self.store.read_shared_visit.return_value = types.SimpleNamespace(
                    **{**vars(self.handoff), field: invalid}
                )
                endpoint.estimate(self.cashier, self.body, "csrf")
        self.price.assert_not_called()

    def test_estimate_unavailable_for_missing_handoff(self):
        self.store.read_shared_visit.return_value = None
        self.assertEqual(endpoint.estimate(self.cashier, self.body, "csrf"), {
            "state": "unavailable"
        })
        self.price.assert_not_called()

    def test_estimate_returns_no_partial_rows_for_unsupported_or_malformed_prices(self):
        for result in (
            None, (), ((("1.00", "1.00"),), "1.00"),
            ((("1.00", "1.00"), ("2.00",)), "3.00"),
            ((("1.00", "1.00"), ("00.50", "2.00")), "3.00"),
            ((("1.00", "1.00"), ("+0.50", "2.00")), "3.00"),
            ((("1.00", "1.00"), ("0.00", "0.00")), "1.00"),
            ((("1.00", "1.00"), ("2.00", 4)), "5.00"),
            ((("1.00", "1.00"), ("2.00", "2.00")), "private detail"),
        ):
            with self.subTest(result=result):
                self.price.return_value = result
                self.assertEqual(endpoint.estimate(self.cashier, self.body, "csrf"), {
                    "state": "unavailable"
                })

    def test_estimate_rejects_unequal_rate_and_amount_for_quantity_one(self):
        self.price.return_value = ((("5.00", "5.00"), ("0.50", "1.00")), "6.00")
        self.assertEqual(endpoint.estimate(self.cashier, self.body, "csrf"), {
            "state": "unavailable"
        })

    def test_estimate_preserves_native_permission_denial(self):
        denied = PermissionError("framework denied")
        self.cashier.is_native_permission_denial.return_value = True
        self.price.side_effect = denied
        with self.assertRaises(PermissionError) as raised:
            endpoint.estimate(self.cashier, self.body, "csrf")
        self.assertIs(raised.exception, denied)
        self.cashier.strip_message_channels.assert_called_once()

    def test_estimate_strips_message_channels_on_unexpected_failure(self):
        self.cashier.is_native_permission_denial.return_value = False
        self.price.side_effect = RuntimeError("private detail")
        with self.assertRaisesRegex(PermissionError, "^denied$"):
            endpoint.estimate(self.cashier, self.body, "csrf")
        self.cashier.strip_message_channels.assert_called_once()

    def test_preview_returns_only_public_fields_with_native_mapping_prices(self):
        self.assertEqual(endpoint.preview(self.cashier, self.body, "csrf"), {
            "state": "ready", "basis": "native_mapping",
            "appointment_number": "APT-1", "currency": "THB",
            "rows": [
                {"kind": "consultation", "service_display": "Consultation", "quantity": 1,
                 "billing_status_at_snapshot": None, "state": "unknown",
                 "rate": "7.00", "amount": "7.00"},
                {"kind": "lab", "service_display": "CBC", "quantity": 1,
                 "billing_status_at_snapshot": "Pending", "state": "snapshot",
                 "rate": "2.00", "amount": "2.00"},
            ],
            "grand_total": "9.00",
        })
        self.assertEqual(self.store.mock_calls, [
            unittest.mock.call.read_shared_visit(self.scope, "APT-1")
        ])
        self.cashier.strip_message_channels.assert_called_once()
        self.review_price.assert_called_once_with(self.cashier, self.handoff)
        self.price.assert_not_called()

    def test_preview_unavailable_has_no_basis_or_prices(self):
        for result in (None, ((("7.00", "7.00"), ("2.00", "3.00")), "10.00", "Retail")):
            with self.subTest(result=result):
                self.review_price.return_value = result
                self.assertEqual(endpoint.preview(self.cashier, self.body, "csrf"), {
                    "state": "unavailable",
                })

    def test_preview_rejects_mismatched_company_before_native_mapping(self):
        self.handoff.company = "Other Clinic"
        with self.assertRaises(PermissionError):
            endpoint.preview(self.cashier, self.body, "csrf")
        self.review_price.assert_not_called()


if __name__ == "__main__":
    unittest.main()
