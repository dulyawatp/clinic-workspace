"""Permissioned Item and exact Item Price reads and version checks."""

import hmac
import json
import math


_ITEM_FIELDS = ("item_code", "item_name", "item_group", "stock_uom")
_ITEM_EDITS = {"name": "item_name", "group": "item_group"}
_PRICE_FIELDS = ("item_code", "price_list", "currency", "uom", "price_list_rate", "valid_from", "valid_upto",
                 "buying", "selling", "customer", "supplier", "batch_no", "packing_unit")
_PAGE_SIZE = 10


class CatalogConflict(Exception):
    http_status_code = 409


class Catalog:
    def __init__(self, gateway, csrf_token):
        self.gateway = gateway
        self.frappe = gateway.frappe
        self.key = csrf_token.encode()

    def _version(self, lane, doc, fields, *scope):
        values = (lane, scope, doc.name, doc.creation, doc.modified, [doc.get(field) for field in fields])
        data = json.dumps(values, default=str, separators=(",", ":")).encode()
        return hmac.digest(self.key, data, "sha256").hex()

    def _fields(self, doctype, fields, ptype="read"):
        meta = self.frappe.get_meta(doctype)
        permitted = meta.get_permitted_fieldnames(permission_type=ptype)
        masked = {field.fieldname for field in meta.get_masked_fields()}
        for field in fields:
            definition = meta.get_field(field)
            if (not definition or field not in permitted or field in masked or definition.is_virtual
                    or (ptype == "write" and definition.read_only)):
                return False
        return True

    def _doc(self, doctype, name, lock):
        try:
            return self.frappe.get_doc(doctype, name, for_update=lock)
        except self.frappe.DoesNotExistError:
            self.gateway.suppress_traceback()
            return None

    def _item(self, code, lock=False):
        # The UI sends item_code; ERPNext links Item Price to the Item docname.
        rows = self.frappe.db.get_values("Item", {"item_code": code}, ["name"], as_dict=True,
                                         for_update=lock, order_by="name asc", limit=2)
        item = self._doc("Item", rows[0]["name"], lock) if len(rows) == 1 else None
        if (item is None or item.item_code != code or not item.has_permission("read")
                or not self._fields("Item", _ITEM_FIELDS)):
            self.gateway.deny()
        return item

    def _item_write(self, item, fields):
        return item.has_permission("write") and self._fields("Item", fields, "write")

    def _group_options(self):
        try:
            return self.frappe.get_list("Item Group", filters={}, pluck="name",
                                        order_by="name asc", limit_page_length=0)
        except self.frappe.PermissionError:
            self.gateway.suppress_traceback()
            return []

    def _price_read(self):
        return (self.frappe.has_permission("Item Price", ptype="read")
                and self._fields("Item Price", _PRICE_FIELDS))

    def _price_write(self, price):
        return price.has_permission("write") and self._fields("Item Price", ("price_list_rate",), "write")

    def _price_scope(self, item, price):
        expiry = price.get("valid_upto")
        return (price.get("item_code") == item.name and price.get("selling") == 1 and price.docstatus != 2
                and (not expiry or str(expiry) >= self.frappe.utils.nowdate()))

    def _price_version(self, item, price):
        return self._version("rate", price, _PRICE_FIELDS, item.name, item.creation, item.item_code)

    def _project_price(self, item, price):
        rate = price.get("price_list_rate")
        if rate is None or not math.isfinite(rate):
            return None
        return {
            "id": price.name, "version": self._price_version(item, price), "rate": float(rate),
            "price_list": price.price_list, "currency": price.currency, "uom": price.get("uom") or None,
            "valid_from": str(price.valid_from) if price.get("valid_from") else None,
            "valid_upto": str(price.valid_upto) if price.get("valid_upto") else None,
            "buying": bool(price.get("buying")), "selling": True, "can_edit": self._price_write(price),
            "customer": price.get("customer") or None, "supplier": price.get("supplier") or None,
            "batch_no": price.get("batch_no") or None, "packing_unit": price.get("packing_unit") or None,
        }

    def _prices(self, item, cursor):
        if not self._price_read():
            return False, [], None
        filters = {"item_code": item.name, "docstatus": ("!=", 2), "selling": 1}
        if cursor:
            filters["name"] = (">", cursor)
        try:
            ids = self.frappe.get_list(
                "Item Price", filters=filters,
                or_filters=[["valid_upto", "is", "not set"], ["valid_upto", ">=", self.frappe.utils.nowdate()]],
                pluck="name", order_by="name asc", limit_page_length=_PAGE_SIZE + 1,
            )
        except self.frappe.PermissionError:
            self.gateway.suppress_traceback()
            return False, [], None
        prices = []
        for name in ids[:_PAGE_SIZE]:
            doc = self._doc("Item Price", name, False)
            if doc and self._price_scope(item, doc) and doc.has_permission("read"):
                row = self._project_price(item, doc)
                if row:
                    prices.append(row)
        if ids and not prices:
            return False, [], None
        return True, prices, prices[-1]["id"] if len(ids) > _PAGE_SIZE else None

    def detail(self, code, cursor=None):
        item = self._item(code)
        available, prices, next_cursor = self._prices(item, cursor)
        can_edit_item = self._item_write(item, tuple(_ITEM_EDITS.values()))
        return {
            "code": code, "name": item.item_name, "group": item.item_group, "uom": item.stock_uom,
            "version": self._version("item", item, _ITEM_FIELDS),
            "can_edit_item": can_edit_item, "item_groups": self._group_options() if can_edit_item else [],
            "prices_available": available, "prices": prices, "prices_has_more": next_cursor is not None,
            "next_price_cursor": next_cursor,
        }

    def update(self, code, version, changes, price_id=None):
        if price_id is not None:
            item = self._item(code)
            if not self._price_read():
                self.gateway.deny()
            price = self._doc("Item Price", price_id, True)
            if price is None:
                self._stale()
            if (price.name != price_id or price.get("item_code") != item.name
                    or not price.has_permission("read") or not self._price_write(price)):
                self.gateway.deny()
            self._check_version(version, self._price_version(item, price))
            if not self._price_scope(item, price):
                self._stale()
            self.gateway.save_inventory_price(price, changes["rate"])
        else:
            item = self._item(code, lock=True)
            item_edits = {_ITEM_EDITS[key]: value for key, value in changes.items()}
            if not self._item_write(item, tuple(item_edits)):
                self.gateway.deny()
            self._check_version(version, self._version("item", item, _ITEM_FIELDS))
            if "item_group" in item_edits and item_edits["item_group"] not in self._group_options():
                self.frappe.throw("Choose an available item group.", self.frappe.ValidationError)
            self.gateway.save_inventory_item(item, item_edits)
        return self.detail(code)

    def _check_version(self, supplied, current):
        if not hmac.compare_digest(supplied, current):
            self._stale()

    def _stale(self):
        self.frappe.throw("Product changed. Reload it before editing.", CatalogConflict)
