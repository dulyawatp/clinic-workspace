"""Permissioned search and creation for linked non-stock procedure templates."""

import math
from datetime import date
from decimal import Decimal

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime.clinical_master_forms import (
    ClinicalMasterOperationConflict,
    ClinicalMasterWriteUncertain,
)

PAGE_SIZE = 20
PRICE_BATCH = 100

ITEM_SEARCH_FIELDS = (
    "item_name", "item_group", "disabled", "is_stock_item", "is_sales_item",
)
ITEM_BUSINESS_FIELDS = (
    "item_code", "item_name", "item_group", "description", "disabled",
    "is_stock_item", "is_sales_item", "is_purchase_item",
    "include_item_in_manufacturing", "stock_uom",
)
TEMPLATE_FIELDS = (
    "template", "description", "item", "item_code", "item_group", "link_existing_item",
    "is_billable", "consume_stock", "disabled", "rate",
)
PRICE_FIELDS = (
    "item_code", "price_list", "price_list_rate", "valid_from", "valid_upto",
    "currency", "uom", "selling",
)


class SearchUnavailable(Exception):
    """The native list and document read could not prove a complete page."""


def _flag(value):
    if value is True or value is False:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    return None


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if not math.isfinite(value):
        return None
    return Decimal(str(value))


def _require_fields(gateway, doctype, permission_type, fields):
    frappe = gateway.frappe
    gateway._clinical_master_fields(doctype, permission_type, fields)
    meta = frappe.get_meta(doctype)
    masked = {field.fieldname for field in meta.get_masked_fields()}
    if masked.intersection(fields):
        raise frappe.PermissionError
    for field in fields:
        definition = meta.get_field(field)
        if (
            definition is None
            or getattr(definition, "is_virtual", 0)
            or (permission_type == "write" and getattr(definition, "read_only", 0))
        ):
            raise frappe.PermissionError


def _readable_master(gateway, doctype, name):
    try:
        return gateway._clinical_master_readable(doctype, name)
    except gateway.frappe.PermissionError:
        raise
    except gateway.frappe.DoesNotExistError:
        raise gateway.frappe.PermissionError


def _eligible_item(row):
    return (
        _flag(row.get("disabled")) is False
        and _flag(row.get("is_stock_item")) is False
        and _flag(row.get("is_sales_item")) is True
    )


def _fields_from_doc(doc, fields):
    return {field: getattr(doc, field, None) for field in fields}


def _like_pattern(query):
    # Frappe v16 get_list uses parameterized qb_query. Escape LIKE
    # metacharacters in the bound value, not SQL syntax.
    return "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class ProcedureSetup:
    """One request's permissioned search over procedure setup masters."""

    def __init__(self, gateway):
        self.gateway = gateway
        self.frappe = gateway.frappe

    def _page(self, doctype, label_field, filters, query, page, project):
        pattern = _like_pattern(query)
        rows = self.frappe.get_list(
            doctype,
            filters=filters,
            or_filters=[["name", "like", pattern], [label_field, "like", pattern]],
            fields=["name"],
            order_by="name asc",
            limit_start=(page - 1) * PAGE_SIZE,
            limit_page_length=PAGE_SIZE + 1,
        )
        if not isinstance(rows, (list, tuple)) or len(rows) > PAGE_SIZE + 1:
            raise SearchUnavailable()
        items = []
        seen = set()
        # If a document disagrees with the native list (including lookahead),
        # do not silently drop it and present a misleading page boundary.
        for row in rows:
            name = row.get("name") if isinstance(row, dict) else None
            if not is_wire_safe_text(name) or name in seen:
                raise SearchUnavailable()
            seen.add(name)
            try:
                doc = _readable_master(self.gateway, doctype, name)
            except self.frappe.PermissionError:
                raise SearchUnavailable() from None
            label = getattr(doc, label_field, None)
            entry = {"name": name, "label": label if is_wire_safe_text(label) else name}
            project(doc, entry)
            items.append(entry)
        return {"items": items[:PAGE_SIZE], "has_more": len(items) > PAGE_SIZE}

    def search_items(self, query, page):
        self.gateway._clinical_master_permission("Item", "read")
        _require_fields(self.gateway, "Item", "read", ITEM_SEARCH_FIELDS)

        def project(doc, entry):
            if not _eligible_item(_fields_from_doc(doc, ITEM_SEARCH_FIELDS)) or not is_wire_safe_text(
                getattr(doc, "item_group", None)
            ):
                raise SearchUnavailable()
            entry["item_group"] = doc.item_group

        return self._page(
            "Item", "item_name", {"disabled": 0, "is_stock_item": 0, "is_sales_item": 1},
            query, page, project,
        )

    def search_groups(self, query, page):
        self.gateway._clinical_master_permission("Item Group", "read")
        _require_fields(self.gateway, "Item Group", "read", ("item_group_name",))
        return self._page("Item Group", "item_group_name", {}, query, page, lambda doc, entry: None)


def _visible_prices(gateway, item_name):
    frappe = gateway.frappe
    filters = {"item_code": item_name}
    # The controller's lookup is permission-blind. Use only a count as
    # completeness evidence; every row and rate must come from native reads.
    total = frappe.db.count("Item Price", filters)
    if type(total) is not int or total < 0:
        raise frappe.PermissionError
    rows_out = []
    seen = set()
    for offset in range(0, total + 1, PRICE_BATCH):
        rows = frappe.get_list(
            "Item Price",
            filters=filters,
            fields=["name", "modified", *PRICE_FIELDS],
            order_by="name asc",
            limit_start=offset,
            limit_page_length=PRICE_BATCH,
        )
        if (
            not isinstance(rows, (list, tuple))
            or len(rows) != min(PRICE_BATCH, total - offset)
            or any(not isinstance(row, dict) for row in rows)
        ):
            raise frappe.PermissionError
        for row in rows:
            name = row.get("name")
            if (
                not is_wire_safe_text(name)
                or name in seen
                or row.get("item_code") != item_name
                or not {"modified", *PRICE_FIELDS}.issubset(row)
            ):
                raise frappe.PermissionError
            _readable_master(gateway, "Item Price", name)
            seen.add(name)
            rows_out.append(row)
    return rows_out


def _latest_rates(frappe, rows):
    newest = date.min
    rates = set()
    for row in rows:
        amount = _number(row["price_list_rate"])
        if amount is None:
            raise frappe.PermissionError
        try:
            # MariaDB sorts NULL after real dates in descending order.
            valid_from = date.fromisoformat(str(row["valid_from"])) if row["valid_from"] else date.min
        except ValueError as exc:
            raise frappe.PermissionError from exc
        if valid_from > newest:
            newest, rates = valid_from, {amount}
        elif valid_from == newest:
            rates.add(amount)
    return rates


def _item_snapshot(item_doc):
    return tuple(getattr(item_doc, field, None) for field in ITEM_BUSINESS_FIELDS)


def _visible_template(gateway, doctype, name):
    frappe = gateway.frappe
    rows = frappe.get_list(doctype, filters={"name": name}, fields=["name"], limit_page_length=1)
    if not rows or rows[0].get("name") != name:
        return False
    try:
        _readable_master(gateway, doctype, name)
    except frappe.PermissionError:
        return False
    return True


def create_template(gateway, payload):
    frappe = gateway.frappe
    doctype = "Clinical Procedure Template"
    gateway._clinical_master_permission(doctype, "create")
    _require_fields(gateway, doctype, "create", TEMPLATE_FIELDS)
    gateway._clinical_master_permission(doctype, "read")
    _require_fields(gateway, doctype, "read", TEMPLATE_FIELDS)

    gateway._clinical_master_permission("Item", "read")
    _require_fields(gateway, "Item", "read", ITEM_BUSINESS_FIELDS)
    gateway._clinical_master_permission("Item", "write")
    _require_fields(gateway, "Item", "write", ("disabled",))
    item_doc = _readable_master(gateway, "Item", payload["item"])
    gateway._clinical_master_permission("Item", "write", item_doc)
    if not _eligible_item(_fields_from_doc(item_doc, ITEM_SEARCH_FIELDS)):
        raise frappe.ValidationError(
            "Procedure template requires an enabled non-stock sales Item."
        )

    gateway._clinical_master_permission("Item Group", "read")
    _readable_master(gateway, "Item Group", payload["item_group"])

    gateway._clinical_master_permission("Item Price", "read")
    _require_fields(gateway, "Item Price", "read", PRICE_FIELDS)
    prices_before = [dict(row) for row in _visible_prices(gateway, payload["item"])]
    latest_rates = _latest_rates(frappe, prices_before)
    item_snapshot_before = _item_snapshot(item_doc)

    template = frappe.get_doc({
        "doctype": doctype,
        "template": payload["name"],
        "description": payload["description"],
        "item": payload["item"],
        "item_code": item_doc.name,
        "item_group": payload["item_group"],
        "link_existing_item": 1,
        "is_billable": 1,
        "consume_stock": 0,
        "disabled": 0,
    })
    template.check_permission("create")
    if _visible_template(gateway, doctype, payload["name"]):
        raise ClinicalMasterOperationConflict()
    missing = getattr(template, "_get_missing_mandatory_fields", None)
    if callable(missing) and missing():
        raise frappe.ValidationError(
            "Clinical Procedure Template has unresolved mandatory fields."
        )
    try:
        template.insert()
        created_name = getattr(template, "name", None)
        if created_name != payload["name"]:
            raise ValueError("template identity mismatch")
        saved = gateway._clinical_master_readable(doctype, created_name)
        flags = (
            _flag(getattr(saved, "link_existing_item", None)),
            _flag(getattr(saved, "is_billable", None)),
            _flag(getattr(saved, "consume_stock", None)),
            _flag(getattr(saved, "disabled", None)),
        )
        if (
            getattr(saved, "name", None) != created_name
            or getattr(saved, "template", None) != payload["name"]
            or getattr(saved, "description", None) != payload["description"]
            or getattr(saved, "item", None) != payload["item"]
            or getattr(saved, "item_code", None) != item_doc.name
            or getattr(saved, "item_group", None) != payload["item_group"]
            or flags != (True, True, False, False)
        ):
            raise ValueError("template fields mismatch")
        stored_rate = getattr(saved, "rate", None)
        if latest_rates:
            if _number(stored_rate) not in latest_rates:
                raise ValueError("template rate does not match latest authorized prices")
        elif stored_rate is not None and _number(stored_rate) != 0:
            raise ValueError("template rate has no authorized price evidence")

        item_after = gateway._clinical_master_readable("Item", payload["item"])
        if _item_snapshot(item_after) != item_snapshot_before:
            raise ValueError("linked Item changed")
        if _visible_prices(gateway, payload["item"]) != prices_before:
            raise ValueError("Item Price changed")
    except Exception as exc:
        gateway.rollback()
        raise ClinicalMasterWriteUncertain() from exc
    return {"name": saved.name}
