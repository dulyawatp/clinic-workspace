from datetime import date, datetime
from decimal import Decimal
from sys import modules
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from clinic_ui.runtime import cashier_estimate as pricing
from clinic_ui.runtime import cashier_estimate_sources
from clinic_ui.runtime import cashier_posting_guard as guard

from .test_cashier_estimate import assert_price_query


class DateSubclass(date):
    pass


class StringSubclass(str):
    pass


class DateLookalike:
    def __str__(self):
        return "2026-12-17"


class InvoiceMappingFixture:
    stock_uoms = {"VISIT": "Unit", "LAB": "Unit"}
    rates = {"VISIT": 100, "LAB": 42.50}

    def setUp(self):
        self.handoff = NS(site="site", company="Clinic", rows=(
            NS(kind="consultation", item_ref="VISIT", source_ref="APT", quantity=1, service_display="Visit"),
            NS(kind="lab", item_ref="LAB", source_ref="SR", quantity=1, service_display="Lab"),
        ))
        self.db = Mock(transaction_writes=0)
        self.db.rollback.side_effect = lambda *, save_point: setattr(self.db, "transaction_writes", 0)
        self.db.get_value.side_effect = self.get_value
        self.db.get_values.side_effect = self.query_prices
        self.db.sql.side_effect = AssertionError("cashier pricing must not call raw SQL")
        self.gateway = Mock(frappe=NS(
            db=self.db, _dict=dict, utils=NS(nowdate=lambda: "2026-12-17"),
            get_doc=lambda _doctype, name: NS(name=name), has_permission=lambda *_a, **_kw: True,
            only_has_select_perm=lambda _doctype: False,
        ))
        self.gateway.cashier_default_selling_price_list.return_value = "Retail"
        self.enterContext(patch.dict(modules, {"erpnext.accounts.party": NS(
            set_price_list=lambda details, _party, _party_type, given, **_: details.update(selling_price_list=given),
        )}))
        self.gateway.map_cashier_invoice.side_effect = lambda **_: self.draft()
        self.sources = self.enterContext(patch.object(
            pricing, "_sources", return_value=("Patient", "Buyer", 100, "Doctor"),
        ))
        self.enterContext(patch.object(pricing, "_native_rate", side_effect=lambda ctx, code:
            self.rates[code]))
        self.calculate = self.enterContext(patch.object(pricing, "_calculate"))

    def query_prices(self, doctype, filters, fields, **options):
        code = assert_price_query(self, doctype, filters, fields, options, self.stock_uoms)
        return [NS(item_code=code, price_list="Retail", currency="THB", customer="", batch_no="", supplier="",
                   price_list_rate=self.rates[code], packing_unit=1, uom=self.stock_uoms[code])]

    def get_value(self, doctype, name, *_args, **_options):
        if doctype == "Company":
            return "THB"
        if doctype == "Price List":
            return NS(name="Retail", enabled=1, selling=1, price_not_uom_dependent=0, currency="THB")
        if doctype == "UOM":
            return NS(name=name, enabled=1, must_be_whole_number=0)
        return NS(name=name, item_code=name, disabled=0, is_sales_item=1, is_stock_item=int(name == "MED"),
                  stock_uom=self.stock_uoms[name])

    def draft(self):
        items = [
            NS(reference_dt=dt, reference_dn=ref, item_code=code, qty=1, rate=rate,
               price_list_rate=rate, amount=rate, net_rate=rate, net_amount=rate,
               base_rate=rate, base_amount=rate, base_net_rate=rate, base_net_amount=rate,
               uom="Unit", stock_uom="Unit", conversion_factor=1, pricing_rules="[]")
            for dt, ref, code, rate in (
                ("Patient Appointment", "APT", "VISIT", 100), ("Service Request", "SR", "LAB", 42.50),
            )
        ]
        return NS(
            doctype="Sales Invoice", is_new=lambda: True, name=None, docstatus=0,
            company="Clinic", patient="Patient", customer="Buyer", posting_date="2026-12-17",
            currency="THB", selling_price_list="Retail", price_list_currency="THB",
            conversion_rate=1, plc_conversion_rate=1, items=items, taxes=[], advances=[], payments=[],
            grand_total=142.50, total=142.50, net_total=142.50,
            base_grand_total=142.50, base_total=142.50, base_net_total=142.50,
            rounded_total=142.50, base_rounded_total=142.50, rounding_adjustment=0,
        )

    def accounted(self, parent_cost_center=None):
        draft = self.draft()
        draft.debit_to = "Debtors - C"
        draft.cost_center = parent_cost_center
        for item, (income, center) in zip(
            draft.items, (("Consult - C", "Main - C"), ("Lab - C", "Main - C")),
        ):
            item.income_account, item.cost_center = income, center
        return draft


class InvoiceReviewRowsTests(InvoiceMappingFixture, TestCase):
    def review(self):
        return pricing.review_invoice_rows(self.gateway, self.handoff)

    def test_native_draft_returns_immutable_prices_in_source_order(self):
        self.assertEqual(self.review(), ((("100.00", "100.00"), ("42.50", "42.50")), "142.50", "Retail"))
        args = self.gateway.map_cashier_invoice.call_args.kwargs.copy()
        lines = args.pop("lines")
        self.assertEqual(args, dict(company="Clinic", patient="Patient", customer="Buyer",
                                    today="2026-12-17", price_list="Retail"))
        self.assertEqual([(line["reference_dt"], line["reference_dn"], line["item_code"],
                           line["qty"], line["rate"], line["practitioner"]) for line in lines],
                         [("Patient Appointment", "APT", "VISIT", 1, 100, "Doctor"),
                          ("Service Request", "SR", "LAB", 1, 42.50, "Doctor")])
        self.calculate.assert_not_called()
        self.gateway.new_cashier_estimate.assert_not_called()
        self.db.commit.assert_not_called()
        point = self.db.savepoint.call_args.args[0]
        self.db.rollback.assert_called_once_with(save_point=point)
        self.db.release_savepoint.assert_called_once_with(point)

    def test_unpriced_authorized_visit_never_reaches_mapper(self):
        self.sources.return_value = ("Patient", "Buyer", 101, "Doctor")
        self.assertIsNone(self.review())
        self.gateway.map_cashier_invoice.assert_not_called()

    def test_review_rejects_invalid_or_changed_native_posting_dates(self):
        for value in (
            date(2026, 12, 18), datetime(2026, 12, 17), DateSubclass(2026, 12, 17),
            StringSubclass("2026-12-17"), DateLookalike(), "20261217",
            "2026-W51-4", "2026-02-30", " 2026-12-17", "", None,
        ):
            with self.subTest(value=value):
                draft = self.draft()
                draft.posting_date = value
                self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
                self.assertIsNone(self.review())

    def test_review_rejects_missing_native_posting_date(self):
        draft = self.draft()
        del draft.posting_date
        self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
        self.assertIsNone(self.review())

    def test_service_review_preserves_header_conversion_rate_compatibility(self):
        draft = self.draft()
        draft.conversion_rate = draft.plc_conversion_rate = True
        self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
        self.assertEqual(self.review(), ((("100.00", "100.00"), ("42.50", "42.50")), "142.50", "Retail"))

    def test_rejects_rebound_or_adjusted_invoices_and_divergent_totals(self):
        for key, value in (
            ("doctype", "Quotation"), ("docstatus", 1), ("name", "SINV-1"), ("is_new", lambda: False),
            ("patient", "Other"), ("company", "Other"), ("customer", "Other"),
            ("posting_date", "2026-12-18"), ("currency", "USD"), ("selling_price_list", "Other"),
            ("price_list_currency", "USD"), ("conversion_rate", 2), ("plc_conversion_rate", 2),
            ("taxes", [NS()]), ("advances", [NS()]), ("payments", [NS()]), ("is_return", 1),
            ("additional_discount_percentage", 1), ("discount_amount", 1), ("base_discount_amount", 1),
            ("write_off_amount", 1), ("rounding_adjustment", 0.50), ("rounded_total", 143),
            ("grand_total", None), ("total", 1), ("net_total", 1),
            ("base_grand_total", 1), ("base_total", 1), ("base_net_total", 1),
        ):
            with self.subTest(key=key):
                draft = self.draft()
                setattr(draft, key, value)
                self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
                self.assertIsNone(self.review())

    def test_rejects_missing_or_reordered_native_items(self):
        for change in (list.reverse, list.pop):
            draft = self.draft()
            change(draft.items)
            self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
            self.assertIsNone(self.review())

    def test_rejects_changed_native_items(self):
        for key, value in (
            ("reference_dt", "Patient Appointment"), ("reference_dn", "Other"), ("item_code", "VISIT"),
            ("qty", 2), ("rate", 42.501), ("amount", 42.501), ("net_amount", 40), ("base_amount", 40),
            ("base_net_amount", 40), ("discount_percentage", 1), ("discount_amount", 1),
            ("margin_rate_or_amount", 1), ("is_free_item", 1), ("pricing_rules", '["SALE"]'),
        ):
            with self.subTest(key=key):
                draft = self.draft()
                setattr(draft.items[1], key, value)
                self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
                self.assertIsNone(self.review())

    def test_mapper_cannot_rebind_expected_input_line(self):
        def change_source(**args):
            args["lines"][0]["reference_dn"] = "Other"
            draft = self.draft()
            draft.items[0].reference_dn = "Other"
            return draft
        self.gateway.map_cashier_invoice.side_effect = change_source
        self.assertIsNone(self.review())

    def test_native_write_discards_review_and_rolls_back(self):
        def write(**_):
            self.db.transaction_writes += 1
            return self.draft()
        self.gateway.map_cashier_invoice.side_effect = write
        self.assertIsNone(self.review())
        self.db.rollback.assert_called_once()
        self.db.release_savepoint.assert_called_once()
        self.db.commit.assert_not_called()

    def test_mapper_exception_rolls_back_without_commit(self):
        self.gateway.map_cashier_invoice.side_effect = RuntimeError("mapping failed")
        with self.assertRaisesRegex(RuntimeError, "mapping failed"):
            self.review()
        self.db.rollback.assert_called_once()
        self.db.release_savepoint.assert_called_once()
        self.db.commit.assert_not_called()


class MixedInvoiceMappingFixture(InvoiceMappingFixture):
    stock_uoms = {"VISIT": "Visit", "LAB": "Test", "MED": "Tablet"}
    rates = {"VISIT": 500, "LAB": 20, "MED": 10}

    def setUp(self):
        super().setUp()
        self.handoff.rows[1].quantity = 0.5
        self.handoff.rows += (
            NS(kind="medication", item_ref="MED", source_ref="MR-1", quantity=2,
               service_display="Medicine", state="snapshot", stock_uom="Tablet"),
            NS(kind="medication", item_ref="MED", source_ref="MR-2", quantity=1,
               service_display="Medicine", state="snapshot", stock_uom="Tablet"),
        )
        self.enterContext(patch.object(
            cashier_estimate_sources, "resolve_estimate_sources",
            return_value=("Patient", "Buyer", 500, "Doctor"),
        ))

    def draft(self):
        draft = super().draft()
        draft.items = [
            NS(reference_dt=dt, reference_dn=ref, item_code=code, qty=qty, rate=rate, amount=amount,
               price_list_rate=rate, net_rate=rate, base_rate=rate, base_net_rate=rate,
               net_amount=amount, base_amount=amount, base_net_amount=amount,
               uom=self.stock_uoms[code], stock_uom=self.stock_uoms[code], stock_qty=qty,
               conversion_factor=1, pricing_rules="[]")
            for dt, ref, code, qty, rate, amount in (
                ("Patient Appointment", "APT", "VISIT", 1, 500, 500),
                ("Service Request", "SR", "LAB", 0.5, 20, 10),
                ("Medication Request", "MR-1", "MED", 2, 10, 20),
                ("Medication Request", "MR-2", "MED", 1, 10, 10),
            )
        ]
        draft.update_stock = 0
        draft.grand_total = draft.total = draft.net_total = 540
        draft.base_grand_total = draft.base_total = draft.base_net_total = 540
        draft.rounded_total = draft.base_rounded_total = 540
        return draft

    def accounted(self, parent_cost_center=None):
        draft = self.draft()
        draft.debit_to = "Debtors - C"
        draft.cost_center = parent_cost_center
        for item, (income, center) in zip(
            draft.items,
            (("Consult - C", "Main - C"), ("Lab - C", "Main - C"),
             ("Med - C", "Main - C"), ("Med - C", "Main - C")),
        ):
            item.income_account, item.cost_center = income, center
        return draft


class MixedInvoiceReviewRowsTests(MixedInvoiceMappingFixture, TestCase):
    def review(self):
        return pricing.review_invoice_rows(self.gateway, self.handoff)

    def test_mixed_review_returns_immutable_native_prices_in_exact_source_order(self):
        self.assertEqual(self.review(), (
            (("500.00", "500.00"), ("20.00", "10.00"), ("10.00", "20.00"), ("10.00", "10.00")),
            "540.00", "Retail",
        ))
        lines = self.gateway.map_cashier_invoice.call_args.kwargs["lines"]
        self.assertEqual(
            [(line["reference_dt"], line["reference_dn"], line["item_code"], line["qty"]) for line in lines],
            [("Patient Appointment", "APT", "VISIT", 1), ("Service Request", "SR", "LAB", 0.5),
             ("Medication Request", "MR-1", "MED", 2), ("Medication Request", "MR-2", "MED", 1)],
        )
        self.sources.assert_not_called()
        self.calculate.assert_not_called()
        self.gateway.new_cashier_estimate.assert_not_called()
        self.db.commit.assert_not_called()
        self.db.savepoint.assert_called_once_with("clinic_cashier_invoice_review")
        self.db.rollback.assert_called_once_with(save_point="clinic_cashier_invoice_review")
        self.db.release_savepoint.assert_called_once_with("clinic_cashier_invoice_review")

    def assert_rejects_mapped_draft(self, draft):
        self.gateway.map_cashier_invoice.reset_mock()
        self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
        self.assertIsNone(self.review())
        self.gateway.map_cashier_invoice.assert_called_once()
        self.gateway.new_cashier_estimate.assert_not_called()

    def test_native_selling_rate_for_nonbillable_medication_blocks_preview_without_mutation(self):
        self.handoff.rows[2].state = "no_charge"
        for flag in (0, 1):
            with self.subTest(is_free_item=flag):
                draft = self.draft()
                draft.items[2].is_free_item = flag
                self.assert_rejects_mapped_draft(draft)
                self.assertEqual(draft.items[2].is_free_item, flag)
                self.assertEqual((draft.items[2].rate, draft.items[2].amount, draft.grand_total), (10, 20, 540))

    def test_explicit_free_review_requires_exact_native_zero_line_and_full_total(self):
        self.handoff.rows[2].state = "no_charge"
        draft = self.draft()
        free = draft.items[2]
        free.is_free_item = 1
        fields = ("rate", "price_list_rate", "net_rate", "base_rate", "base_net_rate",
                  "amount", "net_amount", "base_amount", "base_net_amount")
        for key in fields:
            setattr(free, key, 0)
        for key in ("total", "net_total", "base_total", "base_net_total", "grand_total",
                    "base_grand_total", "rounded_total", "base_rounded_total"):
            setattr(draft, key, 520)
        self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
        self.assertEqual(self.review(), (
            (("500.00", "500.00"), ("20.00", "10.00"), ("0.00", "0.00"), ("10.00", "10.00")),
            "520.00", "Retail",
        ))
        for key in fields:
            with self.subTest(field=key), patch.object(free, key, 1):
                self.assertIsNone(self.review())
        for key in ("mapped_additional_discount_amount", "distributed_discount_amount"):
            with self.subTest(field=key), patch.object(draft.items[3], key, 1, create=True):
                self.assertIsNone(self.review())
        free.is_free_item = 0
        self.assertIsNone(self.review())

    def test_mixed_review_rejects_swapped_or_merged_medication_references(self):
        draft = self.draft()
        draft.items[2].reference_dn, draft.items[3].reference_dn = "MR-2", "MR-1"
        self.assert_rejects_mapped_draft(draft)
        draft = self.draft()
        draft.items.pop()
        draft.items[2].qty = 3
        item = draft.items[2]
        item.amount = item.net_amount = item.base_amount = item.base_net_amount = 30
        self.assert_rejects_mapped_draft(draft)

    def test_mixed_review_rejects_mapper_rebinding_input_copy(self):
        def rebind(**args):
            args["lines"][2]["reference_dn"] = "Other-MR"
            draft = self.draft()
            draft.items[2].reference_dn = "Other-MR"
            return draft
        self.gateway.map_cashier_invoice.side_effect = rebind
        self.assertIsNone(self.review())
        self.gateway.map_cashier_invoice.assert_called_once()

    def test_mixed_review_rejects_quantity_uom_and_amount_drift(self):
        for key, value in (
            ("qty", 0.6), ("qty", 0), ("uom", "Box"), ("stock_uom", "Box"), ("conversion_factor", 2),
            ("conversion_factor", True),
            ("rate", Decimal("20.001")), ("amount", Decimal("10.001")), ("net_amount", 9),
            ("base_amount", 9), ("base_net_amount", 9), ("discount_amount", 1), ("pricing_rules", '["SALE"]'),
        ):
            with self.subTest(key=key, value=value):
                draft = self.draft()
                setattr(draft.items[1], key, value)
                self.assert_rejects_mapped_draft(draft)
        draft = self.draft()
        draft.items[3].qty = True
        self.assert_rejects_mapped_draft(draft)

    def test_mixed_review_rejects_missing_or_noninteger_zero_update_stock(self):
        for value in (1, False, 0.0, "0", None):
            with self.subTest(value=value):
                draft = self.draft()
                draft.update_stock = value
                self.assert_rejects_mapped_draft(draft)
        draft = self.draft()
        del draft.update_stock
        self.assert_rejects_mapped_draft(draft)

    def test_mixed_review_rejects_boolean_header_conversion_rates(self):
        for key in ("conversion_rate", "plc_conversion_rate"):
            with self.subTest(key=key):
                draft = self.draft()
                setattr(draft, key, True)
                self.assert_rejects_mapped_draft(draft)

    def test_mixed_review_rejects_consistent_but_wrong_header_totals(self):
        draft = self.draft()
        draft.grand_total = draft.total = draft.net_total = 541
        draft.base_grand_total = draft.base_total = draft.base_net_total = 541
        draft.rounded_total = draft.base_rounded_total = 541
        self.assert_rejects_mapped_draft(draft)

    def test_mixed_review_rejects_native_rounding(self):
        draft = self.draft()
        draft.base_rounding_adjustment = Decimal("0.01")
        self.assert_rejects_mapped_draft(draft)
        draft = self.draft()
        draft.rounded_total = 541
        self.assert_rejects_mapped_draft(draft)

    def test_mixed_review_rejects_fractional_cent_product_rounded_by_mapper(self):
        self.handoff.rows[1].quantity = Decimal("0.5001")
        draft = self.draft()
        draft.items[1].qty = Decimal("0.5001")
        self.assert_rejects_mapped_draft(draft)

    def test_mixed_review_rejects_dirty_entry_before_savepoint(self):
        self.db.transaction_writes = 1
        with patch.object(cashier_estimate_sources, "resolve_estimate_sources") as sources:
            self.assertIsNone(self.review())
        sources.assert_not_called()
        self.db.savepoint.assert_not_called()
        self.db.rollback.assert_not_called()
        self.db.release_savepoint.assert_not_called()
        self.gateway.map_cashier_invoice.assert_not_called()
        self.assertEqual(self.db.transaction_writes, 1)

    def test_mixed_review_discards_writes_and_rolls_back_without_retry(self):
        def write(**_):
            self.db.transaction_writes += 1
            return self.draft()
        self.gateway.map_cashier_invoice.side_effect = write
        self.assertIsNone(self.review())
        self.gateway.map_cashier_invoice.assert_called_once()
        self.db.rollback.assert_called_once()
        self.db.release_savepoint.assert_called_once()
        self.db.commit.assert_not_called()

    def test_mixed_mapper_failure_rolls_back_without_retry(self):
        self.gateway.map_cashier_invoice.side_effect = RuntimeError("mapping failed")
        with self.assertRaisesRegex(RuntimeError, "mapping failed"):
            self.review()
        self.gateway.map_cashier_invoice.assert_called_once()
        self.db.rollback.assert_called_once()
        self.db.release_savepoint.assert_called_once()
        self.db.commit.assert_not_called()

    def test_mixed_cleanup_failures_do_not_return_prices_or_retry(self):
        for step in ("rollback", "release_savepoint"):
            with self.subTest(step=step):
                self.db.reset_mock()
                self.gateway.map_cashier_invoice.reset_mock()
                with patch.object(self.db, step, side_effect=RuntimeError(f"{step} failed")) as cleanup:
                    with self.assertRaisesRegex(RuntimeError, f"{step} failed"):
                        self.review()
                cleanup.assert_called_once()
                self.gateway.map_cashier_invoice.assert_called_once()
                self.db.commit.assert_not_called()


class MappedEvidenceTests(InvoiceReviewRowsTests):
    def setUp(self):
        super().setUp()
        self.gateway.new_cashier_estimate.return_value = self.draft()
        self.scope = guard.review_scope(
            gateway=self.gateway, actor="cashier@example.test", site="site",
            company="Clinic", request=NS(), transaction=NS(),
        )

    def evidence(self, **kwargs):
        return pricing.mapped_evidence(self.gateway, self.handoff, scope=kwargs.get("scope", self.scope))

    def test_private_pair_keeps_exact_native_document_without_changing_review_results(self):
        draft = self.accounted()
        self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
        evidence, document = pricing._mapped_issue_pair(self.gateway, self.handoff, scope=self.scope)
        self.assertIs(document, draft)
        self.assertIs(evidence.scope, self.scope)
        self.gateway.map_cashier_invoice.assert_called_once()
        self.assertEqual(self.evidence(), evidence)
        self.assertEqual(self.review(), ((("100.00", "100.00"), ("42.50", "42.50")), "142.50", "Retail"))

    def test_native_accounts_and_ordered_lines_become_exact_evidence(self):
        self.gateway.map_cashier_invoice.side_effect = lambda **_: self.accounted()
        evidence = self.evidence()
        self.assertIsInstance(evidence, guard.ReviewedPosting)
        self.assertEqual(
            (evidence.appointment, evidence.customer, evidence.patient, evidence.company,
             evidence.currency, evidence.debit_to, evidence.cost_center, evidence.posting_date),
            ("APT", "Buyer", "Patient", "Clinic", "THB", "Debtors - C", None, "2026-12-17"),
        )
        self.assertIs(evidence.scope, self.scope)
        self.assertEqual(evidence.invoice_lines, (
            guard.ReviewedLine("VISIT", "Patient Appointment", "APT",
                               Decimal("1"), Decimal("100.00"), Decimal("100.00"), "Consult - C", "Main - C"),
            guard.ReviewedLine("LAB", "Service Request", "SR",
                               Decimal("1"), Decimal("42.50"), Decimal("42.50"), "Lab - C", "Main - C"),
        ))
        self.assertEqual(evidence.grand_total, Decimal("142.50"))
        self.assertIsInstance(evidence.grand_total, Decimal)
        self.calculate.assert_not_called()
        self.db.commit.assert_not_called()
        self.db.rollback.assert_called_once()

    def test_optional_parent_cost_center_is_preserved_exactly(self):
        for parent in (None, ""):
            with self.subTest(parent=parent):
                self.gateway.map_cashier_invoice.side_effect = lambda **_: self.accounted(parent)
                self.assertEqual(self.evidence().cost_center, parent)
        for parent in ("   ", 0, ["Main - C"]):
            with self.subTest(parent=parent):
                self.gateway.map_cashier_invoice.side_effect = lambda **_: self.accounted(parent)
                self.assertIsNone(self.evidence())

    def test_native_date_becomes_canonical_iso_evidence(self):
        draft = self.accounted()
        draft.posting_date = date(2026, 12, 17)
        self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
        posting_date = self.evidence().posting_date
        self.assertIs(type(posting_date), str)
        self.assertEqual(posting_date, "2026-12-17")

    def test_same_company_handoff_from_another_site_cannot_supply_posting_evidence(self):
        self.gateway.map_cashier_invoice.side_effect = lambda **_: self.accounted()
        self.handoff.site = "other-site"
        self.assertIsNone(self.evidence())
        self.gateway.map_cashier_invoice.assert_not_called()

    def test_foreign_or_missing_scope_never_maps(self):
        for scope in (
            None,
            object(),
            guard.review_scope(gateway=Mock(), actor="cashier@example.test", site="site",
                               company="Clinic", request=NS(), transaction=NS()),
            guard.review_scope(gateway=self.gateway, actor="cashier@example.test", site="site",
                               company="Other", request=NS(), transaction=NS()),
        ):
            with self.subTest(scope=scope):
                self.assertIsNone(self.evidence(scope=scope))
        self.gateway.map_cashier_invoice.assert_not_called()

    def test_reordered_or_missing_native_accounts_are_not_evidenced(self):
        self.gateway.map_cashier_invoice.side_effect = lambda **_: self.accounted()
        self.assertIsNotNone(self.evidence())
        for change in (
            lambda draft: draft.items.reverse(),
            lambda draft: setattr(draft, "debit_to", ""),
            lambda draft: delattr(draft, "debit_to"),
            lambda draft: delattr(draft, "cost_center"),
            lambda draft: setattr(draft.items[1], "income_account", ""),
            lambda draft: delattr(draft.items[1], "income_account"),
            lambda draft: setattr(draft.items[0], "cost_center", ""),
            lambda draft: delattr(draft.items[0], "cost_center"),
            lambda draft: setattr(draft.items[0], "cost_center", None),
            lambda draft: setattr(draft.items[0], "income_account", 7),
            lambda draft: setattr(draft, "grand_total", None),
        ):
            draft = self.accounted()
            change(draft)
            self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
            self.assertIsNone(self.evidence())

    def test_native_write_or_mapper_failure_rolls_back_without_evidence(self):
        def write(**_):
            self.db.transaction_writes += 1
            return self.accounted()
        self.gateway.map_cashier_invoice.side_effect = write
        self.assertIsNone(self.evidence())
        self.db.rollback.assert_called_once()
        self.db.release_savepoint.assert_called_once()
        self.db.commit.assert_not_called()

        self.db.reset_mock()
        self.gateway.map_cashier_invoice.side_effect = RuntimeError("mapping failed")
        with self.assertRaisesRegex(RuntimeError, "mapping failed"):
            self.evidence()
        self.db.rollback.assert_called_once()
        self.db.release_savepoint.assert_called_once()
        self.db.commit.assert_not_called()

    def test_estimate_contract_is_unchanged_without_accounts(self):
        self.assertEqual(pricing.estimate_rows(self.gateway, self.handoff),
                         ((("100.00", "100.00"), ("42.50", "42.50")), "142.50"))
        self.assertEqual(self.review(), ((("100.00", "100.00"), ("42.50", "42.50")), "142.50", "Retail"))
        self.assertIsNone(self.evidence())


class MixedMappedEvidenceTests(MixedInvoiceMappingFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.scope = guard.review_scope(
            gateway=self.gateway, actor="cashier@example.test", site="site",
            company="Clinic", request=NS(), transaction=NS(),
        )
        self.gateway.map_cashier_invoice.side_effect = lambda **_: self.accounted()

    def evidence(self):
        return pricing.mapped_evidence(self.gateway, self.handoff, scope=self.scope)

    def assert_rejects_evidence(self, draft):
        self.gateway.map_cashier_invoice.reset_mock()
        self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
        self.assertIsNone(self.evidence())
        self.gateway.map_cashier_invoice.assert_called_once()
        self.gateway.new_cashier_estimate.assert_not_called()
        self.calculate.assert_not_called()
        self.db.commit.assert_not_called()

    def test_mixed_no_charge_sibling_blocks_issue_evidence_before_mapping(self):
        self.handoff.rows[2].state = "no_charge"
        self.assertIsNone(self.evidence())
        self.gateway.map_cashier_invoice.assert_not_called()
        self.db.commit.assert_not_called()

    def test_mixed_procedure_review_and_issue_evidence_use_estimate_resolver(self):
        self.handoff.rows += (
            NS(kind="procedure", item_ref="LAB", source_ref="SR-2", quantity=1,
               service_display="ทำแผลที่แขน", state="snapshot", billing_status_at_snapshot="Pending"),
        )
        draft = self.accounted()
        procedure = NS(**vars(draft.items[1]))
        procedure.reference_dn = "SR-2"
        procedure.qty = procedure.stock_qty = 1
        procedure.amount = procedure.net_amount = procedure.base_amount = procedure.base_net_amount = 20
        draft.items.append(procedure)
        for field in (
            "grand_total", "net_total", "total", "base_grand_total", "base_net_total", "base_total",
            "rounded_total", "base_rounded_total",
        ):
            setattr(draft, field, 560)
        self.gateway.map_cashier_invoice.side_effect = lambda **_: draft

        with patch.object(cashier_estimate_sources, "resolve_estimate_sources",
                          wraps=cashier_estimate_sources.resolve_estimate_sources) as resolve:
            self.assertEqual(pricing.review_invoice_rows(self.gateway, self.handoff), (
                (("500.00", "500.00"), ("20.00", "10.00"), ("10.00", "20.00"), ("10.00", "10.00"),
                 ("20.00", "20.00")),
                "560.00", "Retail",
            ))
            resolve.assert_called_once_with(self.gateway, self.handoff)
            resolve.reset_mock()
            evidence, document = pricing._mapped_issue_pair(self.gateway, self.handoff, scope=self.scope)
            resolve.assert_called_once_with(self.gateway, self.handoff)
        self.sources.assert_not_called()
        self.assertIs(document, draft)
        self.assertIsNone(document.name)
        self.assertEqual(document.update_stock, 0)
        self.assertEqual(evidence.grand_total, Decimal("560.00"))
        self.assertEqual(
            [(line.reference_type, line.reference, line.qty, line.amount) for line in evidence.invoice_lines],
            [("Patient Appointment", "APT", 1, 500), ("Service Request", "SR", Decimal("0.5"), 10),
             ("Medication Request", "MR-1", 2, 20), ("Medication Request", "MR-2", 1, 10),
             ("Service Request", "SR-2", 1, 20)],
        )
        self.db.commit.assert_not_called()

    def test_mixed_evidence_retains_exact_validated_unsaved_draft_and_stock_uom(self):
        draft = self.accounted()
        self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
        pair = pricing._mapped_issue_pair(self.gateway, self.handoff, scope=self.scope)
        self.assertIsNotNone(pair)
        evidence, document = pair
        self.assertIs(document, draft)
        self.assertIs(evidence.scope, self.scope)
        self.assertEqual(
            (evidence.appointment, evidence.customer, evidence.patient, evidence.company,
             evidence.currency, evidence.debit_to, evidence.cost_center, evidence.posting_date),
            ("APT", "Buyer", "Patient", "Clinic", "THB", "Debtors - C", None, "2026-12-17"),
        )
        self.assertEqual(evidence.grand_total, Decimal("540.00"))
        self.assertEqual(evidence.invoice_lines, (
            guard.ReviewedLine("VISIT", "Patient Appointment", "APT", Decimal("1"),
                               Decimal("500.00"), Decimal("500.00"), "Consult - C", "Main - C",
                               stock_uom="Visit"),
            guard.ReviewedLine("LAB", "Service Request", "SR", Decimal("0.5"),
                               Decimal("20.00"), Decimal("10.00"), "Lab - C", "Main - C",
                               stock_uom="Test"),
            guard.ReviewedLine("MED", "Medication Request", "MR-1", Decimal("2"),
                               Decimal("10.00"), Decimal("20.00"), "Med - C", "Main - C",
                               stock_uom="Tablet"),
            guard.ReviewedLine("MED", "Medication Request", "MR-2", Decimal("1"),
                               Decimal("10.00"), Decimal("10.00"), "Med - C", "Main - C",
                               stock_uom="Tablet"),
        ))
        self.gateway.map_cashier_invoice.assert_called_once()
        self.sources.assert_not_called()
        self.db.savepoint.assert_called_once_with("clinic_cashier_invoice_evidence")
        self.db.rollback.assert_called_once_with(save_point="clinic_cashier_invoice_evidence")
        self.db.release_savepoint.assert_called_once_with("clinic_cashier_invoice_evidence")
        self.db.commit.assert_not_called()
        self.assertEqual(self.evidence(), evidence)
        for item in draft.items:
            del item.stock_qty
        self.assertEqual(pricing.review_invoice_rows(self.gateway, self.handoff), (
            (("500.00", "500.00"), ("20.00", "10.00"), ("10.00", "20.00"), ("10.00", "10.00")),
            "540.00", "Retail",
        ))

    def test_mixed_evidence_rejects_incomplete_accounting(self):
        for change in (
            lambda draft: setattr(draft.items[2], "income_account", "   "),
            lambda draft: delattr(draft.items[2], "income_account"),
            lambda draft: setattr(draft.items[2], "cost_center", None),
            lambda draft: delattr(draft.items[2], "cost_center"),
            lambda draft: setattr(draft, "debit_to", ""),
            lambda draft: delattr(draft, "debit_to"),
            lambda draft: setattr(draft, "cost_center", "   "),
            lambda draft: delattr(draft, "cost_center"),
        ):
            with self.subTest(change=change):
                draft = self.accounted()
                change(draft)
                self.assert_rejects_evidence(draft)

    def test_mixed_evidence_rejects_invalid_quantities_and_stock_conversion(self):
        for index, key, value in (
            (0, "qty", True), (1, "qty", -0.5), (2, "qty", 1.5),
            (1, "stock_qty", 1), (1, "uom", "Box"), (2, "stock_uom", "Box"),
            (2, "stock_qty", 0), (2, "stock_qty", 3), (2, "stock_qty", True), (2, "stock_qty", None),
            (2, "conversion_factor", 2),
        ):
            with self.subTest(index=index, key=key, value=value):
                draft = self.accounted()
                setattr(draft.items[index], key, value)
                self.assert_rejects_evidence(draft)

    def test_mixed_evidence_requires_native_stock_qty_for_every_row(self):
        for index in range(4):
            with self.subTest(index=index):
                draft = self.accounted()
                delattr(draft.items[index], "stock_qty")
                self.assert_rejects_evidence(draft)

    def unprepared(self):
        draft = self.accounted()
        for item in draft.items:
            item.stock_qty = item.price_list_rate = 0.0
        self.gateway.map_cashier_invoice.side_effect = lambda **_: draft
        return draft

    def prepare(self, draft):
        for item, expected in zip(draft.items, self.accounted().items):
            item.stock_qty = expected.stock_qty
            item.price_list_rate = expected.price_list_rate
        return draft

    def test_prepare_only_private_issue_on_the_same_validated_draft(self):
        draft = self.unprepared()
        prepare = self.gateway.prepare_cashier_issue_defaults
        prepare.side_effect = self.prepare
        self.assertEqual(pricing.review_invoice_rows(self.gateway, self.handoff)[1], "540.00")
        prepare.assert_not_called()
        evidence, document = pricing._mapped_issue_pair(self.gateway, self.handoff, scope=self.scope)
        self.assertIs(document, draft)
        self.assertEqual(evidence.grand_total, Decimal("540.00"))
        self.assertEqual([line.reference for line in evidence.invoice_lines], ["APT", "SR", "MR-1", "MR-2"])
        prepare.assert_called_once_with(draft)
        self.db.commit.assert_not_called()

    def test_preparation_cannot_repair_partial_or_adjusted_inputs(self):
        for key, value in (("price_list_rate", 10), ("stock_qty", False), ("stock_qty", None),
                           ("distributed_discount_amount", 1), ("mapped_additional_discount_amount", 1),
                           ("qty", 3)):
            with self.subTest(key=key):
                draft = self.unprepared()
                setattr(draft.items[2], key, value)
                self.assertIsNone(self.evidence())
                self.gateway.prepare_cashier_issue_defaults.assert_not_called()

    def test_recheck_after_native_preparation_and_rollback_writes(self):
        for change in (
            lambda doc: self.accounted(),
            lambda doc: setattr(doc, "update_stock", 1),
            lambda doc: setattr(doc.items[2], "reference_dn", "MR-2"),
            lambda doc: setattr(doc.items[2], "income_account", "Other - C"),
            lambda doc: setattr(doc.items[1], "stock_qty", 0),
            lambda doc: setattr(doc.items[0], "price_list_rate", 0),
            lambda doc: setattr(self.db, "transaction_writes", 1),
        ):
            with self.subTest(change=change):
                self.unprepared()
                prepare = self.gateway.prepare_cashier_issue_defaults
                prepare.reset_mock()
                prepare.side_effect = lambda doc: change(self.prepare(doc)) or doc
                self.assertIsNone(self.evidence())
                prepare.assert_called_once()
                self.assertEqual(self.db.transaction_writes, 0)
                self.db.commit.assert_not_called()

    def test_mixed_evidence_rejects_native_zero_defaults_without_changing_preview(self):
        draft = self.accounted()
        draft.items[2].stock_qty = draft.items[2].price_list_rate = 0
        self.assert_rejects_evidence(draft)
        self.assertEqual(pricing.review_invoice_rows(self.gateway, self.handoff), (
            (("500.00", "500.00"), ("20.00", "10.00"), ("10.00", "20.00"), ("10.00", "10.00")),
            "540.00", "Retail",
        ))

    def test_mixed_evidence_requires_exact_native_price_list_rate(self):
        draft = self.accounted()
        del draft.items[2].price_list_rate
        self.assert_rejects_evidence(draft)
        for value in (0, 11, "10.00", Decimal("NaN")):
            with self.subTest(value=value):
                draft = self.accounted()
                draft.items[2].price_list_rate = value
                self.assert_rejects_evidence(draft)

    def test_mixed_evidence_rejects_additional_row_discounts(self):
        for field in ("mapped_additional_discount_amount", "distributed_discount_amount"):
            with self.subTest(field=field):
                draft = self.accounted()
                setattr(draft.items[2], field, Decimal("0.01"))
                self.assert_rejects_evidence(draft)

    def test_mixed_evidence_rejects_dirty_entry_before_savepoint(self):
        self.db.transaction_writes = 1
        with patch.object(cashier_estimate_sources, "resolve_estimate_sources") as sources:
            self.assertIsNone(self.evidence())
        sources.assert_not_called()
        self.db.savepoint.assert_not_called()
        self.db.rollback.assert_not_called()
        self.db.release_savepoint.assert_not_called()
        self.gateway.map_cashier_invoice.assert_not_called()
        self.assertEqual(self.db.transaction_writes, 1)

    def test_mixed_evidence_discards_native_writes_and_rolls_back(self):
        def write(**_):
            self.db.transaction_writes += 1
            return self.accounted()
        self.gateway.map_cashier_invoice.side_effect = write
        self.assertIsNone(self.evidence())
        self.gateway.map_cashier_invoice.assert_called_once()
        self.db.rollback.assert_called_once()
        self.db.release_savepoint.assert_called_once()
        self.db.commit.assert_not_called()

    def test_mixed_evidence_rejects_handoff_from_another_site(self):
        self.handoff.site = "other-site"
        self.assertIsNone(self.evidence())
        self.gateway.map_cashier_invoice.assert_not_called()
