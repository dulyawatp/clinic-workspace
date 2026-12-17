from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from clinic_ui.runtime import cashier_estimate as pricing


class InvoiceReviewRowsTests(TestCase):
    def setUp(self):
        self.handoff = NS(company="Clinic", rows=(
            NS(kind="consultation", item_ref="VISIT", source_ref="APT", quantity=1, service_display="Visit"),
            NS(kind="lab", item_ref="LAB", source_ref="SR", quantity=1, service_display="Lab"),
        ))
        self.db = Mock(transaction_writes=0)
        self.db.get_value.side_effect = lambda dt, *_a, **_kw: (
            "THB" if dt == "Company" else NS(disabled=0, is_sales_item=1, is_stock_item=0, stock_uom="Unit")
        )
        self.db.sql.side_effect = lambda sql, args=(), **_kw: (
            [NS(name="Retail", price_not_uom_dependent=0)] if "tabPrice List" in sql else
            [NS(price_list_rate={"VISIT": 100, "LAB": 42.50}[args[0]], packing_unit=1, uom="Unit")]
        )
        self.gateway = Mock(frappe=NS(db=self.db, _dict=dict, utils=NS(nowdate=lambda: "2026-12-17")))
        self.gateway.map_cashier_invoice.side_effect = lambda **_: self.draft()
        self.sources = self.enterContext(patch.object(
            pricing, "_sources", return_value=("Patient", "Buyer", 100, "Doctor"),
        ))
        self.enterContext(patch.object(pricing, "_native_rate", side_effect=lambda ctx, code:
            {"VISIT": 100, "LAB": 42.50}[code]))
        self.calculate = self.enterContext(patch.object(pricing, "_calculate"))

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

    def review(self):
        return pricing.review_invoice_rows(self.gateway, self.handoff)

    def test_native_draft_returns_immutable_prices_in_source_order(self):
        self.assertEqual(self.review(), ((("100.00", "100.00"), ("42.50", "42.50")), "142.50"))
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
