from dataclasses import replace
from datetime import date
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from .test_cashier_billing_handoff import inputs, produce, source_row
from .test_cashier_invoice_review_rows import InvoiceMappingFixture


def _handoff(*, shared=True, procedures=False, **overrides):
    source, producer, recipient = inputs()
    source.update(overrides)
    source["sources"] = [
        source_row(source_ref="APT", kind="consultation", item_ref="VISIT"),
        source_row(source_ref="SR", item_ref="LAB"),
    ]
    source["catalogue"].update(site=source["site"], company=source["company"], entries=[
        {"item_ref": code, "service_display": label, "source": "authorized_billing_catalogue"}
        for code, label in (("VISIT", "Visit"), ("LAB", "Lab"))
    ])
    if procedures:
        source.update(event="authorized_reprojection", native_submit_succeeded=False, reprojection_authorized=True)
        for ref, label in (("SR-2", "ทำแผลที่แขน"), ("SR-3", "Dressing change")):
            source["sources"].append(source_row(source_ref=ref, item_ref="LAB", kind="procedure"))
            source["catalogue"]["entries"].append({
                "item_ref": "LAB", "source_ref": ref, "service_display": label,
                "source": "authorized_billing_catalogue",
            })
    for row in source["sources"]:
        row["appointment_number"] = source["appointment_number"]
    producer.update(site=source["site"], company=source["company"],
                    assigned_appointment_number=source["appointment_number"])
    recipient.update(site=source["site"], company=source["company"])
    if shared:
        recipient.update(user=source["company"], role_code="CAS_SHARED")
    return produce(source, producer, recipient)


def _procedure_invoice(invoice, rate=42.50):
    lab = invoice.items[-1]
    for field in (
        "price_list_rate", "rate", "net_rate", "base_rate", "base_net_rate",
        "amount", "net_amount", "base_amount", "base_net_amount",
    ):
        setattr(lab, field, rate)
    invoice.items.extend(NS(**{**vars(lab), "reference_dn": ref}) for ref in ("SR-2", "SR-3"))
    invoice.update_stock = 0
    total = sum(item.amount for item in invoice.items)
    for field in (
        "grand_total", "net_total", "total", "base_grand_total", "base_net_total", "base_total",
        "rounded_total", "base_rounded_total",
    ):
        setattr(invoice, field, total)
    return invoice


class CashierVisitReviewTests(InvoiceMappingFixture, TestCase):
    def setUp(self):
        from clinic_ui.runtime import cashier_visit_review

        super().setUp()
        self.review = cashier_visit_review
        self.actor = "cashier@example.test"
        self.gateway.site = "marley-sit.local"
        self.gateway.frappe.session = Mock(user=self.actor)
        self.gateway.frappe.local = Mock(request=object())
        self.gateway.frappe.has_permission = Mock(return_value=True)
        self.gateway.map_cashier_invoice.side_effect = self.map_invoice
        self.handoff = _handoff()

    def map_invoice(self, **_values):
        self.mapped = self.accounted()
        return self.mapped

    def prepare(self, handoff=None):
        return self.review.prepare_review(self.gateway, self.handoff if handoff is None else handoff)

    def test_returns_exact_native_pair_and_review_bound_to_live_scope(self):
        evidence, document, token = self.prepare()
        self.assertIs(document, self.mapped)
        self.assertTrue(evidence.scope.matches(
            self.gateway, self.actor, self.gateway.site, "Clinic", self.gateway.frappe.local.request, self.db,
        ))
        self.assertRegex(token, r"\A[0-9a-f]{64}\Z")
        self.assertIsNone(document.name)
        self.assertEqual(self.db.transaction_writes, 0)
        self.db.commit.assert_not_called()
        self.db.sql.assert_not_called()

    def test_rejects_invalid_nonshared_and_cross_site_handoffs_before_mapping(self):
        for handoff in (
            _handoff(shared=False), _handoff(site="other.local"),
            replace(self.handoff, payload_fingerprint="0" * 64),
        ):
            with self.subTest(handoff=handoff.recipient_role_code, site=handoff.site):
                self.assertIsNone(self.prepare(handoff))
        self.gateway.map_cashier_invoice.assert_not_called()

    def test_rejects_missing_request_before_mapping(self):
        self.gateway.frappe.local.request = None
        self.assertIsNone(self.prepare())
        self.gateway.map_cashier_invoice.assert_not_called()

    def test_requires_each_native_permission_on_type_and_exact_document(self):
        def permission(doctype, *, ptype, user, doc=None, **_options):
            self.assertEqual((doctype, user), ("Sales Invoice", self.actor))
            if doc is not None:
                self.assertIs(doc, self.mapped)
            return (ptype, doc is not None) != denied

        self.gateway.frappe.has_permission.side_effect = permission
        for ptype in ("read", "create", "write", "submit"):
            for document_level in (False, True):
                denied = (ptype, document_level)
                with self.subTest(denied=denied):
                    self.assertIsNone(self.prepare())

    def test_digest_is_stable_across_request_and_document_identity(self):
        _, first, token = self.prepare()
        self.gateway.frappe.local.request = object()
        _, second, repeated = self.prepare()
        self.assertIsNot(first, second)
        self.assertEqual(token, repeated)

    def test_equal_prices_on_another_selling_list_require_new_review(self):
        evidence, _, token = self.prepare()
        other = replace(evidence, selling_price_list="Another list")
        self.assertNotEqual(token, self.review._fingerprint(self.handoff, other))

    def test_digest_changes_for_handoff_actor_and_native_line_account(self):
        _, _, token = self.prepare()
        self.assertNotEqual(token, self.prepare(_handoff(event_id="different-event"))[2])
        self.gateway.frappe.session.user = "another-cashier@example.test"
        self.assertNotEqual(token, self.prepare()[2])
        self.gateway.frappe.session.user = self.actor

        def account_changed(**kwargs):
            doc = self.map_invoice(**kwargs)
            doc.items[-1].income_account = "Another Lab Account - C"
            return doc

        self.gateway.map_cashier_invoice.side_effect = account_changed
        self.assertNotEqual(token, self.prepare()[2])

    def test_prices_match_only_exact_ordered_thb_preview(self):
        evidence, _, _ = self.prepare()
        prices = (("100.00", "100.00"), ("42.50", "42.50"))
        total = "142.50"
        match = self.review.prices_match
        self.assertTrue(match(evidence, prices, total))
        self.assertFalse(match(evidence, prices[::-1], total))
        self.assertFalse(match(evidence, prices[:1], total))
        self.assertFalse(match(evidence, (prices[0], ("42.51", "42.50")), total))
        self.assertFalse(match(evidence, prices, "142.51"))
        self.assertFalse(match(evidence, prices, "142.500"))
        self.assertFalse(match(evidence, prices, 142.50))
        self.assertFalse(match(replace(evidence, currency="USD"), prices, total))

    def test_same_item_distinct_requests_keep_two_references(self):
        self.gateway.map_cashier_invoice.side_effect = lambda **_: _procedure_invoice(self.accounted())
        evidence, invoice, _ = self.prepare(_handoff(procedures=True))
        mapped_lines = self.gateway.map_cashier_invoice.call_args.kwargs["lines"]
        self.assertEqual([
            (line["reference_dt"], line["reference_dn"], line["item_code"], line["qty"])
            for line in mapped_lines[1:]
        ], [("Service Request", ref, "LAB", 1) for ref in ("SR", "SR-2", "SR-3")])
        self.assertEqual(
            [(line.reference, line.qty, line.rate) for line in evidence.invoice_lines[1:]],
            [(ref, 1, 42.50) for ref in ("SR", "SR-2", "SR-3")],
        )
        self.assertEqual(evidence.grand_total, 227.50)
        self.assertEqual(invoice.update_stock, 0)
        self.assertIsNone(invoice.name)

        invoice.items.pop()  # A native merge cannot quietly omit a charge.
        self.gateway.map_cashier_invoice.side_effect = lambda **_: invoice
        self.assertIsNone(self.prepare(_handoff(procedures=True)))

    def test_missing_price_is_not_free(self):
        # Missing price on first procedure, after consultation and lab priced correctly.

        def query_prices(*args, **kwargs):
            return [] if self.db.get_values.call_count == 3 else self.query_prices(*args, **kwargs)

        self.db.get_values.side_effect = query_prices
        self.assertIsNone(self.prepare(_handoff(procedures=True)))
        self.assertEqual(self.db.get_values.call_count, 3)
        self.gateway.map_cashier_invoice.assert_not_called()

    def test_current_procedure_price_must_still_match_issue_review(self):
        from clinic_ui.runtime.cashier_posting_guard import PostingDenied
        from clinic_ui.runtime.cashier_visit_issue import issue_visit

        handoff = _handoff(procedures=True, appointment_number="APT")
        self.gateway.map_cashier_invoice.side_effect = lambda **_: _procedure_invoice(
            self.accounted(), self.rates["LAB"],
        )
        _, _, token = self.prepare(handoff)
        with patch.dict(self.rates, LAB=45):
            evidence, _, new_token = self.prepare(handoff)
            self.assertEqual(evidence.invoice_lines[-1].rate, 45)
            self.assertNotEqual(token, new_token)
            self.db.get_value.reset_mock()
            self.gateway.map_cashier_invoice.reset_mock()
            with self.assertRaises(PostingDenied):
                issue_visit(self.gateway, handoff, token)
        self.gateway.map_cashier_invoice.assert_called_once()
        self.assertNotIn("Patient Appointment", [call.args[0] for call in self.db.get_value.call_args_list])


class CashierVisitIssueStatusTests(InvoiceMappingFixture, TestCase):
    def setUp(self):
        from clinic_ui.runtime import cashier_visit_review

        super().setUp()
        self.review = cashier_visit_review
        self.actor = "cashier@example.test"
        self.gateway.site = "marley-sit.local"
        self.gateway.frappe.session = NS(user=self.actor)
        self.gateway.frappe.local = NS(request=object())
        self.gateway.frappe.has_permission = Mock(return_value=True)
        self.handoff = _handoff(appointment_number="APT")
        self.invoice = self.accounted()
        self.gateway.map_cashier_invoice.return_value = self.invoice
        self.gateway.map_cashier_invoice.side_effect = None
        _, _, self.token = self.review.prepare_review(self.gateway, self.handoff)
        self.gateway.map_cashier_invoice.reset_mock()
        vars(self.invoice).update(
            name="SI-1", owner=self.actor, docstatus=1, update_stock=0, is_return=0,
            return_against=None, posting_date=date(2026, 12, 17),
        )
        for idx, row in enumerate(self.invoice.items, 1):
            vars(row).update(
                doctype="Sales Invoice Item", name=f"SII-{idx}", parent="SI-1",
                parenttype="Sales Invoice", parentfield="items", idx=idx,
            )
        self.appointment = dict(name="APT", company="Clinic", patient="Patient", ref_sales_invoice="SI-1")
        self.db.get_value.side_effect = None
        self.db.get_value.return_value = self.appointment
        self.db.get_values.side_effect = None
        self.db.get_values.return_value = []
        self.gateway.frappe.get_doc = Mock(return_value=self.invoice)
        self.gateway.frappe.get_meta = Mock(side_effect=self.meta)
        self.gateway._fields_readable.return_value = True

    @staticmethod
    def meta(doctype):
        fields = {
            "Sales Invoice": {
                "items": NS(fieldname="items", fieldtype="Table", options="Sales Invoice Item"),
            },
            "Sales Invoice Item": {
                "reference_dt": NS(fieldname="reference_dt", fieldtype="Link", options="DocType"),
                "reference_dn": NS(fieldname="reference_dn", fieldtype="Dynamic Link", options="reference_dt"),
            },
        }[doctype]
        return NS(name=doctype, fields=list(fields.values()), get_field=fields.get,
                  get_masked_fields=lambda **_: [])

    def status(self, token=None):
        return self.review.read_issue_status(self.gateway, self.handoff, self.token if token is None else token)

    def test_returns_only_exact_submitted_invoice_and_total_without_mapping_or_writes(self):
        self.assertEqual(self.status(), ("SI-1", "142.50"))
        self.gateway.map_cashier_invoice.assert_not_called()
        self.db.sql.assert_not_called()
        self.db.commit.assert_not_called()
        self.assertEqual(self.db.transaction_writes, 0)

    def test_issue_status_after_lost_response_returns_original(self):
        from clinic_ui.runtime.cashier_estimate import _invoice_evidence_pair
        from clinic_ui.runtime.cashier_posting_guard import review_scope

        self.handoff = _handoff(appointment_number="APT", procedures=True)
        _procedure_invoice(self.invoice)
        for idx, row in enumerate(self.invoice.items[2:], 3):
            vars(row).update(name=f"SII-{idx}", idx=idx)
        scope = review_scope(
            gateway=self.gateway, actor=self.actor, site=self.gateway.site, company="Clinic",
            request=self.gateway.frappe.local.request, transaction=self.db,
        )
        evidence, _ = _invoice_evidence_pair(self.invoice, "2026-12-17", "227.50", False, scope)
        self.token = self.review._fingerprint(self.handoff, evidence)
        self.assertEqual(self.status(), ("SI-1", "227.50"))
        self.assertEqual(self.status(), ("SI-1", "227.50"))
        self.invoice.items[-1].reference_dn = "SR-2"
        changed, _ = _invoice_evidence_pair(self.invoice, "2026-12-17", "227.50", False, scope)
        self.assertIsNone(self.status(self.review._fingerprint(self.handoff, changed)))
        self.gateway.map_cashier_invoice.assert_not_called()
        self.db.sql.assert_not_called()
        self.db.commit.assert_not_called()
        self.assertEqual(self.db.transaction_writes, 0)

    def test_requires_native_read_on_header_and_children(self):
        for denied in ("Sales Invoice", "Sales Invoice Item"):
            with self.subTest(denied=denied):
                self.gateway.frappe.has_permission.side_effect = lambda doctype, **_: doctype != denied
                self.assertIsNone(self.status())

    def test_requires_field_read_on_header_and_children(self):
        for denied in ("Sales Invoice", "Sales Invoice Item"):
            with self.subTest(denied=denied):
                self.gateway._fields_readable.side_effect = lambda meta, *_a, **_kw: meta.name != denied
                self.assertIsNone(self.status())

    def test_rejects_other_owner_even_when_current_actor_has_read_and_review_token(self):
        self.invoice.owner = "different-cashier@example.test"
        self.assertIsNone(self.status())

    def test_rejects_draft_return_stock_or_scope_mismatch(self):
        for field, wrong in (
            ("docstatus", 0), ("is_return", 1), ("return_against", "SI-OTHER"),
            ("update_stock", 1), ("company", "Other Company"), ("patient", "Other Patient"),
            ("currency", "USD"),
        ):
            with self.subTest(field=field):
                old = getattr(self.invoice, field)
                setattr(self.invoice, field, wrong)
                self.assertIsNone(self.status())
                setattr(self.invoice, field, old)

    def test_rejects_wrong_appointment_and_token(self):
        self.assertIsNone(self.status("0" * 64))
        self.appointment["name"] = "apt"
        self.assertIsNone(self.status())

    def test_status_requires_the_reviewed_selling_list_even_if_amounts_match(self):
        self.invoice.selling_price_list = "Another list"
        self.assertIsNone(self.status())

    def test_rejects_price_and_source_drift_even_if_source_digest_is_recomputed(self):
        self.invoice.items[-1].rate = 43
        self.assertIsNone(self.status())
        self.invoice.items[-1].rate = 42.50
        self.invoice.items[-1].reference_dn = "OTHER-SR"
        # A valid-looking digest alone cannot attest source membership.
        from clinic_ui.runtime.cashier_posting_guard import review_scope
        from clinic_ui.runtime.cashier_estimate import _invoice_evidence_pair
        scope = review_scope(
            gateway=self.gateway, actor=self.actor, site=self.gateway.site, company="Clinic",
            request=self.gateway.frappe.local.request, transaction=self.db,
        )
        evidence, _ = _invoice_evidence_pair(self.invoice, "2026-12-17", "142.50", False, scope)
        self.assertIsNone(self.status(self.review._fingerprint(self.handoff, evidence)))

    def test_rejects_conflicting_invoice_reference(self):
        def conflicts(doctype, filters, fields, **_kwargs):
            if doctype == "Sales Invoice Item" and fields == ["name"] and all(
                clause in filters for clause in (
                    ["parent", "!=", "SI-1"],
                    ["reference_dt", "=", "Service Request"],
                    ["reference_dn", "in", ["SR"]],
                )
            ):
                return [{"name": "COMPETING-SII"}]
            return []

        self.db.get_values.side_effect = conflicts
        self.assertIsNone(self.status())
