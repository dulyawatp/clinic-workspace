import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.endpoints import inventory, production_read
from clinic_ui.runtime.frappe_gateway import Gateway


class Denied(Exception):
    pass


class Invalid(Exception):
    pass


class Missing(Exception):
    pass


class Doc(SimpleNamespace):
    def get(self, field):
        return getattr(self, field, None)

    def has_permission(self, permtype):
        return permtype not in self.denied

    def check_permission(self, permtype):
        if not self.has_permission(permtype):
            raise Denied()

    def precision(self, field):
        return 2

    def save(self):
        self.modified += 1
        self.events.append(self.doctype)


class CatalogEditTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.locks = []
        self.field_denials = {}
        self.docs = {}
        self.item = self.doc("Item", "SKU", item_code="SKU", item_name="Boxed", item_group="Products",
                             stock_uom="Box", is_stock_item=1, is_sales_item=1)
        self.group = self.doc("Item Group", "Other", is_group=0)
        self.price = self.make_price("standard")
        self.frappe = Mock(PermissionError=Denied, ValidationError=Invalid, DoesNotExistError=Missing)
        self.frappe.utils.nowdate.return_value = "2026-11-30"
        self.frappe.get_doc.side_effect = self.get_doc
        self.frappe.get_meta.side_effect = self.get_meta
        self.frappe.get_list.side_effect = self.get_list
        self.frappe.db.get_values.side_effect = self.get_values
        self.frappe.throw.side_effect = self.throw
        self.gateway = Gateway(self.frappe)
        self.gateway.mark_no_store = Mock()
        self.gateway.csrf_token_valid = lambda token: token == "token"
        self.auth = self.enterContext(patch.object(
            production_read, "authorize_if_selected", return_value=(None, None, "PHA"),
        ))

    def doc(self, doctype, name, **values):
        doc = Doc(name=name, doctype=doctype, modified=1, creation=1, docstatus=0, events=self.events,
                  denied=set(), **values)
        self.docs.setdefault(doctype, {})[name] = doc
        return doc

    def make_price(self, name, **values):
        return self.doc("Item Price", name, **({
            "item_code": "SKU", "uom": "Box", "price_list": "Standard Selling",
            "currency": "THB", "price_list_rate": 10, "selling": 1, "valid_from": "2026-11-30",
        } | values))

    def get_doc(self, doctype, name=None, *, for_update=False):
        if for_update:
            self.locks.append((doctype, name or doctype))
        try:
            return self.docs[doctype][name or doctype]
        except KeyError:
            raise Missing() from None

    def get_meta(self, doctype):
        def field(name):
            return SimpleNamespace(fieldname=name, read_only=0, permlevel=0, is_virtual=0)

        def fields(*, permission_type, **kwargs):
            visible = set("item_code item_name item_group stock_uom currency price_list uom selling buying "
                          "price_list_rate valid_from valid_upto customer supplier batch_no packing_unit is_group".split())
            return visible - self.field_denials.get((doctype, permission_type), set())

        return SimpleNamespace(get_field=field, get_permitted_fieldnames=fields,
                               get_masked_fields=lambda **kwargs: [])

    def get_list(self, doctype, *, filters, **kwargs):
        if doctype == "Item Group":
            return ["Other", "Products"]
        cursor = filters.get("name", (">", ""))[1]
        return [
            doc.name for doc in sorted(self.docs["Item Price"].values(), key=lambda doc: doc.name)
            if doc.name > cursor and doc.has_permission("read")
            and doc.item_code == filters["item_code"] and doc.selling == 1
            and (not doc.get("valid_upto") or doc.valid_upto >= "2026-11-30")
        ][:kwargs["limit_page_length"]]

    def get_values(self, doctype, filters, fields, *, for_update=False, **kwargs):
        matches = [
            doc for doc in self.docs.get(doctype, {}).values()
            if all(doc.get(key) == value for key, value in filters.items())
        ][:kwargs.get("limit")]
        if for_update:
            self.locks.extend((doctype, doc.name) for doc in matches)
        return [{key: doc.get(key) for key in fields} for doc in matches]

    @staticmethod
    def throw(message, exc):
        raise exc(message)

    def detail(self, token="token", **options):
        self.assertTrue(hasattr(inventory, "product_detail"), "catalog detail endpoint missing")
        return inventory.product_detail(self.gateway, {"code": "SKU", **options}, token)

    def update(self, version, *, price_id=None, **changes):
        self.assertTrue(hasattr(inventory, "update_product"), "catalog update endpoint missing")
        payload = {"code": "SKU", "version": version, "changes": changes}
        if price_id is not None:
            payload["price_id"] = price_id
        return inventory.update_product(self.gateway, payload, "token")

    def test_exact_saved_item_read_requires_enrollment_and_csrf_not_create(self):
        self.frappe.has_permission.side_effect = lambda doctype, ptype: ptype != "create"
        detail = self.detail()
        self.assertEqual({key: detail[key] for key in ("code", "name", "group", "uom")},
                         {"code": "SKU", "name": "Boxed", "group": "Products", "uom": "Box"})
        self.assertTrue(detail["prices_available"])
        self.assertEqual(detail["prices"], [{"id": "standard", "version": detail["prices"][0]["version"],
                                           "price_list": "Standard Selling", "currency": "THB", "uom": "Box",
                                           "rate": 10, "can_edit": True, "valid_from": "2026-11-30",
                                           "valid_upto": None, "buying": False, "selling": True, "customer": None,
                                           "supplier": None, "batch_no": None, "packing_unit": None}])
        self.assertEqual(self.events, [])
        self.assertEqual(self.locks, [])
        with self.assertRaises(Denied):
            self.detail(None)
        self.auth.return_value = None
        with self.assertRaises(Denied):
            self.detail()

    def test_name_group_can_save_when_price_permission_denied(self):
        self.frappe.has_permission.side_effect = lambda doctype, ptype: doctype != "Item Price"
        detail = self.detail()
        self.assertFalse(detail["prices_available"])
        result = self.update(detail["version"], name="New", group="Other")
        self.assertEqual((result["name"], result["group"]), ("New", "Other"))
        self.assertEqual(self.events, ["Item"])
        self.assertIn(("Item", "SKU"), self.locks)

    def test_exact_selected_native_price_only_saves_without_item_or_medication_write(self):
        child = self.doc("Medication Linked Item", "child", parent="MED", item="SKU", rate=10)
        self.item.denied.add("write")
        future = self.make_price("future", valid_from="2026-12-01")
        tier = self.make_price("tier", price_list="Other", customer="Customer", uom=None)
        detail = self.detail()
        self.assertFalse(detail["can_edit_item"])
        row = next(price for price in detail["prices"] if price["id"] == "tier")
        self.assertEqual((row["price_list"], row["customer"], row["uom"]), ("Other", "Customer", None))
        self.assertTrue(row["can_edit"])
        self.update(row["version"], price_id=row["id"], rate=20.25)
        self.assertEqual((tier.price_list_rate, child.rate), (20.25, 10))
        self.assertEqual(self.events, ["Item Price"])
        self.assertIn(("Item Price", "tier"), self.locks)
        self.assertNotIn(("Item Price", "standard"), self.locks)
        self.assertEqual(future.price_list_rate, 10)
        self.assertEqual(self.price.price_list_rate, 10)

    def test_price_write_denial_leaves_own_edit_lane_open(self):
        self.price.denied.add("write")
        detail = self.detail()
        self.assertTrue(detail["can_edit_item"])
        row = detail["prices"][0]
        self.assertFalse(row["can_edit"])
        with self.assertRaises(Denied):
            self.update(row["version"], price_id=row["id"], rate=20)
        self.assertEqual(self.events, [])

    def test_hidden_rate_is_not_reported_as_zero_or_empty_list(self):
        self.field_denials["Item Price", "read"] = {"price_list_rate"}
        self.assertFalse(self.detail()["prices_available"])
        self.assertEqual(self.detail()["prices"], [])

    def test_document_level_read_denial_is_not_reported_as_empty_or_exposed_in_cursor(self):
        self.price.denied.add("read")
        self.frappe.get_list.side_effect = lambda doctype, **kwargs: (
            ["standard"] if doctype == "Item Price" else self.get_list(doctype, **kwargs)
        )
        detail = self.detail()
        self.assertFalse(detail["prices_available"])
        self.assertEqual(detail["prices"], [])
        self.assertIsNone(detail["next_price_cursor"])

    def test_stale_selected_row_returns_conflict_without_saving(self):
        detail = self.detail()
        row = detail["prices"][0]
        self.price.modified += 1
        with self.assertRaises(Exception) as failure:
            self.update(row["version"], price_id=row["id"], rate=22)
        self.assertEqual(getattr(failure.exception, "http_status_code", None), 409)
        self.assertEqual(self.events, [])
        self.update(detail["version"], name="New")
        row = self.detail()["prices"][0]
        self.item.modified += 1
        self.update(row["version"], price_id=row["id"], rate=23)
        self.assertEqual(self.events, ["Item", "Item Price"])

    def test_list_paginates_and_does_not_offer_expired_buying_or_other_item_rows(self):
        for index in range(11):
            self.make_price(f"row-{index:02}")
        self.make_price("no-buying", selling=0)
        self.make_price("no-expired", valid_upto="2026-11-29")
        self.make_price("no-other-item", item_code="OTHER")
        detail = self.detail()
        self.assertTrue(detail["prices_has_more"])
        self.assertEqual([row["id"] for row in detail["prices"]], [f"row-{i:02}" for i in range(10)])
        detail = self.detail(price_cursor=detail["next_price_cursor"])
        self.assertFalse(detail["prices_has_more"])
        self.assertEqual([row["id"] for row in detail["prices"]], ["row-10", "standard"])

    def test_sell_row_version_cannot_be_used_for_different_row_or_other_item(self):
        version = self.detail()["prices"][0]["version"]
        self.make_price("different")
        self.make_price("outside", item_code="OTHER")
        with self.assertRaises(Exception) as stale:
            self.update(version, price_id="different", rate=21)
        self.assertEqual(getattr(stale.exception, "http_status_code", None), 409)
        with self.assertRaises(Denied):
            self.update(version, price_id="outside", rate=21)
        self.assertEqual(self.events, [])

    def test_malformed_patch_and_native_field_denial_do_not_save(self):
        version = self.detail()["version"]
        with self.assertRaises(Invalid):
            self.update(version, uom="Case")
        with self.assertRaises(Invalid):
            self.update(version, rate=True)
        with self.assertRaises(Invalid):
            self.update(version, price_id="standard", rate=20, name="Other")
        self.field_denials["Item", "write"] = {"item_name"}
        with self.assertRaises(Denied):
            self.update(version, name="New")
        self.assertEqual(self.events, [])
