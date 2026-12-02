"""Socket-free tests for native delivery receipt payload validation."""

import importlib.util
import json
import sys
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import delivery_receipts
from clinic_ui.endpoints.delivery_receipts import _delivery_payload
from clinic_ui.runtime import delivery_receipt_history
from tests.unit import test_native_purchase_receipt_lots as legacy


FLAG = "clinic_ui_delivery_receipt_draft_enabled"
WORKFLOW_FLAG = "clinic_ui_delivery_receipt_workflow_enabled"


class Frappe:
    class ValidationError(Exception):
        pass

    @staticmethod
    def throw(message, error):
        raise error(message)


def _row(**changes):
    return {"line_id": None, "item_code": "SKU", "qty": 10, "rate": 2.5, "lots": [], **changes}


def _payload(*rows, **changes):
    return {
        "company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1",
        "warehouse": "Stores", "items": list(rows), **changes,
    }


class DeliveryPayloadTests(unittest.TestCase):
    def assert_invalid(self, payload, *, edit=False):
        with self.assertRaises(Frappe.ValidationError):
            _delivery_payload(Frappe, payload, edit=edit)

    def test_create_normalizes_key_and_mixed_rows_without_mutation(self):
        ordinary = _row()
        tracked = _row(item_code="Batch SKU", lots=[
            {"batch_no": "LOT-1", "qty": 6}, {"batch_no": "LOT-2", "qty": 4},
        ])
        payload = _payload(ordinary, tracked)
        parsed = _delivery_payload(Frappe, payload, edit=False)
        self.assertEqual(parsed, {
            "key": {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"},
            "warehouse": "Stores", "items": [ordinary, tracked],
        })
        parsed["items"][1]["lots"][0]["qty"] = 1
        self.assertEqual(payload["items"][1]["lots"][0]["qty"], 6)

    def test_edit_preserves_exact_identity_and_accepts_repeated_item_codes(self):
        rows = [_row(line_id="row-1"), _row(line_id="row-2"), _row(), _row()]
        parsed = _delivery_payload(Frappe, _payload(*rows, name="PR-1", version="a" * 64), edit=True)
        self.assertEqual(parsed["items"], rows)
        self.assertEqual(parsed["name"], "PR-1")
        self.assertEqual(parsed["version"], "a" * 64)

    def test_payload_requires_exact_header_fields(self):
        self.assert_invalid(None)
        self.assert_invalid([_payload(_row())])
        for field in _payload(_row()):
            with self.subTest(missing=field):
                payload = _payload(_row())
                del payload[field]
                self.assert_invalid(payload)
        for field in ("name", "version", "currency", "posting_date", "docstatus", "company_id"):
            with self.subTest(extra=field):
                self.assert_invalid(_payload(_row(), **{field: "extra"}))

    def test_edit_requires_exact_name_and_shaped_version(self):
        self.assert_invalid(_payload(_row(), name="PR-1"), edit=True)
        self.assert_invalid(_payload(_row(), version="a" * 64), edit=True)
        self.assert_invalid(_payload(_row(), name="PR-1", version="a" * 64, currency="THB"), edit=True)
        for value in (None, 123, "", "a" * 63, "a" * 65, "A" * 64, "g" * 64, "a" * 64 + "\n"):
            with self.subTest(version=value):
                self.assert_invalid(_payload(_row(), name="PR-1", version=value), edit=True)

    def test_item_count_is_bounded_and_items_must_be_a_list(self):
        for items in (None, {}, (_row(),), [], [_row()] * 51):
            with self.subTest(items_type=type(items).__name__):
                self.assert_invalid(_payload(items=items))
        parsed = _delivery_payload(Frappe, _payload(*[_row() for _ in range(50)]), edit=False)
        self.assertEqual(len(parsed["items"]), 50)

    def test_row_requires_exact_fields(self):
        self.assert_invalid(_payload([]))
        for field in _row():
            with self.subTest(missing=field):
                row = _row()
                del row[field]
                self.assert_invalid(_payload(row))
        for field in ("company", "warehouse", "uom", "stock_uom", "conversion_factor",
                      "purchase_order", "purchase_order_item", "serial_and_batch_bundle", "amount"):
            with self.subTest(extra=field):
                self.assert_invalid(_payload(_row(**{field: "extra"})))

    def test_create_rejects_non_null_ids_and_edit_rejects_duplicate_ids(self):
        row = _row(line_id="row-1")
        self.assert_invalid(_payload(row))
        self.assert_invalid(_payload(row, _row(line_id="row-1", item_code="Other SKU"),
                                     name="PR-1", version="a" * 64), edit=True)

    def test_identifiers_reject_bad_types_whitespace_controls_and_invalid_unicode(self):
        for value in (True, 123, "", " x", "x ", "x\nx", "x\x7fx", "x\ud800", "x" * 141, "😀" * 71):
            for field in ("company", "supplier", "supplier_delivery_note", "warehouse"):
                with self.subTest(field=field, value=value):
                    self.assert_invalid(_payload(_row(), **{field: value}))
            with self.subTest(value=value):
                self.assert_invalid(_payload(_row(item_code=value)))
                self.assert_invalid(_payload(_row(lots=[{"batch_no": value, "qty": 10}])))
                self.assert_invalid(_payload(_row(line_id=value), name="PR-1", version="a" * 64),
                                    edit=True)
                self.assert_invalid(_payload(_row(), name=value, version="a" * 64), edit=True)

    def test_identifiers_accept_exact_utf16_boundary_without_trimming(self):
        identifier = "😀" * 69 + "ยา"
        row = _row(line_id=identifier, item_code=identifier, lots=[{"batch_no": identifier, "qty": 10}])
        parsed = _delivery_payload(Frappe, _payload(row, supplier_delivery_note=identifier,
                                                   name=identifier, version="a" * 64), edit=True)
        self.assertEqual(parsed["key"]["supplier_delivery_note"], identifier)
        self.assertEqual(parsed["name"], identifier)
        self.assertEqual(parsed["items"], [row])

    def test_qty_rate_and_lot_qty_require_positive_bounded_numbers(self):
        for value in (True, "1", None, 0, -1, float("nan"), float("inf"), float("-inf"), 10**12):
            with self.subTest(value=value):
                self.assert_invalid(_payload(_row(qty=value)))
                self.assert_invalid(_payload(_row(rate=value)))
                self.assert_invalid(_payload(_row(lots=[{"batch_no": "LOT-1", "qty": value}])))

    def test_nonempty_lots_require_exact_rows_unique_batches_and_matching_sum(self):
        for lots in (None, "", {}, (), [None], [{"batch_no": "LOT-1"}],
                     [{"batch_no": "LOT-1", "qty": 10, "expiry_date": None}],
                     [{"batch_no": "LOT-1", "qty": 6}, {"batch_no": "LOT-1", "qty": 4}],
                     [{"batch_no": "LOT-1", "qty": 9}], [{"batch_no": "LOT-1", "qty": 11}]):
            with self.subTest(lots=lots):
                self.assert_invalid(_payload(_row(lots=lots)))
        lots = [{"batch_no": "LOT-1", "qty": 0.1}, {"batch_no": "LOT-2", "qty": 0.2}]
        parsed = _delivery_payload(Frappe, _payload(_row(qty=0.3, lots=lots)), edit=False)
        self.assertEqual(parsed["items"][0]["lots"], lots)

    def test_lot_limit_and_batch_uniqueness_apply_per_row(self):
        lots = [{"batch_no": f"LOT-{idx}", "qty": 1} for idx in range(50)]
        row = _row(qty=50, lots=lots)
        parsed = _delivery_payload(Frappe, _payload(row, row), edit=False)
        self.assertEqual(parsed["items"], [row, row])
        self.assert_invalid(_payload(_row(qty=51, lots=[*lots, {"batch_no": "LOT-50", "qty": 1}])))

    def test_parser_rejects_a_split_that_only_matches_after_decimal_rounding(self):
        lots = [{"batch_no": "LOT-1", "qty": 1}, {"batch_no": "LOT-2", "qty": 1e-29}]
        self.assert_invalid(_payload(_row(qty=1, lots=lots)))

    def test_exact_split_does_not_depend_on_ambient_decimal_precision(self):
        lots = [{"batch_no": "LOT-1", "qty": 0.12}, {"batch_no": "LOT-2", "qty": 0.13}]
        with localcontext() as context:
            context.prec = 1
            parsed = _delivery_payload(Frappe, _payload(_row(qty=0.25, lots=lots)), edit=False)
        self.assertEqual(parsed["items"][0]["lots"], lots)


class DeliveryFixture:
    def setUp(self):
        fixture = self.fixture = legacy.LotReceiptTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.frappe.local.site = "clinic.test"
        fixture.frappe.local.request = legacy.Row(headers={"X-Clinic-Workspace": "PHA"}, cookies={})
        self.set_epoch("native-session-1")
        self.flag = True
        self.workflow_flag = None
        fixture.gateway.setting = Mock(side_effect=lambda key: {
            FLAG: self.flag, WORKFLOW_FLAG: self.workflow_flag,
        }.get(key))
        data = fixture.doc.data
        tracked = data["items"][0]
        ordinary = legacy.Row(
            tracked, name="LINE-ORDINARY", item_code="PLAIN", idx=1, serial_and_batch_bundle=None,
            qty=5, received_qty=5, stock_qty=5, amount=250, base_amount=250,
            net_amount=250, base_net_amount=250,
        )
        tracked["idx"] = 2
        data.update(items=[ordinary, tracked], total_qty=15, total=750, base_total=750,
                    net_total=750, base_net_total=750, grand_total=750, base_grand_total=750)
        fixture.bundle.data.update(voucher_no="PR-1", voucher_detail_no="LINE")
        list_rows = fixture.frappe.get_list.side_effect
        get_doc = fixture.frappe.get_doc.side_effect
        get_values = fixture.frappe.db.get_values.side_effect

        def list_docs(doctype, *, filters, fields, **kwargs):
            if doctype == "Item" and filters.get("name") == "PLAIN":
                return [] if "PLAIN" in fixture.denied_choices else [{"name": "PLAIN"}]
            return list_rows(doctype, filters=filters, fields=fields, **kwargs)

        def get_document(doctype, name=None, **kwargs):
            if doctype == "Item" and name == "PLAIN":
                return fixture.make_doc("Item", legacy.Row(fixture.item, name="PLAIN", has_batch_no=0))
            return get_doc(doctype, name, **kwargs)

        def read_values(doctype, filters, *fields, **kwargs):
            if doctype == "GL Entry":
                return self.gl
            if doctype == "Serial and Batch Bundle":
                return [bundle.get("name") for bundle in fixture.bundle_docs.values()
                        if all(bundle.get(field) == value for field, value in filters.items())]
            return get_values(doctype, filters, *fields, **kwargs)

        self.gl = []
        fixture.frappe.get_list.side_effect = list_docs
        fixture.frappe.get_doc.side_effect = get_document
        fixture.frappe.db.get_values.side_effect = read_values

    def set_epoch(self, sid):
        f = self.fixture
        settings, view, _ = f.auth.return_value
        view["sid"] = sid
        request = f.frappe.local.request
        request.cookies["sid"] = sid
        request.headers["X-Clinic-Session-Epoch"] = session_epoch(settings.epoch_secret, f.gateway.site, sid)

    def status(self, payload=None, csrf="token"):
        return delivery_receipts._delivery_status(
            self.fixture.gateway, {"name": "PR-1"} if payload is None else payload, csrf,
        )

    @contextmanager
    def api_module(self):
        f = self.fixture
        frappe = ModuleType("frappe")
        frappe.whitelist = lambda **kw: lambda fn: fn
        frappe.local = f.frappe.local
        patients = ModuleType("clinic_ui.api.patients")
        patients._body = lambda form: {key: value for key, value in form.items() if key != "csrf_token"}
        patients._csrf_token = lambda form: form.get("csrf_token")
        path = Path(__file__).resolve().parents[2] / "clinic_ui" / "api" / "purchase_receipts.py"
        spec = importlib.util.spec_from_file_location("_delivery_api_wire_test", path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"frappe": frappe, patients.__name__: patients}):
            spec.loader.exec_module(module)
            with patch.object(module, "Gateway", return_value=f.gateway):
                yield module


class DeliveryStatusTests(DeliveryFixture, unittest.TestCase):
    def test_exact_mixed_draft_returns_all_rows_and_native_child_ids(self):
        result = self.status()
        self.assertEqual((result["name"], result["docstatus"], result["warehouse"],
                          result["net_total"], result["grand_total"]), ("PR-1", 0, "Stores", 750, 750))
        self.assertEqual(result["items"], [
            {"line_id": "LINE-ORDINARY", "item_code": "PLAIN", "stock_uom": "Box", "qty": 5,
             "rate": 50, "allocation_state": "not_required", "lots": []},
            {"line_id": "LINE", "item_code": "SKU", "stock_uom": "Box", "qty": 10, "rate": 50,
             "allocation_state": "allocated", "lots": [
                 {"batch_no": "LOT-A", "qty": 6, "expiry_date": "2027-11-30"},
                 {"batch_no": "LOT-B", "qty": 4, "expiry_date": "2028-11-29"},
             ]},
        ])
        self.assertRegex(result["version"], r"\A[0-9a-f]{64}\Z")
        self.assertEqual(self.status()["version"], result["version"])
        self.assertFalse(result["can_save"])
        self.assertFalse(result["can_submit"])
        self.fixture.doc.insert.assert_not_called()
        self.fixture.doc.save.assert_not_called()
        self.fixture.doc.submit.assert_not_called()
        self.fixture.frappe.db.commit.assert_not_called()

    def test_version_binds_split_bundle_identity_actor_epoch_and_recovery_source(self):
        f = self.fixture
        exact = self.status()["version"]
        f.matching = ["PR-1"]
        key = {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"}
        recovery = self.status(key)
        self.assertNotEqual(recovery["version"], exact)
        self.assertFalse(recovery["can_save"])
        f.bundle.data["entries"][0]["qty"] = 7
        f.bundle.data["entries"][1]["qty"] = 3
        split = self.status()["version"]
        self.assertNotEqual(split, exact)
        f.bundle.data["modified"] = "2026-11-30 10:21:00"
        bundle = self.status()["version"]
        self.assertNotEqual(bundle, split)
        f.frappe.session.user = "someone-else@example.com"
        other_actor = self.status()["version"]
        self.assertNotEqual(other_actor, bundle)
        f.auth.return_value[0]["epoch_secret"] = b"next-session-epoch"
        self.set_epoch("native-session-1")
        self.assertNotEqual(self.status()["version"], other_actor)

    def test_exact_and_key_recovery_sign_same_snapshot_differently_in_each_session(self):
        self.fixture.matching = ["PR-1"]
        key = {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"}
        first = (self.status(), self.status(key))
        self.set_epoch("native-session-2")
        second = (self.status(), self.status(key))
        self.assertEqual(len({review["version"] for review in (*first, *second)}), 4)
        for old, new in zip(first, second, strict=True):
            self.assertEqual({**old, "version": new["version"]}, new)

    def test_recovery_is_null_when_absent_and_rejects_a_mixed_lookup(self):
        key = {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"}
        self.assertIsNone(self.status(key))
        with self.assertRaises(legacy.Invalid):
            self.status({**key, "name": "PR-1"})
        self.fixture.frappe.permissions.get_user_permissions.return_value = {"Company": ["Clinic"]}
        self.fixture.frappe.permissions.get_allowed_docs_for_doctype.return_value = ["Clinic"]
        with self.assertRaises(legacy.Denied):
            self.status(key)
        self.assertEqual(self.status()["name"], "PR-1")

    def test_legacy_blank_bundle_owners_remain_readable_by_name_and_key(self):
        f = self.fixture
        f.bundle.data.update(voucher_no=None, voucher_detail_no=None)
        f.matching = ["PR-1"]
        key = {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"}
        exact, recovery = self.status(), self.status(key)
        self.assertEqual(exact["items"], recovery["items"])
        self.assertEqual(exact["items"][1]["allocation_state"], "allocated")
        self.assertNotEqual(exact["version"], recovery["version"])

    def test_csrf_and_hidden_item_or_row_field_deny_entire_snapshot(self):
        f = self.fixture
        with self.assertRaises(legacy.Denied):
            self.status(csrf="invalid")
        f.denied_choices.add("PLAIN")
        with self.assertRaises(legacy.Denied):
            self.status()
        f.denied_choices.clear()
        f.frappe.get_meta("Purchase Receipt Item").get_masked_fields.return_value = [
            legacy.Row(fieldname="stock_uom"),
        ]
        with self.assertRaises(legacy.Denied):
            self.status()

    def test_hidden_header_and_child_eligibility_fields_deny_both_states(self):
        f = self.fixture
        header = f.doc.data
        line = header["items"][0]
        for meta, data, field, eligible, ineligible in (
            (f.doc.meta, header, "taxes", [], [{"name": "tax"}]),
            (f.doc.meta, header, "base_total", 750, 100),
            (f.frappe.get_meta("Purchase Receipt Item"), line, "batch_no", None, "HIDDEN"),
            (f.frappe.get_meta("Purchase Receipt Item"), line, "item_tax_rate", "{}", '{"GST":10}'),
        ):
            field_lookup = meta.get_field.side_effect
            try:
                meta.get_field.side_effect = lambda key: (
                    legacy.Row(permlevel=1) if key == field else
                    field_lookup(key) if field_lookup is not None else meta.get_field.return_value
                )
                for value in (eligible, ineligible):
                    with self.subTest(field=field, value=value), self.assertRaisesRegex(
                        legacy.Denied, "^Not permitted$",
                    ):
                        data[field] = value
                        self.status()
            finally:
                meta.get_field.side_effect = field_lookup
                data[field] = eligible
        self.assertEqual(self.status()["name"], "PR-1")

    def test_hidden_item_taxes_deny_empty_and_nonempty_values(self):
        f = self.fixture
        tracked = legacy.Row(f.item)
        item = f.make_doc("Item", tracked)
        item.meta.get_field.side_effect = lambda field: legacy.Row(permlevel=int(field == "taxes"))
        get_doc = f.frappe.get_doc.side_effect
        f.frappe.get_doc.side_effect = lambda doctype, name, **kwargs: (
            item if doctype == "Item" and name == "SKU" else get_doc(doctype, name, **kwargs)
        )
        for taxes in ([], [{"name": "tax"}]):
            with self.subTest(taxes=taxes), self.assertRaisesRegex(legacy.Denied, "^Not permitted$"):
                tracked["taxes"] = taxes
                self.status()

    def test_optional_undeclared_exclusions_do_not_read_raw_values(self):
        f = self.fixture
        header_meta = f.doc.meta
        child_meta = f.frappe.get_meta("Purchase Receipt Item")
        optional_header = "inter_company_reference"
        optional_line = "subcontracting_receipt_item"
        header_lookup = header_meta.get_field.side_effect
        header_meta.get_field.side_effect = lambda field: (
            None if field == optional_header else header_lookup(field)
        )
        child_meta.get_field.side_effect = lambda field: (
            None if field == optional_line else child_meta.get_field.return_value
        )
        expected = self.status()
        f.doc.data[optional_header] = "undeclared"
        f.doc.data["items"][0][optional_line] = "undeclared"
        self.assertEqual(self.status(), expected)

    def test_rejects_duplicate_or_foreign_child_ids(self):
        ordinary, tracked = self.fixture.doc.data["items"]
        ordinary["name"] = tracked["name"]
        with self.assertRaises(legacy.Invalid):
            self.status()
        ordinary.update(name="LINE-ORDINARY", parent="PR-OTHER")
        with self.assertRaises(legacy.Denied):
            self.status()

    def test_rejects_unsupported_bundle_ownership_and_clears(self):
        f = self.fixture
        f.bundle.data["voucher_detail_no"] = "LINE-ORDINARY"
        with self.assertRaises(legacy.Invalid):
            self.status()
        f.bundle.data["voucher_detail_no"] = "LINE"
        f.doc.data["items"][1]["serial_and_batch_bundle"] = None
        with self.assertRaises(legacy.Invalid):
            self.status()

    def test_unallocated_tracked_draft_is_distinct_from_non_tracked_row(self):
        f = self.fixture
        f.doc.data["items"][1]["serial_and_batch_bundle"] = None
        f.bundle_docs.clear()
        result = self.status()
        self.assertEqual([(row["allocation_state"], row["lots"]) for row in result["items"]],
                         [("not_required", []), ("unallocated", [])])
        self.assertFalse(result["can_save"])
        self.assertFalse(result["can_submit"])
        f.doc.data["docstatus"] = 1
        with self.assertRaises(legacy.Invalid):
            self.status()

    def test_attached_empty_bundle_is_not_an_unallocated_row(self):
        self.fixture.bundle.data["entries"] = []
        with self.assertRaises(legacy.Invalid):
            self.status()

    def test_repeated_tracked_item_projects_distinct_bundles_only(self):
        f = self.fixture
        first, second = f.doc.data["items"]
        first.update(second, name="LINE-REPEATED", idx=1, serial_and_batch_bundle="SBB-2")
        f.doc.data.update(total_qty=20, total=1000, base_total=1000, net_total=1000,
                          base_net_total=1000, grand_total=1000, base_grand_total=1000)
        f.bundle_docs["SBB-2"] = f.make_doc("Serial and Batch Bundle", legacy.Row(
            f.bundle.data, name="SBB-2", voucher_detail_no="LINE-REPEATED",
            entries=[legacy.Row(entry, parent="SBB-2") for entry in f.bundle.data["entries"]],
        ))
        result = self.status()
        self.assertEqual([(row["line_id"], row["item_code"]) for row in result["items"]],
                         [("LINE-REPEATED", "SKU"), ("LINE", "SKU")])
        first["serial_and_batch_bundle"] = "SBB-1"
        with self.assertRaises(legacy.Invalid):
            self.status()

    def test_rejects_wrong_warehouse_total_or_draft_ledger_activity(self):
        f = self.fixture
        f.doc.data["items"][1]["warehouse"] = "Another warehouse"
        with self.assertRaises(legacy.Invalid):
            self.status()
        f.doc.data["items"][1]["warehouse"] = "Stores"
        f.doc.data["net_total"] = 751
        with self.assertRaises(legacy.Invalid):
            self.status()
        f.doc.data["net_total"] = 750
        f.ledger = [{"voucher_no": "PR-1"}]
        with self.assertRaises(legacy.Invalid):
            self.status()
        f.ledger = []
        self.gl = [{"voucher_no": "PR-1"}]
        with self.assertRaises(legacy.Invalid):
            self.status()


class DeliveryWriterFixture(DeliveryFixture):
    def setUp(self):
        super().setUp()
        f = self.fixture
        self.account = "Default Expense - C"
        self.company_valuation_method = "FIFO"
        self.events = []
        self.changed_readback = None
        self.bundle_owners = lambda receipt, line: (receipt, line)
        f.matching = []
        f.frappe.utils.nowtime.return_value = "10:20:30"
        f.frappe.utils.get_datetime.side_effect = lambda value: value
        list_docs = f.frappe.get_list.side_effect
        get_document = f.frappe.get_doc.side_effect
        line_meta = f.frappe.get_meta("Purchase Receipt Item")
        line_meta.get_field.side_effect = lambda field: (
            None if field == "doctype" else line_meta.get_field.return_value
        )

        def choices(doctype, *, filters, fields, **kwargs):
            if doctype == "Account":
                return ([{"name": self.account}] if self.account not in f.denied_choices and filters == {
                    "name": self.account, "company": "Clinic", "root_type": "Expense", "is_group": 0, "disabled": 0,
                } else [])
            return list_docs(doctype, filters=filters, fields=fields, **kwargs)

        def document(doctype, name=None, **kwargs):
            if type(doctype) is dict:
                fields = doctype
                doc = f.make_doc(fields["doctype"], legacy.Row(fields))
                field = "items" if doc.doctype == "Purchase Receipt" else "entries"
                # Frappe's child initializer mutates the supplied row dictionary.
                if field == "items":
                    for row in fields[field]:
                        row["doctype"] = "Purchase Receipt Item"
                doc.data[field] = [legacy.Row(row, parenttype=doc.doctype, parentfield=field)
                                   for row in fields[field]]
                doc.insert.side_effect = lambda: self.insert(doc)
                return doc
            if doctype == "Company" and name == "Clinic":
                return f.make_doc(doctype, legacy.Row(name=name, default_expense_account=self.account,
                                                      valuation_method=self.company_valuation_method))
            if doctype == "Account" and name == self.account:
                return f.make_doc(doctype, legacy.Row(name=name))
            return get_document(doctype, name, **kwargs)

        f.frappe.get_list.side_effect = choices
        f.frappe.get_doc.side_effect = document

    def insert(self, doc):
        f = self.fixture
        self.events.append(("insert", doc.doctype))
        if doc.doctype == "Serial and Batch Bundle":
            doc.data.update(name=self.bundle_name(), modified="2026-11-30 10:20:30", docstatus=0)
            for idx, row in enumerate(doc.data["entries"], 1):
                row.update(parent=doc.get("name"), name=f"{doc.get('name')}-{idx}", idx=idx,
                           posting_datetime=doc.get("posting_datetime"))
            f.bundle_docs[doc.get("name")] = doc
            return
        doc.data.update(name="PR-1", modified="2026-11-30 10:20:30", docstatus=0)
        rows = doc.data["items"]
        for idx, row in enumerate(rows, 1):
            amount = row["qty"] * row["rate"]
            row.update(name=f"NEW-{idx}", parent="PR-1", idx=idx, stock_qty=row["qty"],
                       net_amount=amount, net_rate=row["rate"])
            if bundle_name := row.get("serial_and_batch_bundle"):
                voucher_no, detail_no = self.bundle_owners(doc.get("name"), row["name"])
                f.bundle_docs[bundle_name].data.update(voucher_no=voucher_no, voucher_detail_no=detail_no)
        total = sum(row["net_amount"] for row in rows)
        doc.data.update(total_qty=sum(row["qty"] for row in rows), total=total, base_total=total,
                        net_total=total, base_net_total=total, grand_total=total, base_grand_total=total)
        if self.changed_readback:
            self.changed_readback(doc)
        f.doc = doc
        f.matching = ["PR-1"]

    def bundle_name(self):
        return "SBB-NEW"

    def save(self, payload):
        return delivery_receipts._save_delivery_draft(self.fixture.gateway, payload, "token")

    def mixed(self, lots=None):
        return _payload(_row(item_code="PLAIN", qty=5), _row(lots=[] if lots is None else lots))


class DeliveryCreateTests(DeliveryWriterFixture, unittest.TestCase):
    def test_create_mixed_empty_tracked_draft_reopens_exactly(self):
        f = self.fixture
        result = self.save(self.mixed())
        self.assertEqual(self.events, [("insert", "Purchase Receipt")])
        self.assertEqual(self.status(), result)
        self.assertEqual([(r["line_id"], r["allocation_state"]) for r in result["items"]],
                         [("NEW-1", "not_required"), ("NEW-2", "unallocated")])
        self.assertEqual([row["expense_account"] for row in f.doc.data["items"]], [self.account] * 2)
        self.assertNotIn("expense_account", result["items"][0])
        self.assertIn(("supplier_lock", "Supplier", True), f.events)
        self.assertIn(("receipt", "PR-1", True), f.events)
        self.assertFalse(result["can_save"])
        self.assertFalse(result["can_submit"])
        f.frappe.db.commit.assert_not_called()

    def test_create_stays_read_only_with_workflow_enabled(self):
        self.workflow_flag = True
        with self.api_module() as api:
            created = api.save_delivery_draft(**self.mixed(), csrf_token="token")
            self.assertFalse(created["can_save"])
            exact = api.delivery_status(name="PR-1", csrf_token="token")
            self.assertTrue(exact["can_save"])
            self.assertNotEqual(created["version"], exact["version"])

    def test_workflow_create_allows_complete_line_beside_unallocated_line(self):
        self.workflow_flag = True
        result = self.save(_payload(_row(), _row(lots=[{"batch_no": "LOT-A", "qty": 10}])))
        self.assertEqual([row["allocation_state"] for row in result["items"]], ["unallocated", "allocated"])

    def test_workflow_create_rejects_incomplete_quantities_and_bound_permission_overrides(self):
        self.workflow_flag = True
        f = self.fixture
        lots = [{"batch_no": "LOT-A", "qty": 10}]
        with self.assertRaises(legacy.Invalid):
            self.save(_payload(_row(), _row(lots=[{"batch_no": "LOT-A", "qty": 6}])))
        f.frappe.get_hooks.side_effect = lambda hook, default=None: (
            {"Serial and Batch Bundle": ["owner_sensitive_hook"]} if hook == "has_permission" else {}
        )
        with self.assertRaises(legacy.Denied):
            self.save(self.mixed(lots))
        self.assertEqual(self.events, [])

    def test_workflow_create_strict_scope_storage_failure_does_not_change_legacy_error(self):
        f = self.fixture
        f.frappe.db.exists.side_effect = RuntimeError("scope storage failure")
        with self.assertRaises(legacy.Denied):
            self.save(self.mixed())
        self.workflow_flag = True
        with self.assertRaisesRegex(RuntimeError, "^scope storage failure$"):
            self.save(self.mixed())
        self.assertEqual(self.events, [])

    def test_create_mixed_split_persists_native_bundle_and_exact_lots(self):
        f = self.fixture
        lots = [{"batch_no": "LOT-A", "qty": 6}, {"batch_no": "LOT-B", "qty": 4}]
        result = self.save(self.mixed(lots))
        self.assertEqual(self.events, [("insert", "Serial and Batch Bundle"), ("insert", "Purchase Receipt")])
        self.assertEqual(self.status(), result)
        self.assertEqual(f.doc.data["items"][1]["serial_and_batch_bundle"], "SBB-NEW")
        bundle = f.bundle_docs["SBB-NEW"]
        self.assertEqual((bundle.get("voucher_no"), bundle.get("voucher_detail_no")), ("PR-1", "NEW-2"))
        self.assertEqual([lot["qty"] for lot in result["items"][1]["lots"]], [6, 4])
        self.assertIn(("bundle", "SBB-NEW", True), f.events)

    def test_duplicate_recovery_and_supplied_id_never_insert(self):
        f = self.fixture
        f.matching = ["PR-1"]
        conflict = self.save(self.mixed())
        self.assertEqual(f.frappe.local.response["http_status_code"], 409)
        self.assertIsNotNone(conflict)
        recovery = self.status({k: self.mixed()[k] for k in ("company", "supplier", "supplier_delivery_note")})
        with self.assertRaises(legacy.Invalid):
            self.save({**self.mixed(), "name": "PR-1", "version": recovery["version"]})
        with self.assertRaises(legacy.Invalid):
            self.save(_payload(_row(line_id="FOREIGN")))
        self.assertEqual(self.events, [])

    def test_denied_account_or_prospective_child_write_does_not_insert(self):
        f = self.fixture
        f.denied_choices.add(self.account)
        with self.assertRaises(legacy.Denied):
            self.save(self.mixed())
        f.denied_choices.clear()
        meta = f.frappe.get_meta("Purchase Receipt Item")
        meta.get_field.side_effect = lambda name: legacy.Row(permlevel=1 if name == "expense_account" else 0)
        with self.assertRaises(legacy.Denied):
            self.save(self.mixed())
        self.assertEqual(self.events, [])

    def test_hidden_company_default_denies_equally_without_reading_it(self):
        f = self.fixture
        meta = f.frappe.get_meta("Company")
        for masked in (False, True):
            meta.get_field.return_value = legacy.Row(permlevel=0 if masked else 1)
            meta.get_masked_fields.return_value = [legacy.Row(fieldname="default_expense_account")] if masked else []
            for self.account in ("Default Expense - C", None):
                with self.subTest(masked=masked, has_default=bool(self.account)), self.assertRaisesRegex(
                    legacy.Denied, "^Not permitted$",
                ):
                    self.save(self.mixed())
        self.assertEqual(self.events, [])
        self.assertFalse(any(call.args[:2] == ("Company", "Clinic") for call in f.frappe.get_doc.call_args_list))
        self.assertFalse(any(call.args[-1:] == ("default_expense_account",)
                             for call in f.frappe.db.get_value.call_args_list))

    def test_exact_company_and_account_select_denials_block_list_visible_defaults(self):
        f = self.fixture
        for denied in ("Company", "Account"):
            with self.subTest(doctype=denied):
                f.frappe.has_permission.side_effect = lambda doctype, ptype, doc=None: not (
                    doctype == denied and ptype == "select" and doc is not None
                )
                with self.assertRaisesRegex(legacy.Denied, "^Not permitted$"):
                    self.save(self.mixed())
                self.assertEqual(self.events, [])

    def test_company_and_account_need_select_not_read(self):
        f = self.fixture
        f.frappe.has_permission.side_effect = lambda doctype, ptype, doc=None: not (
            doctype in ("Company", "Account") and ptype == "read"
        )
        self.assertEqual(self.save(self.mixed())["name"], "PR-1")
        for doctype in ("Company", "Account"):
            self.assertTrue(any(call.args == (doctype,) and call.kwargs.get("ptype") == "select"
                                and call.kwargs.get("doc") is not None
                                for call in f.frappe.has_permission.call_args_list))

    def test_hidden_serial_or_owner_field_denies_before_any_insert(self):
        f = self.fixture
        lots = [{"batch_no": "LOT-A", "qty": 6}, {"batch_no": "LOT-B", "qty": 4}]
        entry_meta = f.frappe.get_meta("Serial and Batch Entry")
        get_doc = f.frappe.get_doc.side_effect
        for hidden in ("serial_no", "voucher_no", "voucher_detail_no"):
            with self.subTest(field=hidden):
                entry_meta.get_field.side_effect = lambda name: legacy.Row(permlevel=int(
                    name == hidden == "serial_no",
                ))

                def document(*args, **kwargs):
                    doc = get_doc(*args, **kwargs)
                    if doc.doctype == "Serial and Batch Bundle":
                        doc.meta.get_field.side_effect = lambda name: legacy.Row(permlevel=int(name == hidden))
                    return doc

                f.frappe.get_doc.side_effect = document
                self.events.clear()
                f.matching = []
                with self.assertRaisesRegex(legacy.Denied, "^Not permitted$"):
                    self.save(self.mixed(lots))
                self.assertEqual(self.events, [])

    def test_bundle_ownership_requires_document_and_field_write_before_any_insert(self):
        f = self.fixture
        lots = [{"batch_no": "LOT-A", "qty": 6}, {"batch_no": "LOT-B", "qty": 4}]
        f.frappe.has_permission.side_effect = lambda doctype, ptype, doc=None: not (
            doctype == "Serial and Batch Bundle" and ptype == "write" and doc is not None
        )
        with self.assertRaisesRegex(legacy.Denied, "^Not permitted$"):
            self.save(self.mixed(lots))
        self.assertEqual(self.events, [])
        f.frappe.has_permission.side_effect = None
        get_doc = f.frappe.get_doc.side_effect

        def restricted_owner_write(*args, **kwargs):
            doc = get_doc(*args, **kwargs)
            if doc.doctype == "Serial and Batch Bundle":
                doc.meta.get_field.side_effect = lambda name: legacy.Row(
                    permlevel=int(name in ("voucher_no", "voucher_detail_no")),
                )
                doc.get_permlevel_access.side_effect = lambda permission: [0, 1] if permission == "read" else [0]
            return doc

        f.frappe.get_doc.side_effect = restricted_owner_write
        with self.assertRaisesRegex(legacy.Denied, "^Not permitted$"):
            self.save(self.mixed(lots))
        self.assertEqual(self.events, [])

    def test_allocated_create_rejects_blank_and_conflicting_native_owners(self):
        f = self.fixture
        lots = [{"batch_no": "LOT-A", "qty": 6}, {"batch_no": "LOT-B", "qty": 4}]
        for owners in ((None, None), ("PR-1", ""), (None, "NEW-2"), ("OTHER", "NEW-2"), ("PR-1", "FOREIGN")):
            with self.subTest(owners=owners):
                self.bundle_owners = lambda receipt, line: owners
                f.matching = []
                f.events.clear()
                with self.assertRaises(legacy.Invalid):
                    self.save(self.mixed(lots))
                self.assertEqual(f.events.count(("bundle", "SBB-NEW", True)), 1)
        f.frappe.db.commit.assert_not_called()

    def test_native_precision_or_ordinary_lots_fail_before_any_insert(self):
        with self.assertRaises(legacy.Invalid):
            self.save(self.mixed([{"batch_no": "LOT-A", "qty": 9.9999999},
                                  {"batch_no": "LOT-B", "qty": 0.0000001}]))
        with self.assertRaises(legacy.Invalid):
            self.save(_payload(_row(item_code="PLAIN", lots=[{"batch_no": "LOT-A", "qty": 10}])))
        self.assertEqual(self.events, [])

    def test_readback_mismatch_or_ledger_error_escapes_request(self):
        f = self.fixture
        self.changed_readback = lambda doc: doc.data["items"][0].update(expense_account="WRONG")
        with self.assertRaises(legacy.Invalid):
            self.save(self.mixed())
        f.matching = []
        self.changed_readback = None
        self.gl = [{"voucher_no": "PR-1"}]
        with self.assertRaises(legacy.Invalid):
            self.save(self.mixed())
        self.assertEqual(self.events, [("insert", "Purchase Receipt")] * 2)
        f.frappe.db.commit.assert_not_called()
        f.frappe.db.rollback.assert_not_called()

    def test_receipt_insert_error_after_bundle_insert_escapes_to_request(self):
        def refuse_receipt(doc):
            raise legacy.Invalid("native controller refused")

        self.changed_readback = refuse_receipt
        with self.assertRaisesRegex(legacy.Invalid, "native controller refused"):
            self.save(self.mixed([{"batch_no": "LOT-A", "qty": 6}, {"batch_no": "LOT-B", "qty": 4}]))
        self.assertEqual(self.events, [("insert", "Serial and Batch Bundle"), ("insert", "Purchase Receipt")])
        db = self.fixture.frappe.db
        db.commit.assert_not_called()
        db.rollback.assert_not_called()
        self.assertEqual(self.fixture.matching, [])


class DeliveryEditTests(DeliveryWriterFixture, unittest.TestCase):
    lots = [{"batch_no": "LOT-A", "qty": 6}, {"batch_no": "LOT-B", "qty": 4}]

    def setUp(self):
        super().setUp()
        self.fail_insert_at = None
        self.save(_payload(_row(item_code="PLAIN", qty=5), _row(), _row(), _row()))
        self.events.clear()
        self.fixture.events.clear()
        self.fail_save = False
        self.valuation_rate = 2.5
        self.queue_rate = 2.5
        self.fixture.frappe.get_precision.return_value = 6
        self.fixture.item["valuation_method"] = "Moving Average"
        self.fixture.doc.save.side_effect = self.persist_edit
        saver = patch.object(delivery_receipts.receipts.native, "save_draft", side_effect=lambda doc: doc.save())
        saver.start()
        self.addCleanup(saver.stop)

    def insert(self, doc):
        if self.fail_insert_at is not None and len(self.events) == self.fail_insert_at:
            raise legacy.Invalid("bundle insert failed")
        super().insert(doc)

    def bundle_name(self):
        number = sum(name.startswith("SBB-NEW") for name in self.fixture.bundle_docs)
        return f"SBB-NEW-{number + 1}" if number else super().bundle_name()

    def persist_edit(self):
        f = self.fixture
        self.events.append(("save", "Purchase Receipt"))
        if self.fail_save:
            raise legacy.Invalid("receipt save failed")
        f.doc.data["posting_time"] = timedelta(hours=11, minutes=22, seconds=33, microseconds=123456)
        for row in f.doc.get("items"):
            if name := row.get("serial_and_batch_bundle"):
                bundle = f.bundle_docs[name]
                bundle.data.update(voucher_no="PR-1", voucher_detail_no=row["name"],
                                                posting_datetime=datetime(2026, 11, 30, 11, 22, 33, 123456),
                                                modified="2026-11-30 11:22:33.123456", is_cancelled=0)
                if name == "SBB-1" or row.get("valuation_rate"):
                    self.bundle_amounts(bundle)
        f.doc.data["modified"] = "2026-11-30 10:20:31"
        if self.changed_readback:
            self.changed_readback(f.doc)

    def review(self):
        return delivery_receipts._review_delivery_lot_edit(self.fixture.gateway, "PR-1", "token")

    def edit_payload(self, review=None):
        review = self.review() if review is None else review
        return _payload(
            _row(line_id="NEW-1", item_code="PLAIN", qty=5),
            _row(line_id="NEW-2", lots=self.lots),
            _row(line_id="NEW-3", lots=[{"batch_no": lot["batch_no"], "qty": lot["qty"]}
                                        for lot in review["items"][2]["lots"]]),
            _row(line_id="NEW-4", lots=self.lots),
            name="PR-1", version=review["version"],
        )

    def edit(self, payload):
        return delivery_receipts._edit_delivery_draft_lots(self.fixture.gateway, payload, "token")

    def attach_sibling(self):
        f = self.fixture
        f.doc.get("items")[2]["serial_and_batch_bundle"] = "SBB-1"
        f.bundle.data.update(voucher_no="PR-1", voucher_detail_no="NEW-3",
                             posting_datetime=datetime(2026, 11, 30, 10, 20, 30), is_cancelled=0)
        for idx, entry in enumerate(f.bundle.get("entries"), 1):
            entry.update(name=f"ENTRY-{idx}", idx=idx, posting_datetime=datetime(2026, 11, 30, 10, 20, 29))
        f.doc.get("items")[2]["valuation_rate"] = self.valuation_rate
        self.bundle_amounts(f.bundle)
        f.bundle.save.side_effect = self.persist_bundle

    def bundle_amounts(self, bundle):
        entries = bundle.get("entries")
        queue = []
        method = self.fixture.item["valuation_method"] or self.company_valuation_method
        for entry in entries:
            entry.update(incoming_rate=self.valuation_rate, stock_value_difference=entry["qty"] * self.valuation_rate)
            if method in ("FIFO", "LIFO") and entry.get("batch_no") in {
                batch.name for batch in self.fixture.batch_rows if batch.use_batchwise_valuation == 0
            }:
                queue.append([entry["qty"], self.queue_rate])
                entry["stock_queue"] = json.dumps(queue)
        bundle.data.update(avg_rate=self.valuation_rate, total_qty=sum(entry["qty"] for entry in entries),
                           total_amount=sum(entry["stock_value_difference"] for entry in entries))

    def persist_bundle(self):
        bundle = self.fixture.bundle
        self.events.append(("save", "Serial and Batch Bundle"))
        for entry in bundle.get("entries"):
            for field in ("warehouse", "posting_datetime", "voucher_type", "voucher_no",
                          "voucher_detail_no", "type_of_transaction", "item_code"):
                entry[field] = bundle.get(field)
            entry["is_outward"] = 0
        self.bundle_amounts(bundle)
        bundle.data["modified"] = "2026-11-30 11:22:32"

    def attached_edit_payload(self):
        payload = self.edit_payload()
        for idx in (1, 3):
            payload["items"][idx]["lots"] = []
        payload["items"][2]["lots"] = [{"batch_no": "LOT-A", "qty": 7}, {"batch_no": "LOT-B", "qty": 3}]
        return payload

    def test_edits_attached_split_in_place_then_saves_and_reopens_receipt(self):
        self.attach_sibling()
        f = self.fixture
        payload = self.attached_edit_payload()
        result = self.edit(payload)
        self.assertEqual(self.events, [("save", "Serial and Batch Bundle"), ("save", "Purchase Receipt")])
        self.assertEqual([row["line_id"] for row in result["items"]], ["NEW-1", "NEW-2", "NEW-3", "NEW-4"])
        self.assertEqual([row["allocation_state"] for row in result["items"]],
                         ["not_required", "unallocated", "allocated", "unallocated"])
        self.assertEqual(f.doc.get("items")[2]["serial_and_batch_bundle"], "SBB-1")
        self.assertEqual([(entry["name"], entry["qty"]) for entry in f.bundle.get("entries")],
                         [("ENTRY-1", 7), ("ENTRY-2", 3)])
        self.assertEqual(f.bundle.get("posting_datetime"), datetime(2026, 11, 30, 11, 22, 33, 123456))
        self.assertEqual([lot["qty"] for lot in result["items"][2]["lots"]], [7, 3])
        self.assertEqual(result["posting_date"], "2026-11-30")
        self.assertEqual(self.review(), result)
        self.events.clear()
        self.edit(payload)
        self.assertEqual(f.frappe.local.response["http_status_code"], 409)
        self.assertEqual(self.events, [])
        f.frappe.db.commit.assert_not_called()

    def test_attached_split_preflights_native_bundle_entry_and_fields_before_save(self):
        self.attach_sibling()
        f = self.fixture
        payload = self.attached_edit_payload()
        for blocked in ("Serial and Batch Bundle", "Serial and Batch Entry", "Purchase Receipt Item"):
            f.frappe.has_permission.side_effect = lambda doctype, ptype="read", doc=None, **kw: (
                doctype != blocked or ptype != "write"
            )
            with self.subTest(doctype=blocked), self.assertRaises(legacy.Denied):
                self.edit(payload)
            self.assertEqual(self.events, [])
        f.frappe.has_permission.side_effect = None
        for meta, field in ((f.bundle.meta, "is_cancelled"),
                            (f.frappe.get_meta("Serial and Batch Entry"), "stock_value_difference")):
            meta.get_field.side_effect = lambda name: legacy.Row(permlevel=7 if name == field else 0)
            f.bundle.get_permlevel_access.side_effect = lambda ptype: [7] if ptype == "read" else []
            with self.subTest(field=field), self.assertRaises(legacy.Denied):
                self.edit(payload)
            self.assertEqual(self.events, [])
            meta.get_field.side_effect = None

    def test_attached_split_rejects_wrong_row_and_incomplete_or_replaced_batches(self):
        self.attach_sibling()
        payload = self.attached_edit_payload()
        item = payload["items"][2]
        for changes in ({"line_id": "OTHER"}, {"lots": []},
                        {"lots": [{"batch_no": "LOT-A", "qty": 7}]},
                        {"lots": [{"batch_no": "LOT-A", "qty": 10}]}):
            items = [*payload["items"][:2], {**item, **changes}, payload["items"][3]]
            with self.subTest(changes=changes), self.assertRaises(legacy.Invalid):
                self.edit({**payload, "items": items})
            self.assertEqual(self.events, [])

    def test_attached_split_rejects_changed_entry_identity_after_native_save(self):
        self.attach_sibling()
        self.changed_readback = lambda doc: self.fixture.bundle.get("entries")[0].update(name="REPLACED")
        with self.assertRaises(legacy.Invalid):
            self.edit(self.attached_edit_payload())
        self.assertEqual(self.events, [("save", "Serial and Batch Bundle"), ("save", "Purchase Receipt")])

    def test_attached_split_rejects_inconsistent_derived_amount_after_native_save(self):
        self.attach_sibling()
        self.changed_readback = lambda doc: self.fixture.bundle.get("entries")[0].update(stock_value_difference=75)
        with self.assertRaises(legacy.Invalid):
            self.edit(self.attached_edit_payload())
        self.assertEqual(self.events, [("save", "Serial and Batch Bundle"), ("save", "Purchase Receipt")])

    def test_attached_split_rejects_stale_entry_revision_before_save(self):
        self.attach_sibling()
        payload = self.attached_edit_payload()
        self.fixture.bundle.get("entries")[0]["modified"] = "2026-11-30 11:00:00"
        self.edit(payload)
        self.assertEqual(self.fixture.frappe.local.response["http_status_code"], 409)
        self.assertEqual(self.events, [])

    def test_attached_split_rejects_stale_bundle_posting_time_after_native_save(self):
        self.attach_sibling()
        self.changed_readback = lambda doc: self.fixture.bundle.data.update(
            posting_datetime=datetime(2026, 11, 30, 10, 20, 30),
        )
        with self.assertRaises(legacy.Invalid):
            self.edit(self.attached_edit_payload())
        self.assertEqual(self.events, [("save", "Serial and Batch Bundle"), ("save", "Purchase Receipt")])

    def test_wrong_day_bundle_cannot_copy_yesterdays_timestamp_to_entries(self):
        self.attach_sibling()
        self.fixture.bundle.data["posting_datetime"] = datetime(2026, 11, 29, 10, 20, 30)
        payload = self.attached_edit_payload()
        with self.assertRaises(legacy.Invalid):
            self.edit(payload)
        self.assertEqual(self.events, [])

    def test_bundle_and_entry_timestamp_only_drift_stales_version_before_writes(self):
        self.attach_sibling()
        f = self.fixture
        entry = f.bundle.get("entries")[0]
        for data in (f.bundle.data, entry):
            with self.subTest(data=data.get("name")):
                payload = self.attached_edit_payload()
                prior = data["posting_datetime"]
                data["posting_datetime"] = prior + timedelta(microseconds=1)
                self.assertEqual(self.edit(payload), {"code": "STALE_VERSION"})
                self.assertEqual(self.events, [])
                data["posting_datetime"] = prior

    def attach_queue_bundle(self, method="FIFO", *, batchwise=0):
        f = self.fixture
        f.item["valuation_method"] = method
        for batch in f.batch_rows:
            batch["use_batchwise_valuation"] = batchwise
        self.attach_sibling()

    def test_fifo_readback_accepts_cumulative_queues_in_preserved_entry_order(self):
        self.attach_queue_bundle()
        payload = self.attached_edit_payload()
        payload["items"][2]["lots"].reverse()
        self.edit(payload)
        entries = self.fixture.bundle.get("entries")
        self.assertEqual([json.loads(entry["stock_queue"]) for entry in entries],
                         [[[7, 2.5]], [[7, 2.5], [3, 2.5]]])
        self.assertEqual([entry["posting_datetime"] for entry in entries],
                         [datetime(2026, 11, 30, 10, 20, 30)] * 2)

    def test_incorrect_queue_on_readback_fails_even_when_numeric_values_match(self):
        self.attach_queue_bundle()
        entry = self.fixture.bundle.get("entries")[-1]
        self.changed_readback = lambda doc: entry.update(stock_queue="[[6, 2.5], [4, 2.5]]")
        with self.assertRaises(legacy.Invalid):
            self.edit(self.attached_edit_payload())
        self.assertEqual(self.events, [("save", "Serial and Batch Bundle"), ("save", "Purchase Receipt")])

    def test_fractional_queue_rate_matches_persisted_rate_at_native_precision(self):
        self.valuation_rate = 0.70
        self.queue_rate = 2.10 / 3
        self.assertNotEqual(self.valuation_rate, self.queue_rate)
        self.attach_queue_bundle()
        entry = self.fixture.bundle.get("entries")[-1]
        self.assertEqual(json.loads(entry["stock_queue"]), [[6, self.queue_rate], [4, self.queue_rate]])
        self.edit(self.attached_edit_payload())
        self.assertEqual(json.loads(entry["stock_queue"]), [[7, self.queue_rate], [3, self.queue_rate]])
        self.assertEqual(self.events, [("save", "Serial and Batch Bundle"), ("save", "Purchase Receipt")])

    def test_queue_rejects_rate_beyond_native_precision_nonfinite_and_inexact_quantity(self):
        self.valuation_rate = self.queue_rate = 0.70
        self.attach_queue_bundle()
        entry = self.fixture.bundle.get("entries")[-1]
        for invalid in (
            [[6, 0.700002], [4, 0.70]],
            [[6, float("inf")], [4, 0.70]],
            [[6.0000001, 0.70], [4, 0.70]],
        ):
            with self.subTest(queue=invalid), self.assertRaises(legacy.Invalid):
                entry["stock_queue"] = json.dumps(invalid)
                self.edit(self.attached_edit_payload())
            self.assertEqual(self.events, [])
        entry["stock_queue"] = "[[6, 0.70], [4, 0.70]]"
        self.changed_readback = lambda doc: entry.update(stock_queue="[[7, 0.700002], [3, 0.70]]")
        with self.assertRaises(legacy.Invalid):
            self.edit(self.attached_edit_payload())
        self.assertEqual(self.events, [("save", "Serial and Batch Bundle"), ("save", "Purchase Receipt")])

    def test_fifo_company_fallback_works_for_native_select_only_company_and_batch_roles(self):
        self.attach_queue_bundle(None)
        f = self.fixture
        f.frappe.has_permission.side_effect = lambda doctype, ptype="read", **kwargs: not (
            doctype in ("Batch", "Company") and ptype == "read"
        )
        self.edit(self.attached_edit_payload())
        entry = f.bundle.get("entries")[-1]
        self.assertEqual(json.loads(entry["stock_queue"]), [[7, 2.5], [3, 2.5]])

    def test_corrupt_persisted_queue_and_invisible_valuation_field_fail_before_writes(self):
        self.attach_queue_bundle("LIFO")
        f = self.fixture
        entry = f.bundle.get("entries")[0]
        entry["stock_queue"] = "[[true, 2.5]]"
        with self.assertRaises(legacy.Invalid):
            self.edit(self.attached_edit_payload())
        self.assertEqual(self.events, [])
        entry["stock_queue"] = "[[6, 2.5]]"
        payload = self.attached_edit_payload()
        meta = f.frappe.get_meta("Batch")
        meta.get_masked_fields.return_value = [legacy.Row(fieldname="use_batchwise_valuation")]
        with self.assertRaises(legacy.Denied):
            self.edit(payload)
        self.assertEqual(self.events, [])

    def test_second_attached_bundle_blocks_edit_before_either_save(self):
        self.attach_sibling()
        f = self.fixture
        other = f.make_bundle()
        other.data.update(name="SBB-2", voucher_no="PR-1", voucher_detail_no="NEW-2",
                          posting_datetime=datetime(2026, 11, 30, 10, 20, 30))
        for idx, entry in enumerate(other.get("entries"), 1):
            entry.update(parent="SBB-2", name=f"OTHER-{idx}", idx=idx, posting_datetime=other.get("posting_datetime"))
        f.bundle_docs["SBB-2"] = other
        f.doc.get("items")[1]["serial_and_batch_bundle"] = "SBB-2"
        payload = self.attached_edit_payload()
        payload["items"][1]["lots"] = self.lots
        with self.assertRaises(legacy.Invalid):
            self.edit(payload)
        self.assertEqual(self.events, [])

    def test_alternate_attachment_slot_cannot_be_indirectly_saved(self):
        self.attach_sibling()
        payload = self.attached_edit_payload()
        self.fixture.doc.get("items")[0]["current_serial_and_batch_bundle"] = "OTHER"
        with self.assertRaises(legacy.Invalid):
            self.edit(payload)
        self.assertEqual(self.events, [])

    def test_allocates_repeated_rows_after_native_time_refresh(self):
        f = self.fixture
        result = self.edit(self.edit_payload())
        self.assertEqual(self.events, [
            ("insert", "Serial and Batch Bundle"), ("insert", "Serial and Batch Bundle"),
            ("save", "Purchase Receipt"),
        ])
        self.assertEqual([row["line_id"] for row in result["items"]], ["NEW-1", "NEW-2", "NEW-3", "NEW-4"])
        self.assertEqual([row.get("serial_and_batch_bundle") for row in f.doc.get("items")],
                         [None, "SBB-NEW", None, "SBB-NEW-2"])
        self.assertEqual([f.bundle_docs[name].get("voucher_detail_no") for name in
                          ("SBB-NEW", "SBB-NEW-2")], ["NEW-2", "NEW-4"])
        self.assertEqual([[lot["qty"] for lot in row["lots"]] for row in result["items"]],
                         [[], [6, 4], [], [6, 4]])
        self.assertEqual(result["posting_date"], "2026-11-30")
        self.assertEqual(f.doc.get("posting_time"), timedelta(hours=11, minutes=22, seconds=33, microseconds=123456))
        events = f.events
        self.assertLess(events.index(("supplier_lock", "Supplier", True)),
                        events.index(("delivery_key", {field: result[field] for field in
                                     ("company", "supplier", "supplier_delivery_note")}, True)))
        self.assertLess(events.index(("receipt", "PR-1", True)), events.index(("bundle", "SBB-NEW", True)))
        self.assertFalse(result["can_submit"])
        f.frappe.db.commit.assert_not_called()

    def test_attached_sibling_rejects_mutation_before_any_controller_call(self):
        self.attach_sibling()
        with self.assertRaises(legacy.Invalid):
            self.edit(self.edit_payload())
        self.assertEqual(self.events, [])

    def test_attached_sibling_no_op_keeps_lock_verified_snapshot_without_save(self):
        self.attach_sibling()
        review = self.review()
        payload = self.edit_payload(review)
        for idx in (1, 3):
            payload["items"][idx]["lots"] = []
        self.assertEqual(self.edit(payload), review)
        self.assertEqual(self.events, [])
        self.assertIn(("bundle", "SBB-1", True), self.fixture.events)

    def test_public_exact_recovery_and_forged_versions_cannot_edit_fresh_snapshot(self):
        f = self.fixture
        payload = self.edit_payload()
        versions = [self.status()["version"], self.status({
            key: payload[key] for key in ("company", "supplier", "supplier_delivery_note")
        })["version"], "a" * 64]
        for version in versions:
            with self.subTest(version=version):
                self.edit({**payload, "version": version})
                self.assertEqual(f.frappe.local.response["http_status_code"], 409)
                self.assertEqual(self.events, [])

    def test_previous_session_token_rejected_before_controller_mutation(self):
        f = self.fixture
        payload = self.edit_payload()
        self.set_epoch("native-session-2")
        self.assertNotEqual(self.review()["version"], payload["version"])
        result = self.edit(payload)
        self.assertEqual(result, {"code": "STALE_VERSION"})
        self.assertEqual(f.frappe.local.response["http_status_code"], 409)
        self.assertEqual(self.events, [])

    def test_workflow_exact_version_authorizes_first_allocation_but_readback_requires_refresh(self):
        self.workflow_flag = True
        f = self.fixture
        with self.api_module() as api:
            review = api.delivery_status(name="PR-1", csrf_token="token")
            self.assertTrue(review["can_save"])
            self.assertFalse(review["can_submit"])
            self.assertEqual(self.events, [])
            payload = self.edit_payload(review)
            payload["items"][2]["lots"] = self.lots
            result = api.save_delivery_draft(**payload, csrf_token="token")
            self.assertFalse(result["can_save"])
            self.assertEqual([row["allocation_state"] for row in result["items"]],
                             ["not_required", "allocated", "allocated", "allocated"])
            self.assertEqual(self.events[-1], ("save", "Purchase Receipt"))
            self.events.clear()
            self.assertEqual(api.save_delivery_draft(
                **{**payload, "version": result["version"]}, csrf_token="token",
            ), {"code": "STALE_VERSION"})
            self.assertEqual(self.events, [])
            f.frappe.db.commit.assert_not_called()

    def test_workflow_rejects_noop_and_incomplete_first_allocation_before_insert(self):
        self.workflow_flag = True
        payload = self.edit_payload(self.status())
        payload["items"][1]["lots"] = self.lots[:1]
        with self.assertRaises(legacy.Invalid):
            self.save(payload)
        for item in payload["items"]:
            item["lots"] = []
        with self.assertRaises(legacy.Invalid):
            self.save(payload)
        self.assertEqual(self.events, [])

    def test_workflow_first_allocation_rejects_owner_sensitive_bundle_policy(self):
        self.workflow_flag = True
        f = self.fixture
        payload = self.edit_payload(self.status())
        payload["items"][2]["lots"] = self.lots
        exists = f.frappe.db.exists.side_effect
        f.frappe.db.exists.side_effect = lambda doctype, filters: (
            filters.get("reference_doctype") == "Serial and Batch Bundle"
            if doctype == "Server Script" else (exists(doctype, filters) if exists else False)
        )
        self.assertFalse(self.status()["can_save"])
        with self.assertRaises(legacy.Denied):
            self.save(payload)
        self.assertEqual(self.events, [])

    def test_workflow_scope_lookup_failures_propagate_for_exact_review_and_edit(self):
        self.workflow_flag = True
        f = self.fixture
        payload = self.edit_payload(self.status())
        f.frappe.db.exists.side_effect = RuntimeError("scope storage failure")
        with self.assertRaisesRegex(RuntimeError, "^scope storage failure$"):
            self.status()
        with self.assertRaisesRegex(RuntimeError, "^scope storage failure$"):
            self.save(payload)
        self.assertEqual(self.events, [])

    def test_workflow_edit_dispatch_rejects_missing_half_and_nonliteral_gate(self):
        payload = self.edit_payload()
        with self.api_module() as api:
            for flag in (None, False, 1, "true"):
                self.workflow_flag = flag
                self.assertFalse(api.delivery_status(name="PR-1", csrf_token="token")["can_save"])
                with self.assertRaises(legacy.Invalid):
                    api.save_delivery_draft(**payload, csrf_token="token")
            self.workflow_flag = True
            for field in ("name", "version"):
                with self.assertRaises(legacy.Invalid):
                    api.save_delivery_draft(**{k: v for k, v in payload.items() if k != field}, csrf_token="token")
        self.assertEqual(self.events, [])

    def test_workflow_only_exact_edit_version_survives_action_and_epoch_checks(self):
        key = {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"}
        read_only = self.status()
        self.workflow_flag = True
        recovery = self.status(key)
        self.assertFalse(recovery["can_save"])
        edit = self.status()
        self.assertTrue(edit["can_save"])
        for version in (read_only["version"], recovery["version"], self.review()["version"]):
            self.assertEqual(self.save({**self.edit_payload(edit), "version": version}), {"code": "STALE_VERSION"})
        self.set_epoch("new-workflow-session")
        self.assertEqual(self.save(self.edit_payload(edit)), {"code": "STALE_VERSION"})
        self.assertEqual(self.events, [])

    def test_workflow_rechecks_child_authority_before_public_edit(self):
        self.workflow_flag = True
        f = self.fixture
        payload = self.edit_payload(self.status())
        self.assertTrue(self.status()["can_save"])
        f.frappe.has_permission.side_effect = lambda doctype, ptype="read", **kw: not (
            doctype == "Purchase Receipt Item" and ptype == "write"
        )
        self.assertFalse(self.status()["can_save"])
        with self.assertRaises(legacy.Denied):
            self.save(payload)
        self.assertEqual(self.events, [])

    def test_workflow_first_allocation_checks_indirect_native_entry_field_writes(self):
        self.workflow_flag = True
        f = self.fixture
        meta = f.frappe.get_meta("Serial and Batch Entry")
        meta.get_field.side_effect = lambda field: legacy.Row(
            permlevel=7 if field == "stock_queue" else 0,
        )
        self.assertFalse(self.status()["can_save"])
        self.assertEqual(self.events, [])

    def test_workflow_exact_refuses_ambiguous_draft_but_opens_without_any_batch(self):
        self.workflow_flag = True
        f = self.fixture
        f.matching = ["PR-1", "OTHER"]
        self.assertFalse(self.status()["can_save"])
        f.matching = ["PR-1"]
        f.batch_rows = []
        self.assertTrue(self.status()["can_save"])
        self.assertEqual(self.events, [])

    def test_workflow_exact_offers_attached_split_only_for_supported_mixed_shape(self):
        self.workflow_flag = True
        self.attach_sibling()
        self.assertTrue(self.status()["can_save"])
        f = self.fixture
        lines = f.doc.get("items")
        f.doc.data["items"] = [lines[0], lines[2]]
        self.insert(f.doc)  # Model saved native mixed draft with no unallocated siblings.
        self.events.clear()
        review = self.status()
        self.assertTrue(review["can_save"])
        result = self.save(_payload(
            _row(line_id="NEW-1", item_code="PLAIN", qty=5),
            _row(line_id="NEW-2", lots=[{"batch_no": "LOT-A", "qty": 7}, {"batch_no": "LOT-B", "qty": 3}]),
            name="PR-1", version=review["version"],
        ))
        self.assertFalse(result["can_save"])
        self.assertEqual(self.events, [("save", "Serial and Batch Bundle"), ("save", "Purchase Receipt")])

    def workflow_rows_payload(self, review, splits):
        return _payload(*[
            _row(line_id=row["line_id"], item_code=row["item_code"], qty=row["qty"], rate=row["rate"],
                 lots=lots)
            for row, lots in zip(review["items"], splits, strict=True)
        ], name=review["name"], version=review["version"])

    def test_workflow_saves_and_revises_two_tracked_lines_on_same_draft(self):
        self.workflow_flag = True
        f = self.fixture
        f.matching = []
        self.save(_payload(_row(item_code="PLAIN", qty=5), _row(), _row(qty=5)))
        f.doc.save.side_effect = self.persist_edit
        self.events.clear()
        batches, f.batch_rows = f.batch_rows, []
        review = self.status()
        self.assertTrue(review["can_save"])
        self.assertEqual(self.events, [])
        f.batch_rows = batches  # Model two successful native Batch creates in Receive.
        with self.assertRaises(legacy.Invalid):
            self.save(self.workflow_rows_payload(review, [[], self.lots[:1], []]))
        self.assertEqual(self.events, [])
        first = self.save(self.workflow_rows_payload(review, [[], self.lots, []]))
        self.assertEqual([row["allocation_state"] for row in first["items"]],
                         ["not_required", "allocated", "unallocated"])
        self.assertEqual(self.status()["items"], first["items"])
        sibling = [{"batch_no": "LOT-A", "qty": 5}]
        allocated = self.save(self.workflow_rows_payload(self.status(), [[], self.lots, sibling]))
        self.assertEqual([row["allocation_state"] for row in allocated["items"]],
                         ["not_required", "allocated", "allocated"])

        # Prior native side effects populated valuation. Model direct save
        # on first bundle only; unchanged sibling has one lot, not editable.
        first_bundle, second_bundle = [f.bundle_docs[row["serial_and_batch_bundle"]]
                                      for row in f.doc.get("items")[1:]]
        f.bundle = first_bundle
        f.doc.get("items")[1]["valuation_rate"] = self.valuation_rate
        self.bundle_amounts(first_bundle)
        first_bundle.save.side_effect = self.persist_bundle
        review = self.status()
        self.assertTrue(review["can_save"])
        self.events.clear()
        revised = [{"batch_no": "LOT-A", "qty": 7}, {"batch_no": "LOT-B", "qty": 3}]
        payload = self.workflow_rows_payload(review, [[], revised, sibling])
        result = self.save(payload)
        self.assertEqual(result["name"], "PR-1")
        self.assertEqual(result["items"][0], review["items"][0])
        self.assertEqual(result["items"][2], review["items"][2])
        self.assertEqual([row["qty"] for row in result["items"][1]["lots"]], [7, 3])
        self.assertEqual(f.doc.get("items")[2]["serial_and_batch_bundle"], second_bundle.get("name"))
        self.assertEqual(self.status()["items"], result["items"])
        self.assertEqual(self.events, [("save", "Serial and Batch Bundle"), ("save", "Purchase Receipt")])
        self.events.clear()
        self.assertEqual(self.save(payload), {"code": "STALE_VERSION"})
        self.assertEqual(self.events, [])
        f.frappe.db.commit.assert_not_called()

    def test_workflow_allocation_checks_unchanged_sibling_native_write_permission(self):
        self.workflow_flag = True
        self.attach_sibling()
        f = self.fixture
        payload = self.workflow_rows_payload(self.status(), [[], self.lots, self.lots, []])
        f.frappe.has_permission.side_effect = lambda doctype, ptype="read", doc=None, **kw: not (
            doctype == "Serial and Batch Entry" and ptype == "write" and doc.get("parent") == "SBB-1"
        )
        self.assertFalse(self.status()["can_save"])
        with self.assertRaises(legacy.Denied):
            self.save(payload)
        self.assertEqual(self.events, [])

    def test_workflow_allocation_raises_for_rollback_if_unchanged_sibling_readback_drifts(self):
        self.workflow_flag = True
        self.attach_sibling()
        f = self.fixture
        payload = self.workflow_rows_payload(self.status(), [[], self.lots, self.lots, []])
        self.changed_readback = lambda doc: f.bundle.get("entries")[0].update(name="REPLACED-ENTRY")
        with self.assertRaises(legacy.Invalid):
            self.save(payload)
        self.assertEqual(self.events, [("insert", "Serial and Batch Bundle"), ("save", "Purchase Receipt")])
        f.frappe.db.commit.assert_not_called()
        f.frappe.db.rollback.assert_not_called()  # Propagated exception leaves rollback to Frappe.

    def test_workflow_exact_propagates_storage_failure_during_eligibility_check(self):
        self.workflow_flag = True
        f = self.fixture
        read = f.frappe.db.get_values.side_effect

        def unexpected_error(doctype, *args, **kwargs):
            if doctype == "Purchase Receipt":
                raise RuntimeError("storage failure")
            return read(doctype, *args, **kwargs)

        f.frappe.db.get_values.side_effect = unexpected_error
        with self.assertRaisesRegex(RuntimeError, "^storage failure$"):
            self.status()
        self.assertEqual(self.events, [])

    def test_version_is_recomputed_from_locked_state(self):
        f = self.fixture
        payload = self.edit_payload()
        load = f.frappe.get_doc.side_effect

        def locked_change(doctype, name=None, **kwargs):
            if doctype == "Purchase Receipt" and kwargs.get("for_update"):
                f.doc.data["modified"] = "2026-11-30 10:20:32"
            return load(doctype, name, **kwargs)

        f.frappe.get_doc.side_effect = locked_change
        self.edit(payload)
        self.assertEqual(f.frappe.local.response["http_status_code"], 409)
        self.assertEqual(self.events, [])

    def test_rejects_lot_clears_replacement_and_row_or_header_tampering(self):
        self.attach_sibling()
        payload = self.edit_payload()
        rows = payload["items"]
        for changes in (
            {"items": rows[:-1]}, {"items": rows[::-1]}, {"warehouse": "Other"},
            {"items": [rows[0], {**rows[1], "line_id": "FOREIGN"}, *rows[2:]]},
            {"items": [rows[0], {**rows[1], "item_code": "PLAIN"}, *rows[2:]]},
            {"items": [{**rows[0], "qty": 6}, *rows[1:]]},
            {"items": [{**rows[0], "rate": 1}, *rows[1:]]},
            {"items": [*rows[:2], {**rows[2], "lots": []}, rows[3]]},
        ):
            with self.subTest(changes=changes), self.assertRaises(legacy.Invalid):
                self.edit({**payload, **changes})
        self.assertEqual(self.events, [])

    def test_rejects_each_blank_or_foreign_owner_even_for_unchanged_attachment(self):
        self.attach_sibling()
        payload = self.edit_payload()
        bundle = self.fixture.bundle
        for field, saved in (("voucher_no", "PR-1"), ("voucher_detail_no", "NEW-3")):
            for bad in (None, "FOREIGN"):
                with self.subTest(owner=field, bad=bad), self.assertRaises(legacy.Invalid):
                    bundle.data[field] = bad
                    self.edit(payload)
            bundle.data[field] = saved
        self.assertEqual(self.events, [])

    def test_preflights_last_row_and_mutation_permissions_before_first_insert(self):
        f = self.fixture
        payload = self.edit_payload()
        for deny in ("Purchase Receipt", "Purchase Receipt Item", "Serial and Batch Bundle"):
            with self.subTest(denied=deny), self.assertRaises(legacy.Denied):
                f.frappe.has_permission.side_effect = lambda doctype, ptype="read", doc=None, **kw: (
                    doctype != deny or ptype != "write"
                )
                self.edit(payload)
        f.frappe.has_permission.side_effect = None
        line_meta = f.frappe.get_meta("Purchase Receipt Item")
        line_meta.get_field.side_effect = lambda field: legacy.Row(permlevel=7 if field == "serial_and_batch_bundle" else 0)
        f.doc.get_permlevel_access.side_effect = lambda permission: [7] if permission == "read" else []
        with self.assertRaises(legacy.Denied):
            self.edit(payload)
        line_meta.get_field.side_effect = None
        payload["items"][-1]["lots"] = [{"batch_no": "LOT-A", "qty": 6.0000001},
                                        {"batch_no": "LOT-B", "qty": 3.9999999}]
        with self.assertRaises(legacy.Invalid):
            self.edit(payload)
        self.assertEqual(self.events, [])

    def test_same_day_required_at_edit_even_for_an_issued_version(self):
        payload = self.edit_payload()
        self.fixture.frappe.utils.nowdate.return_value = "2026-12-01"
        with self.assertRaises(legacy.Invalid):
            self.edit(payload)
        self.assertEqual(self.events, [])

    def test_second_insert_and_receipt_save_failures_escape_to_request(self):
        payload = self.edit_payload()
        self.fail_insert_at = 1
        with self.assertRaisesRegex(legacy.Invalid, "bundle insert failed"):
            self.edit(payload)
        self.assertEqual(self.events, [("insert", "Serial and Batch Bundle")])
        f = self.fixture
        # Simulate native rollback before exercising the next controller failure.
        del f.bundle_docs["SBB-NEW"]
        f.doc.get("items")[1]["serial_and_batch_bundle"] = None
        self.events.clear()
        self.fail_insert_at = None
        self.fail_save = True
        with self.assertRaisesRegex(legacy.Invalid, "receipt save failed"):
            self.edit(payload)
        self.assertEqual(self.events, [
            ("insert", "Serial and Batch Bundle"), ("insert", "Serial and Batch Bundle"),
            ("save", "Purchase Receipt"),
        ])
        f.frappe.db.commit.assert_not_called()

    def test_partial_or_unrelated_readback_mismatch_raises_after_save(self):
        self.changed_readback = lambda doc: doc.get("items")[0].update(amount=999)
        with self.assertRaises(legacy.Invalid):
            self.edit(self.edit_payload())
        self.assertEqual(self.events[-1], ("save", "Purchase Receipt"))
        self.fixture.frappe.db.commit.assert_not_called()

    def test_missing_attachment_on_readback_raises_after_save(self):
        self.changed_readback = lambda doc: doc.get("items")[-1].update(serial_and_batch_bundle=None)
        with self.assertRaises(legacy.Invalid):
            self.edit(self.edit_payload())
        self.assertEqual(self.events[-1], ("save", "Purchase Receipt"))

    def test_posting_date_change_raises_after_save_even_on_native_day_rollover(self):
        def rollover(doc):
            doc.data["posting_date"] = "2026-12-01"
            self.fixture.frappe.utils.nowdate.return_value = "2026-12-01"
            for name in ("SBB-NEW", "SBB-NEW-2"):
                self.fixture.bundle_docs[name].data["posting_datetime"] = datetime(2026, 12, 1, 11, 22, 33, 123456)

        self.changed_readback = rollover
        with self.assertRaises(legacy.Invalid):
            self.edit(self.edit_payload())
        self.assertEqual(self.events[-1], ("save", "Purchase Receipt"))

    def test_invalid_native_time_raises_after_save(self):
        self.changed_readback = lambda doc: doc.data.update(posting_time="25:22:33")
        with self.assertRaises(legacy.Invalid):
            self.edit(self.edit_payload())
        self.assertEqual(self.events[-1], ("save", "Purchase Receipt"))

    def test_new_bundle_must_match_refreshed_native_posting_datetime(self):
        self.changed_readback = lambda doc: self.fixture.bundle_docs["SBB-NEW"].data.update(
            posting_datetime=datetime(2026, 11, 30, 10, 20, 30),
        )
        with self.assertRaises(legacy.Invalid):
            self.edit(self.edit_payload())
        self.assertEqual(self.events[-1], ("save", "Purchase Receipt"))

    def test_ledger_activity_on_readback_raises_after_save(self):
        self.changed_readback = lambda doc: self.gl.append("GL-UNEXPECTED")
        with self.assertRaises(legacy.Invalid):
            self.edit(self.edit_payload())
        self.assertEqual(self.events[-1], ("save", "Purchase Receipt"))


class DeliveryPostingTests(DeliveryWriterFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.workflow_flag = True
        self.profile_ready = True
        self.stock_baseline = None
        self.synthetic_attestation = True
        self.cost_center = "Main - C"
        self.account_revision = "revision-1"
        self.calls = []
        self.ledger_changes = None
        self.created = self.save(self.mixed([{"batch_no": "LOT-A", "qty": 10}]))
        f = self.fixture
        f.frappe.db.db_type = "mariadb"
        f.frappe.in_test = False
        f.frappe.db.sql.return_value = ((1, "InnoDB"),)
        require = delivery_receipt_history.require_repeat_stock_transaction

        def attest(frappe, *, locked):
            if not self.synthetic_attestation:
                require(frappe, locked=locked)

        attestation = patch.object(delivery_receipt_history, "require_repeat_stock_transaction", side_effect=attest)
        attestation.start()
        self.addCleanup(attestation.stop)
        self.foreign_stock = []
        self.reposts = []
        self.closings = []
        read = f.frappe.db.get_values.side_effect

        def read_values(doctype, filters, *fields, **kwargs):
            if doctype == "Repost Item Valuation":
                return [row for row in self.reposts
                        if all(row.get(key) in value[1] if isinstance(value, tuple) else row.get(key) == value
                               for key, value in filters.items())]
            if doctype == "Stock Closing Entry":
                rows = [row for row in self.closings if row["company"] == filters["company"]
                        and row["docstatus"] == filters["docstatus"] and row["status"] in filters["status"][1]
                        and row["to_date"] >= filters["to_date"][1]]
                return sorted(rows, key=lambda row: (row["to_date"], row["name"]))[:kwargs["limit"]]
            if doctype == "Stock Ledger Entry" and "item_code" in filters:
                lower = datetime.fromisoformat(filters["posting_datetime"][1])
                rows = [row for row in [*f.ledger, *self.foreign_stock]
                        if row["item_code"] == filters["item_code"] and row["warehouse"] == filters["warehouse"]
                        and row["is_cancelled"] == 0
                        and datetime.fromisoformat(str(row["posting_datetime"])) >= lower]
                rows.sort(key=lambda row: (str(row["posting_datetime"]), str(row["creation"])), reverse=True)
                return rows[:kwargs["limit"]]
            return read(doctype, filters, *fields, **kwargs)

        f.frappe.db.get_values.side_effect = read_values
        f.doc.data["cost_center"] = self.cost_center
        f.doc.submit.side_effect = self.persist_submission
        f.bundle_docs["SBB-NEW"].data.update(is_cancelled=0, avg_rate=2.5, total_amount=25, total_qty=10)
        for row in f.doc.get("items"):
            row.update(docstatus=0, valuation_rate=2.5, modified="2026-11-30 10:20:30",
                       cost_center=self.cost_center)
        f.bundle_docs["SBB-NEW"].get("entries")[0].update(
            docstatus=0, is_cancelled=0, incoming_rate=2.5, stock_value_difference=25,
        )
        self.events.clear()
        expectations = patch.object(delivery_receipts.receipts.native, "delivery_posting_expectations",
                                    side_effect=self.posting_expectations, create=True)
        expectations.start()
        self.addCleanup(expectations.stop)
        center = patch.object(delivery_receipts.receipts.native, "posting_cost_center",
                              side_effect=self.posting_cost_center, create=True)
        center.start()
        self.addCleanup(center.stop)

    @staticmethod
    def posting_cost_center(doc):
        centers = {row.get("cost_center") for row in doc.get("items")}
        if len(centers) != 1:
            return None
        center = next(iter(centers))
        return center if center and doc.get("cost_center") in (None, "", center) else None

    def posting_expectations(self, frappe, doc, *, for_update=False, posted=False):
        self.calls.append(("profile", for_update, posted))
        if not self.profile_ready:
            return None
        expected = {
            "voucher_no": "PR-1", "company": "Clinic", "gl_precision": 2, "cost_center": self.cost_center,
            "lines": {
                "NEW-1": ("PLAIN", "Stores", "Box", Decimal(5), Decimal("2.5"), None, Decimal("12.5")),
                "NEW-2": ("SKU", "Stores", "Box", Decimal(10), Decimal("2.5"), "SBB-NEW", Decimal(25)),
            },
            "stock_debits": {"Stock - C": (Decimal("37.5"),)},
            "received_account": "Nothing Billed - C", "received_credits": (Decimal("37.5"),),
        }
        claims = {"cost_center": self.cost_center, "valuation": ("FIFO",),
                  "account_revision": self.account_revision}
        if self.stock_baseline is not None:
            transitions = {"NEW-2": ("SKU", "Stores", Decimal(10), Decimal("2.5"), Decimal(25),
                                     Decimal(14), Decimal(33), ((Decimal(4), Decimal(2)),
                                                                (Decimal(10), Decimal("2.5"))))}
            expected["stock_transitions"] = transitions
            claims.update(stock_predecessors=self.stock_baseline, stock_transitions=transitions)
        return expected, claims

    def persist_submission(self):
        f = self.fixture
        self.events.append(("submit", "PR-1"))
        posted_stamp = datetime(2026, 11, 30, 10, 22, 33, 123456)
        f.doc.data.update(docstatus=1, modified="2026-11-30 10:22:33", posting_time="10:22:33.123456")
        bundle = f.bundle_docs["SBB-NEW"]
        bundle.data.update(docstatus=1, modified="2026-11-30 10:22:33", posting_datetime=posted_stamp)
        for row in (*f.doc.get("items"), *bundle.get("entries")):
            row["docstatus"] = 1
        for entry in bundle.get("entries"):
            for field in ("warehouse", "posting_datetime", "voucher_type", "voucher_no", "voucher_detail_no",
                          "type_of_transaction", "item_code"):
                entry[field] = bundle.get(field)
        voucher = dict(voucher_no="PR-1", voucher_type="Purchase Receipt", company="Clinic", is_cancelled=0,
                       posting_date=posted_stamp.date())
        f.ledger = [
            {**voucher, "name": "SLE-1", "voucher_detail_no": "NEW-1", "item_code": "PLAIN",
             "warehouse": "Stores", "stock_uom": "Box", "actual_qty": 5, "incoming_rate": 2.5,
             "serial_and_batch_bundle": None, "stock_value_difference": 12.5, "batch_no": None, "serial_no": None,
             "posting_datetime": posted_stamp, "creation": posted_stamp + timedelta(seconds=1)},
            {**voucher, "name": "SLE-2", "voucher_detail_no": "NEW-2", "item_code": "SKU",
             "warehouse": "Stores", "stock_uom": "Box", "actual_qty": 10, "incoming_rate": 2.5,
             "serial_and_batch_bundle": "SBB-NEW", "stock_value_difference": 25, "batch_no": None, "serial_no": None,
             "posting_datetime": posted_stamp.isoformat(sep=" "), "creation": posted_stamp + timedelta(seconds=2),
             "qty_after_transaction": 14, "stock_value": 33, "stock_queue": "[[4, 2], [10, 2.5]]"},
        ]
        self.gl = [
            dict(voucher, name="GL-1", voucher_detail_no=None, cost_center=self.cost_center,
                 account="Stock - C", debit=37.5, credit=0),
            dict(voucher, name="GL-2", voucher_detail_no=None, cost_center=self.cost_center,
                 account="Nothing Billed - C", debit=0, credit=37.5),
        ]
        if self.ledger_changes:
            self.ledger_changes()

    def submit(self, version, **changes):
        return delivery_receipts._submit_delivery_draft(
            self.fixture.gateway, {"name": "PR-1", "version": version, **changes}, "token",
        )

    def test_posts_exact_once_and_recovers_verified_same_id_without_create_authority(self):
        f = self.fixture
        review = self.status()
        self.assertFalse(review["can_save"])  # Single batch cannot be redistributed.
        self.assertTrue(review["can_submit"])
        self.assertNotEqual(review["version"], review["submit_version"])
        self.assertEqual(self.events, [])
        self.assertEqual(f.doc.get("posting_time"), "10:20:30")
        result = self.submit(review["submit_version"])
        self.assertEqual((result["name"], result["docstatus"]), ("PR-1", 1))
        self.assertEqual((result["posting_date"], f.doc.get("posting_time")), ("2026-11-30", "10:22:33.123456"))
        self.assertEqual(result["items"], review["items"])
        self.assertFalse(result["can_submit"])
        self.assertFalse(result["can_save"])
        self.assertNotIn("submit_version", result)
        self.assertEqual(self.events, [("submit", "PR-1")])
        self.assertIn(("profile", True, False), self.calls)
        self.assertIn(("profile", True, True), self.calls)
        self.assertEqual(self.submit(review["submit_version"]), {"code": "STALE_VERSION"})
        self.assertEqual(self.events, [("submit", "PR-1")])
        f.frappe.has_permission.side_effect = lambda doctype, ptype="read", **kw: not (
            doctype == "Purchase Receipt" and ptype == "create"
        )
        self.assertEqual(self.status(), result)
        f.frappe.db.commit.assert_not_called()

    def test_first_inward_keeps_eligibility_without_repeat_attestation_or_closing_clearance(self):
        f = self.fixture
        self.synthetic_attestation = False
        f.frappe.db.sql.return_value = (("READ-COMMITTED", 1, "InnoDB"),)
        self.closings.append(dict(name="CLOSE-1", company="Clinic", docstatus=1, status="Completed",
                                  to_date="2026-11-30"))
        token = self.status().get("submit_version")
        self.assertIsNotNone(token)
        self.assertEqual(self.submit(token)["docstatus"], 1)
        f.frappe.db.sql.assert_not_called()

    def test_repeat_session_default_does_not_attest_read_committed_override(self):
        self.stock_baseline = "SLE-opening"
        token = self.status()["submit_version"]
        self.synthetic_attestation = False  # Actual isolation is not visible from unchanged session metadata.
        db = self.fixture.frappe.db
        db.sql.reset_mock()
        # Even if old session-default metadata would have looked safe, don't query or trust it.
        db.sql.return_value = (("REPEATABLE-READ", 1, "InnoDB"),)
        self.assertFalse(self.status()["can_submit"])
        with self.assertRaises(legacy.Invalid):
            self.submit(token)
        self.fixture.doc.submit.assert_not_called()
        db.sql.assert_not_called()

    def test_native_submit_raises_when_child_keeps_same_day_old_time(self):
        entry = self.fixture.bundle_docs["SBB-NEW"].get("entries")[0]
        self.ledger_changes = lambda: entry.update(posting_datetime=datetime(2026, 11, 30, 10, 20, 30))
        with self.assertRaises(legacy.Invalid):
            self.submit(self.status()["submit_version"])
        self.fixture.doc.submit.assert_called_once()

    def test_blank_header_uses_shared_child_cost_center_for_submit_and_verified_recovery(self):
        f = self.fixture
        f.doc.data["cost_center"] = ""
        version = self.status()["submit_version"]
        posted = self.submit(version)
        self.assertEqual((posted["name"], posted["docstatus"]), ("PR-1", 1))
        self.assertEqual(self.status(), posted)
        self.assertEqual(f.doc.get("cost_center"), "")
        self.assertEqual(self.events, [("submit", "PR-1")])

    def test_conflicting_or_missing_native_cost_center_denies_before_submit(self):
        f = self.fixture
        version = self.status()["submit_version"]
        for header, child in (("Other - C", self.cost_center), ("", "Other - C"), ("", None)):
            with self.subTest(header=header, child=child):
                f.doc.data["cost_center"] = header
                f.doc.get("items")[0]["cost_center"] = child
                self.assertFalse(self.status()["can_submit"])
                with self.assertRaises(legacy.Invalid):
                    self.submit(version)
        self.assertEqual(self.events, [])

    def test_wrong_actor_epoch_and_read_only_tokens_never_submit(self):
        f = self.fixture
        review = self.status()
        key = {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"}
        recovery = self.status(key)
        self.assertNotIn("submit_version", self.created)
        self.assertNotIn("submit_version", recovery)
        for wrong in (review["version"], self.created["version"], recovery["version"]):
            self.assertEqual(self.submit(wrong), {"code": "STALE_VERSION"})
        f.frappe.session.user = "other@example.com"
        self.assertEqual(self.submit(review["submit_version"]), {"code": "STALE_VERSION"})
        f.frappe.session.user = "pha@example.com"
        self.set_epoch("native-submit-new-epoch")
        self.assertEqual(self.submit(review["submit_version"]), {"code": "STALE_VERSION"})
        with self.assertRaises(legacy.Invalid):
            self.submit(review["submit_version"], company="Clinic")
        self.assertEqual(self.events, [])

    def test_stale_posting_profile_and_duplicate_key_stop_before_submit_without_sibling_load(self):
        f = self.fixture
        version = self.status()["submit_version"]
        self.account_revision = "revision-2"
        self.assertEqual(self.submit(version), {"code": "STALE_VERSION"})
        f.matching = ["PR-1", "HIDDEN"]
        self.assertEqual(self.submit(version), {"code": "OPERATION_CONFLICT"})
        self.assertFalse(any(call.args[:2] == ("Purchase Receipt", "HIDDEN")
                             for call in f.frappe.get_doc.call_args_list))
        self.assertEqual(self.events, [])

    def test_changed_stock_baseline_rejects_before_native_submit(self):
        self.stock_baseline = "SLE-opening"
        old = self.status().get("submit_version")
        self.assertIsNotNone(old)
        self.stock_baseline = "SLE-competitor"
        self.assertEqual(self.submit(old), {"code": "STALE_VERSION"})
        self.fixture.doc.submit.assert_not_called()
        new = self.status()["submit_version"]
        self.assertNotEqual(old, new)
        self.assertEqual(self.submit(new)["docstatus"], 1)
        self.assertEqual(self.submit(new), {"code": "STALE_VERSION"})
        self.fixture.doc.submit.assert_called_once()

    def test_non_append_native_post_raises_for_rollback(self):
        self.stock_baseline = "SLE-opening"
        def foreign_successor():
            target = self.fixture.ledger[1]
            self.foreign_stock.append(dict(target, name="SLE-OTHER", voucher_type="Stock Entry",
                                           posting_datetime=datetime(2026, 11, 30, 10, 22, 34)))

        review = self.status()["submit_version"]
        self.ledger_changes = foreign_successor
        with self.assertRaises(legacy.Invalid):
            self.submit(review)
        self.fixture.doc.submit.assert_called_once()
        self.fixture.frappe.db.commit.assert_not_called()
        pair_reads = [call for call in self.fixture.frappe.db.get_values.call_args_list
                      if call.args[0] == "Stock Ledger Entry" and "item_code" in call.args[1]]
        self.assertEqual({call.args[1]["item_code"] for call in pair_reads}, {"PLAIN", "SKU"})
        self.assertTrue(all(call.kwargs["for_update"] and call.kwargs["limit"] == 2 for call in pair_reads))

    def test_same_time_foreign_predecessor_raises_even_when_creation_would_append(self):
        self.stock_baseline = "SLE-opening"
        def foreign_tie():
            target = self.fixture.ledger[1]
            self.foreign_stock.append(dict(target, name="SLE-OTHER", voucher_no="OTHER",
                                           creation=datetime(2026, 11, 30, 10, 22, 33)))

        self.ledger_changes = foreign_tie
        with self.assertRaises(legacy.Invalid):
            self.submit(self.status()["submit_version"])
        self.fixture.doc.submit.assert_called_once()

    def test_item_wise_native_repost_raises_for_rollback(self):
        self.stock_baseline = "SLE-opening"
        self.ledger_changes = lambda: self.reposts.append({
            "item_code": "SKU", "warehouse": "Stores", "docstatus": 1,
            "posting_date": "2026-11-30", "posting_time": "10:22:33.123456",
        })
        with self.assertRaises(legacy.Invalid):
            self.submit(self.status()["submit_version"])
        self.fixture.doc.submit.assert_called_once()

    def test_pending_company_repost_outside_target_time_raises_for_rollback(self):
        self.stock_baseline = "SLE-opening"
        self.ledger_changes = lambda: self.reposts.append({
            "company": "Clinic", "docstatus": 1, "status": "Queued",
            "posting_date": "2026-11-29", "posting_time": "07:00:00",
        })
        with self.assertRaises(legacy.Invalid):
            self.submit(self.status()["submit_version"])
        self.fixture.doc.submit.assert_called_once()

    def test_stock_closing_horizon_blocks_submit_even_if_ledger_would_append(self):
        self.stock_baseline = "SLE-opening"
        token = self.status()["submit_version"]
        self.closings.append(dict(name="CLOSE-1", company="Clinic", docstatus=1, status="Completed",
                                  to_date="2026-11-30"))
        self.assertFalse(self.status()["can_submit"])
        with self.assertRaises(legacy.Invalid):
            self.submit(token)
        self.fixture.doc.submit.assert_not_called()

    def test_draft_and_unchanged_outdated_closings_do_not_block_append(self):
        self.stock_baseline = "SLE-opening"
        closing = dict(name="CLOSE-1", company="Clinic", docstatus=1, status="Outdated", to_date="2026-11-30")
        self.closings.extend((closing, dict(closing, name="CLOSE-DRAFT", docstatus=0, status="Completed")))
        token = self.status().get("submit_version")
        self.assertIsNotNone(token)
        self.assertEqual(self.submit(token)["docstatus"], 1)

    def test_new_outdated_closing_identity_raises_for_rollback(self):
        self.stock_baseline = "SLE-opening"
        closing = dict(name="CLOSE-1", company="Clinic", docstatus=1, status="Outdated", to_date="2026-11-30")
        self.closings.append(closing)
        self.ledger_changes = lambda: self.closings.__setitem__(0, dict(closing, name="CLOSE-OTHER"))
        token = self.status().get("submit_version")
        self.assertIsNotNone(token)
        with self.assertRaises(legacy.Invalid):
            self.submit(token)
        self.fixture.doc.submit.assert_called_once()

    def test_inactive_repeat_write_transaction_never_calls_native_submit(self):
        self.stock_baseline = "SLE-opening"
        token = self.status()["submit_version"]
        self.fixture.frappe.db.sql.return_value = ((0, "InnoDB"),)
        with self.assertRaises(legacy.Invalid):
            self.submit(token)
        self.fixture.doc.submit.assert_not_called()

    def test_nontransactional_ledger_never_calls_native_submit(self):
        self.stock_baseline = "SLE-opening"
        token = self.status()["submit_version"]
        f = self.fixture
        f.frappe.db.sql.return_value = ((1, "MyISAM"),)
        self.assertFalse(self.status()["can_submit"])
        with self.assertRaises(legacy.Invalid):
            self.submit(token)
        f.doc.submit.assert_not_called()

    def test_repeat_fifo_or_gl_mismatch_raises_for_rollback(self):
        self.stock_baseline = "SLE-opening"
        f = self.fixture
        token = self.status().get("submit_version")
        self.assertIsNotNone(token)
        for bad in ("fifo", "gl"):
            with self.subTest(bad=bad):
                f.doc.data.update(docstatus=0, posting_time="10:20:30")
                bundle = f.bundle_docs["SBB-NEW"]
                bundle.data.update(docstatus=0, posting_datetime=datetime(2026, 11, 30, 10, 20, 30))
                bundle.get("entries")[0]["posting_datetime"] = bundle.get("posting_datetime")
                for row in (*f.doc.get("items"), *bundle.get("entries")):
                    row["docstatus"] = 0
                f.ledger, self.gl = [], []
                f.doc.submit.reset_mock()
                self.ledger_changes = (
                    (lambda: f.ledger[1].update(stock_queue="[[10, 2.5], [4, 2]]")) if bad == "fifo"
                    else (lambda: self.gl[0].update(debit=38))
                )
                with self.assertRaises(legacy.Invalid):
                    self.submit(self.status()["submit_version"])
                f.doc.submit.assert_called_once()
                f.frappe.db.commit.assert_not_called()

    def test_repeat_wrong_lot_split_with_correct_total_raises_for_rollback(self):
        self.stock_baseline = "SLE-opening"
        entries = self.fixture.bundle_docs["SBB-NEW"].get("entries")
        entries[0].update(qty=6, stock_value_difference=15)
        entries.append(legacy.Row(entries[0], name="SBB-NEW-2", idx=2, batch_no="LOT-B",
                                  qty=4, stock_value_difference=10))
        token = self.status()["submit_version"]

        def wrong_split():
            entries[0].update(qty=4, stock_value_difference=10)
            entries[1].update(qty=6, stock_value_difference=15)
            self.assertEqual(sum(row["qty"] for row in entries), 10)
            self.assertEqual(sum(row["stock_value_difference"] for row in entries), 25)

        self.ledger_changes = wrong_split
        with self.assertRaises(legacy.Invalid):
            self.submit(token)
        self.fixture.doc.submit.assert_called_once()
        self.fixture.frappe.db.commit.assert_not_called()

    def test_unverified_posted_exact_read_has_no_authority(self):
        self.stock_baseline = "SLE-opening"
        token = self.status().get("submit_version")
        self.assertIsNotNone(token)
        self.submit(token)
        f = self.fixture
        f.ledger[1]["stock_queue"] = "[[14, 2.5]]"
        f.frappe.db.get_values.reset_mock()
        f.frappe.db.sql.reset_mock()
        status = self.status()
        self.assertEqual((status["name"], status["docstatus"], status["posted_verification"]),
                         ("PR-1", 1, "unverified"))
        self.assertFalse(status["can_submit"])
        self.assertFalse(status["can_save"])
        self.assertNotIn("submit_version", status)
        self.assertFalse(any(call.kwargs.get("for_update") for call in f.frappe.db.get_values.call_args_list))
        f.frappe.db.sql.assert_not_called()
        with self.assertRaises(legacy.Invalid):
            self.status({"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"})
        self.assertEqual(self.submit(token), {"code": "STALE_VERSION"})
        f.doc.submit.assert_called_once()

    def test_posted_read_does_not_mask_operational_or_permission_errors(self):
        self.submit(self.status()["submit_version"])
        f = self.fixture
        with patch.object(delivery_receipts.receipts.native, "read_posting_ledger",
                          side_effect=RuntimeError("ledger unavailable")):
            with self.assertRaisesRegex(RuntimeError, "^ledger unavailable$"):
                self.status()
        f.frappe.has_permission.side_effect = lambda doctype, ptype="read", **kw: not (
            doctype == "Purchase Receipt" and ptype == "read"
        )
        with self.assertRaises(legacy.Denied):
            self.status()

    def test_posted_status_with_pending_repost_has_no_submit_authority(self):
        self.submit(self.status()["submit_version"])
        with patch.object(delivery_receipts.receipts.native, "delivery_posting_expectations",
                          side_effect=delivery_receipt_history.StockPredecessorUnavailable("pending repost")):
            result = self.status()
        self.assertEqual(result["posted_verification"], "unverified")
        self.assertFalse(result["can_save"])
        self.assertFalse(result["can_submit"])
        self.assertNotIn("submit_version", result)

    def test_submit_strict_scope_storage_error_is_not_translated_to_denial(self):
        f = self.fixture
        version = self.status()["submit_version"]
        f.frappe.db.exists.side_effect = RuntimeError("submit scope storage")
        with self.assertRaisesRegex(RuntimeError, "^submit scope storage$"):
            self.submit(version)
        self.assertEqual(self.events, [])

    def test_exact_draft_offer_and_posted_recovery_do_not_lock_or_write(self):
        f = self.fixture

        def review_without_locks():
            for lookup in (f.frappe.db.get_value, f.frappe.db.get_values, f.frappe.get_doc):
                lookup.reset_mock()
            self.calls.clear()
            result = self.status()
            for lookup in (f.frappe.db.get_value, f.frappe.db.get_values, f.frappe.get_doc):
                self.assertFalse(any(call.kwargs.get("for_update") for call in lookup.call_args_list))
            self.assertEqual(self.calls, [("profile", False, result["docstatus"] == 1)])
            self.assertNotIn("http_status_code", f.frappe.local.response)
            return result

        self.submit(review_without_locks()["submit_version"])
        self.assertEqual(review_without_locks()["docstatus"], 1)
        self.assertEqual(self.events, [("submit", "PR-1")])

    def test_unallocated_profile_absence_and_native_bundle_submit_denial_do_not_offer(self):
        f = self.fixture
        version = self.status()["submit_version"]
        f.frappe.has_permission.side_effect = lambda doctype, ptype="read", **kw: not (
            doctype == "Serial and Batch Bundle" and ptype == "submit"
        )
        self.assertFalse(self.status()["can_submit"])
        with self.assertRaises(legacy.Denied):
            self.submit(version)
        f.frappe.has_permission.side_effect = None
        self.profile_ready = False
        self.assertFalse(self.status()["can_submit"])
        with self.assertRaises(legacy.Invalid):
            self.submit(version)
        self.profile_ready = True
        f.bundle_docs.pop("SBB-NEW")
        f.doc.get("items")[1]["serial_and_batch_bundle"] = None
        self.assertFalse(self.status()["can_submit"])
        with self.assertRaises(legacy.Invalid):
            self.submit(version)
        self.assertEqual(self.events, [])

    def test_incomplete_native_ledger_after_submit_raises_for_rollback(self):
        f = self.fixture
        version = self.status()["submit_version"]
        self.ledger_changes = lambda: f.ledger.pop()
        with self.assertRaises(legacy.Invalid):
            self.submit(version)
        self.assertEqual(self.events, [("submit", "PR-1")])
        self.assertEqual(self.status()["posted_verification"], "unverified")
        f.frappe.db.commit.assert_not_called()

    def test_posted_recovery_cannot_verify_wrong_or_missing_ledger_dates_and_timestamps(self):
        self.submit(self.status()["submit_version"])
        sle = self.fixture.ledger[0]
        gl = self.gl[0]
        for row, field, bad in (
            (sle, "posting_date", "2026-11-29"),
            (sle, "posting_datetime", "2026-11-30 10:20:30"),
            (sle, "posting_datetime", "2026-11-30 10:22:33.123455"),
            (sle, "posting_datetime", "2026-11-30 10:22:33.123456+00:00"),
            (sle, "posting_datetime", None),
            (gl, "posting_date", "2026-12-01"),
            (gl, "posting_date", None),
        ):
            with self.subTest(row=row["name"], field=field, bad=bad):
                original = row.pop(field)
                if bad is not None:
                    row[field] = bad
                self.assertEqual(self.status()["posted_verification"], "unverified")
                row[field] = original
        self.assertEqual(self.events, [("submit", "PR-1")])

    def test_wrong_gl_posting_date_after_native_submit_raises_for_rollback(self):
        version = self.status()["submit_version"]
        self.ledger_changes = lambda: self.gl[0].update(posting_date="2026-12-01")
        with self.assertRaises(legacy.Invalid):
            self.submit(version)
        self.assertEqual(self.events, [("submit", "PR-1")])
        self.fixture.frappe.db.commit.assert_not_called()

    def test_posted_recovery_rejects_missing_profile_and_scoped_collision(self):
        self.submit(self.status()["submit_version"])
        self.profile_ready = False
        with self.assertRaises(legacy.Invalid):
            self.status()
        self.profile_ready = True
        self.fixture.matching = ["PR-1", "HIDDEN"]
        with self.assertRaises(legacy.Invalid):
            self.status()
        self.assertEqual(self.events, [("submit", "PR-1")])


class DeliveryIntegrationTests(DeliveryFixture, unittest.TestCase):
    def options(self, csrf="token"):
        return self.fixture.api.options(self.fixture.gateway, {}, csrf)

    def test_options_disabled_or_nonliteral_preserves_payload_and_native_checks(self):
        f = self.fixture
        expected = {
            "companies": [{"name": "Clinic", "currency": "THB"}],
            "warehouses": [{"name": "Stores", "company": "Clinic"}],
            "suppliers": [{"name": "Supplier"}],
            "items": [{"name": "SKU", "stock_uom": "Box"}],
            "can_create": True, "can_assign_receipt_lots": True, "supplier_creation": None,
        }
        for flag in (None, False, "true", "1", 1, {}, []):
            with self.subTest(flag=flag):
                self.flag = flag
                f.frappe.db.get_single_value.reset_mock()
                f.gateway.setting.reset_mock()
                self.assertEqual(self.options(), expected)
                f.gateway.setting.assert_any_call(FLAG)
                batch_reads = [call for call in f.frappe.db.get_single_value.call_args_list
                               if call.args == ("Stock Settings", "enable_serial_and_batch_no_for_item")]
                self.assertEqual(len(batch_reads), 1)  # Existing lot capability only.

    def test_options_requires_auth_create_settings_and_unrestricted_key_scope(self):
        f = self.fixture
        self.assertIs(self.options()["can_record_delivery"], True)
        f.auth.assert_called_once_with(f.gateway, ("PHA",), begun=True, strict_selection=True)
        with self.assertRaises(legacy.Denied):
            self.options(csrf="bad")
        f.batch_setting = 0
        self.assertNotIn("can_record_delivery", self.options())
        f.batch_setting = 1
        f.frappe.permissions.get_role_permissions.return_value = {"read": 1, "if_owner": {"read": 1}}
        self.assertNotIn("can_record_delivery", self.options())
        f.frappe.permissions.get_role_permissions.return_value = {"read": 1}
        f.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: not (
            doctype == "Purchase Receipt" and ptype == "create"
        )
        self.assertNotIn("can_record_delivery", self.options())
        f.frappe.has_permission.side_effect = lambda doctype, ptype, **kw: not (
            doctype == "Purchase Receipt" and ptype == "read"
        )
        with self.assertRaises(legacy.Denied):
            self.options()

    def test_both_public_wrappers_gate_off_without_native_lookup(self):
        f = self.fixture
        with self.api_module() as api:
            for flag in (None, False, 1, "true"):
                self.flag = flag
                for method in (api.save_delivery_draft, api.delivery_status):
                    with self.subTest(flag=flag, method=method.__name__), self.assertRaises(legacy.Denied):
                        method(csrf_token="token")
        f.auth.assert_not_called()
        f.frappe.get_doc.assert_not_called()
        f.frappe.db.get_values.assert_not_called()

    def test_public_status_explicit_null_and_both_wrappers_delegate_auth_once(self):
        f = self.fixture
        key = {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"}
        with self.api_module() as api:
            self.assertIsNone(api.delivery_status(**key, csrf_token="token"))
            self.assertEqual(f.frappe.local.response, {"message": None})
            f.auth.assert_called_once_with(f.gateway, ("PHA",), begun=True, strict_selection=True)
            for method, payload in ((api.delivery_status, key), (api.save_delivery_draft, _payload(_row()))):
                f.auth.reset_mock()
                f.frappe.db.get_values.reset_mock()
                with self.subTest(method=method.__name__), self.assertRaises(legacy.Denied):
                    method(**payload, csrf_token="bad")
                f.auth.assert_called_once_with(f.gateway, ("PHA",), begun=True, strict_selection=True)
                f.frappe.db.get_values.assert_not_called()
            f.auth.return_value = None
            with self.assertRaises(legacy.Denied):
                api.save_delivery_draft(**_payload(_row()), csrf_token="token")
        f.frappe.get_doc.assert_not_called()

    def test_delivery_status_requires_native_receipt_create_before_either_lookup(self):
        f = self.fixture
        f.frappe.has_permission.side_effect = lambda doctype, ptype, **kwargs: not (
            doctype == "Purchase Receipt" and ptype == "create"
        )
        with self.api_module() as api:
            for target in ({"name": "PR-1"}, {
                "company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1",
            }):
                with self.subTest(target=target), self.assertRaisesRegex(legacy.Denied, "^Not permitted$"):
                    api.delivery_status(**target, csrf_token="token")
        f.frappe.get_doc.assert_not_called()
        f.frappe.db.get_values.assert_not_called()

    def test_missing_or_noncanonical_verified_epoch_denies_without_native_lookup(self):
        f = self.fixture
        headers = f.frappe.local.request.headers
        key = {"company": "Clinic", "supplier": "Supplier", "supplier_delivery_note": "DN-1"}
        with self.api_module() as api:
            for epoch in (None, "", "1" * 63, "A" * 64, "g" * 64, 12):
                if epoch is None:
                    headers.pop("X-Clinic-Session-Epoch", None)
                else:
                    headers["X-Clinic-Session-Epoch"] = epoch
                for method, payload in ((api.delivery_status, {"name": "PR-1"}),
                                        (api.delivery_status, key),
                                        (api.save_delivery_draft, _payload(_row()))):
                    with self.subTest(epoch=epoch, method=method.__name__), self.assertRaises(legacy.Denied):
                        method(**payload, csrf_token="token")
        f.frappe.get_doc.assert_not_called()
        f.frappe.db.get_values.assert_not_called()
