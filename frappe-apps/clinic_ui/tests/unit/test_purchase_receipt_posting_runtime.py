from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from os import getenv
from pathlib import Path
from sys import modules
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, mock_open, patch

from clinic_ui.core import purchase_contract
from clinic_ui.endpoints.delivery_receipt_posting import _posting_matches
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime import delivery_receipt_history, purchase_receipts

_PINNED_NATIVE_SHA256 = "4bbdb67c67aab6fe3929dc7df0b19d138b952b93b64bc3ad8660be5b5d53b750"


def flt(value, precision=None):
    number = float(value or 0)
    return round(number, precision) if precision is not None else number


class InboundFifoDouble:
    """Offline native-call double for supported positive inbound fixture inputs."""

    def __init__(self, queue):
        self.state = queue

    def get_total_stock_and_value(self):
        return (sum(qty for qty, _ in self.state), sum(qty * rate for qty, rate in self.state))

    def add_stock(self, qty, rate):
        if self.state and self.state[-1][1] == rate:
            self.state[-1][0] += qty
        elif self.state and self.state[-1][0] == 0:
            self.state[-1] = [qty, rate]
        else:
            self.state.append([qty, rate])


def native_module_doubles():
    return {
        "frappe.utils": SimpleNamespace(flt=flt),
        "erpnext.stock.valuation": SimpleNamespace(
            FIFOValuation=InboundFifoDouble, round_off_if_near_zero=flt,
        ),
        "erpnext.stock.utils": SimpleNamespace(
            is_serial_no_wise_valuation_disabled=lambda _item: False,
            get_valuation_method=lambda _item, _company: "FIFO",
        ),
    }


class PostingReadbackTests(TestCase):
    def test_keeps_extra_and_cancelled_voucher_rows_for_rejection(self):
        queries = []
        stock_rows = [{"name": f"SLE-{i}", "is_cancelled": i == 3} for i in range(1, 4)]
        accounting_rows = [{"name": f"GL-{i}", "is_cancelled": i == 3} for i in range(1, 4)]

        def get_values(doctype, filters, fields, *, as_dict, limit, for_update):
            queries.append((doctype, filters, set(fields), as_dict, limit, for_update))
            return (stock_rows if doctype == "Stock Ledger Entry" else accounting_rows)[:limit]

        frappe = SimpleNamespace(db=SimpleNamespace(get_values=get_values))
        self.assertEqual(purchase_receipts.read_posting_ledger(frappe, "PR-1", 2, for_update=True),
                         (stock_rows, accounting_rows))
        self.assertEqual([q[0] for q in queries], ["Stock Ledger Entry", "GL Entry"])
        for _, filters, _, as_dict, limit, for_update in queries:
            self.assertEqual(filters, {"voucher_type": "Purchase Receipt", "voucher_no": "PR-1"})
            self.assertEqual((as_dict, limit, for_update), (True, 3, True))
        scope = {"name", "voucher_type", "voucher_no", "voucher_detail_no", "company",
                 "is_cancelled", "posting_date"}
        self.assertEqual(queries[0][2], scope | {
            "posting_datetime", "creation", "item_code", "warehouse", "stock_uom", "actual_qty",
            "incoming_rate", "serial_and_batch_bundle", "batch_no", "serial_no", "stock_value_difference",
            "qty_after_transaction", "stock_value", "stock_queue",
        })
        self.assertEqual(queries[1][2], scope | {"account", "cost_center", "debit", "credit"})

    def test_read_only_recovery_uses_voucher_bounds_not_current_inventory(self):
        queries = []

        def get_values(doctype, filters, fields, **kwargs):
            queries.append((doctype, filters, kwargs["limit"], kwargs["for_update"]))
            return []

        frappe = SimpleNamespace(db=SimpleNamespace(get_values=get_values))
        self.assertEqual(purchase_receipts.read_posting_ledger(frappe, "PR-2", 4), ([], []))
        voucher = {"voucher_type": "Purchase Receipt", "voucher_no": "PR-2"}
        self.assertEqual(queries, [("Stock Ledger Entry", voucher, 5, False), ("GL Entry", voucher, 3, False)])


class PostingProfileFixture:
    def setUp(self):
        self.doc = Mock()
        self.doc.doctype = "Purchase Receipt"
        self.rows = [Mock(), Mock()]
        self.header = dict(name="PR-1", company="Clinic", currency="THB", docstatus=0,
                           conversion_rate=1, posting_date="2026-12-01", set_warehouse="Main",
                           cost_center="CC", posting_time="09:30:00", items=self.rows)
        self.line_values = [
            dict(name=f"line-{n}", parent="PR-1", parenttype="Purchase Receipt", parentfield="items",
                 item_code="ITEM", stock_uom="Each", uom="Each", warehouse="Main", cost_center="CC",
                 conversion_factor=1, stock_qty=n, qty=n, received_qty=n, valuation_rate="2.25",
                 base_net_amount=n * 2.25)
            for n in (1, 2)
        ]
        self.doc.get.side_effect = self.header.get
        for row, values in zip(self.rows, self.line_values):
            row.get.side_effect = values.get
            row.precision.return_value = 2
        self.inventory = {"Main": {"account": "Stock", "account_currency": "THB"}}
        self.doc.get_inventory_account_map.return_value = self.inventory
        self.doc.get_inventory_account_dict.side_effect = lambda row, accounts, **kw: accounts["Main"]
        defaults = {
            "default_inventory_account": "Stock", "stock_received_but_not_billed": "SRBNB",
        }
        self.doc.get_company_default.side_effect = lambda field, **kwargs: defaults.get(field)
        self.records = {
            ("Company", "Clinic"): dict(default_currency="THB", enable_perpetual_inventory=1,
                                         enable_item_wise_inventory_account=0, valuation_method="FIFO"),
            ("Warehouse", "Main"): dict(company="Clinic", is_group=0, disabled=0),
            ("Cost Center", "CC"): dict(company="Clinic", is_group=0, disabled=0),
            ("Account", "Stock"): dict(company="Clinic", account_currency="THB", disabled=0, is_group=0,
                                        account_type="Stock"),
            ("Account", "SRBNB"): dict(company="Clinic", account_currency="THB", disabled=0, is_group=0,
                                        account_type="Stock Received But Not Billed"),
            ("Item", "ITEM"): dict(stock_uom="Each", is_stock_item=1, has_batch_no=0, has_serial_no=0,
                                   disabled=0, valuation_method=None, is_fixed_asset=0),
        }
        self.frappe = Mock()
        self.frappe.utils.nowdate.return_value = self.header["posting_date"]
        self.frappe.utils.nowtime.return_value = "10:00:00"
        self.frappe.utils.get_datetime.side_effect = datetime.fromisoformat
        self.frappe.db.get_default.return_value = "3"
        self.frappe.db.get_value.side_effect = self.get_value
        self.frappe.db.get_values.return_value = []
        self.frappe.db.exists.return_value = None
        self.frappe.db.get_single_value.return_value = 0
        self.frappe.get_precision.return_value = 3
        self.frappe.get_hooks.return_value = []
        self.policy = patch.object(purchase_receipts, "_posting_precision",
                                   side_effect=lambda frappe, currency: (2, 2, 4, self.round_exact),
                                   create=True).start()
        self.boundary = patch.object(purchase_receipts, "_posting_boundary",
                                     return_value=(("erpnext", "16.52.1"),), create=True).start()
        self.addCleanup(patch.stopall)

    def get_value(self, doctype, name, fields, *, as_dict):
        values = self.records.get((doctype, name)) if isinstance(name, str) else None
        return {key: values[key] for key in fields if key in values} if values is not None else None

    @staticmethod
    def round_exact(value, precision):
        return value.quantize(Decimal(f"1e-{precision}"))

    def derive(self, **overrides):
        return purchase_receipts.delivery_posting_expectations(self.frappe, self.doc, **({"for_update": True} | overrides))


class PostingProfileTests(PostingProfileFixture, TestCase):
    def test_reads_exact_native_profile_for_repeated_first_inward_stock(self):
        expected, context = self.derive()
        self.assertEqual(expected["stock_debits"], {"Stock": (Decimal("6.75"),)})
        self.assertEqual(expected["received_account"], "SRBNB")
        self.assertEqual(expected["received_credits"], (Decimal("6.75"),))
        self.assertEqual(expected["lines"]["line-2"], ("ITEM", "Main", "Each", 2, Decimal("2.25"), None, 4.5))
        self.assertEqual(expected["cost_center"], "CC")
        self.assertIn(("valuation_method", "FIFO"), context)
        self.policy.assert_called_once_with(self.frappe, "THB")
        self.doc.get_inventory_account_dict.assert_any_call(self.rows[1], self.inventory, raise_error=False)
        self.frappe.db.get_values.assert_called_once_with(
            "Stock Ledger Entry", {"item_code": "ITEM", "warehouse": "Main", "is_cancelled": 0},
            delivery_receipt_history.FIELDS, as_dict=True,
            order_by="posting_datetime desc, creation desc", limit=2, for_update=True,
        )
        for row in self.rows:
            row.precision.assert_called_once_with("base_net_amount")

    def test_missing_hook_evidence_never_queries(self):
        self.boundary.return_value = None
        self.assertIsNone(self.derive())
        self.frappe.db.get_values.assert_not_called()
        self.frappe.db.get_value.assert_not_called()

    def test_read_only_draft_observation_matches_locked_recheck_until_native_drift(self):
        self.mixed()
        observed = self.derive(for_update=False)
        self.assertIsNotNone(observed)
        self.assertTrue(all(not call.kwargs["for_update"] for call in self.frappe.db.get_values.call_args_list))
        self.assertFalse(self.frappe.get_doc.call_args.kwargs["for_update"])
        self.assertEqual(observed, self.derive())
        self.line_values[0].update(valuation_rate="2.50", base_net_amount="2.50")
        self.assertNotEqual(observed, self.derive())

    def test_uses_native_child_cost_center_without_filling_blank_header(self):
        explicit = self.derive()
        for header in (None, ""):
            with self.subTest(header=header):
                self.header["cost_center"] = header
                self.assertEqual(self.derive(for_update=False), explicit)
                self.assertEqual(purchase_receipts.posting_cost_center(self.doc), "CC")
                self.assertEqual(self.header["cost_center"], header)
        self.doc.set.assert_not_called()
        for row in self.rows:
            row.set.assert_not_called()

    def test_rejects_invalid_or_differing_child_center_and_conflicting_header(self):
        self.header["cost_center"] = None
        for center in (None, "", " ", " CC", "Other"):
            with self.subTest(center=center):
                self.line_values[1]["cost_center"] = center
                self.assertIsNone(purchase_receipts.posting_cost_center(self.doc))
                self.assertIsNone(self.derive())
        self.line_values[1]["cost_center"] = "CC"
        self.header["cost_center"] = "Other"
        self.assertIsNone(purchase_receipts.posting_cost_center(self.doc))
        self.assertIsNone(self.derive())

    def test_prior_active_stock_even_if_not_for_this_company_fails_closed(self):
        self.frappe.db.get_values.return_value = [{"name": "prior"}]
        self.assertIsNone(self.derive())

    def test_nonzero_bin_without_prior_stock_fails_closed(self):
        original = self.get_value
        self.frappe.db.get_value.side_effect = lambda *args, **kw: (
            {"actual_qty": -1} if args[0] == "Bin" else original(*args, **kw)
        )
        self.assertIsNone(self.derive())

    def test_rejects_invalid_cost_center_dimensions_and_repost(self):
        self.line_values[1]["cost_center"] = "Other"
        self.assertIsNone(self.derive())
        self.line_values[1]["cost_center"] = "CC"
        for doctype in ("Accounting Dimension", "Inventory Dimension", "Cost Center Allocation",
                        "Repost Item Valuation"):
            with self.subTest(doctype=doctype):
                self.frappe.db.exists.side_effect = lambda kind, filters: kind == doctype
                self.assertIsNone(self.derive())

    def test_rejects_unsupported_settings_or_accounts(self):
        for record, field, value in (
            (("Company", "Clinic"), "enable_perpetual_inventory", 0),
            (("Company", "Clinic"), "enable_item_wise_inventory_account", 1),
            (("Company", "Clinic"), "valuation_method", "Moving Average"),
            (("Account", "Stock"), "account_currency", "USD"),
            (("Account", "SRBNB"), "company", "Other"),
            (("Item", "ITEM"), "has_batch_no", 1),
        ):
            with self.subTest(record=record, field=field):
                state = self.records[record]
                old = state[field]
                state[field] = value
                self.assertIsNone(self.derive())
                state[field] = old

    def test_rejects_nonexact_native_valuation_and_backdating(self):
        self.line_values[0]["valuation_rate"] = "2.125"
        self.line_values[0]["base_net_amount"] = "2.125"
        self.assertIsNone(self.derive())
        self.line_values[0].update(valuation_rate="2.25", base_net_amount="2.25")
        self.header["posting_date"] = "2026-11-30"
        self.assertIsNone(self.derive())

    def test_derived_matcher_requires_exact_gl_cost_center(self):
        expected, _ = self.derive()
        common = dict(voucher_type="Purchase Receipt", voucher_no="PR-1", company="Clinic", is_cancelled=0)
        stock = [dict(common, voucher_detail_no=f"line-{n}", item_code="ITEM", warehouse="Main",
                      stock_uom="Each", actual_qty=n, incoming_rate=2.25, serial_and_batch_bundle=None,
                      batch_no=None, serial_no=None, stock_value_difference=n * 2.25) for n in (1, 2)]
        gl = [dict(common, name="GL-1", account="Stock", voucher_detail_no=None, cost_center="CC",
                   debit=6.75, credit=0),
              dict(common, name="GL-2", account="SRBNB", voucher_detail_no=None, cost_center="CC",
                   debit=0, credit=6.75)]
        self.assertTrue(_posting_matches(stock, gl, **expected))
        self.assertFalse(_posting_matches(stock, [gl[0], dict(gl[1], cost_center="Other")], **expected))

    def mixed(self):
        self.line_values[1].update(item_code="LOT", serial_and_batch_bundle="BUNDLE-1")
        self.records["Item", "LOT"] = dict(self.records["Item", "ITEM"], has_batch_no=1)
        bundle = dict(name="BUNDLE-1", docstatus=self.header["docstatus"], is_cancelled=0,
                      voucher_type="Purchase Receipt", voucher_no="PR-1", voucher_detail_no="line-2",
                      item_code="LOT", warehouse="Main", company="Clinic", type_of_transaction="Inward",
                      posting_datetime=datetime(2026, 12, 1, 9, 30),
                      entries=[dict(name=f"alloc-{n}", idx=n, is_cancelled=0, batch_no=f"BATCH-{n}",
                                     qty=1, warehouse="Main", posting_datetime=datetime(2026, 12, 1, 9, 30),
                                    parent="BUNDLE-1", parentfield="entries",
                                    parenttype="Serial and Batch Bundle", incoming_rate=2.25) for n in (1, 2)])
        self.frappe.get_doc.return_value = bundle
        for n in (1, 2):
            self.records["Batch", f"BATCH-{n}"] = dict(item="LOT", disabled=0, use_batchwise_valuation=1,
                                                     expiry_date="2027-01-01")
        return bundle

    def post_bundle(self, bundle):
        self.header["docstatus"] = 1
        ledger = [dict(name=f"SLE-{n}", item_code=line["item_code"], warehouse="Main", company="Clinic",
                       voucher_type="Purchase Receipt", voucher_no="PR-1",
                       voucher_detail_no=line["name"], posting_datetime=datetime(2026, 12, 1, 9, 30),
                       creation=datetime(2026, 12, 1, 9, 30, 0, n), is_cancelled=0)
                  for n, line in enumerate(self.line_values, 1)]
        self.frappe.db.get_values.side_effect = lambda _dt, filters, fields, **kwargs: (
            [{field: row[field] for field in fields}
             for row in ledger if StockPredecessorReadTests.matches(row, filters)][:kwargs["limit"]]
        )
        bundle.update(docstatus=1, total_qty=2, total_amount=4.5, avg_rate=2.25)
        for entry in bundle["entries"]:
            entry.update(stock_value_difference=2.25, stock_queue=None)

    def test_derives_mixed_tracked_receipt_from_exact_legal_split(self):
        bundle = self.mixed()
        expected, _ = self.derive()
        self.assertEqual(expected["lines"]["line-2"][-2:], ("BUNDLE-1", Decimal("4.50")))
        self.frappe.get_doc.assert_called_once_with("Serial and Batch Bundle", "BUNDLE-1", for_update=True)
        bundle["entries"][0]["qty"] = 0.5
        self.assertIsNone(self.derive())
        bundle["entries"][0]["qty"] = 1
        bundle["entries"][0]["incoming_rate"] = "2.250001"
        self.assertIsNone(self.derive())

    def test_initial_pair_locks_follow_pair_order_not_signed_line_order(self):
        self.mixed()
        self.rows.reverse()
        expected, context = self.derive()
        self.assertEqual(tuple(expected["lines"]), ("line-2", "line-1"))
        self.assertEqual(tuple(fact[0] for fact in dict(context)["native_lines"]), ("line-2", "line-1"))
        locked = [call.args[1]["item_code"] for call in self.frappe.db.get_values.call_args_list
                  if call.args[0] == "Stock Ledger Entry" and call.kwargs["for_update"]]
        self.assertEqual(locked, ["ITEM", "LOT"])

    def test_pending_repost_makes_authorized_historical_proof_unavailable(self):
        self.post_bundle(self.mixed())
        self.frappe.db.exists.side_effect = lambda doctype, filters: "REPOST" if doctype == "Repost Item Valuation" else None
        with self.assertRaises(delivery_receipt_history.StockPredecessorUnavailable):
            self.derive(posted=True, for_update=False)
        self.assertIsNone(self.derive(posted=True, for_update=True))
        self.frappe.db.exists.side_effect = RuntimeError("repost read failed")
        with self.assertRaisesRegex(RuntimeError, "^repost read failed$"):
            self.derive(posted=True, for_update=False)

    def test_posted_candidate_lot_same_day_drift_is_not_proof(self):
        bundle = self.mixed()
        self.post_bundle(bundle)
        self.assertIsNotNone(self.derive(posted=True))
        for record in (bundle, bundle["entries"][0]):
            with self.subTest(record=record["name"]):
                stamp = record["posting_datetime"]
                record["posting_datetime"] += timedelta(microseconds=1)
                self.assertIsNone(self.derive(posted=True))
                record["posting_datetime"] = stamp

    def test_posted_recomputes_same_context_without_current_bin_or_posted_voucher_values(self):
        bundle = self.mixed()
        before, context = self.derive()
        self.post_bundle(bundle)
        self.frappe.utils.nowdate.return_value = "2026-12-19"
        self.frappe.db.reset_mock()
        after, recovered = self.derive(posted=True, for_update=False)
        self.assertEqual((before, context), (after, recovered))
        self.assertFalse(any(call.args[0] == "Bin" for call in self.frappe.db.get_value.call_args_list))
        target_read, *historical_reads = self.frappe.db.get_values.call_args_list
        self.assertNotIn("stock_value_difference", target_read.args[2])
        for call in historical_reads:
            self.assertIn(call.args[1]["posting_datetime"],
                          ("2026-12-01 09:30:00.000000", ("<", "2026-12-01 09:30:00.000000")))
        original = self.frappe.db.get_values.side_effect
        self.frappe.db.get_values.side_effect = lambda *args, **kw: (
            [{"name": "earlier other voucher"}] if isinstance(args[1].get("posting_datetime"), tuple)
            else original(*args, **kw)
        )
        self.assertIsNone(self.derive(posted=True))

    def test_posted_bundle_values_and_ordered_fifo_queues_are_independent_of_matching_ledgers(self):
        bundle = self.mixed()
        self.line_values[1].update(valuation_rate=4, base_net_amount=8)
        for n in (1, 2):
            self.records["Batch", f"BATCH-{n}"]["use_batchwise_valuation"] = 0
        first, second = bundle["entries"]
        first.update(qty=0.5, incoming_rate=4)
        second.update(qty=1.5, incoming_rate=4)
        draft = self.derive()
        self.post_bundle(bundle)
        bundle.update(total_amount=8, avg_rate=4)
        first.update(stock_value_difference=2, stock_queue="[[0.5, 4.0]]")
        second.update(stock_value_difference=6, stock_queue="[[0.5,4],[1.5,4]]")
        self.assertEqual(draft, self.derive(posted=True))

        expected, _ = draft
        common = dict(voucher_type="Purchase Receipt", voucher_no="PR-1", company="Clinic", is_cancelled=0)
        stock = [
            dict(common, voucher_detail_no=detail, item_code=item, warehouse="Main", stock_uom="Each",
                 actual_qty=qty, incoming_rate=rate, serial_and_batch_bundle=ref, batch_no=None, serial_no=None,
                 stock_value_difference=value)
            for detail, item, qty, rate, ref, value in (
                ("line-1", "ITEM", 1, 2.25, None, 2.25), ("line-2", "LOT", 2, 4, "BUNDLE-1", 8),
            )
        ]
        gl = [
            dict(common, name=f"GL-{n}", account=account, voucher_detail_no=None, cost_center="CC",
                 debit=dr, credit=cr)
            for n, account, dr, cr in ((1, "Stock", 10.25, 0), (2, "SRBNB", 0, 10.25))
        ]
        for row, field, stale in (
            (bundle, "total_qty", 1), (bundle, "total_amount", 7), (bundle, "avg_rate", 3),
            (first, "stock_value_difference", 0), (second, "stock_value_difference", "6.0001"),
            (second, "stock_queue", "[[1.5,4],[0.5,4]]"),
            (second, "stock_queue", "[[0.5,4],[1.5,4.001]]"),
            (second, "stock_queue", "[[1.5,4]]"),
            (second, "stock_queue", '[["0.5",4],[1.5,4]]'),
            (second, "idx", 1), (second, "is_cancelled", 1), (second, "is_cancelled", None),
        ):
            with self.subTest(field=field, stale=stale):
                self.assertTrue(_posting_matches(stock, gl, **expected))
                current = row[field]
                row[field] = stale
                self.assertIsNone(self.derive(posted=True))
                row[field] = current

    def test_rejects_populated_batchwise_queue_and_missing_native_precision(self):
        bundle = self.mixed()
        self.post_bundle(bundle)
        bundle["entries"][0]["stock_queue"] = "[]"
        self.assertIsNone(self.derive(posted=True))
        bundle["entries"][0]["stock_queue"] = None
        self.frappe.get_precision.return_value = None
        self.assertIsNone(self.derive(posted=True))

    def test_rejects_repeated_tracked_item_without_proven_cross_bundle_order(self):
        second = self.mixed()
        self.line_values[0].update(item_code="LOT", serial_and_batch_bundle="BUNDLE-0")
        first = dict(second, name="BUNDLE-0", voucher_detail_no="line-1",
                     entries=[dict(second["entries"][0], name="alloc-0", parent="BUNDLE-0")])
        self.frappe.get_doc.side_effect = lambda doctype, name, **kw: {"BUNDLE-0": first, "BUNDLE-1": second}[name]
        self.assertIsNone(self.derive())


class NativePostingBoundaryTests(TestCase):
    medical_record = (
        "healthcare.healthcare.doctype.patient_history_settings.patient_history_settings.create_medical_record"
    )

    def active_hooks(self):
        frappe = Mock()
        wildcard = {
            "after_delete": ["frappe.core.doctype.permission_log.permission_log.make_perm_log"],
            "after_rename": ["frappe.desk.notifications.clear_doctype_notifications"],
            "on_trash": ["frappe.files", "healthcare.cleanup"],
            "on_cancel": ["frappe.workflow", "healthcare.cancel"],
            "on_update_after_submit": ["frappe.workflow", "healthcare.update"],
            "on_submit": [self.medical_record],
        }
        frappe.get_hooks.return_value = {"doc_events": {"*": wildcard}}
        frappe.get_installed_apps.return_value = ("frappe", "erpnext", "healthcare", "clinic_ui")
        frappe.get_app_path.return_value = "/native/healthcare/healthcare/doctype/patient_history_settings/patient_history_settings.py"
        frappe.get_meta.side_effect = lambda doctype: SimpleNamespace(module="Accounts" if doctype == "GL Entry" else "Stock")
        return frappe, wildcard

    def reviewed_medical_source(self, frappe, *, source=b"reviewed"):
        with (patch.object(Gateway, "native_purchase_boundary_problem", return_value=None),
              patch("builtins.open", mock_open(read_data=source)),
              patch("importlib.util.find_spec", return_value=SimpleNamespace(origin=frappe.get_app_path.return_value)),
              patch.object(purchase_receipts, "_MEDICAL_RECORD_SOURCE_SHA256",
                           sha256(b"reviewed").hexdigest(), create=True)):
            return purchase_receipts._posting_boundary(frappe)

    def test_accepts_standard_wildcard_shape_with_pinned_non_healthcare_submit_callback(self):
        frappe, _ = self.active_hooks()
        result = self.reviewed_medical_source(frappe)
        self.assertIsNotNone(result)
        self.assertIn(sha256(b"reviewed").hexdigest(), repr(result))
        for doctype in ("Purchase Receipt", "Serial and Batch Bundle", "Stock Ledger Entry", "GL Entry"):
            frappe.get_meta.assert_any_call(doctype)

    def test_rejects_unknown_submit_handler_changed_source_and_healthcare_document(self):
        frappe, wildcard = self.active_hooks()
        wildcard["on_submit"].append("custom.on_submit")
        self.assertIsNone(self.reviewed_medical_source(frappe))
        wildcard["on_submit"].pop()
        self.assertIsNone(self.reviewed_medical_source(frappe, source=b"changed"))
        frappe.get_meta.side_effect = lambda dt: SimpleNamespace(module="Healthcare" if dt == "GL Entry" else "Stock")
        self.assertIsNone(self.reviewed_medical_source(frappe))

    def test_rejects_participating_before_submit_and_direct_hooks(self):
        frappe, wildcard = self.active_hooks()
        wildcard["before_submit"] = ["custom.before_submit"]
        self.assertIsNone(self.reviewed_medical_source(frappe))
        del wildcard["before_submit"]
        frappe.get_hooks.return_value["doc_events"]["GL Entry"] = {"on_submit": ["custom.gl"]}
        self.assertIsNone(self.reviewed_medical_source(frappe))

    def test_accepts_erpnext_only_empty_submit_hook_without_waiving_other_baseline_checks(self):
        frappe, wildcard = self.active_hooks()
        wildcard["on_submit"] = []
        frappe.get_installed_apps.return_value = ("frappe", "erpnext", "clinic_ui")
        snapshot = {
            "versions": dict(purchase_contract.REVIEWED_VERSIONS, healthcare=None),
            "source_sha256": purchase_contract.REVIEWED_SOURCE_SHA256,
            "controller_mro": purchase_contract.REVIEWED_MRO,
            "submittable": {"Purchase Order": 1, "Purchase Receipt": 1},
            "enabled_server_scripts": 0, "doc_events": {},
            "wildcard_doc_events": purchase_contract.REVIEWED_WILDCARD_EVENTS,
            "scheduler_purchase_jobs": (), "class_overrides": {},
            "fence_kinds": purchase_contract.PURCHASE_KINDS,
        }
        with (patch.object(Gateway, "native_purchase_boundary_problem", return_value="versions drift for healthcare"),
              patch.object(Gateway, "_collect_purchase_boundary_snapshot", return_value=snapshot)):
            result = purchase_receipts._posting_boundary(frappe)
            self.assertIsNotNone(result)
            self.assertNotIn("16.6.1", repr(result))
            snapshot["enabled_server_scripts"] = 1
            self.assertIsNone(purchase_receipts._posting_boundary(frappe))
        frappe.get_app_path.assert_not_called()

    def test_uses_stock_value_and_company_currency_debit_precisions(self):
        frappe = Mock()
        fields = {"stock_value": object(), "stock_value_difference": object(),
                  "incoming_rate": object(), "debit": object()}
        frappe.get_meta.return_value.get_field.side_effect = fields.get
        precisions = {fields["stock_value"]: 4, fields["stock_value_difference"]: 4,
                      fields["incoming_rate"]: 5, fields["debit"]: 2}
        precision = Mock(side_effect=lambda field, **kwargs: precisions[field])
        rounded = Mock(return_value=1.25)
        with patch.dict(modules, {
            "frappe.model.meta": SimpleNamespace(get_field_precision=precision),
            "frappe.utils": SimpleNamespace(rounded=rounded),
        }):
            svd, gl, rate, adapter = purchase_receipts._posting_precision(frappe, "THB")
            self.assertEqual((svd, gl, rate), (4, 2, 5))
            self.assertEqual(adapter(Decimal("1.25"), 2), 1.25)
        precision.assert_any_call(fields["stock_value"])
        precision.assert_any_call(fields["debit"], currency="THB")
        rounded.assert_called_once_with(1.25, 2)

    def test_rejects_extra_regional_receipt_gl_hook(self):
        frappe = Mock()
        frappe.get_hooks.return_value = {"regional_overrides": {"Country": {
            "erpnext.stock.doctype.purchase_receipt.purchase_receipt.update_regional_gl_entries": "custom.hook",
        }}}
        with patch.object(Gateway, "native_purchase_boundary_problem", return_value=None):
            self.assertIsNone(purchase_receipts._posting_boundary(frappe))


class StockPredecessorReadTests(TestCase):
    """Native ledger order and offset semantics, independent of posting."""

    stamp = dict(posting_datetime=datetime(2026, 12, 1, 8, 0), creation=datetime(2026, 12, 1, 8, 0, 1))

    def setUp(self):
        self.queries = []
        self.rows = [self.ledger_row(name="SLE-A")]
        self.frappe = SimpleNamespace(db=SimpleNamespace(get_values=self.get_values))
        self.addCleanup(patch.stopall)

    def ledger_row(self, **overrides):
        row = dict(
            name="SLE", voucher_type="Purchase Receipt", voucher_no="MAT-PRE-2026-00001",
            voucher_detail_no="line", item_code="ITEM", warehouse="Main", is_cancelled=0,
            actual_qty=4, incoming_rate=10.25, qty_after_transaction=4, valuation_rate=10.25,
            stock_value=41.0, stock_value_difference=41.0, stock_queue="[[4, 10.25]]",
            batch_no=None, serial_and_batch_bundle=None, serial_no=None, company="Clinic", stock_uom="Each",
            **self.stamp,
        )
        row.update(overrides)
        return row

    @staticmethod
    def comparable(value):
        return value.strftime("%Y-%m-%d %H:%M:%S.%f") if isinstance(value, datetime) else value

    @classmethod
    def matches(cls, row, filters):
        for field, wanted in filters.items():
            actual = cls.comparable(row[field])
            if isinstance(wanted, tuple):
                operator, expected = wanted
                expected = cls.comparable(expected)
                if operator == "<" and not actual < expected:
                    return False
                if operator == "<=" and not actual <= expected:
                    return False
                if operator == "!=" and not actual != expected:
                    return False
            elif actual != cls.comparable(wanted):
                return False
        return True

    def get_values(self, doctype, filters, fields, *, as_dict, order_by=None, limit=None,
                   for_update=False):
        self.queries.append((filters, tuple(fields), order_by, limit, for_update))
        rows = [row for row in self.rows if self.matches(row, filters)]
        rows.sort(key=lambda row: (row["posting_datetime"], row["creation"]), reverse=True)
        return [{field: row[field] for field in fields} for row in rows[:limit]]

    def read(self, **overrides):
        return delivery_receipt_history.read_stock_predecessor(self.frappe, "ITEM", "Main", **overrides)

    def test_reads_the_native_tail_with_a_bounded_unique_order(self):
        snapshot = self.read()
        self.assertEqual(snapshot["name"], "SLE-A")
        self.assertEqual((snapshot["posting_datetime"], snapshot["creation"]),
                         ("2026-12-01 08:00:00.000000", "2026-12-01 08:00:01.000000"))
        self.assertEqual(snapshot["stock_queue"], ((Decimal("4"), Decimal("10.25")),))
        self.assertEqual(self.queries, [(
            {"item_code": "ITEM", "warehouse": "Main", "is_cancelled": 0},
            delivery_receipt_history.FIELDS, "posting_datetime desc, creation desc", 2, False,
        )])
        self.read(for_update=True)
        self.assertTrue(self.queries[-1][4])

    def test_returns_none_only_for_no_active_rows(self):
        self.rows = []
        self.assertIsNone(self.read())
        self.assertIsNone(self.read(before=(datetime(2026, 12, 1, 9, 0), datetime(2026, 12, 1, 9, 0, 1))))

    def test_cursor_excludes_the_target_row_and_keeps_the_native_creation_tiebreak(self):
        first = self.ledger_row(name="SLE-A")
        earlier = self.ledger_row(name="SLE-B", posting_datetime=datetime(2026, 12, 1, 9, 0),
                                  creation=datetime(2026, 12, 1, 9, 0, 1))
        target = self.ledger_row(name="SLE-TARGET", posting_datetime=datetime(2026, 12, 1, 9, 0),
                                 creation=datetime(2026, 12, 1, 9, 0, 5))
        self.rows = [first, earlier, target]
        self.assertEqual(self.read(before=("2026-12-01 09:00:00", "2026-12-01 09:00:05"))["name"],
                         "SLE-B")
        self.assertEqual(self.read(before=("2026-12-01 09:00:00", "2026-12-01 09:00:01"))["name"],
                         "SLE-A")
        self.assertEqual([query[0] for query in self.queries[-2:]], [
            {"item_code": "ITEM", "warehouse": "Main", "is_cancelled": 0,
             "posting_datetime": "2026-12-01 09:00:00.000000",
             "creation": ("<", "2026-12-01 09:00:01.000000")},
            {"item_code": "ITEM", "warehouse": "Main", "is_cancelled": 0,
             "posting_datetime": ("<", "2026-12-01 09:00:00.000000")},
        ])

    def test_rejects_a_repeated_native_sort_key(self):
        duplicate = self.ledger_row(name="SLE-B")
        self.rows = [self.ledger_row(), duplicate]
        with self.assertRaises(delivery_receipt_history.StockPredecessorUnavailable):
            self.read()

    def test_rejects_a_source_that_ignores_the_native_order(self):
        later = self.ledger_row(name="SLE-LATER", posting_datetime=datetime(2026, 12, 1, 9, 0))
        self.frappe = SimpleNamespace(db=SimpleNamespace(
            get_values=lambda *args, **kwargs: [self.ledger_row(), later]))
        with self.assertRaises(delivery_receipt_history.StockPredecessorUnavailable):
            self.read()

    def test_rejects_malformed_rows_and_queues(self):
        for overrides in (
            dict(stock_queue='[["a", 1]]'), dict(stock_queue="[[1, NaN]]"), dict(stock_queue="{}"),
            dict(qty_after_transaction=None),
        ):
            with self.subTest(overrides=overrides):
                self.rows = [self.ledger_row(**overrides)]
                with self.assertRaises(delivery_receipt_history.StockPredecessorUnavailable):
                    self.read()
        for overrides in (dict(item_code="OTHER"), dict(is_cancelled=1), dict(name="")):
            with self.subTest(unfiltered=overrides):
                row = self.ledger_row(**overrides)
                self.frappe = SimpleNamespace(db=SimpleNamespace(
                    get_values=lambda *args, **kwargs: [{field: row[field] for field in args[2]}]))
                with self.assertRaises(delivery_receipt_history.StockPredecessorUnavailable):
                    self.read()
        self.frappe = SimpleNamespace(db=SimpleNamespace(
            get_values=lambda *args, **kwargs: [{"name": "SLE-INCOMPLETE"}]))
        with self.assertRaises(delivery_receipt_history.StockPredecessorUnavailable):
            self.read()


class RepeatPostingProfileTests(PostingProfileFixture, TestCase):
    """Repeat receipts prove the inbound transition against read-only history."""

    stamp = dict(posting_datetime=datetime(2026, 12, 1, 8, 15), creation=datetime(2026, 12, 1, 8, 15, 2))

    def setUp(self):
        super().setUp()
        self.rows.pop()
        self.line_values.pop()
        self.header["name"] = "PR-2"
        self.line_values[0].update(parent="PR-2", valuation_rate="12.34", base_net_amount="12.34")
        self.ledger = [self.predecessor()]
        self.queries = []
        self.frappe.db.get_values.side_effect = self.get_values
        self.native = native_module_doubles()

    def predecessor(self, **overrides):
        row = dict(
            name="SLE-PREV", voucher_type="Purchase Receipt", voucher_no="MAT-PRE-2026-00009",
            voucher_detail_no="prev-line", item_code="ITEM", warehouse="Main", is_cancelled=0,
            actual_qty=4, incoming_rate=10.25, qty_after_transaction=4, valuation_rate=10.25,
            stock_value=41.0, stock_value_difference=41.0, stock_queue="[[4, 10.25]]",
            batch_no=None, serial_and_batch_bundle=None, serial_no=None, company="Clinic", stock_uom="Each",
            **self.stamp,
        )
        row.update(overrides)
        return row

    def get_values(self, doctype, filters, fields, *, as_dict, order_by=None, limit=None,
                   for_update=False):
        self.queries.append((doctype, dict(filters), tuple(fields), order_by, limit, for_update))
        if doctype != "Stock Ledger Entry":
            return []
        rows = [row for row in self.ledger if StockPredecessorReadTests.matches(row, filters)]
        rows.sort(key=lambda row: (row["posting_datetime"], row["creation"]), reverse=True)
        return [{field: row[field] for field in fields} for row in rows[:limit]]

    def derive(self, **overrides):
        with patch.dict(modules, self.native):
            return super().derive(**overrides)

    def test_repeat_from_positive_tail_produces_fifo_and_accounting_proof(self):
        expected, context = self.derive()
        self.assertEqual(expected["stock_debits"], {"Stock": (Decimal("12.34"),)})
        self.assertEqual(expected["received_credits"], (Decimal("12.34"),))
        self.assertEqual(tuple(expected["stock_transitions"]), ("line-1",))
        self.assertEqual(expected["stock_transitions"]["line-1"], (
            "ITEM", "Main", Decimal("1"), Decimal("12.34"), Decimal("12.34"), Decimal("5.000"),
            Decimal("53.34"),
            ((Decimal("4"), Decimal("10.25")), (Decimal("1"), Decimal("12.34"))),
        ))
        signed = dict(context)
        self.assertEqual([entry[0] for entry in signed["stock_transitions"]], ["line-1"])
        snapshot = signed["stock_predecessors"][0][2]
        self.assertEqual((snapshot["name"], snapshot["voucher_no"]), ("SLE-PREV", "MAT-PRE-2026-00009"))
        self.assertEqual((snapshot["posting_datetime"], snapshot["creation"]),
                         ("2026-12-01 08:15:00.000000", "2026-12-01 08:15:02.000000"))
        # The proof reads only earlier history: no voucher scoped or posted row.
        self.assertTrue(self.queries)
        for doctype, filters, _fields, order_by, limit, for_update in self.queries:
            self.assertEqual((doctype, order_by, limit, for_update),
                             ("Stock Ledger Entry", "posting_datetime desc, creation desc", 2, True))
            self.assertEqual(set(filters), {"item_code", "warehouse", "is_cancelled"})

    def test_repeat_from_zero_after_issue_preserves_history(self):
        self.ledger = [self.predecessor(
            name="SLE-ISSUE", voucher_type="Stock Entry", voucher_no="MAT-STE-2026-00004",
            voucher_detail_no="issue-line", actual_qty=-4, incoming_rate=0, qty_after_transaction=0,
            valuation_rate=10.25, stock_value=0.0, stock_value_difference=-41.0,
            stock_queue="[[0, 10.25]]",
        )]
        self.line_values[0].update(stock_qty=2, qty=2, received_qty=2, base_net_amount="24.68")
        expected, context = self.derive()
        self.assertEqual(expected["stock_debits"], {"Stock": (Decimal("24.68"),)})
        self.assertEqual(expected["received_credits"], (Decimal("24.68"),))
        transition = expected["stock_transitions"]["line-1"]
        self.assertEqual(transition[4:], (Decimal("24.68"), Decimal("2.000"), Decimal("24.68"),
                                          ((Decimal("2"), Decimal("12.34")),)))
        snapshot = dict(context)["stock_predecessors"][0][2]
        self.assertEqual((snapshot["name"], snapshot["voucher_no"]), ("SLE-ISSUE", "MAT-STE-2026-00004"))
        self.assertEqual(snapshot["stock_queue"], ((Decimal("0"), Decimal("10.25")),))

    def test_same_rate_repeat_uses_native_layer_merge(self):
        self.line_values[0].update(stock_qty=2, qty=2, received_qty=2, valuation_rate="10.25",
                                   base_net_amount="20.50")
        expected, _ = self.derive()
        self.assertEqual(expected["stock_transitions"]["line-1"][7],
                         ((Decimal("6"), Decimal("10.25")),))
        self.assertEqual(expected["stock_debits"], {"Stock": (Decimal("20.50"),)})

    def test_recovery_uses_voucher_position_not_current_tail(self):
        draft = self.derive()
        self.header["docstatus"] = 1
        target = self.predecessor(
            name="SLE-TARGET", voucher_no="PR-2", voucher_detail_no="line-1",
            posting_datetime=datetime(2026, 12, 1, 9, 30), creation=datetime(2026, 12, 1, 9, 30, 1),
            stock_value_difference=999, stock_value=999, stock_queue="invalid",
        )
        self.ledger.extend((target, self.predecessor(
            name="SLE-LATER", posting_datetime=datetime(2026, 12, 1, 9, 30),
            creation=datetime(2026, 12, 1, 9, 30, 2), stock_queue="not the prior queue",
        )))
        self.assertEqual(self.derive(posted=True, for_update=False), draft)
        # Historical native order uses creation within a posting timestamp,
        # even though a draft may not offer posting at that same timestamp.
        self.ledger[0]["posting_datetime"] = target["posting_datetime"]
        self.ledger[0]["creation"] = datetime(2026, 12, 1, 9, 30, 0, 1)
        posted, context = self.derive(posted=True, for_update=False)
        self.assertEqual(posted, draft[0])
        self.assertEqual(dict(context)["stock_predecessors"][0][2]["name"], "SLE-PREV")
        self.assertTrue(all("stock_value_difference" not in fields for _, filters, fields, *_ in self.queries
                            if filters.get("voucher_no") == "PR-2"))

    def test_historical_position_unavailable_is_distinct_from_native_failure(self):
        self.header["docstatus"] = 1
        with self.assertRaises(delivery_receipt_history.StockPredecessorUnavailable):
            self.derive(posted=True, for_update=False)
        self.frappe.db.get_values.side_effect = RuntimeError("ledger storage")
        with self.assertRaisesRegex(RuntimeError, "^ledger storage$"):
            self.derive(posted=True, for_update=False)

    def test_missing_or_denied_predecessor_bundle_does_not_become_unverified_status(self):
        self.tracked_repeat(batchwise=1)
        self.header["docstatus"] = 1
        self.ledger.append(self.predecessor(
            name="SLE-TARGET", voucher_no="PR-2", voucher_detail_no="line-1",
            posting_datetime=datetime(2026, 12, 1, 9, 30), creation=datetime(2026, 12, 1, 9, 30, 1),
        ))
        self.frappe.DoesNotExistError = LookupError
        self.frappe.PermissionError = PermissionError
        for error in (LookupError, PermissionError):
            with self.subTest(error=error):
                self.frappe.get_doc.side_effect = error("predecessor bundle")
                with self.assertRaisesRegex(error, "^predecessor bundle$"):
                    self.derive(posted=True, for_update=False)

    def test_posted_repeat_rejects_foreign_row_at_exact_target_key(self):
        self.header["docstatus"] = 1
        target = self.predecessor(
            name="SLE-TARGET", voucher_no="PR-2", voucher_detail_no="line-1",
            posting_datetime=datetime(2026, 12, 1, 9, 30), creation=datetime(2026, 12, 1, 9, 30, 1),
        )
        self.ledger.extend((target, dict(target, name="SLE-COLLISION", voucher_type="Stock Entry")))
        self.assertIsNone(self.derive(posted=True))
        self.ledger[-1]["is_cancelled"] = 1
        self.assertIsNotNone(self.derive(posted=True))

    def test_posted_first_inward_rejects_later_created_foreign_row_at_same_time(self):
        self.header["docstatus"] = 1
        self.line_values[0].update(valuation_rate="10.25", base_net_amount="10.25")
        target = self.predecessor(
            name="SLE-TARGET", voucher_no="PR-2", voucher_detail_no="line-1",
            posting_datetime=datetime(2026, 12, 1, 9, 30), creation=datetime(2026, 12, 1, 9, 30, 1),
        )
        self.ledger = [target, dict(target, name="SLE-FOREIGN", voucher_no="PR-OTHER",
                                    creation=datetime(2026, 12, 1, 9, 30, 2))]
        self.assertIsNone(self.derive(posted=True))
        self.ledger[-1]["posting_datetime"] = datetime(2026, 12, 1, 9, 31)
        self.assertEqual(dict(self.derive(posted=True)[1])["profile"], "fifo-first-inward-v1")

    def tracked_repeat(self, *, batchwise=0):
        self.records["Item", "ITEM"]["has_batch_no"] = 1
        self.line_values[0].update(stock_qty=2, qty=2, received_qty=2, valuation_rate="10.25",
                                   base_net_amount="20.50", serial_and_batch_bundle="BUNDLE-NEW")
        self.records["Batch", "Batch-X"] = dict(
            item="ITEM", disabled=0, use_batchwise_valuation=batchwise, expiry_date="2027-01-01",
        )
        prior = self.ledger[0]
        prior["serial_and_batch_bundle"] = "BUNDLE-PREV"
        if batchwise:
            prior["stock_queue"] = "[]"
        bundles = {}
        for bundle, voucher, detail, qty, status in (
            ("BUNDLE-PREV", prior["voucher_no"], prior["voucher_detail_no"], 4, 1),
            ("BUNDLE-NEW", "PR-2", "line-1", 2, 0),
        ):
            stamp = prior["posting_datetime"] if status else datetime(2026, 12, 1, 9, 30)
            entry = dict(name=f"{bundle}-entry", qty=qty, batch_no="Batch-X", idx=1, is_cancelled=0,
                         warehouse="Main", parent=bundle, parenttype="Serial and Batch Bundle",
                         parentfield="entries", incoming_rate="10.25", posting_datetime=stamp)
            bundles[bundle] = dict(name=bundle, voucher_no=voucher, voucher_detail_no=detail,
                                   company="Clinic", warehouse="Main", item_code="ITEM",
                                   voucher_type="Purchase Receipt", type_of_transaction="Inward",
                                   docstatus=status, is_cancelled=0, entries=[entry], posting_datetime=stamp)
        bundles["BUNDLE-PREV"].update(total_qty=4, total_amount=41, avg_rate=10.25)
        bundles["BUNDLE-PREV"]["entries"][0].update(
            stock_queue=None if batchwise else "[[4,10.25]]", stock_value_difference=41,
        )
        self.frappe.get_doc.side_effect = lambda _dt, name, **_kw: bundles[name]
        return bundles

    def test_non_batchwise_repeat_appends_bundle_layers_without_merging(self):
        bundles = self.tracked_repeat()
        expected, context = self.derive()
        self.assertEqual(expected["stock_debits"], {"Stock": (Decimal("20.50"),)})
        self.assertEqual(expected["stock_transitions"]["line-1"][7],
                         ((Decimal("4"), Decimal("10.25")), (Decimal("2"), Decimal("10.25"))))
        self.assertEqual(dict(context)["stock_predecessors"][0][2]["serial_and_batch_bundle"], "BUNDLE-PREV")
        self.header["docstatus"] = 1
        self.ledger.append(self.predecessor(
            name="SLE-TARGET", voucher_no="PR-2", voucher_detail_no="line-1",
            posting_datetime=datetime(2026, 12, 1, 9, 30), creation=datetime(2026, 12, 1, 9, 30, 1),
        ))
        current = bundles["BUNDLE-NEW"]
        current.update(docstatus=1, total_qty=2, total_amount="20.50", avg_rate="10.25")
        current["entries"][0].update(stock_value_difference="20.50", stock_queue="[[4,10.25],[2,10.25]]")
        self.assertEqual(self.derive(posted=True), (expected, context))
        current["entries"][0]["stock_queue"] = "[[6,10.25]]"
        self.assertIsNone(self.derive(posted=True))

    def test_rejects_unproved_tracked_repeat_baseline(self):
        prior = self.tracked_repeat()["BUNDLE-PREV"]
        prior["entries"][0]["stock_queue"] = "[[3,10.25]]"
        self.assertIsNone(self.derive())
        prior["entries"][0]["stock_queue"] = "[[4,10.25]]"
        self.records["Batch", "Batch-X"]["use_batchwise_valuation"] = 1
        self.assertIsNone(self.derive())

    def test_predecessor_lot_same_day_drift_is_not_a_repeat_baseline(self):
        prior = self.tracked_repeat(batchwise=1)["BUNDLE-PREV"]
        self.assertIsNotNone(self.derive())
        prior["entries"][0]["posting_datetime"] += timedelta(microseconds=1)
        self.assertIsNone(self.derive())

    def test_batchwise_repeat_proves_split_inward_with_empty_fifo_queue(self):
        bundles = self.tracked_repeat(batchwise=1)
        opening = bundles["BUNDLE-PREV"]["entries"]
        opening[0].update(qty=1, stock_value_difference="10.25")
        for idx, qty, value in ((2, 1, "10.25"), (3, 2, "20.50")):
            batch = f"Opening-{idx}"
            self.records["Batch", batch] = dict(self.records["Batch", "Batch-X"])
            opening.append(dict(opening[0], name=batch, idx=idx, batch_no=batch,
                                qty=qty, stock_value_difference=value))
        self.line_values[0].update(valuation_rate="12.34", base_net_amount="24.68")
        current = bundles["BUNDLE-NEW"]
        first = current["entries"][0]
        first.update(qty=1, incoming_rate="12.34")
        current["entries"].append(dict(first, name="split-2", idx=2, batch_no="Batch-Y"))
        self.records["Batch", "Batch-Y"] = dict(self.records["Batch", "Batch-X"])
        expected, context = self.derive()
        self.assertEqual(expected["stock_debits"], {"Stock": (Decimal("24.68"),)})
        self.assertEqual(expected["received_credits"], (Decimal("24.68"),))
        self.assertEqual(expected["stock_transitions"]["line-1"][4:],
                         (Decimal("24.68"), Decimal("6"), Decimal("65.68"), ()))
        self.assertEqual(dict(context)["stock_predecessors"][0][2]["stock_value"], Decimal("41"))
        self.header["docstatus"] = 1
        self.ledger.append(self.predecessor(
            name="SLE-TARGET", voucher_no="PR-2", voucher_detail_no="line-1",
            posting_datetime=datetime(2026, 12, 1, 9, 30), creation=datetime(2026, 12, 1, 9, 30, 1),
        ))
        current.update(docstatus=1, total_qty=2, total_amount="24.68", avg_rate="12.34")
        for entry in current["entries"]:
            entry.update(stock_value_difference="12.34", stock_queue=None)
        self.assertEqual(self.derive(posted=True), (expected, context))
        # Same aggregate quantity and amount, but wrong amount for both lots.
        current["entries"][0]["stock_value_difference"] = "12.35"
        current["entries"][1]["stock_value_difference"] = "12.33"
        self.assertIsNone(self.derive(posted=True))
        current["entries"][0]["stock_value_difference"] = "12.34"
        current["entries"][1]["stock_value_difference"] = "12.34"
        self.ledger[0]["stock_value"] = 40
        self.assertIsNone(self.derive(posted=True))

    def test_rejects_mixed_tracking_mode_and_stale_batchwise_child_queue(self):
        bundles = self.tracked_repeat(batchwise=1)
        entry = bundles["BUNDLE-NEW"]["entries"][0]
        entry["stock_queue"] = "[[5,10.25]]"
        self.assertIsNone(self.derive())
        entry["stock_queue"] = None
        self.records["Batch", "Batch-Y"] = dict(self.records["Batch", "Batch-X"], use_batchwise_valuation=0)
        entry.update(qty=1)
        bundles["BUNDLE-NEW"]["entries"].append(dict(entry, name="split-2", idx=2, batch_no="Batch-Y"))
        self.assertIsNone(self.derive())

    def test_batchwise_repeat_replays_predecessor_from_positive_earlier_anchor(self):
        self.tracked_repeat(batchwise=1)
        self.ledger[0].update(qty_after_transaction=7, stock_value="71.75")
        self.ledger.append(self.predecessor(
            name="SLE-OPEN", voucher_no="MAT-PRE-2026-00008", serial_and_batch_bundle="BUNDLE-OPEN",
            posting_datetime=datetime(2026, 12, 1, 8), creation=datetime(2026, 12, 1, 8, 0, 1),
            actual_qty=3, qty_after_transaction=3, stock_value="30.75", stock_value_difference="30.75",
            stock_queue="[]",
        ))
        expected, context = self.derive()
        self.assertEqual(expected["stock_transitions"]["line-1"][4:],
                         (Decimal("20.50"), Decimal("9"), Decimal("92.25"), ()))
        self.assertEqual(expected["stock_debits"], {"Stock": (Decimal("20.50"),)})
        self.assertEqual(expected["received_credits"], (Decimal("20.50"),))
        anchor, _bundle = dict(dict(context)["tracked_baselines"])["ITEM"]
        self.assertEqual(anchor["name"], "SLE-OPEN")
        self.ledger[-1]["stock_value"] = 30
        self.assertIsNone(self.derive())

    def test_rejects_malformed_fifo_queue(self):
        for queue in ("not json", '[["a", 1]]', "[[1]]", "[[1, 2, 3]]", "{}", "[[1, NaN]]",
                      "[" + ",".join(["[1, 2]"] * 101) + "]"):
            with self.subTest(queue=queue):
                self.ledger = [self.predecessor(stock_queue=queue)]
                self.assertIsNone(self.derive())

    def test_rejects_history_whose_quantity_or_value_no_longer_reconciles(self):
        for overrides in (
            dict(qty_after_transaction=5),
            dict(stock_value=40.0),
            dict(stock_queue="[[4, 10.25], [1, 11]]", qty_after_transaction=5, stock_value=53.0),
            dict(stock_queue="[[-1, 10.25]]", qty_after_transaction=-1, stock_value=-10.25),
            dict(stock_value=0.0),
        ):
            with self.subTest(overrides=overrides):
                self.ledger = [self.predecessor(**overrides)]
                self.assertIsNone(self.derive())

    def test_rejects_ambiguous_predecessor_order(self):
        self.ledger = [self.predecessor(), self.predecessor(name="SLE-OTHER")]
        self.assertIsNone(self.derive())

    def test_rejects_predecessor_at_the_target_posting_moment(self):
        self.ledger = [self.predecessor(posting_datetime=datetime(2026, 12, 1, 10))]
        self.assertIsNone(self.derive())

    def test_exact_review_can_use_same_day_movement_after_stored_draft_time(self):
        original = self.derive()
        self.ledger = [self.predecessor(name="SLE-SAME-DAY",
                                        posting_datetime=datetime(2026, 12, 1, 9, 45),
                                        creation=datetime(2026, 12, 1, 9, 45, 1))]
        fresh = self.derive()
        self.assertIsNotNone(fresh)
        self.assertEqual(fresh[0], original[0])
        self.assertNotEqual(fresh[1], original[1])


class PinnedFifoConformanceTests(TestCase):
    def test_pinned_native_inbound_transitions(self):
        path = getenv("CLINIC_UI_PINNED_FIFO")
        if not path:
            self.skipTest("optional pinned FIFO conformance; set CLINIC_UI_PINNED_FIFO to cached valuation.py")
        source = Path(path).read_bytes()
        self.assertEqual(sha256(source).hexdigest(), _PINNED_NATIVE_SHA256)
        native = native_module_doubles()
        engine = ModuleType("erpnext.stock.valuation")
        with patch.dict(modules, native | {"erpnext.stock.valuation": engine}):
            exec(compile(source, path, "exec"), engine.__dict__)
            for previous_qty, previous_value, queue, rate, want in (
                ("4", "41", (("4", "10.25"),), "12.34",
                 ("24.68", "6", "65.68", (("4", "10.25"), ("2", "12.34")))),
                ("4", "41", (("4", "10.25"),), "10.25", ("20.50", "6", "61.50", (("6", "10.25"),))),
                ("0", "0", (("0", "10.25"),), "12.34", ("24.68", "2", "24.68", (("2", "12.34"),))),
            ):
                with self.subTest(previous_qty=previous_qty, rate=rate):
                    baseline = Decimal(previous_qty), Decimal(previous_value), self.decimal_bins(queue)
                    actual = purchase_receipts._stock_transition(
                        baseline, Decimal(2), Decimal(rate), qty_precision=3, svd_precision=2,
                        round_native=PostingProfileFixture.round_exact,
                    )
                    self.assertEqual(actual, (*map(Decimal, want[:3]), self.decimal_bins(want[3])))

    @staticmethod
    def decimal_bins(queue):
        return tuple((Decimal(qty), Decimal(rate)) for qty, rate in queue)
