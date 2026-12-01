import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.endpoints import inventory, production_read
from clinic_ui.runtime.frappe_gateway import Gateway
from tests.unit.test_inventory_product_setup import Denied, Duplicate, Invalid, Unique


class Missing(Exception):
    pass


class StockItemSetupTest(unittest.TestCase):
    def setUp(self):
        self.frappe = Mock(PermissionError=Denied, ValidationError=Invalid,
                           DuplicateEntryError=Duplicate, UniqueValidationError=Unique,
                           DoesNotExistError=Missing)
        self.frappe.throw.side_effect = lambda message, exc: self.raise_error(exc(message))
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **_: (
            (doctype, ptype) in {("Item", "create"), ("Item", "read"),
                                 ("Item Group", "select"), ("UOM", "select")}
        )
        self.frappe.permissions.has_user_permission.return_value = True
        self.frappe.permissions.get_role_permissions.return_value = {"read": 1}
        self.frappe.permissions.get_user_permissions.return_value = {}
        self.frappe.get_hooks.return_value = {}
        self.frappe.get_cached_value.return_value = 0
        self.frappe.session.user = "pha@example.test"
        self.frappe.db.exists.return_value = False
        self.frappe.db.get_default.return_value = "Item Code"
        self.frappe.db.get_single_value.return_value = 1
        self.gateway = Gateway(self.frappe)
        self.gateway.setting = Mock(return_value=True)
        self.gateway.mark_no_store = Mock()
        self.gateway.csrf_token_valid = lambda token: token == "token"
        self.gateway.stock_item_native_supported = Mock(return_value=True)
        auth = patch.object(production_read, "authorize_if_selected",
                            return_value=(None, SimpleNamespace(user="pha@example.test"), "PHA"))
        self.auth = auth.start()
        self.addCleanup(auth.stop)
        self.payload = {"code": "SKU-1", "name": "Example", "group": "Products", "uom": "Box",
                        "tracking": "ordinary", "track_expiry": False}
        self.rows = {"Item Group": ["Products"], "UOM": ["Box"], "Item": []}
        self.frappe.get_list.side_effect = lambda doctype, **_: self.rows[doctype]
        self.meta = Mock(issingle=0, is_submittable=0, autoname="field:item_code", title_field="item_name")
        self.meta.get_masked_fields.return_value = []
        self.fields = {}
        for fieldtype, names in {
            "Data": "item_code item_name batch_number_series serial_no_series",
            "Check": ("has_batch_no has_expiry_date is_stock_item is_purchase_item is_sales_item disabled "
                      "has_serial_no create_new_batch has_variants is_fixed_asset is_customer_provided_item"),
            "Currency": "standard_rate valuation_rate",
            "Float": "opening_stock",
            "Int": "shelf_life_in_days",
            "Attach Image": "image",
        }.items():
            for field in names.split():
                self.add_field(field, fieldtype)
        for field, target in {"item_group": "Item Group", "stock_uom": "UOM", "variant_of": "Item"}.items():
            self.add_field(field, "Link", target)
        for field, target in {"uoms": "UOM Conversion Detail", "item_defaults": "Item Default",
                              "attributes": "Item Variant Attribute", "taxes": "Item Tax"}.items():
            self.add_field(field, "Table", target)
        self.meta.fields = self.fields.values()
        self.meta.get_field.side_effect = self.fields.get
        self.child_metas = {
            "UOM Conversion Detail": SimpleNamespace(istable=1, fields=[]),
            "Item Tax": SimpleNamespace(istable=1, fields=[]),
            "Item Default": SimpleNamespace(istable=1, fields=[
                SimpleNamespace(fieldname="inventory_account_currency", fieldtype="Link",
                                options="Currency", fetch_from="default_inventory_account.account_currency"),
            ]),
            "Item Variant Attribute": SimpleNamespace(istable=1, fields=[
                SimpleNamespace(fieldname="disabled", fieldtype="Check", options=None, fetch_from="attribute.disabled"),
            ]),
        }
        self.frappe.get_meta.side_effect = lambda doctype: self.meta if doctype == "Item" else self.child_metas[doctype]
        self.values = {}
        self.draft = self.doc(self.values)
        self.frappe.new_doc.return_value = self.draft
        self.frappe.get_doc.side_effect = self.get_doc
        self.saved = None
        self.draft.insert.side_effect = self.insert

    def add_field(self, field, fieldtype, options=None, fetch_from=None):
        self.fields[field] = SimpleNamespace(
            fieldname=field, fieldtype=fieldtype, options=options, fetch_from=fetch_from, permlevel=0,
        )

    @staticmethod
    def raise_error(error):
        raise error

    def doc(self, fields):
        doc = Mock(meta=self.meta)
        doc.get.side_effect = fields.get
        doc.update.side_effect = fields.update
        doc.get_permlevel_access.return_value = [0]
        return doc

    def get_doc(self, doctype, name, **_):
        if doctype == "Item":
            if self.saved is None:
                raise Missing()
            return self.saved
        return self.doc({"name": name, "is_group": 0, "enabled": 1})

    def insert(self):
        self.values["name"] = self.values["item_code"]
        self.values["docstatus"] = 0
        self.saved = self.doc(dict(self.values))
        self.rows["Item"] = [self.values["name"]]

    def create(self, **overrides):
        return inventory.create_stock_item(self.gateway, dict(self.payload, **overrides), "token")

    def status(self, code="SKU-1"):
        return inventory.stock_item_setup_status(self.gateway, {"code": code}, "token")

    def test_options_require_strict_workspace_csrf_and_explicit_enable(self):
        self.assertEqual(inventory.stock_item_setup_options(self.gateway, {}, "token"),
                         {"can_create": True, "item_groups": ["Products"], "uoms": ["Box"]})
        self.auth.assert_called_with(self.gateway, ("PHA",), begun=True, strict_selection=True)
        self.gateway.setting.assert_called_with("clinic_ui_purchase_stock_item_create_enabled")
        self.gateway.setting.return_value = "true"
        self.assertFalse(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
        with self.assertRaises(Denied):
            self.create()
        with self.assertRaises(Denied):
            inventory.stock_item_setup_options(self.gateway, {}, "bad")
        self.auth.return_value = None
        with self.assertRaises(Denied):
            self.status()

    def test_native_create_without_write_or_price_permission_inserts_only_item(self):
        self.assertEqual(self.create(), self.payload)
        self.draft.insert.assert_called_once_with()
        self.frappe.new_doc.assert_called_once_with("Item")
        self.assertEqual({field: self.values[field] for field in (
            "opening_stock", "standard_rate", "valuation_rate", "has_serial_no", "create_new_batch",
            "is_stock_item", "is_purchase_item", "is_sales_item", "has_batch_no", "has_expiry_date",
        )}, {"opening_stock": 0, "standard_rate": 0, "valuation_rate": 0, "has_serial_no": 0,
             "create_new_batch": 0, "is_stock_item": 1, "is_purchase_item": 1, "is_sales_item": 0,
             "has_batch_no": 0, "has_expiry_date": 0})
        self.draft.save.assert_not_called()
        self.frappe.db.commit.assert_not_called()

    def test_batch_tracks_expiry_only_when_explicit_and_never_auto_creates(self):
        result = self.create(tracking="batch", track_expiry=True)
        self.assertEqual(result, dict(self.payload, tracking="batch", track_expiry=True))
        self.assertEqual(self.status(), result)
        self.assertEqual(self.values["create_new_batch"], 0)

    def test_invalid_input_is_rejected_without_insert(self):
        for fields in ({"tracking": []}, {"track_expiry": 1}, {"track_expiry": True},
                       {"code": " SKU-1"}, {"opening_stock": 1}):
            with self.subTest(fields=fields), self.assertRaises(Invalid):
                self.create(**fields)
        self.draft.insert.assert_not_called()

    def test_field_and_link_denial_happen_before_insert(self):
        self.fields["stock_uom"].permlevel = 1
        with self.assertRaises(Denied):
            self.create()
        self.fields["stock_uom"].permlevel = 0
        self.rows["UOM"] = ["box"]
        with self.assertRaises(Denied):
            self.create()
        self.rows["UOM"] = ["Box"]
        self.frappe.permissions.has_user_permission.side_effect = lambda doc, **_: doc.get("name") != "Box"
        with self.assertRaises(Denied):
            self.create()
        self.draft.insert.assert_not_called()

    def test_native_item_scoped_permissions_limit_choices_before_draft_permissions(self):
        self.rows["Item Group"] = ["Products", "Other"]
        self.rows["UOM"] = ["Box", "Each"]
        self.frappe.permissions.get_user_permissions.return_value = {
            "Item Group": [{"doc": "Products", "applicable_for": "Item"}],
            "UOM": [{"doc": "Box", "applicable_for": "Item"},
                    {"doc": "Each", "applicable_for": "Sales Order"}],
        }
        self.frappe.permissions.get_allowed_docs_for_doctype.side_effect = lambda entries, doctype: [
            rule["doc"] for rule in entries if rule["applicable_for"] == doctype
        ]
        self.assertEqual(inventory.stock_item_setup_options(self.gateway, {}, "token"),
                         {"can_create": True, "item_groups": ["Products"], "uoms": ["Box"]})
        for override in ({"group": "Other"}, {"uom": "Each"}):
            with self.subTest(override=override), self.assertRaises(Denied):
                self.create(**override)
        self.draft.insert.assert_not_called()
        self.frappe.permissions.has_user_permission.side_effect = (
            lambda doc, **_: doc.get("item_code") is None
        )
        with self.assertRaises(Denied):
            self.create()
        self.draft.insert.assert_not_called()

    def test_native_create_denial_is_not_unlocked_by_flag(self):
        self.frappe.has_permission.side_effect = lambda doctype, ptype, **_: (doctype, ptype) != ("Item", "create")
        self.assertFalse(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
        with self.assertRaises(Denied):
            self.create()
        self.draft.insert.assert_not_called()

    def test_unsupported_native_naming_or_runtime_cannot_insert(self):
        self.frappe.db.get_default.return_value = "Naming Series"
        self.assertFalse(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
        with self.assertRaises(Denied):
            self.create()
        self.frappe.db.get_default.return_value = "Item Code"
        self.gateway.stock_item_native_supported.return_value = False
        with self.assertRaises(Denied):
            self.create()
        self.draft.insert.assert_not_called()

    def test_pinned_search_hook_allowed_but_added_insert_hooks_refuse_creation(self):
        hooks = {
            "Item": {"on_update": ["erpnext.stock.doctype.item.item_search.reindex_item"]},
            "*": {"on_submit": ["not_called_during_insert"]},
        }
        self.frappe.get_hooks.side_effect = lambda hook, **_: hooks if hook == "doc_events" else {}
        self.assertTrue(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
        hooks["Item"]["after_insert"] = ["custom.create_related_record"]
        self.assertFalse(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
        with self.assertRaises(Denied):
            self.create()
        self.draft.insert.assert_not_called()

    def test_unsupported_site_automation_and_defaults_cannot_insert(self):
        self.frappe.db.exists.side_effect = lambda doctype, *_: doctype == "Workflow"
        with self.assertRaises(Denied):
            self.create()
        self.frappe.db.exists.side_effect = None
        self.values["batch_number_series"] = "BATCH.####"
        with self.assertRaises(Denied):
            self.create(tracking="batch")
        self.draft.insert.assert_not_called()

    def test_attachment_defaults_cannot_reach_native_file_hook(self):
        self.add_field("custom_attachment", "Attach")
        for field in ("image", "custom_attachment"):
            with self.subTest(field=field):
                self.values[field] = "/files/example.png"
                self.assertFalse(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
                with self.assertRaises(Denied):
                    self.create()
                self.values.pop(field)
        self.draft.insert.assert_not_called()

    def test_editor_default_is_denied_before_insert_without_blocking_native_description(self):
        self.add_field("description", "Text Editor")
        self.values["description"] = '<img src="data:image/png;base64,aGVsbG8=">'
        self.assertFalse(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
        with self.assertRaises(Denied):
            self.create()
        self.draft.insert.assert_not_called()
        self.values["description"] = ""

        def native_insert():
            self.values["description"] = "Example"
            self.insert()

        self.draft.insert.side_effect = native_insert
        self.assertEqual(self.create(), self.payload)
        self.draft.insert.assert_called_once_with()

    def test_only_native_item_name_title_is_allowed_before_title_synthesis(self):
        self.add_field("title", "Attach", "https://example.test/default.png")
        for title_field in ("title", "image", None):
            with self.subTest(title_field=title_field):
                self.meta.title_field = title_field
                self.assertFalse(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
                with self.assertRaises(Denied):
                    self.create()
        self.draft.insert.assert_not_called()
        self.meta.title_field = "item_name"
        self.assertEqual(self.create(), self.payload)

    def test_parent_or_child_fetch_drift_disables_setup_before_native_link_validation(self):
        self.fields["standard_rate"].fetch_from = "item_group.custom_rate"
        self.assertFalse(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
        with self.assertRaises(Denied):
            self.create()
        self.fields["standard_rate"].fetch_from = None
        self.assertTrue(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
        self.child_metas["Item Default"].fields[0].fetch_from = "default_inventory_account.custom_value"
        with self.assertRaises(Denied):
            self.create()
        self.draft.insert.assert_not_called()

    def test_critical_fieldtypes_and_link_targets_must_match_pinned_item_schema(self):
        self.fields["opening_stock"].fieldtype = "Data"
        with self.assertRaises(Denied):
            self.create()
        self.fields["opening_stock"].fieldtype = "Float"
        self.fields["stock_uom"].options = "Item Group"
        with self.assertRaises(Denied):
            self.create()
        self.draft.insert.assert_not_called()

    def test_prepopulated_child_rows_are_denied_but_controller_generated_uom_is_allowed(self):
        row = {"uom": "Box", "conversion_factor": 1}
        self.values["uoms"] = [row]
        self.assertFalse(inventory.stock_item_setup_options(self.gateway, {}, "token")["can_create"])
        with self.assertRaises(Denied):
            self.create()
        self.draft.insert.assert_not_called()
        self.values.pop("uoms")

        def native_insert():
            self.values["uoms"] = [row]
            self.insert()

        self.draft.insert.side_effect = native_insert
        self.assertEqual(self.create(), self.payload)
        self.draft.insert.assert_called_once_with()

    def test_authoritative_miss_only_if_reading_is_unrestricted(self):
        self.assertIsNone(self.status())
        self.frappe.permissions.get_role_permissions.return_value = {"read": 1, "if_owner": {"read": 1}}
        with self.assertRaises(Denied):
            self.status()

    def test_readback_denial_or_mismatch_is_uncertain_after_dispatch(self):
        def changed():
            self.insert()
            self.saved.get.side_effect = dict(self.values, item_name="Different").get

        self.draft.insert.side_effect = changed
        with self.assertRaises(RuntimeError):
            self.create()
        self.draft.insert.assert_called_once()
        self.frappe.db.rollback.assert_called_once()

    def test_insert_denial_is_not_reported_as_pre_dispatch_denial(self):
        self.draft.insert.side_effect = Denied()
        with self.assertRaises(RuntimeError):
            self.create()
        self.frappe.db.rollback.assert_called_once()

    def test_failed_rollback_cannot_masquerade_as_pre_dispatch_denial(self):
        self.draft.insert.side_effect = Invalid()
        self.frappe.db.rollback.side_effect = Denied()
        with self.assertRaises(RuntimeError):
            self.create()

    def test_duplicate_only_reports_conflict_for_visible_supported_exact_item(self):
        self.create()
        self.draft.insert.reset_mock(side_effect=True)
        self.gateway.respond_write = Mock(return_value={"code": "OPERATION_CONFLICT"})
        self.assertEqual(self.create(), {"code": "OPERATION_CONFLICT"})
        self.gateway.respond_write.assert_called_once_with(409, {"code": "OPERATION_CONFLICT"})
        self.draft.insert.assert_not_called()
        self.saved.get.side_effect = dict(self.values, disabled=1).get
        with self.assertRaises(Denied):
            self.status()

    def test_unproven_insert_collision_rolls_back_without_claiming_conflict(self):
        self.draft.insert.side_effect = Duplicate()
        with self.assertRaises(RuntimeError):
            self.create()
        self.frappe.db.rollback.assert_called_once()
