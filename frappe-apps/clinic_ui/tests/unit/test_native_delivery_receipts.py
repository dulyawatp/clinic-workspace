"""Socket-free tests for native delivery receipt payload validation."""

import importlib.util
import sys
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import localcontext
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

from clinic_ui.endpoints import delivery_receipts
from clinic_ui.endpoints.delivery_receipts import _delivery_payload
from tests.unit import test_native_purchase_receipt_lots as legacy


FLAG = "clinic_ui_delivery_receipt_draft_enabled"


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
        self.flag = True
        fixture.gateway.setting = Mock(side_effect=lambda key: self.flag if key == FLAG else None)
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

    def status(self, payload=None, csrf="token"):
        return delivery_receipts._delivery_status(
            self.fixture.gateway, {"name": "PR-1"} if payload is None else payload, csrf,
        )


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
        self.assertNotEqual(self.status()["version"], other_actor)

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
        self.events = []
        self.changed_readback = None
        self.bundle_owners = lambda receipt, line: (receipt, line)
        f.matching = []
        f.frappe.utils.nowtime.return_value = "10:20:30"
        f.frappe.utils.get_datetime.side_effect = lambda value: value
        list_docs = f.frappe.get_list.side_effect
        get_document = f.frappe.get_doc.side_effect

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
                doc.data[field] = [legacy.Row(row, parenttype=doc.doctype, parentfield=field)
                                   for row in fields[field]]
                doc.insert.side_effect = lambda: self.insert(doc)
                return doc
            if doctype == "Company" and name == "Clinic":
                return f.make_doc(doctype, legacy.Row(name=name, default_expense_account=self.account))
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
            for row in doc.data["entries"]:
                row["parent"] = doc.get("name")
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
                f.bundle_docs[name].data.update(voucher_no="PR-1", voucher_detail_no=row["name"],
                                                posting_datetime=datetime(2026, 11, 30, 11, 22, 33, 123456),
                                                modified="2026-11-30 11:22:33.123456", is_cancelled=0)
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
                             posting_datetime=datetime(2026, 11, 30, 10, 20, 30))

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
            {"items": [*rows[:2], {**rows[2], "lots": list(reversed([
                {"batch_no": "LOT-A", "qty": 7}, {"batch_no": "LOT-B", "qty": 3},
            ]))}, rows[3]]},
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


class DeliveryIntegrationTests(DeliveryFixture, unittest.TestCase):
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
