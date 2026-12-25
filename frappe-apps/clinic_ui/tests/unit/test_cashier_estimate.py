from decimal import Decimal
from sys import modules
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, call, patch

from clinic_ui.runtime import cashier_estimate as pricing
from clinic_ui.runtime import cashier_estimate_sources
from clinic_ui.runtime.frappe_gateway import Gateway


def assert_price_query(test, doctype, filters, fields, options, stock_uoms):
    test.assertEqual(options, dict(as_dict=True, cache=False, order_by=None, limit=2))
    test.assertEqual(doctype, "Item Price")
    code = filters[0][2]
    today = "2026-12-17"
    test.assertEqual(filters, [
        ["item_code", "=", code], "and",
        ["price_list", "=", "Retail"], "and",
        ["selling", "=", 1], "and",
        ["currency", "=", "THB"], "and",
        [["uom", "is", "not set"], "or", ["uom", "=", stock_uoms[code]]], "and",
        ["batch_no", "is", "not set"], "and",
        [["customer", "is", "not set"], "or", ["customer", "=", "Buyer"]], "and",
        ["supplier", "is", "not set"], "and",
        [["valid_from", "is", "not set"], "or", ["valid_from", "<=", today]], "and",
        [["valid_upto", "is", "not set"], "or", ["valid_upto", ">=", today]],
    ])
    test.assertCountEqual(fields, [
        "item_code", "price_list", "currency", "customer", "batch_no", "supplier", "uom",
        "price_list_rate", "packing_unit",
    ])
    return code


class EstimateTests(TestCase):
    def setUp(self):
        self.handoff = NS(company="Clinic", rows=(
            NS(kind="consultation", item_ref="VISIT", source_ref="APT", quantity=1, service_display="Visit"),
            NS(kind="lab", item_ref="TEST", source_ref="SR", quantity=1, service_display="Test"),
        ))
        self.db = Mock(transaction_writes=0)
        self.db.get_value.side_effect = self.get_value
        self.db.count.return_value = 0
        self.prices = {
            code: [NS(item_code=code, price_list="Retail", currency="THB", customer=None, batch_no=None,
                      supplier=None, price_list_rate=rate, packing_unit=1, uom="Unit")]
            for code, rate in (("VISIT", 100), ("TEST", 42.50))
        }
        self.price_list = NS(name="Retail", price_not_uom_dependent=0, currency="THB", enabled=1, selling=1)
        self.price_lists = {"Retail": self.price_list}
        self.stock_uoms = {"VISIT": "Unit", "TEST": "Unit"}
        self.db.get_values.side_effect = self.query
        self.db.sql.side_effect = AssertionError("cashier pricing must not call raw SQL")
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
        self.invoice.selling_price_list = "Invoice default"
        self.frappe.new_doc.return_value = self.invoice
        self.customer = NS(name="Buyer", default_price_list="Retail")
        self.frappe.get_doc.return_value = self.customer
        self.frappe.has_permission.return_value = True
        self.frappe.only_has_select_perm.return_value = False
        self.frappe.defaults.get_user_default.return_value = "User default"
        self.select_list = Mock(side_effect=lambda details, party, *_a, **_kw:
            details.update(selling_price_list=party.default_price_list))
        self.enterContext(patch.dict(modules, {"erpnext.accounts.party": NS(set_price_list=self.select_list)}))
        self.gateway = Gateway(self.frappe)
        self.fields = self.enterContext(patch.object(self.gateway, "_fields_readable", return_value=True))
        self.sources = self.enterContext(patch.object(pricing, "_sources", return_value=("Patient", "Buyer", 100, "Doctor")))
        self.rate = self.enterContext(patch.object(pricing, "_native_rate", side_effect=lambda ctx, code:
            {"VISIT": 100, "TEST": 42.50}[code]))
        self.calculate = self.enterContext(patch.object(pricing, "_calculate", side_effect=self.native_totals))

    def query(self, doctype, filters, fields, **options):
        code = assert_price_query(self, doctype, filters, fields, options, self.stock_uoms)
        return self.prices[code]

    def get_value(self, doctype, name, fields, **options):
        if doctype == "Company":
            return "THB"
        if doctype == "Price List":
            self.assertCountEqual(fields, ["name", "enabled", "selling", "currency", "price_not_uom_dependent"])
            self.assertEqual(options, dict(as_dict=True, cache=False))
            return self.price_lists.get(name)
        self.assertEqual(doctype, "Item")
        return NS(disabled=0, is_sales_item=1, is_stock_item=0, stock_uom="Unit")

    def native_totals(self, doc):
        for line in doc.items:
            line.amount = line.rate
        doc.grand_total = 142.50
        doc.base_grand_total = 142.50
        doc.total = doc.net_total = 142.50

    def estimate(self):
        return pricing.estimate_rows(self.gateway, self.handoff)

    def mixed_visit(self):
        self.mixed_sources = self.enterContext(patch.object(
            cashier_estimate_sources, "resolve_estimate_sources",
            return_value=("Patient", "Buyer", 100, "Doctor"),
        ))
        consultation, lab = self.handoff.rows
        lab.quantity = 0.5
        self.handoff.rows = (consultation, lab, *(
            NS(kind="medication", item_ref="MED", source_ref=ref, quantity=qty,
               service_display="Medicine", state="snapshot", stock_uom="Tablet")
            for ref, qty in (("MR-1", 2), ("MR-2", 1))
        ))
        self.uoms = {
            "Unit": NS(name="Unit", enabled=1, must_be_whole_number=1),
            "mL": NS(name="mL", enabled=1, must_be_whole_number=0),
            "Tablet": NS(name="Tablet", enabled=1, must_be_whole_number=1),
        }
        self.items = {
            code: NS(name=code, item_code=code, disabled=0, is_sales_item=1,
                     is_stock_item=int(code == "MED"), stock_uom=unit)
            for code, unit in (("VISIT", "Unit"), ("TEST", "mL"), ("MED", "Tablet"))
        }
        self.stock_uoms = {code: item.stock_uom for code, item in self.items.items()}
        self.prices["TEST"] = [NS(price_list_rate=42.50, packing_unit=0, uom="mL")]
        self.prices["MED"] = [NS(price_list_rate=12.30, packing_unit=1, uom="Tablet")]
        for code, customer in (("VISIT", None), ("TEST", ""), ("MED", "Buyer")):
            vars(self.prices[code][0]).update(
                item_code=code, price_list="Retail", currency="THB", customer=customer,
                batch_no=None, supplier="",
            )

        def get_value(doctype, name, fields, **options):
            if doctype == "UOM":
                uom = self.uoms[name]
                return uom if options.get("as_dict") else getattr(uom, fields, None)
            if doctype == "Item":
                return self.items[name]
            return self.get_value(doctype, name, fields, **options)

        self.db.get_value.side_effect = get_value
        self.rate.side_effect = lambda _ctx, code: self.prices[code][0].price_list_rate
        self.calculate.side_effect = self.mixed_totals

    def mixed_totals(self, doc):
        for line in doc.items:
            line.amount = round(Decimal(str(line.rate)) * Decimal(str(line.qty)), 2)
        doc.grand_total = doc.base_grand_total = doc.total = doc.net_total = sum(
            line.amount for line in doc.items
        )

    def test_mixed_estimate_prices_fractional_lab_and_separate_prescriptions(self):
        self.mixed_visit()
        self.assertEqual(self.estimate(), ((
            ("100.00", "100.00"), ("42.50", "21.25"), ("12.30", "24.60"), ("12.30", "12.30"),
        ), "158.15"))
        self.assertEqual([(r.reference_dt, r.reference_dn) for r in self.invoice.items], [
            ("Patient Appointment", "APT"), ("Service Request", "SR"),
            ("Medication Request", "MR-1"), ("Medication Request", "MR-2"),
        ])
        self.assertEqual([
            (ctx["qty"], ctx["uom"], ctx["stock_uom"], ctx["conversion_factor"])
            for (ctx, code), _ in self.rate.call_args_list if code == "MED"
        ], [(2, "Tablet", "Tablet", 1), (1, "Tablet", "Tablet", 1)])
        self.mixed_sources.assert_called_once_with(self.gateway, self.handoff)
        self.sources.assert_not_called()
        self.db.get_value.assert_has_calls([
            call("UOM", uom, ["name", "enabled", "must_be_whole_number"], as_dict=True, cache=False)
            for uom in ("Unit", "mL", "Tablet", "Tablet")
        ], any_order=True)
        self.calculate.assert_called_once_with(self.invoice)
        for method in ("insert", "save", "submit", "set_missing_values"):
            getattr(self.invoice, method).assert_not_called()
        self.db.commit.assert_not_called()
        point = self.db.savepoint.call_args.args[0]
        self.db.rollback.assert_called_once_with(save_point=point)
        self.db.release_savepoint.assert_called_once_with(point)

    def test_explicit_free_medication_keeps_quantity_without_price_lookup(self):
        self.mixed_visit()
        for row in self.handoff.rows[2:]:
            row.state = "no_charge"
        del self.prices["MED"]
        self.assertEqual(self.estimate(), ((
            ("100.00", "100.00"), ("42.50", "21.25"), ("0.00", "0.00"), ("0.00", "0.00"),
        ), "121.25"))
        self.assertEqual([(r.reference_dn, r.qty, r.is_free_item) for r in self.invoice.items[2:]],
                         [("MR-1", 2, 1), ("MR-2", 1, 1)])
        self.assertEqual(self.rate.call_count, 2)

    def test_free_estimate_denies_repricing_or_missing_native_free_marker(self):
        self.mixed_visit()
        self.handoff.rows[2].state = "no_charge"
        for key, value in (("is_free_item", 0), ("is_free_item", True), ("price_list_rate", 1),
                           ("amount", 1), ("rate", False), ("amount", None),
                           ("conversion_factor", True), ("pricing_rules", '["RULE"]')):
            def drift(doc):
                self.mixed_totals(doc)
                setattr(doc.items[2], key, value)
            self.calculate.side_effect = drift
            with self.subTest(key=key, value=value):
                self.assertIsNone(self.estimate())

    def test_invalid_medication_rows_reject_whole_estimate(self):
        self.mixed_visit()
        row = self.handoff.rows[2]
        for field, value in (("stock_uom", "Box"), ("quantity", 1.5), ("state", "unknown")):
            with self.subTest(field=field):
                original = getattr(row, field)
                setattr(row, field, value)
                self.assertIsNone(self.estimate())
                setattr(row, field, original)
        self.calculate.assert_not_called()

    def test_mixed_estimate_rejects_fractional_lab_without_native_uom_support(self):
        self.mixed_visit()
        for flag in (1, None):
            with self.subTest(flag=flag):
                self.uoms["mL"].must_be_whole_number = flag
                self.assertIsNone(self.estimate())
        self.calculate.assert_not_called()

    def test_mixed_estimate_rejects_missing_disabled_or_invalid_native_uoms(self):
        self.mixed_visit()
        for name, lab_qty in (("Unit", 0.5), ("Tablet", 0.5), ("mL", 1), ("mL", 0.5)):
            self.handoff.rows[1].quantity = lab_qty
            valid = self.uoms[name]
            for invalid in (
                None, NS(name=name, enabled=0, must_be_whole_number=0),
                NS(name=name, enabled="1", must_be_whole_number=0),
                NS(name=name, enabled=1, must_be_whole_number=2), NS(name=name, enabled=1),
            ):
                with self.subTest(uom=name, lab_qty=lab_qty, invalid=invalid):
                    self.uoms[name] = invalid
                    self.assertIsNone(self.estimate())
            self.uoms[name] = valid
        self.calculate.assert_not_called()

    def test_mixed_estimate_rejects_inexact_item_or_uom_identity_before_native_rate(self):
        self.mixed_visit()
        for record, field, mismatch in (
            (self.items["VISIT"], "name", "visit"),
            (self.items["VISIT"], "item_code", "VISIT "),
            (self.uoms["Unit"], "name", "unit "),
            (self.uoms["Unit"], "name", None),
        ):
            with self.subTest(record=record, field=field, mismatch=mismatch):
                original = getattr(record, field)
                setattr(record, field, mismatch)
                self.assertIsNone(self.estimate())
                setattr(record, field, original)
                self.rate.assert_not_called()

    def test_mixed_estimate_rejects_inexact_item_price_dimensions_before_native_rate(self):
        self.mixed_visit()
        price = self.prices["VISIT"][0]
        for field, mismatch in (
            ("item_code", "visit"), ("item_code", None), ("price_list", "Retail "),
            ("customer", "buyer"), ("customer", "Buyer "), ("currency", "thb"),
            ("uom", "Unit "), ("batch_no", " "), ("supplier", " "),
        ):
            with self.subTest(field=field, mismatch=mismatch):
                original = getattr(price, field)
                setattr(price, field, mismatch)
                self.assertIsNone(self.estimate())
                setattr(price, field, original)
                self.rate.assert_not_called()

    def test_mixed_estimate_rejects_inexact_price_list_currency_before_native_rate(self):
        self.mixed_visit()
        for currency in ("thb", "THB ", None):
            with self.subTest(currency=currency):
                self.price_list.currency = currency
                self.assertIsNone(self.estimate())
                self.rate.assert_not_called()

    def test_mixed_estimate_rejects_fractional_lab_when_native_rate_is_unavailable(self):
        self.mixed_visit()
        self.prices["TEST"][0].packing_unit = 1
        self.rate.side_effect = lambda _ctx, code: {"VISIT": 100, "TEST": None}[code]
        self.assertIsNone(self.estimate())
        ctx, code = self.rate.call_args.args
        self.assertEqual((code, ctx["qty"]), ("TEST", 0.5))
        self.calculate.assert_not_called()

    def test_mixed_estimate_rejects_native_rounding_of_fractional_line_amount(self):
        self.mixed_visit()
        self.handoff.rows[1].quantity = 0.25  # 42.50 * .25 = 10.625; native rounds.
        self.assertIsNone(self.estimate())
        self.calculate.assert_called_once()

    def test_mixed_estimate_rejects_missing_native_item_attributes(self):
        self.mixed_visit()
        for field in (
            "reference_dt", "reference_dn", "item_code", "uom", "stock_uom",
            "conversion_factor", "qty", "rate", "amount",
        ):
            with self.subTest(field=field):
                def changed(doc):
                    self.mixed_totals(doc)
                    delattr(doc.items[-1], field)
                self.calculate.side_effect = changed
                self.assertIsNone(self.estimate())

    def test_mixed_estimate_rejects_native_row_total_or_transaction_changes(self):
        self.mixed_visit()

        def swap_medications(doc):
            doc.items[-2], doc.items[-1] = doc.items[-1], doc.items[-2]

        def wrong_totals(doc):
            doc.grand_total = doc.base_grand_total = doc.total = doc.net_total = 1

        for change in (
            swap_medications, wrong_totals,
            lambda doc: setattr(doc.items[-1], "amount", 12.31),
            lambda doc: setattr(doc.items[-1], "conversion_factor", 2),
            lambda doc: setattr(self.db, "transaction_writes", 1),
        ):
            with self.subTest(change=change):
                def changed(doc):
                    self.mixed_totals(doc)
                    change(doc)
                self.calculate.side_effect = changed
                self.assertIsNone(self.estimate())
        self.assertEqual(self.calculate.call_count, 5)
        self.assertEqual(self.db.rollback.call_count, 5)
        self.assertEqual(self.db.release_savepoint.call_count, 5)
        self.db.commit.assert_not_called()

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
        for prices in ([], [price, price], [NS(**(vars(price) | {"price_list_rate": 12}))]):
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

    def test_native_customer_selection_with_multiple_price_lists(self):
        self.price_lists["Special"] = NS(**(vars(self.price_list) | {"name": "Special"}))
        self.assertEqual(pricing._priced_visit(self.gateway, self.handoff)["price_list"], "Retail")
        self.frappe.get_doc.assert_called_once_with("Customer", "Buyer")
        self.frappe.only_has_select_perm.assert_called_once_with("Customer")
        self.frappe.has_permission.assert_called_once_with("Customer", ptype="read", doc=self.customer)
        self.frappe.new_doc.assert_called_once_with("Sales Invoice")
        args, kwargs = self.select_list.call_args
        self.assertIs(args[1], self.customer)
        self.assertEqual(args[2:], ("Customer", "Invoice default"))
        self.assertEqual(kwargs, dict(pos=None, doctype="Sales Invoice"))
        self.frappe.defaults.get_user_default.assert_not_called()
        self.assertEqual([args[0]["price_list"] for args, _ in self.rate.call_args_list], ["Retail", "Retail"])

    def test_native_invoice_user_default_and_customer_select_permission(self):
        self.invoice.selling_price_list = None
        self.frappe.only_has_select_perm.return_value = True
        self.frappe.has_permission.side_effect = lambda _doctype, *, ptype, **_: ptype == "select"
        self.price_list.price_not_uom_dependent = 1
        self.assertIsNotNone(pricing._priced_visit(self.gateway, self.handoff))
        self.frappe.defaults.get_user_default.assert_called_once_with("selling_price_list")
        self.assertEqual(self.select_list.call_args.args[3], "User default")
        self.frappe.only_has_select_perm.assert_called_once_with("Customer")
        self.assertEqual([entry.kwargs["ptype"] for entry in self.frappe.has_permission.call_args_list],
                         ["select"])
        self.assertFalse(self.rate.call_args.args[0]["price_list_uom_dependant"])

    def test_unauthorized_or_inexact_customer_never_reaches_native_selection(self):
        with self.subTest("denied"):
            self.frappe.has_permission.return_value = False
            self.assertIsNone(pricing._priced_visit(self.gateway, self.handoff))
        with self.subTest("inexact"):
            self.frappe.has_permission.return_value = True
            self.customer.name = "buyer"
            self.assertIsNone(pricing._priced_visit(self.gateway, self.handoff))
        self.select_list.assert_not_called()
        self.rate.assert_not_called()

    def test_read_denial_cannot_fall_back_to_customer_select(self):
        self.frappe.has_permission.side_effect = lambda _doctype, *, ptype, **_: ptype == "select"
        self.assertIsNone(pricing._priced_visit(self.gateway, self.handoff))
        self.assertEqual([entry.kwargs["ptype"] for entry in self.frappe.has_permission.call_args_list], ["read"])
        self.select_list.assert_not_called()
        self.rate.assert_not_called()

    def test_invalid_selected_price_list_never_falls_back_to_another_list(self):
        for change in (
            {"name": "RETAIL"}, {"enabled": 0}, {"selling": 0}, {"currency": "thb"},
            {"price_not_uom_dependent": None}, {"price_not_uom_dependent": 2},
        ):
            with self.subTest(change=change):
                self.price_lists["Retail"] = NS(**(vars(self.price_list) | change))
                self.assertIsNone(pricing._priced_visit(self.gateway, self.handoff))
        self.price_lists["Retail"] = self.price_list
        for selected in (None, "Missing"):
            with self.subTest(selected=selected):
                self.customer.default_price_list = selected
                self.assertIsNone(pricing._priced_visit(self.gateway, self.handoff))
        self.rate.assert_not_called()

    def test_service_price_list_mismatch_is_rejected_even_when_rates_match(self):
        self.prices["VISIT"][0].price_list = "retail"
        self.assertIsNone(pricing._priced_visit(self.gateway, self.handoff))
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
