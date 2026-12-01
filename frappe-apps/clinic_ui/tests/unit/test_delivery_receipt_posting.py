"""Socket-free checks for Purchase Receipt posting readback."""

import unittest
from decimal import Decimal, ROUND_HALF_UP

from clinic_ui.endpoints import delivery_receipt_posting


class DeliveryReceiptPostingTests(unittest.TestCase):
    def setUp(self):
        self.voucher = {
            "voucher_type": "Purchase Receipt", "voucher_no": "PR-1",
            "company": "Clinic", "is_cancelled": 0,
        }
        self.expect = {
            "voucher_no": "PR-1", "company": "Clinic", "gl_precision": 2,
            "lines": {
                "a": ("GLOVES", "Main", "Box", 2, "4.25", None, "8.50"),
                "b": ("LOT", "Main", "Each", 3, "8.00", "bundle-1", "24.00"),
                "c": ("LOT", "Main", "Each", 1, "8.50", "bundle-2", "8.50"),
            },
            "stock_debits": {"Stock": ("41.00",)},
            "received_account": "SRBNB", "received_credits": ("41.00",),
        }
        self.sle_rows = [
            self.sle("c", "LOT", "Each", 1, Decimal("8.500000"), "bundle-2", "8.50"),
            self.sle("a", "GLOVES", "Box", 2.0, 4.25, "", 8.5),
            self.sle("b", "LOT", "Each", "3", 8, "bundle-1", 24),
        ]
        self.gl_rows = [
            self.gl("g-3", "SRBNB", 0, 41),
            self.gl("g-1", "Stock", 41, 0),
        ]

    def sle(self, detail, item, uom, qty, rate, bundle, value_difference):
        return dict(self.voucher, voucher_detail_no=detail, item_code=item, warehouse="Main",
                    stock_uom=uom, actual_qty=qty, incoming_rate=rate, serial_and_batch_bundle=bundle,
                    stock_value_difference=value_difference, batch_no=None, serial_no="")

    def gl(self, name, account, debit, credit):
        return dict(self.voucher, name=name, account=account, debit=debit, credit=credit,
                    voucher_detail_no=None)

    def matches(self, *, sle_rows=None, gl_rows=None, **expected):
        return delivery_receipt_posting._posting_matches(
            self.sle_rows if sle_rows is None else sle_rows,
            self.gl_rows if gl_rows is None else gl_rows,
            **(self.expect | expected),
        )

    def test_matches_mixed_repeated_items_with_native_merged_gl(self):
        self.assertTrue(self.matches())

    def test_rejects_split_gl_when_native_shape_expects_merged(self):
        self.assertFalse(self.matches(gl_rows=[
            self.gl("g-1", "Stock", 32.5, 0), self.gl("g-2", "Stock", 8.5, 0), self.gl_rows[0],
        ]))

    def test_matches_multiple_stock_accounts_and_equal_postings_when_native_shape_expects_them(self):
        self.assertTrue(self.matches(
            stock_debits={"Stock": ("8.50", "8.50"), "Item stock": ("24",)},
            gl_rows=[self.gl("g-1", "Stock", 8.5, 0), self.gl("g-2", "Stock", 8.5, 0),
                     self.gl("g-3", "Item stock", 24, 0), self.gl("g-4", "SRBNB", 0, 41)],
        ))

    def test_rejects_repeated_readback_of_same_gl_row(self):
        repeated = self.gl("g-1", "Stock", 8.5, 0)
        self.assertFalse(self.matches(
            stock_debits={"Stock": ("8.50", "8.50"), "Item stock": ("24",)},
            gl_rows=[repeated, repeated, self.gl("g-3", "Item stock", 24, 0),
                     self.gl("g-4", "SRBNB", 0, 41)],
        ))

    def test_rejects_missing_extra_or_duplicated_child(self):
        unknown = dict(self.sle_rows[0], voucher_detail_no="other")
        for rows in (self.sle_rows[1:], [*self.sle_rows, unknown],
                     [*self.sle_rows[1:], self.sle_rows[1]]):
            with self.subTest(rows=rows):
                self.assertFalse(self.matches(sle_rows=rows))

    def test_rejects_swapped_detail_or_bundle_on_same_item(self):
        c, a, b = self.sle_rows
        self.assertFalse(self.matches(sle_rows=[
            dict(c, voucher_detail_no="b"), a, dict(b, voucher_detail_no="c"),
        ]))
        self.assertFalse(self.matches(sle_rows=[
            dict(c, serial_and_batch_bundle="bundle-1"), a,
            dict(b, serial_and_batch_bundle="bundle-2"),
        ]))

    def test_rejects_shared_bundle_even_if_expectations_and_rows_agree(self):
        lines = self.expect["lines"] | {"c": ("LOT", "Main", "Each", 1, "8.50", "bundle-1", "8.50")}
        self.assertFalse(self.matches(
            lines=lines, sle_rows=[dict(self.sle_rows[0], serial_and_batch_bundle="bundle-1"),
                                  *self.sle_rows[1:]],
        ))

    def test_rejects_wrong_sle_scope_or_values(self):
        for field, value in (("voucher_no", "PR-2"), ("voucher_type", "Purchase Invoice"),
                             ("company", "Other"), ("is_cancelled", 1), ("item_code", "OTHER"),
                             ("warehouse", "Other"), ("stock_uom", "Pack"), ("actual_qty", -1),
                             ("actual_qty", 2), ("incoming_rate", 8), ("incoming_rate", "NaN")):
            with self.subTest(field=field, value=value):
                self.assertFalse(self.matches(sle_rows=[
                    dict(self.sle_rows[0], **{field: value}), *self.sle_rows[1:],
                ]))
        ordinary_with_bundle = dict(self.sle_rows[1], serial_and_batch_bundle="unused-bundle")
        self.assertFalse(self.matches(sle_rows=[self.sle_rows[0], ordinary_with_bundle, self.sle_rows[2]]))

    def test_rejects_wrong_sle_stock_value_difference_even_when_gl_matches(self):
        for value in (None, "8.500001", 0, -8.5, "Infinity"):
            with self.subTest(value=value):
                self.assertFalse(self.matches(sle_rows=[
                    dict(self.sle_rows[0], stock_value_difference=value), *self.sle_rows[1:],
                ]))

    def test_rejects_legacy_direct_batch_or_serial_pointer_without_bundle(self):
        c, a, b = self.sle_rows
        for pointer in ({"batch_no": "legacy-batch"}, {"serial_no": "legacy-serial"}):
            with self.subTest(pointer=pointer):
                self.assertFalse(self.matches(sle_rows=[c, dict(a, **pointer), b]))

    def test_rejects_unprojected_legacy_pointer_fields(self):
        for field in ("batch_no", "serial_no"):
            with self.subTest(field=field):
                row = self.sle_rows[0].copy()
                del row[field]
                self.assertFalse(self.matches(sle_rows=[row, *self.sle_rows[1:]]))

    def test_rejects_wrong_gl_scope_account_amount_or_direction(self):
        for field, value in (("voucher_no", "PR-2"), ("voucher_type", "Purchase Invoice"),
                             ("company", "Other"), ("is_cancelled", 1), ("account", "Other stock"),
                             ("voucher_detail_no", "a"), ("debit", 40), ("credit", 1),
                             ("credit", -1), ("debit", "NaN"), ("debit", "41.001")):
            with self.subTest(field=field, value=value):
                self.assertFalse(self.matches(gl_rows=[
                    self.gl_rows[0], dict(self.gl_rows[1], **{field: value}),
                ]))

    def test_rejects_unprojected_gl_detail(self):
        row = self.gl_rows[1].copy()
        del row["voucher_detail_no"]
        self.assertFalse(self.matches(gl_rows=[self.gl_rows[0], row]))

    def test_rejects_unexpected_gl_totals_or_extra_rows(self):
        for rows in (
            [self.gl("g-1", "Stock", 42, 0), self.gl("g-2", "SRBNB", 0, 42)],
            [*self.gl_rows, self.gl("g-4", "Stock", 0, 0)],
            [dict(self.gl_rows[0], credit=40), *self.gl_rows[1:]],
        ):
            with self.subTest(rows=rows):
                self.assertFalse(self.matches(gl_rows=rows))

    def test_rejects_roundoff_account_even_when_voucher_balances(self):
        self.assertFalse(self.matches(gl_rows=[
            self.gl_rows[0], self.gl("g-1", "Stock", "40.99", 0), self.gl("g-2", "Round Off", "0.01", 0),
        ]))

    def test_rejects_unbalanced_expected_native_profile(self):
        self.assertFalse(self.matches(received_credits=("40",), gl_rows=[
            dict(self.gl_rows[0], credit=40), *self.gl_rows[1:],
        ]))

    def snapshot(self):
        return [
            {
                "line_id": detail, "item_code": "LOT", "warehouse": "Main", "stock_uom": "Each",
                "stock_qty": qty, "valuation_rate": "0.50249", "base_net_amount": "1.005",
                "bundle": bundle, "conversion_factor": 1, "merge_group": {"cost_center": "Clinic - C"},
            }
            for detail, qty, bundle in (("b", 2, "bundle-1"), ("c", 2, "bundle-2"))
        ]

    def derive(self, lines, **overrides):
        def round_native(amount, precision):
            # Test policy only. Production caller must pin the actual native policy.
            return amount.quantize(Decimal(f"1e-{precision}"), rounding=ROUND_HALF_UP)

        return delivery_receipt_posting._derive_posting_expectations(lines, **({
            "voucher_no": "PR-1", "company": "Clinic", "warehouse": "Main",
            "stock_account": "Stock", "received_account": "SRBNB", "cost_center": "Clinic - C",
            "conversion_rate": 1, "svd_precision": 3, "base_net_precision": 3,
            "gl_precision": 2, "round_native": round_native,
        } | overrides))

    def test_derives_stored_svd_and_rounds_each_merged_gl_total_once(self):
        lines = self.snapshot()
        expected = self.derive(lines)
        self.assertIsNotNone(expected)
        self.assertEqual(expected["lines"]["b"][-1], Decimal("1.005"))
        self.assertEqual(expected["stock_debits"]["Stock"], (Decimal("2.01"),))
        self.assertEqual(expected["received_credits"], (Decimal("2.01"),))
        with self.assertRaises(TypeError):
            expected["lines"]["b"] = ()
        with self.assertRaises(TypeError):
            expected["stock_debits"]["Stock"] = ()
        with self.assertRaises(TypeError):
            expected["gl_precision"] = 3
        lines[0]["valuation_rate"] = "0.51"
        sle_rows = [
            self.sle("b", "LOT", "Each", 2, "0.50249", "bundle-1", "1.005"),
            self.sle("c", "LOT", "Each", 2, "0.50249", "bundle-2", "1.005"),
        ]
        gl_rows = [self.gl("g-1", "Stock", "2.01", 0), self.gl("g-2", "SRBNB", 0, "2.01")]
        self.assertTrue(delivery_receipt_posting._posting_matches(sle_rows, gl_rows, **expected))
        per_line_total = [self.gl("g-1", "Stock", "2.02", 0), self.gl("g-2", "SRBNB", 0, "2.02")]
        self.assertFalse(delivery_receipt_posting._posting_matches(sle_rows, per_line_total, **expected))

    def test_rejects_other_groups_and_unhandled_dimensions(self):
        for group in ({}, {"cost_center": "Other - C"},
                      {"cost_center": "Clinic - C", "project": "Project"}):
            with self.subTest(group=group):
                lines = self.snapshot()
                lines[1]["merge_group"] = group
                self.assertIsNone(self.derive(lines))

    def test_rejects_roundoff_and_unsupported_native_conversion_or_amounts(self):
        lines = self.snapshot()
        lines[1]["base_net_amount"] = "1.015"  # Would need a 0.01 round-off GL row.
        self.assertIsNone(self.derive(lines))
        self.assertIsNone(self.derive(self.snapshot(), conversion_rate="1.01"))
        for field, value in (("conversion_factor", 2), ("stock_qty", 0),
                             ("valuation_rate", "Infinity"), ("valuation_rate", "1000000000000"),
                             ("base_net_amount", 0), ("base_net_amount", "1.0051"),
                             ("warehouse", "Other"), ("line_id", "b"), ("bundle", "bundle-1")):
            with self.subTest(field=field, value=value):
                lines = self.snapshot()
                lines[1][field] = value
                self.assertIsNone(self.derive(lines))
