"""Socket-free tests for the native Batch master read/create/delete surface."""

import base64
import hashlib
import importlib
import json
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core import production_enrollment
from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import production_read, receipt_batch_master
from clinic_ui.runtime.frappe_gateway import Gateway
from .fake_gateway import SECRET, session_view


class Row(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


class Doc(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__

    def __init__(self, meta, **values):
        super().__init__(values, meta=meta)

    def get_permlevel_access(self, ptype="read"):
        return [0]


class Denied(Exception):
    pass


class Invalid(Exception):
    pass


class Missing(Exception):
    pass


class Duplicate(Exception):
    pass


class Linked(Exception):
    pass


TOKEN = "token"
ITEM = "SKU"
WRITE_KEY = "clinic_ui_receipt_batch_master_write_enabled"
CREATE_KEY = "clinic_ui_receipt_batch_create_enabled"
MANUAL_ITEM = Row(name="SKU", has_batch_no=1, create_new_batch=0, batch_number_series="",
                  has_expiry_date=1, shelf_life_in_days=30)


class ReceiptBatchMasterTest(unittest.TestCase):
    real_production_auth = staticmethod(production_read.authorize_if_selected)

    def setUp(self):
        self.frappe = Mock(PermissionError=Denied, ValidationError=Invalid, DoesNotExistError=Missing,
                           DuplicateEntryError=Duplicate, LinkExistsError=Linked)
        self.frappe.local.response = {}
        self.frappe.local.flags = Row()
        self.frappe.local.response_headers = {}
        self.frappe.local.message_log = []
        self.frappe.session.user = "pha@example.test"
        self.frappe.has_permission.return_value = True
        self.frappe.permissions.has_user_permission.return_value = True
        self.frappe.permissions.get_user_permissions.return_value = {}
        self.frappe.permissions.get_allowed_docs_for_doctype.return_value = []
        self.frappe.permissions.get_role_permissions.return_value = {"read": 1, "if_owner": {}}
        self.frappe.get_hooks.return_value = {}
        self.frappe.get_meta.return_value = Mock(
            autoname="field:batch_id",
            get_field=lambda field: None if field == "modified" else Row(permlevel=0),
            get_masked_fields=lambda parenttype=None: [
                Row(fieldname=field) for field in self.masked
            ],
        )
        self.masked = set()
        self.denied_batch_names = set()
        self.items = {
            ITEM: Doc(self.frappe.get_meta("Item"), **MANUAL_ITEM),
            "NONBATCH": Doc(self.frappe.get_meta("Item"), name="NONBATCH", has_batch_no=0,
                            create_new_batch=0, has_expiry_date=0, shelf_life_in_days=0),
            "AUTO": Doc(self.frappe.get_meta("Item"), name="AUTO", has_batch_no=1,
                        create_new_batch=1, batch_number_series="", has_expiry_date=1,
                        shelf_life_in_days=30),
        }
        self.batches = {}
        self.before_insert = None
        self.batch("LOT-1", modified="2026-12-01 10:00:00.000000")
        self.batch("LOT-2", modified="2026-11-01 10:00:00.000000")
        self.batch("OTHER-1", item="NONBATCH", modified="2026-12-02 10:00:00.000000")
        self.duplicate = False
        self.inserted = []
        self.insert_error = None
        self.after_insert = None
        self.delete_error = None
        self.deleted = []
        self.frappe.get_list.side_effect = self.list_rows
        self.frappe.get_doc.side_effect = self.get_doc
        self.frappe.db.exists.side_effect = self.exists
        self.frappe.db.rollback.side_effect = self.rollback
        self.frappe.delete_doc.side_effect = self.delete_doc
        self.frappe.throw.side_effect = self.throw
        self.view = session_view(user=self.frappe.session.user, roles=("Pharmacy",))
        auth = patch.object(production_read, "authorize_if_selected", return_value=(None, self.view, "PHA"))
        self.read_auth = auth.start()
        self.addCleanup(auth.stop)
        self.gateway = Gateway(self.frappe)
        self.settings = {WRITE_KEY: True}
        self.gateway.setting = self.settings.get
        self.gateway.csrf_token_valid = lambda token: token == TOKEN

    def batch(self, name, item=ITEM, expiry="2027-01-01", modified="2026-12-01 10:00:00.000000"):
        doc = Doc(self.frappe.get_meta("Batch"), name=name, batch_id=name, item=item,
                  expiry_date=expiry, manufacturing_date="2026-12-01", disabled=0,
                  modified=modified)
        self.batches[name] = doc
        return doc

    @staticmethod
    def throw(message, exc):
        raise exc(message)

    def list_rows(self, doctype, *, filters, fields, **kwargs):
        if doctype == "Item":
            return [Row(name=name) for name in self.items if filters.get("name") == name]
        self.assertEqual(doctype, "Batch")
        rows = sorted(
            (doc for doc in self.batches.values()
             if doc.name not in self.denied_batch_names
             and all(doc.get(key) == value for key, value in filters.items())),
            key=lambda doc: (doc.get("modified"), doc.get("name")), reverse=True,
        )
        start = kwargs.get("limit_start", 0)
        length = kwargs.get("limit_page_length", len(rows))
        return [Row(name=doc["name"]) for doc in rows[start:start + length]]

    def get_doc(self, doctype, name=None, **kwargs):
        if isinstance(doctype, dict):
            values = dict(doctype)
            doc = Doc(self.frappe.get_meta("Batch"), **values)

            def insert():
                self.inserted.append(values)
                if self.insert_error is not None:
                    raise self.insert_error
                self.before_insert = self.batches.copy()
                doc["name"] = values["batch_id"]
                doc["batch_id"] = values["batch_id"]
                doc.setdefault("manufacturing_date", "2026-12-01")
                doc.setdefault("expiry_date", "2027-01-01")
                doc.setdefault("disabled", 0)
                doc["modified"] = "2026-12-02 10:00:00.000000"
                self.batches[doc["name"]] = doc
                if self.after_insert is not None:
                    self.after_insert(doc)

            doc["insert"] = insert
            return doc
        if doctype == "Item":
            if name not in self.items:
                raise Missing(name)
            return self.items[name]
        self.assertEqual(doctype, "Batch")
        if name not in self.batches:
            raise Missing(name)
        return self.batches[name]

    def exists(self, doctype, name=None, *args, **kwargs):
        if doctype != "Batch":
            return None
        if self.duplicate and name not in self.batches:
            return True
        return name if name in self.batches else None

    def rollback(self):
        if self.before_insert is not None:
            self.batches = self.before_insert
            self.before_insert = None

    def delete_doc(self, doctype, name, **kwargs):
        self.assertEqual(doctype, "Batch")
        self.deleted.append((name, kwargs))
        if self.delete_error is not None:
            raise self.delete_error
        if self.keep_after_delete:
            return None
        self.batches.pop(name, None)
        return None

    keep_after_delete = False

    def version(self, doc):
        return hashlib.sha256(json.dumps(
            [doc["name"], str(doc.get("modified"))], separators=(",", ":"),
        ).encode()).hexdigest()

    def summary(self, name="LOT-1", **fields):
        row = {key: value for key, value in self.batches[name].items() if key != "meta"}
        row.update(fields)
        return row

    def test_read_gate_requires_enrolled_scope_csrf_and_native_read(self):
        self.read_auth.return_value = None
        with self.assertRaises(Denied):
            receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)
        self.read_auth.return_value = (None, self.view, "PHA")
        with self.assertRaises(Denied):
            receipt_batch_master.lots(self.gateway, {"item": ITEM}, "wrong")
        self.frappe.has_permission.side_effect = lambda doctype, ptype="read", **kw: doctype != "Batch"
        with self.assertRaises(Denied):
            receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)
        self.assertFalse(self.frappe.get_list.called)

    def test_lots_are_item_bound_searchable_and_omit_stock_fields(self):
        result = receipt_batch_master.lots(self.gateway, {"item": ITEM, "query": "lot", "offset": 0}, TOKEN)
        self.assertEqual([row["name"] for row in result["rows"]], ["LOT-1", "LOT-2"])
        self.assertEqual(result["item"]["naming"], "manual")
        self.assertTrue(result["item"]["can_create"])
        self.assertIsNone(result["next_offset"])
        row = result["rows"][0]
        self.assertEqual(
            set(row),
            {"name", "batch_id", "item", "expiry_date", "manufacturing_date", "disabled", "version"},
        )
        self.assertNotIn("batch_qty", row)
        self.assertEqual(row["expiry_date"], "2027-01-01")
        self.assertEqual(row["version"], self.version(self.batches["LOT-1"]))
        self.frappe.get_list.assert_any_call(
            "Batch", filters={"item": ITEM}, fields=["name"],
            order_by="modified desc, name desc", limit_start=0, limit_page_length=26,
        )
        only = receipt_batch_master.lots(self.gateway, {"item": ITEM, "query": "LOT-2"}, TOKEN)
        self.assertEqual([row["name"] for row in only["rows"]], ["LOT-2"])

    def test_lots_keep_rows_when_optional_fields_are_masked(self):
        self.masked = {"manufacturing_date", "disabled"}
        result = receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)
        self.assertEqual(len(result["rows"]), 2)
        self.assertIsNone(result["rows"][0]["manufacturing_date"])
        self.assertIsNone(result["rows"][0]["disabled"])
        self.assertFalse(result["item"]["can_create"])

    def test_lots_skip_rows_whose_identity_or_expiry_is_masked(self):
        self.masked = {"expiry_date"}
        result = receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)
        self.assertEqual(result["rows"], [])
        self.masked = {"batch_id"}
        result = receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)
        self.assertEqual(result["rows"], [])
        self.assertIn("next_offset", result)

    def test_lots_deny_an_unreadable_item_before_listing_batches(self):
        self.frappe.get_list.side_effect = lambda doctype, **kwargs: [] if doctype == "Item" else [
            Row(name="LOT-1")]
        with self.assertRaises(Denied):
            receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)

    def test_lots_reject_invalid_bodies(self):
        for payload in (
            {"item": ITEM, "offset": 1},
            {"item": ITEM, "offset": -25},
            {"item": ITEM, "query": "x" * 141},
            {"item": ITEM, "extra": 1},
            {"item": ""},
        ):
            with self.subTest(payload=payload), self.assertRaises(Invalid):
                receipt_batch_master.lots(self.gateway, payload, TOKEN)

    def test_wire_unsafe_identifiers_are_rejected_before_lookup_or_insert(self):
        for bad in ("LOT\u200d9", "LOT\u00859", "LOT\x009", " LOT-9", "LOT-9 ", "💊" * 71):
            operations = (
                (receipt_batch_master.lots, {"item": bad}),
                (receipt_batch_master.lot_detail, {"name": bad}),
                (receipt_batch_master.create_lot, {"item": ITEM, "batch_id": bad}),
                (receipt_batch_master.create_lot, {"item": bad, "batch_id": "LOT-9"}),
                (receipt_batch_master.delete_lot, {"name": bad, "item": ITEM, "version": "0" * 64}),
                (receipt_batch_master.delete_lot, {"name": "LOT-1", "item": bad, "version": "0" * 64}),
            )
            for operation, payload in operations:
                with self.subTest(bad=bad, operation=operation.__name__, payload=payload), self.assertRaises(Invalid):
                    operation(self.gateway, payload, TOKEN)
        self.frappe.get_list.assert_not_called()
        self.frappe.get_doc.assert_not_called()
        self.frappe.db.exists.assert_not_called()
        self.assertEqual(self.inserted, [])
        self.assertEqual(self.deleted, [])

    def test_wire_valid_thai_marks_and_utf16_limit_round_trip_exactly(self):
        item = "สินค้ากิ"
        self.items[item] = Doc(self.frappe.get_meta("Item"), **dict(MANUAL_ITEM, name=item))
        for batch_id in ("ล็อตกิ", "💊" * 70):
            with self.subTest(batch_id=batch_id):
                result = receipt_batch_master.create_lot(
                    self.gateway, {"item": item, "batch_id": batch_id}, TOKEN,
                )
                self.assertEqual(result["batch"]["item"], item)
                self.assertEqual(result["batch"]["name"], batch_id)
                self.assertEqual(self.inserted[-1]["batch_id"], batch_id)

    def test_wire_unsafe_existing_batches_do_not_poison_list(self):
        self.batch("LOT\u200d9")
        self.batch("💊" * 71)
        self.batch("LOT-3").batch_id = "LOT\u00853"
        rows = receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)["rows"]
        self.assertEqual([row["name"] for row in rows], ["LOT-1", "LOT-2"])

    def test_lot_detail_projects_identity_expiry_and_delete_capability(self):
        result = receipt_batch_master.lot_detail(self.gateway, {"name": "LOT-1"}, TOKEN)
        self.assertEqual(result["batch"]["name"], "LOT-1")
        self.assertEqual(result["batch"]["item"], ITEM)
        self.assertEqual(result["batch"]["expiry_date"], "2027-01-01")
        self.assertTrue(result["can_delete"])
        self.assertEqual(result["version"], self.version(self.batches["LOT-1"]))
        self.assertNotIn("batch_qty", result["batch"])

    def test_lot_detail_fails_closed_when_identity_or_expiry_is_masked(self):
        for field in ("expiry_date", "batch_id", "item"):
            with self.subTest(field=field):
                self.masked = {field}
                with self.assertRaises(Denied):
                    receipt_batch_master.lot_detail(self.gateway, {"name": "LOT-1"}, TOKEN)

    def test_standard_metadata_versions_system_modified_without_exposing_timestamp(self):
        doc = self.batches["LOT-1"]
        doc.modified = datetime(2026, 12, 1, 10, 0, 0)
        self.assertIsNone(doc.meta.get_field("modified"))
        result = receipt_batch_master.lot_detail(self.gateway, {"name": "LOT-1"}, TOKEN)
        self.assertEqual(result["version"], self.version(doc))
        self.assertNotIn("modified", result["batch"])

    def test_lot_detail_missing_or_unreadable_denied(self):
        with self.assertRaises(Denied):
            receipt_batch_master.lot_detail(self.gateway, {"name": "UNKNOWN"}, TOKEN)
        self.frappe.has_permission.side_effect = lambda doctype, ptype="read", **kw: doctype != "Batch"
        with self.assertRaises(Denied):
            receipt_batch_master.lot_detail(self.gateway, {"name": "LOT-1"}, TOKEN)

    def test_create_only_flag_requires_native_create_permission(self):
        self.settings.pop(WRITE_KEY)
        self.settings[CREATE_KEY] = True
        self.frappe.has_permission.side_effect = lambda doctype, ptype="read", **kw: doctype != "Batch" or (
            ptype != "create")
        self.assertFalse(receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)["item"]["can_create"])
        self.read_auth.assert_called_once_with(self.gateway, ("PHA",), begun=True, strict_selection=True)
        self.read_auth.reset_mock()
        with self.assertRaises(Denied):
            receipt_batch_master.create_lot(
                self.gateway, {"item": ITEM, "batch_id": "LOT-9"}, TOKEN,
            )
        self.read_auth.assert_called_once_with(self.gateway, ("PHA",), begun=True, strict_selection=True)
        self.assertEqual(self.inserted, [])

    def test_create_only_flag_denies_creation_with_batch_permission_query(self):
        self.settings.pop(WRITE_KEY)
        self.settings[CREATE_KEY] = True
        self.frappe.get_hooks.side_effect = lambda hook, **kw: (
            {"Batch": ["restricted_batch_query"]} if hook == "permission_query_conditions" else {}
        )
        lots = receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)
        self.assertFalse(lots["item"]["can_create"])
        with self.assertRaises(Denied):
            receipt_batch_master.create_lot(self.gateway, {"item": ITEM, "batch_id": "LOT-9"}, TOKEN)
        self.assertFalse(any(call.args[0] == "Batch" for call in self.frappe.db.exists.call_args_list))
        self.assertEqual(self.inserted, [])

    def test_create_only_flag_with_broader_flag_absent_or_false_supports_exact_recovery(self):
        # Ordinary Pharmacy staff may have Batch read/create without write/delete.
        self.frappe.has_permission.side_effect = lambda dt, ptype, **kw: dt != "Batch" or (
            ptype in ("read", "create"))
        self.settings.pop(WRITE_KEY)
        self.settings[CREATE_KEY] = True
        for batch_id, broader in (("LOT-9", None), ("LOT-10", False)):
            with self.subTest(broader=broader):
                if broader is not None:
                    self.settings[WRITE_KEY] = broader
                lots = receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)
                self.assertTrue(lots["item"]["can_create"])
                self.assertIn("LOT-1", [row["name"] for row in lots["rows"]])
                payload = {
                    "item": ITEM, "batch_id": batch_id,
                    "expiry_date": "2027-05-01", "manufacturing_date": "2026-05-01",
                }
                inserts_before = len(self.inserted)
                # Simulate losing the create response, then recover by exact name.
                receipt_batch_master.create_lot(self.gateway, payload, TOKEN)
                recovered = receipt_batch_master.lot_detail(self.gateway, {"name": batch_id}, TOKEN)
                row = recovered["batch"]
                self.assertEqual(row["name"], batch_id)
                self.assertEqual({key: row[key] for key in payload}, payload)
                self.assertFalse(row["disabled"])
                self.assertFalse(recovered["can_delete"])
                self.assertEqual(len(self.inserted), inserts_before + 1)

    def test_create_only_flag_cannot_enable_delete_or_overwrite_existing_expiry(self):
        self.settings.pop(WRITE_KEY)
        self.settings[CREATE_KEY] = True
        # Even with native delete permission in this fixture, the app gate stays off.
        detail = receipt_batch_master.lot_detail(self.gateway, {"name": "LOT-1"}, TOKEN)
        self.assertFalse(detail["can_delete"])
        with self.assertRaises(Denied):
            receipt_batch_master.delete_lot(self.gateway, {
                "name": "LOT-1", "item": ITEM, "version": detail["version"],
            }, TOKEN)
        conflict = receipt_batch_master.create_lot(self.gateway, {
            "item": ITEM, "batch_id": "LOT-1", "expiry_date": "2027-06-01",
        }, TOKEN)
        self.assertEqual(conflict, {"code": "OPERATION_CONFLICT"})
        recovered = receipt_batch_master.lot_detail(self.gateway, {"name": "LOT-1"}, TOKEN)
        self.assertEqual(recovered["batch"]["expiry_date"], "2027-01-01")
        self.assertEqual(recovered["version"], detail["version"])
        self.assertEqual(self.inserted, [])
        self.frappe.delete_doc.assert_not_called()

    def test_writes_require_explicit_enrolled_browser_context_before_discovery(self):
        site = "enrolled.example"
        view = session_view(user=self.frappe.session.user, roles=("Pharmacy", "Nurse"))
        good_headers = {
            "X-Clinic-Workspace": "PHA",
            "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), site, view.sid),
        }
        settings = {
            production_read.ENABLED: True,
            "clinic_ui_production_site": site,
            "clinic_ui_production_epoch_secret": SECRET,
            "clinic_ui_production_role_map": {"PHA": ["Pharmacy"], "NUR": ["Nurse"]},
            "clinic_ui_production_patient_ref_key": base64.urlsafe_b64encode(bytes(range(64))).decode().rstrip("="),
        }
        self.frappe.local.site = site
        self.frappe.get_site_path.return_value = f"sites/{site}/private"
        gateway = Mock(wraps=self.gateway, frappe=self.frappe, site=site, current_session=view)
        gateway.setting.side_effect = settings.get
        gateway.fresh_user_roles.return_value = view.roles
        cases = (
            ("ambiguous role with no selection", {}, {"sid": view.sid}, TOKEN),
            ("only epoch", {"X-Clinic-Session-Epoch": good_headers["X-Clinic-Session-Epoch"]}, {"sid": view.sid}, TOKEN),
            ("only role", {"X-Clinic-Workspace": "PHA"}, {"sid": view.sid}, TOKEN),
            ("wrong epoch", dict(good_headers, **{"X-Clinic-Session-Epoch": "wrong"}), {"sid": view.sid}, TOKEN),
            ("wrong role", dict(good_headers, **{"X-Clinic-Workspace": "NUR"}), {"sid": view.sid}, TOKEN),
            ("missing cookie", good_headers, {}, TOKEN),
            ("wrong cookie", good_headers, {"sid": "other"}, TOKEN),
            ("token auth", dict(good_headers, Authorization="token x:y"), {"sid": view.sid}, TOKEN),
            ("wrong csrf", good_headers, {"sid": view.sid}, "wrong"),
        )
        operations = (
            (CREATE_KEY, receipt_batch_master.create_lot, {"item": ITEM, "batch_id": "LOT-9"}),
            (WRITE_KEY, receipt_batch_master.delete_lot,
             {"item": ITEM, "name": "LOT-1", "version": self.version(self.batches["LOT-1"])}),
        )
        with patch.object(production_read, "authorize_if_selected", self.real_production_auth), \
                patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for key, operation, payload in operations:
                settings[key] = True
                for reason, headers, cookies, csrf in cases:
                    with self.subTest(operation=operation.__name__, reason=reason):
                        self.frappe.local.request = SimpleNamespace(headers=headers, cookies=cookies)
                        with self.assertRaises(Denied):
                            operation(gateway, payload, csrf)
                settings.pop(key)
            self.frappe.local.request = SimpleNamespace(headers=good_headers, cookies={"sid": view.sid})
            for _, operation, payload in operations:
                with self.assertRaises(Denied):
                    operation(gateway, payload, TOKEN)
            self.frappe.get_list.assert_not_called()
            self.frappe.get_doc.assert_not_called()
            self.frappe.delete_doc.assert_not_called()
            # An opted-in enrolled site does not need the legacy stock site or flag.
            settings[CREATE_KEY] = True
            created = receipt_batch_master.create_lot(gateway, operations[0][2], TOKEN)
            self.assertEqual(created["batch"]["name"], "LOT-9")
            self.assertFalse(created["can_delete"])
            settings.pop(CREATE_KEY)
            settings[WRITE_KEY] = True
            created = receipt_batch_master.create_lot(gateway, {"item": ITEM, "batch_id": "LOT-10"}, TOKEN)
            self.assertEqual(created["batch"]["name"], "LOT-10")
            self.assertTrue(created["can_delete"])
            deleted = receipt_batch_master.delete_lot(gateway, operations[1][2], TOKEN)
            self.assertEqual(deleted, {"deleted": True, "name": "LOT-1"})

    def test_advertised_capabilities_require_literal_opt_in_and_enrollment(self):
        for raw in (None, False, "true", 1, True):
            with self.subTest(raw=raw):
                self.settings[WRITE_KEY] = raw
                lots = receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)
                detail = receipt_batch_master.lot_detail(self.gateway, {"name": "LOT-1"}, TOKEN)
                self.assertIs(lots["item"]["can_create"], raw is True)
                self.assertIs(detail["can_delete"], raw is True)

    def test_create_only_flag_requires_literal_opt_in(self):
        self.settings.pop(WRITE_KEY)
        for raw in (None, False, "true", 1):
            with self.subTest(raw=raw):
                self.settings[CREATE_KEY] = raw
                lots = receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)
                self.assertFalse(lots["item"]["can_create"])
                with self.assertRaises(Denied):
                    receipt_batch_master.create_lot(self.gateway, {"item": ITEM, "batch_id": "LOT-9"}, TOKEN)
        self.assertEqual(self.inserted, [])

    def test_create_only_flag_keeps_native_field_and_naming_restrictions(self):
        self.settings.pop(WRITE_KEY)
        self.settings[CREATE_KEY] = True
        self.masked = {"expiry_date"}
        lots = receipt_batch_master.lots(self.gateway, {"item": ITEM}, TOKEN)
        self.assertFalse(lots["item"]["can_create"])
        with self.assertRaises(Denied):
            receipt_batch_master.create_lot(self.gateway, {"item": ITEM, "batch_id": "LOT-9"}, TOKEN)

        self.masked.clear()
        lots = receipt_batch_master.lots(self.gateway, {"item": "AUTO"}, TOKEN)
        self.assertEqual(lots["item"]["naming"], "automatic")
        self.assertFalse(lots["item"]["can_create"])
        with self.assertRaises(Invalid):
            receipt_batch_master.create_lot(self.gateway, {"item": "AUTO", "batch_id": "LOT-9"}, TOKEN)
        self.assertEqual(self.inserted, [])

    def test_candidate_item_is_rechecked_after_list_selection(self):
        source = self.list_rows

        def race(doctype, **kwargs):
            rows = source(doctype, **kwargs)
            if doctype == "Batch":
                self.batches["LOT-1"].item = "NONBATCH"
            return rows

        self.frappe.get_list.side_effect = race
        result = receipt_batch_master.lots(self.gateway, {"item": ITEM, "query": "LOT-1"}, TOKEN)
        self.assertEqual(result["rows"], [])

    def test_create_requires_explicit_manual_lot_identity(self):
        for payload in (
            {"batch_id": "LOT-9"},
            {"item": ITEM},
            {"item": ITEM, "batch_id": ""},
            {"item": ITEM, "batch_id": "LOT-9", "expiry_date": "not-a-date"},
            {"item": ITEM, "batch_id": "LOT-9", "extra": 1},
        ):
            with self.subTest(payload=payload), self.assertRaises(Invalid):
                receipt_batch_master.create_lot(self.gateway, payload, TOKEN)
        with self.assertRaises(Invalid):
            receipt_batch_master.create_lot(
                self.gateway, {"item": "NONBATCH", "batch_id": "LOT-9"}, TOKEN,
            )
        with self.assertRaises(Invalid):
            receipt_batch_master.create_lot(
                self.gateway, {"item": "AUTO", "batch_id": "LOT-9"}, TOKEN,
            )
        self.assertEqual(self.inserted, [])

    def test_auto_named_item_cannot_be_created_and_reports_no_capability(self):
        result = receipt_batch_master.lots(self.gateway, {"item": "AUTO"}, TOKEN)
        self.assertEqual(result["item"]["naming"], "automatic")
        self.assertFalse(result["item"]["can_create"])
        self.assertEqual(result["rows"], [])

    def test_create_duplicate_explicit_id_conflicts_without_insert(self):
        result = receipt_batch_master.create_lot(
            self.gateway, {"item": ITEM, "batch_id": "LOT-1"}, TOKEN,
        )
        self.assertEqual(result, {"code": "OPERATION_CONFLICT"})
        self.assertEqual(self.frappe.local.response["http_status_code"], 409)
        self.assertEqual(self.inserted, [])

    def test_denied_candidate_and_restricted_read_never_probe_batch_collision(self):
        payload = {"item": ITEM, "batch_id": "LOT-1"}
        self.frappe.has_permission.side_effect = lambda dt, ptype, doc=None, **kw: not (
            dt == "Batch" and ptype == "create" and doc is not None)
        with self.assertRaises(Denied):
            receipt_batch_master.create_lot(self.gateway, payload, TOKEN)
        self.frappe.has_permission.side_effect = None
        self.frappe.permissions.get_role_permissions.return_value = {"read": 1, "if_owner": {"read": 1}}
        with self.assertRaises(Denied):
            receipt_batch_master.create_lot(self.gateway, payload, TOKEN)
        self.assertFalse(any(call.args[0] == "Batch" for call in self.frappe.db.exists.call_args_list))
        self.assertEqual(self.inserted, [])

    def test_duplicate_for_unreadable_batch_has_no_conflict_response(self):
        self.denied_batch_names.add("LOT-1")
        with self.assertRaises(Denied):
            receipt_batch_master.create_lot(self.gateway, {"item": ITEM, "batch_id": "LOT-1"}, TOKEN)
        self.assertEqual(self.inserted, [])
        self.assertNotIn("http_status_code", self.frappe.local.response)

    def test_create_unreadable_or_renamed_result_rolls_back(self):
        def rename(doc):
            self.batches.pop(doc.name)
            doc.name = doc.batch_id = "ALT"
            self.batches[doc.name] = doc

        for after_insert in (
            lambda doc: self.denied_batch_names.add(doc.name),
            rename,
        ):
            with self.subTest(after_insert=after_insert):
                self.after_insert = after_insert
                with self.assertRaises((Invalid, Denied)):
                    receipt_batch_master.create_lot(self.gateway, {"item": ITEM, "batch_id": "LOT-9"}, TOKEN)
                self.assertNotIn("LOT-9", self.batches)
                self.assertNotIn("ALT", self.batches)
        self.assertEqual(self.frappe.db.rollback.call_count, 2)

    def test_create_cannot_return_a_disabled_batch(self):
        self.after_insert = lambda doc: setattr(doc, "disabled", 1)
        with self.assertRaises(Invalid):
            receipt_batch_master.create_lot(self.gateway, {"item": ITEM, "batch_id": "LOT-9"}, TOKEN)
        self.assertNotIn("LOT-9", self.batches)
        self.frappe.db.rollback.assert_called_once_with()

    def test_create_rollback_when_explicit_manufacturing_date_cannot_be_re_read(self):
        self.after_insert = lambda doc: self.masked.add("manufacturing_date")
        with self.assertRaises(Invalid):
            receipt_batch_master.create_lot(self.gateway, {
                "item": ITEM, "batch_id": "LOT-9", "manufacturing_date": "2026-12-01",
            }, TOKEN)
        self.assertNotIn("LOT-9", self.batches)
        self.frappe.db.rollback.assert_called_once_with()

    def test_create_passes_only_native_fields_and_re_reads_the_exact_doc(self):
        result = receipt_batch_master.create_lot(self.gateway, {
            "item": ITEM, "batch_id": "LOT-9", "expiry_date": "2027-05-01",
            "manufacturing_date": "2026-05-01",
        }, TOKEN)
        self.assertEqual(self.inserted, [{
            "doctype": "Batch", "item": ITEM, "batch_id": "LOT-9",
            "expiry_date": "2027-05-01", "manufacturing_date": "2026-05-01",
        }])
        self.assertEqual(result["batch"]["name"], "LOT-9")
        self.assertEqual(result["batch"]["expiry_date"], "2027-05-01")
        self.assertEqual(result["version"], self.version(self.batches["LOT-9"]))
        self.frappe.db.commit.assert_not_called()

    def test_create_returns_the_native_derived_expiry_when_omitted(self):
        result = receipt_batch_master.create_lot(
            self.gateway, {"item": ITEM, "batch_id": "LOT-9"}, TOKEN,
        )
        self.assertEqual(result["batch"]["expiry_date"], "2027-01-01")
        self.assertEqual(result["batch"]["manufacturing_date"], "2026-12-01")

    def test_create_fails_closed_before_insert_when_expiry_is_masked(self):
        self.masked = {"expiry_date"}
        with self.assertRaises(Denied):
            receipt_batch_master.create_lot(
                self.gateway, {"item": ITEM, "batch_id": "LOT-9"}, TOKEN,
            )
        self.assertEqual(self.inserted, [])

    def test_create_fails_closed_when_re_read_differs(self):
        self.after_insert = lambda doc: doc.__setitem__("expiry_date", "2027-06-01")
        with self.assertRaises(Invalid):
            receipt_batch_master.create_lot(self.gateway, {
                "item": ITEM, "batch_id": "LOT-9", "expiry_date": "2027-05-01",
            }, TOKEN)

    def test_create_native_duplicate_race_maps_to_conflict(self):
        def concurrent_insert(_doc):
            self.frappe.local.message_log.append("private native details")
            self.batch("LOT-9")
            raise Duplicate("private native details")

        self.gateway.insert_batch_master = concurrent_insert
        result = receipt_batch_master.create_lot(
            self.gateway, {"item": ITEM, "batch_id": "LOT-9"}, TOKEN,
        )
        self.assertEqual(result, {"code": "OPERATION_CONFLICT"})
        self.assertEqual(self.frappe.local.response["http_status_code"], 409)
        self.frappe.db.rollback.assert_called_once_with()
        self.assertEqual(self.frappe.local.message_log, [])

    def test_delete_requires_item_identity_version_and_native_delete(self):
        version = self.version(self.batches["LOT-1"])
        with self.assertRaises(Denied):
            self.frappe.has_permission.side_effect = lambda doctype, ptype="read", **kw: (
                not (doctype == "Batch" and ptype == "delete" and kw.get("doc") is not None))
            receipt_batch_master.delete_lot(
                self.gateway, {"name": "LOT-1", "item": ITEM, "version": version}, TOKEN,
            )
        self.frappe.has_permission.side_effect = None
        self.frappe.has_permission.return_value = True
        wrong_item = receipt_batch_master.delete_lot(
            self.gateway, {"name": "LOT-1", "item": "NONBATCH", "version": version}, TOKEN,
        )
        self.assertEqual(wrong_item, {"code": "OPERATION_CONFLICT"})
        stale = receipt_batch_master.delete_lot(
            self.gateway, {"name": "LOT-1", "item": ITEM, "version": "0" * 64}, TOKEN,
        )
        self.assertEqual(stale, {"code": "STALE_VERSION"})
        self.assertEqual(self.deleted, [])
        for payload in (
            {"name": "LOT-1", "item": ITEM},
            {"name": "LOT-1", "item": ITEM, "version": "x"},
            {"name": "LOT-1", "item": ITEM, "version": version, "force": True},
        ):
            with self.subTest(payload=payload), self.assertRaises(Invalid):
                receipt_batch_master.delete_lot(self.gateway, payload, TOKEN)

    def test_delete_uses_normal_native_delete_and_confirms_absence(self):
        version = self.version(self.batches["LOT-1"])
        result = receipt_batch_master.delete_lot(
            self.gateway, {"name": "LOT-1", "item": ITEM, "version": version}, TOKEN,
        )
        self.assertEqual(result, {"deleted": True, "name": "LOT-1"})
        self.assertEqual(self.deleted, [(
            "LOT-1",
            {"force": False, "ignore_missing": False},
        )])
        self.assertNotIn("LOT-1", self.batches)
        self.frappe.db.commit.assert_not_called()

    def test_delete_missing_and_unreadable_are_indistinguishable(self):
        self.denied_batch_names.add("LOT-1")
        for name in ("GONE", "LOT-1"):
            with self.subTest(name=name), self.assertRaises(Denied):
                receipt_batch_master.delete_lot(
                    self.gateway, {"name": name, "item": ITEM, "version": "0" * 64}, TOKEN,
                )
        self.assertEqual(self.deleted, [])
        self.assertNotIn("http_status_code", self.frappe.local.response)

    def test_delete_native_link_and_disappearance_roll_back_before_conflict(self):
        def link_failure(_doctype, _name, **kwargs):
            self.frappe.local.message_log.append("private linked record")
            raise Linked("private linked record")

        self.frappe.delete_doc.side_effect = link_failure
        result = receipt_batch_master.delete_lot(
            self.gateway, {"name": "LOT-1", "item": ITEM, "version": self.version(self.batches["LOT-1"])},
            TOKEN,
        )
        self.assertEqual(result, {"code": "OPERATION_CONFLICT"})
        self.assertEqual(self.frappe.local.message_log, [])
        self.frappe.delete_doc.side_effect = self.delete_doc
        self.delete_error = Missing("gone")
        result = receipt_batch_master.delete_lot(
            self.gateway, {"name": "LOT-2", "item": ITEM, "version": self.version(self.batches["LOT-2"])},
            TOKEN,
        )
        self.assertEqual(result, {"code": "STALE_VERSION"})
        self.assertEqual(self.frappe.db.rollback.call_count, 2)

    def test_delete_rejects_when_system_version_source_is_missing(self):
        version = self.version(self.batches["LOT-1"])
        self.batches["LOT-1"].modified = None
        result = receipt_batch_master.delete_lot(
            self.gateway, {"name": "LOT-1", "item": ITEM, "version": version}, TOKEN,
        )
        self.assertEqual(result, {"code": "STALE_VERSION"})
        self.assertEqual(self.deleted, [])

    def test_delete_partial_effect_raises_for_rollback(self):
        self.keep_after_delete = True
        self.addCleanup(setattr, self, "keep_after_delete", False)
        with self.assertRaises(Invalid):
            receipt_batch_master.delete_lot(
                self.gateway, {"name": "LOT-1", "item": ITEM, "version": self.version(self.batches["LOT-1"])},
                TOKEN,
            )
        self.frappe.db.rollback.assert_called_once_with()

    def test_adapter_inserts_a_new_batch_with_plain_native_insert(self):
        doc = SimpleNamespace(doctype="Batch", name=None, insert=Mock())
        self.assertIs(self.gateway.insert_batch_master(doc), doc)
        doc.insert.assert_called_once_with()

    def test_adapter_rejects_non_batch_or_already_persisted_documents(self):
        for doc in (
            SimpleNamespace(doctype="Item", name=None, insert=Mock()),
            SimpleNamespace(doctype="Batch", name="LOT-1", insert=Mock()),
        ):
            with self.subTest(doctype=doc.doctype):
                with self.assertRaises(ValueError):
                    self.gateway.insert_batch_master(doc)
                doc.insert.assert_not_called()

    def test_api_wrappers_are_post_only_and_forward_body_and_csrf(self):
        calls = []
        whitelist = Mock(side_effect=lambda **kwargs: (calls.append(kwargs) or (lambda fn: fn)))
        frappe = SimpleNamespace(whitelist=whitelist, get_request_header=lambda name: None, request=None)
        endpoints = Mock()
        with patch.dict(sys.modules, {"frappe": frappe}):
            importlib.import_module("clinic_ui.api.patients")
            calls.clear()
            sys.modules.pop("clinic_ui.api.receipt_batch_master", None)
            api = importlib.import_module("clinic_ui.api.receipt_batch_master")
            with patch.object(api, "Gateway", return_value=self.gateway), \
                    patch.object(api, "receipt_batch_master", endpoints):
                api.lots(item=ITEM, csrf_token=TOKEN, cmd="x")
                api.lot_detail(name="LOT-1", csrf_token=TOKEN)
                api.create_lot(item=ITEM, batch_id="LOT-9", csrf_token=TOKEN)
                api.delete_lot(name="LOT-1", item=ITEM, version="0" * 64, csrf_token=TOKEN)
        sys.modules.pop("clinic_ui.api.receipt_batch_master", None)
        self.assertEqual(calls, [{"methods": ["POST"]}] * 4)
        endpoints.lots.assert_called_with(self.gateway, {"item": ITEM}, TOKEN)
        endpoints.lot_detail.assert_called_with(self.gateway, {"name": "LOT-1"}, TOKEN)
        endpoints.create_lot.assert_called_with(
            self.gateway, {"item": ITEM, "batch_id": "LOT-9"}, TOKEN,
        )
        endpoints.delete_lot.assert_called_with(
            self.gateway, {"name": "LOT-1", "item": ITEM, "version": "0" * 64}, TOKEN,
        )
