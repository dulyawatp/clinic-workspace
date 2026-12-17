from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from clinic_ui.runtime import cashier_estimate as pricing
from clinic_ui.runtime.frappe_gateway import Gateway


class EstimateTests(TestCase):
    def setUp(self):
        self.handoff = NS(company="Clinic", rows=(
            NS(kind="consultation", item_ref="VISIT", source_ref="APT", quantity=1, service_display="Visit"),
            NS(kind="lab", item_ref="TEST", source_ref="SR", quantity=1, service_display="Test"),
        ))
        self.db = Mock(transaction_writes=0)
        self.db.get_value.side_effect = lambda dt, *_a, **_kw: (
            "THB" if dt == "Company" else NS(disabled=0, is_sales_item=1, is_stock_item=0, stock_uom="Unit")
        )
        self.db.count.return_value = 0
        self.prices = {"VISIT": [NS(price_list_rate=100, packing_unit=0, uom="Unit")],
                       "TEST": [NS(price_list_rate=42.50, packing_unit=1, uom="Unit")]}
        self.db.sql.side_effect = self.query
        self.invoice = Mock(name="invoice", is_new=Mock(return_value=True))
        self.invoice.name = None
        self.invoice.taxes = []
        self.invoice.patient = "User default"
        def update(values):
            for key, value in values.items():
                setattr(self.invoice, key, [NS(**item) for item in value] if key == "items" else value)
        self.invoice.update.side_effect = update
        self.frappe = Mock(db=self.db, _dict=dict)
        self.frappe.utils.nowdate.return_value = "2026-12-17"
        self.frappe.new_doc.return_value = self.invoice
        self.gateway = Gateway(self.frappe)
        self.fields = self.enterContext(patch.object(self.gateway, "_fields_readable", return_value=True))
        self.sources = self.enterContext(patch.object(pricing, "_sources", return_value=("Patient", "Buyer", 100, "Doctor")))
        self.rate = self.enterContext(patch.object(pricing, "_native_rate", side_effect=lambda ctx, code:
            {"VISIT": 100, "TEST": 42.50}[code]))
        self.calculate = self.enterContext(patch.object(pricing, "_calculate", side_effect=self.native_totals))

    def query(self, sql, args=(), **_kwargs):
        if "tabPrice List" in sql:
            return [NS(name="Retail", price_not_uom_dependent=0)]
        self.assertIn("tabItem Price", sql)
        self.assertIn("Buyer", args)
        self.assertIn("Retail", args)
        self.assertIn("2026-12-17", args)
        return self.prices[args[0]]

    def native_totals(self, doc):
        for line in doc.items:
            line.amount = line.rate
        doc.grand_total = 142.50
        doc.base_grand_total = 142.50
        doc.total = doc.net_total = 142.50

    def estimate(self):
        return pricing.estimate_rows(self.gateway, self.handoff)

    def test_only_native_prices_in_source_order_and_no_persistence(self):
        self.assertEqual(self.estimate(), ((("100.00", "100.00"), ("42.50", "42.50")), "142.50"))
        self.assertEqual([(r.reference_dt, r.reference_dn) for r in self.invoice.items],
                         [("Patient Appointment", "APT"), ("Service Request", "SR")])
        self.assertEqual([(call.args[0]["customer"], call.args[1]) for call in self.rate.call_args_list],
                         [("Buyer", "VISIT"), ("Buyer", "TEST")])
        self.calculate.assert_called_once_with(self.invoice)
        for method in ("insert", "save", "submit", "set_missing_values"):
            getattr(self.invoice, method).assert_not_called()
        self.db.commit.assert_not_called()
        self.db.rollback.assert_called_once_with(save_point=self.db.savepoint.call_args.args[0])

    def test_stale_sources_never_reach_prices(self):
        self.sources.return_value = None
        self.assertIsNone(self.estimate())
        self.rate.assert_not_called()

    def test_hidden_amount_fields_never_reach_the_calculator(self):
        self.fields.return_value = False
        self.assertIsNone(self.estimate())
        self.calculate.assert_not_called()

    def test_native_read_checks_exact_patient_and_practitioner_not_user_defaults(self):
        def restricted(permission):
            self.assertEqual(permission, "read")
            self.assertEqual(self.invoice.patient, "Patient")
            self.assertEqual(self.invoice.customer, "Buyer")
            self.assertEqual([r.practitioner for r in self.invoice.items], ["Doctor", "Doctor"])
            raise PermissionError()
        self.invoice.check_permission.side_effect = restricted
        with self.assertRaises(PermissionError):
            self.estimate()
        self.calculate.assert_not_called()
        self.db.rollback.assert_called_once()

    def test_missing_duplicate_or_mismatched_price_rejects_whole_visit(self):
        price = self.prices["TEST"][0]
        for prices in ([], [price, price], [NS(price_list_rate=12, packing_unit=1, uom="Unit")]):
            with self.subTest(prices=prices):
                self.prices["TEST"] = prices
                self.assertIsNone(self.estimate())
        self.calculate.assert_not_called()

    def test_changed_practitioner_charge_is_not_overridden(self):
        self.sources.return_value = ("Patient", "Buyer", 199, "Doctor")
        self.assertIsNone(self.estimate())
        self.calculate.assert_not_called()

    def test_pre_tax_total_must_match_native_net_and_grand_total(self):
        def changed(doc):
            self.native_totals(doc)
            doc.grand_total = doc.base_grand_total = 100
        self.calculate.side_effect = changed
        self.assertIsNone(self.estimate())

    def test_multiple_selling_lists_are_not_guessed(self):
        self.db.sql.side_effect = None
        self.db.sql.return_value = [NS(name="Retail"), NS(name="Special")]
        self.assertIsNone(self.estimate())
        self.rate.assert_not_called()

    def test_unknown_amounts_or_precision_never_round_or_default_to_zero(self):
        for value in (None, False, 0, -1, float("nan"), float("inf"), 2.345):
            with self.subTest(value=value):
                self.assertIsNone(pricing._money(value))

    def test_native_write_or_reordered_result_is_not_returned(self):
        for change in (lambda doc: doc.items.reverse(), lambda doc: setattr(self.db, "transaction_writes", 1)):
            def changed(doc):
                self.native_totals(doc)
                change(doc)
            self.calculate.side_effect = changed
            self.assertIsNone(self.estimate())
        self.assertEqual(self.db.rollback.call_count, 2)

    def test_calculator_exception_rolls_back_and_does_not_commit(self):
        self.calculate.side_effect = RuntimeError("calculation failed")
        with self.assertRaises(RuntimeError):
            self.estimate()
        self.db.rollback.assert_called_once()
        self.db.commit.assert_not_called()
