import importlib
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.endpoints import production_read
from clinic_ui.runtime.frappe_gateway import Gateway, ItemCodeConflict


class Denied(Exception):
    pass


class Invalid(Exception):
    pass


class Duplicate(Exception):
    pass


class Unique(Exception):
    pass


class ProductSetupTest(unittest.TestCase):
    def setUp(self):
        inventory = importlib.util.find_spec("clinic_ui.endpoints.inventory")
        self.assertIsNotNone(inventory, "Native inventory product setup endpoint is missing")
        self.endpoint = importlib.import_module(inventory.name)
        self.docs = []
        self.events = []
        self.frappe = Mock(
            PermissionError=Denied, ValidationError=Invalid,
            DuplicateEntryError=Duplicate, UniqueValidationError=Unique,
        )
        self.frappe.has_permission.return_value = True
        self.frappe.db.get_single_value.return_value = "Standard Selling"
        self.frappe.get_doc.side_effect = self.make_doc
        self.frappe.get_list.side_effect = self.get_list
        self.frappe.throw.side_effect = lambda message, exc: self.raise_error(exc(message))
        self.gateway = Gateway(self.frappe)
        self.gateway.mark_no_store = Mock()
        self.gateway.csrf_token_valid = lambda token: token == "token"
        session = SimpleNamespace(user="pha@example.test")
        auth = patch.object(production_read, "authorize_if_selected", return_value=(None, session, "PHA"))
        self.auth = auth.start()
        self.addCleanup(auth.stop)
        self.payload = {
            "code": "SKU-1", "name": "Example", "group": "Products", "uom": "Box",
            "price_list": "Standard Selling", "rate": 15.25, "is_medication": False,
        }

    @staticmethod
    def raise_error(error):
        raise error

    def get_list(self, doctype, **kwargs):
        reference = {
            "Price List": [{"name": "Standard Selling", "currency": "THB"}],
            "Item Group": ["Products"], "UOM": ["Box", "mg"],
            "Medication Class": ["Example class"], "Dosage Form": ["Tablet"],
        }
        return reference[doctype]

    def make_doc(self, fields):
        doc = Mock(**fields)
        doc.name = fields.get("item_code", fields["doctype"] + "-1")
        if fields["doctype"] != "Item":
            doc.name = fields["doctype"] + "-1"
        if fields["doctype"] == "Item Price":
            doc.selling = 1
        doc.precision.return_value = 2
        doc.get.side_effect = fields.get
        doc.append.side_effect = lambda _, row: self.events.append(("append", row))
        doc.insert.side_effect = lambda: self.events.append(("insert", fields))
        doc.save.side_effect = lambda: self.events.append(("save", fields["doctype"]))
        self.docs.append(doc)
        return doc

    def test_options_limit_to_native_selectable_reference_rows(self):
        self.assertEqual(self.endpoint.product_setup_options(self.gateway), {
            "price_list": "Standard Selling", "currency": "THB",
            "item_groups": ["Products"], "uoms": ["Box", "mg"],
            "medication_classes": ["Example class"], "dosage_forms": ["Tablet"],
        })
        filters = {call.args[0]: call.kwargs["filters"] for call in self.frappe.get_list.call_args_list}
        self.assertEqual(filters["Price List"], {"name": "Standard Selling", "enabled": 1, "selling": 1})
        self.assertEqual(filters["Item Group"], {"is_group": 0})
        self.assertEqual(filters["UOM"], {"enabled": 1})
        self.auth.assert_called_once_with(self.gateway, ("PHA",), begun=True, strict_selection=True)
        self.gateway.mark_no_store.assert_called_once()

    def test_unreadable_medication_options_do_not_disable_product_setup(self):
        self.frappe.get_list.side_effect = lambda doctype, **kwargs: (
            self.raise_error(Denied()) if doctype == "Dosage Form" else self.get_list(doctype, **kwargs)
        )
        options = self.endpoint.product_setup_options(self.gateway)
        self.assertEqual(options["uoms"], ["Box", "mg"])
        self.assertEqual(options["dosage_forms"], [])

    def test_not_enrolled_or_csrf_invalid_performs_no_native_work(self):
        with self.assertRaises(Denied):
            self.endpoint.create_product(self.gateway, self.payload, None)
        self.auth.return_value = None
        with self.assertRaises(Denied):
            self.endpoint.product_setup_options(self.gateway)
        self.frappe.get_list.assert_not_called()
        self.assertEqual(self.events, [])

    def test_native_create_permission_required_before_exposing_options(self):
        self.frappe.has_permission.side_effect = lambda doctype, **_: doctype != "Item Price"
        with self.assertRaises(Denied):
            self.endpoint.product_setup_options(self.gateway)
        self.frappe.get_list.assert_not_called()

    def test_unavailable_default_selling_list_denies_setup(self):
        self.frappe.get_list.side_effect = lambda doctype, **_: []
        with self.assertRaises(Denied):
            self.endpoint.product_setup_options(self.gateway)
        self.assertEqual(self.events, [])

    def test_creates_only_stock_item_and_one_selling_price(self):
        result = self.endpoint.create_product(self.gateway, self.payload, "token")
        self.assertEqual(result, {"item_code": "SKU-1", "medication": None, "item_price": "Item Price-1"})
        self.assertEqual([data["doctype"] for action, data in self.events], ["Item", "Item Price"])
        item, price = (data for _, data in self.events)
        self.assertEqual((item["item_code"], item["item_name"], item["stock_uom"]), ("SKU-1", "Example", "Box"))
        self.assertEqual((item["opening_stock"], item["standard_rate"]), (0, 0))
        self.assertEqual((price["item_code"], price["uom"], price["currency"],
                          price["price_list"], price["price_list_rate"]),
                         ("SKU-1", "Box", "THB", "Standard Selling", 15.25))
        self.frappe.db.commit.assert_not_called()

    def test_medication_only_saves_a_prelinked_billable_row_after_empty_insert(self):
        result = self.endpoint.create_product(self.gateway, dict(
            self.payload, is_medication=True, medication_class="Example class",
            dosage_form="Tablet", strength=0.25, strength_uom="mg",
        ), "token")
        self.assertEqual(result["medication"], "Medication-1")
        self.assertEqual([event[0] for event in self.events], ["insert", "insert", "append", "save", "insert"])
        medication = self.events[1][1]
        self.assertNotIn("linked_items", medication)
        self.assertEqual((medication["generic_name"], medication["strength"], medication["strength_uom"]),
                         ("Example", 0.25, "mg"))
        row = self.events[2][1]
        self.assertEqual((row["item"], row["item_code"], row["is_billable"],
                          row["change_in_item"], row["stock_uom"]), ("SKU-1", "SKU-1", 1, 0, "Box"))
        price = self.events[4][1]
        self.assertEqual((row.get("rate"), price["price_list_rate"]), (15.25, 15.25))

    def test_native_medication_strength_precision_rejected_before_insert(self):
        with self.assertRaisesRegex(Invalid, "Strength supports at most 2 decimal places"):
            self.endpoint.create_product(self.gateway, dict(
                self.payload, is_medication=True, medication_class="Example class",
                dosage_form="Tablet", strength=0.003, strength_uom="mg",
            ), "token")
        self.assertEqual(self.events, [])

    def test_medication_flag_requires_native_write_and_all_explicit_fields(self):
        with self.assertRaises(Invalid):
            self.endpoint.create_product(self.gateway, dict(self.payload, is_medication=True), "token")
        self.frappe.has_permission.side_effect = lambda doctype, ptype: (doctype, ptype) != ("Medication", "write")
        with self.assertRaises(Denied):
            self.endpoint.create_product(self.gateway, dict(
                self.payload, is_medication=True, medication_class="Example class",
                dosage_form="Tablet", strength=0.25, strength_uom="mg",
            ), "token")
        self.assertEqual(self.events, [])

    def test_native_duplicate_reports_conflict_without_saving_anything(self):
        for duplicate in (Duplicate, Unique):
            with self.subTest(duplicate=duplicate):
                def make_doc(fields):
                    doc = self.make_doc(fields)
                    if fields["doctype"] == "Item":
                        doc.insert.side_effect = duplicate()
                    return doc

                self.frappe.get_doc.side_effect = make_doc
                with self.assertRaisesRegex(ItemCodeConflict, "Item code already exists") as caught:
                    self.endpoint.create_product(self.gateway, self.payload, "token")
                self.assertEqual(caught.exception.http_status_code, 409)
                self.assertEqual(len(self.docs), 2)
                for doc in self.docs:
                    doc.save.assert_not_called()
                self.docs.clear()
        self.assertEqual(self.events, [])

    def test_native_alternate_item_naming_aborts_instead_of_linking_a_different_code(self):
        def make_doc(fields):
            doc = self.make_doc(fields)
            if fields["doctype"] == "Item":
                doc.name = "Native-Series-1"
                doc.item_code = doc.name
            return doc

        self.frappe.get_doc.side_effect = make_doc
        with self.assertRaisesRegex(Invalid, "Native item naming"):
            self.endpoint.create_product(self.gateway, self.payload, "token")
        self.assertEqual([data["doctype"] for _, data in self.events], ["Item"])
        self.frappe.db.commit.assert_not_called()

    def test_invalid_price_or_unselectable_values_do_not_write(self):
        for change in (
            {"rate": True}, {"rate": float("nan")}, {"rate": float("inf")}, {"rate": 0},
            {"rate": 0.001}, {"rate": 15.255}, {"rate": 1e12}, {"rate": "15.25"},
            {"price_list": "Other"}, {"group": "Root"}, {"uom": "Each"},
            {"is_medication": "false"}, {"opening_stock": 2}, {"strength": 1},
        ):
            with self.subTest(change=change), self.assertRaises(Invalid):
                self.endpoint.create_product(self.gateway, self.payload | change, "token")
        self.assertEqual(self.events, [])

    def test_medication_failure_escapes_before_price_without_committing_item(self):
        payload = dict(
            self.payload, is_medication=True, medication_class="Example class",
            dosage_form="Tablet", strength=0.25, strength_uom="mg",
        )
        for step, inserted in (("insert", ["Item"]), ("save", ["Item", "Medication"])):
            with self.subTest(step=step):
                self.events.clear()

                def make_doc(fields):
                    doc = self.make_doc(fields)
                    if fields["doctype"] == "Medication":
                        getattr(doc, step).side_effect = Invalid("native medication validation")
                    return doc

                self.frappe.get_doc.side_effect = make_doc
                with self.assertRaisesRegex(Invalid, "native medication validation"):
                    self.endpoint.create_product(self.gateway, payload, "token")
                self.assertEqual([data["doctype"] for action, data in self.events if action == "insert"], inserted)
                self.frappe.db.commit.assert_not_called()

    def test_price_write_failure_escapes_for_request_transaction_rollback(self):
        def make_doc(fields):
            doc = self.make_doc(fields)
            if fields["doctype"] == "Item Price":
                doc.insert.side_effect = Invalid("native price validation")
            return doc

        self.frappe.get_doc.side_effect = make_doc
        with self.assertRaisesRegex(Invalid, "native price validation"):
            self.endpoint.create_product(self.gateway, self.payload, "token")
        self.assertEqual([data["doctype"] for action, data in self.events], ["Item"])
        self.frappe.db.commit.assert_not_called()

    def test_native_price_list_change_aborts_instead_of_returning_a_success(self):
        def make_doc(fields):
            doc = self.make_doc(fields)
            if fields["doctype"] == "Item Price":
                doc.currency = "USD"
            return doc

        self.frappe.get_doc.side_effect = make_doc
        with self.assertRaisesRegex(Invalid, "selling price list changed"):
            self.endpoint.create_product(self.gateway, self.payload, "token")
        self.frappe.db.commit.assert_not_called()
