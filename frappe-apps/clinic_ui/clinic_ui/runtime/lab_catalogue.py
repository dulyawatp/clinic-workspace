"""Read-only external Lab catalogue: discovery, literal search and detail.

Everything here reads through the installed framework with the caller's own
permissions. There is no write, retry, cache, raw SQL or fallback to another
Item, price list, currency or unit. A record is catalogued only when it proves
the supported external Lab configuration: a billable ``No Result`` template
whose linked Item is the same code, exists, is readable and is a non-stock
sales Item. Eligibility is decided before a record may consume a page slot, so
an unsupported or newly unreadable row can never shift the window or reveal
another page.

Native permissions are rechecked on every request and on every returned
document: the earlier list filter is never authority. Pricing is reported only
when exactly one effective selling price proves the current native date, the
configured selling list, its currency and the Item's stock unit. Anything
overlapping, expired, differently scoped, unreadable or unprovable yields
``None`` rather than an invented amount or currency.
"""

import math
import re
from decimal import Decimal

from clinic_ui.core.text import is_wire_safe_text

TEMPLATE_DOCTYPE = "Lab Test Template"
ITEM_DOCTYPE = "Item"
PRICE_DOCTYPE = "Item Price"
DEPARTMENT_DOCTYPE = "Medical Department"
PRICE_LIST_DOCTYPE = "Price List"

SUPPORTED_TEMPLATE_TYPE = "No Result"

PAGE_SIZE = 20
SCAN_BATCH = 100
MAX_SCAN = 1000

_TEMPLATE_FIELDS = (
    "lab_test_name", "lab_test_code", "department", "disabled",
    "lab_test_template_type", "is_billable", "link_existing_item", "item",
)
_ITEM_FIELDS = ("item_code", "is_stock_item", "is_sales_item", "disabled", "stock_uom")
_PRICE_FIELDS = (
    "item_code", "price_list", "price_list_rate", "valid_from", "valid_upto",
    "currency", "uom", "selling", "customer", "supplier", "batch_no", "packing_unit",
)
_CONDITIONAL_PRICE_FIELDS = ("customer", "supplier", "batch_no", "packing_unit")
_PRICE_LIST_FIELDS = ("name", "currency", "selling", "enabled")
_PRICE_LIST_READ_FIELDS = ("currency", "selling", "enabled")
_MAX_AMOUNT = 10**12
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class CatalogueUnavailable(Exception):
    """The bounded read could not prove a complete, trustworthy page."""


def _fields_visible(gateway, doctype, fields):
    """True only when every projected field is currently readable, unmasked."""

    try:
        meta = gateway.frappe.get_meta(doctype)
        return gateway._fields_readable(meta, fields) is True
    except Exception:
        return False


def _optional_text(value, max_length=140):
    """A trimmed, control-free string that may be empty (e.g. an unset link)."""

    if not isinstance(value, str) or value != value.strip() or len(value) > max_length:
        return False
    return not any(ord(char) < 32 or ord(char) == 127 for char in value)


def _day(value):
    text = str(value)[:10] if value not in (None, "") else ""
    return text if _DAY.fullmatch(text) else None


def discovery_available(gateway):
    """Server-side discovery for the session bootstrap; never raises.

    Affirmative means the caller can currently read all four documents and the
    projected fields. It does not require a named role, a write capability or
    any feature switch, and a failed probe advertises nothing.
    """

    try:
        for doctype in (TEMPLATE_DOCTYPE, ITEM_DOCTYPE, PRICE_DOCTYPE, DEPARTMENT_DOCTYPE):
            if gateway.native_doctype_can_read(doctype) is not True:
                return False
        return (
            _fields_visible(gateway, TEMPLATE_DOCTYPE, _TEMPLATE_FIELDS)
            and _fields_visible(gateway, ITEM_DOCTYPE, _ITEM_FIELDS)
            and _fields_visible(gateway, PRICE_DOCTYPE, _PRICE_FIELDS)
        )
    except Exception:
        return False


def _amount(value):
    """A finite non-negative amount as JSON, or ``None`` when unprovable."""

    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        value = float(value)
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    if not 0 <= value < _MAX_AMOUNT:
        return None
    return value


def _text_matches(row, needle):
    for field in ("lab_test_name", "lab_test_code"):
        value = row.get(field)
        if isinstance(value, str) and needle in value.casefold():
            return True
    return False


def _price_row_effective(row, item_name, price_list_name, currency, uom, today):
    if row.get("item_code") != item_name or row.get("price_list") != price_list_name:
        return False
    if row.get("uom") != uom or row.get("currency") != currency:
        return False
    start = _day(row.get("valid_from"))
    if start is None or start > today:
        return False
    if row.get("valid_upto") not in (None, ""):
        closed = _day(row.get("valid_upto"))
        if closed is None or closed < today:
            return False
    return all(row.get(field) in (None, "") for field in _CONDITIONAL_PRICE_FIELDS)


class Catalogue:
    """One request's permissioned view of the catalogue."""

    def __init__(self, gateway):
        self.gateway = gateway
        self.frappe = gateway.frappe

    # -- shared checks -------------------------------------------------
    def _require_scope(self):
        if not discovery_available(self.gateway):
            self.gateway.deny()

    def _readable_doc(self, doctype, name, fields):
        if not is_wire_safe_text(name):
            return None
        try:
            doc = self.frappe.get_doc(doctype, name)
        except Exception:
            return None
        if getattr(doc, "name", None) != name:
            return None
        if self.gateway.native_doctype_can_read(doctype, name) is not True:
            return None
        if not _fields_visible(self.gateway, doctype, fields):
            return None
        return doc

    # -- native batches ------------------------------------------------
    def _template_batch(self, limit, offset):
        try:
            rows = self.frappe.get_list(
                TEMPLATE_DOCTYPE,
                filters={},
                fields=["name", *_TEMPLATE_FIELDS],
                order_by="name asc",
                limit_start=offset,
                limit_page_length=limit,
            )
        except Exception as exc:
            raise CatalogueUnavailable() from exc
        if not isinstance(rows, (list, tuple)) or any(
            not isinstance(row, dict) for row in rows
        ):
            raise CatalogueUnavailable()
        return list(rows)

    def _readable_items(self, names):
        names = sorted(
            {name for name in names if isinstance(name, str) and is_wire_safe_text(name)}
        )
        if not names:
            return {}
        try:
            rows = self.frappe.get_list(
                ITEM_DOCTYPE,
                filters={"name": ("in", names)},
                fields=["name", *_ITEM_FIELDS],
                order_by="name asc",
                limit_page_length=len(names) + 1,
            )
        except Exception as exc:
            raise CatalogueUnavailable() from exc
        if not isinstance(rows, (list, tuple)) or len(rows) > len(names):
            raise CatalogueUnavailable()
        items = {}
        for row in rows:
            if not isinstance(row, dict):
                raise CatalogueUnavailable()
            name = row.get("name")
            if not is_wire_safe_text(name) or name in items:
                raise CatalogueUnavailable()
            items[name] = row
        return items

    # -- eligibility ---------------------------------------------------
    def _project(self, rows):
        if not rows:
            return []
        items = self._readable_items([row.get("item") for row in rows])
        projected = []
        for row in rows:
            if row.get("lab_test_template_type") != SUPPORTED_TEMPLATE_TYPE:
                continue
            if not row.get("is_billable") or row.get("link_existing_item"):
                continue
            name = row.get("name")
            code = row.get("lab_test_code")
            item_name = row.get("item")
            if not (
                is_wire_safe_text(name)
                and is_wire_safe_text(code)
                and is_wire_safe_text(item_name)
            ):
                continue
            item = items.get(item_name)
            if item is None or item.get("item_code") != code:
                continue
            if item.get("is_stock_item") or not item.get("is_sales_item"):
                continue
            if self.gateway.native_doctype_can_read(TEMPLATE_DOCTYPE, name) is not True:
                continue
            if self.gateway.native_doctype_can_read(ITEM_DOCTYPE, item_name) is not True:
                continue
            projected.append({"name": name, "itemCode": code})
        return projected

    # -- search --------------------------------------------------------
    def search(self, query, page):
        """Return one stable page of authorized, supported matches."""

        self._require_scope()
        start = (page - 1) * PAGE_SIZE
        end = start + PAGE_SIZE
        needle = query.casefold()
        verified = []
        seen = set()
        offset = 0
        more_unknown = False
        while offset < MAX_SCAN and len(verified) <= end:
            limit = min(SCAN_BATCH, MAX_SCAN - offset)
            rows = self._template_batch(limit, offset)
            if len(rows) > limit:
                raise CatalogueUnavailable()
            for entry in self._project(
                [row for row in rows if _text_matches(row, needle)]
            ):
                if entry["name"] in seen:
                    continue
                seen.add(entry["name"])
                verified.append(entry)
            offset += len(rows)
            if len(rows) < limit:
                more_unknown = False
                break
            more_unknown = True
        if more_unknown and len(verified) <= end:
            # The scan cap was reached before the page window was resolved:
            # report unavailability rather than a misleading partial page.
            raise CatalogueUnavailable()
        return {"items": verified[start:end], "hasNext": len(verified) > end}

    # -- detail --------------------------------------------------------
    def detail(self, name):
        """Return the current detail, or ``None`` for an opaque denial."""

        self._require_scope()
        doc = self._readable_doc(TEMPLATE_DOCTYPE, name, _TEMPLATE_FIELDS)
        if doc is None:
            return None
        if getattr(doc, "lab_test_template_type", None) != SUPPORTED_TEMPLATE_TYPE:
            return None
        if not getattr(doc, "is_billable", 0) or getattr(doc, "link_existing_item", 0):
            return None
        code = getattr(doc, "lab_test_code", None)
        item_name = getattr(doc, "item", None)
        department = getattr(doc, "department", None)
        if not (
            is_wire_safe_text(code)
            and is_wire_safe_text(item_name)
            and _optional_text(department)
        ):
            return None
        if department and (
            self.gateway.native_doctype_can_read(DEPARTMENT_DOCTYPE, department) is not True
        ):
            return None
        item = self._readable_doc(ITEM_DOCTYPE, item_name, _ITEM_FIELDS)
        if item is None:
            return None
        if (
            getattr(item, "item_code", None) != code
            or getattr(item, "is_stock_item", 1)
            or not getattr(item, "is_sales_item", 0)
        ):
            return None
        return {
            "name": doc.name,
            "itemCode": code,
            "department": department,
            "disabled": bool(
                getattr(doc, "disabled", 0) or getattr(item, "disabled", 0)
            ),
            "referencePrice": self._reference_price(item),
        }

    # -- pricing -------------------------------------------------------
    def _reference_price(self, item):
        """Verified unique effective selling price, or ``None``."""

        if not _fields_visible(self.gateway, PRICE_DOCTYPE, _PRICE_FIELDS):
            return None
        try:
            price_list_name = self.frappe.db.get_single_value(
                "Selling Settings", "selling_price_list"
            )
        except Exception:
            return None
        if not is_wire_safe_text(price_list_name):
            return None
        price_list = self._readable_price_list(price_list_name)
        if price_list is None:
            return None
        currency = price_list.get("currency")
        if not is_wire_safe_text(currency):
            return None
        item_name = getattr(item, "name", None)
        uom = getattr(item, "stock_uom", None)
        if not is_wire_safe_text(item_name) or not is_wire_safe_text(uom):
            return None
        try:
            today = str(self.frappe.utils.nowdate())
        except Exception:
            return None
        if _day(today) is None:
            return None
        rows = self._effective_price_rows(item_name, price_list_name, uom, today)
        if rows is None:
            return None
        effective = [
            row for row in rows
            if _price_row_effective(row, item_name, price_list_name, currency, uom, today)
        ]
        if len(effective) != 1:
            return None
        amount = _amount(effective[0].get("price_list_rate"))
        if amount is None:
            return None
        return {"amount": amount, "currency": currency}

    def _readable_price_list(self, name):
        if not _fields_visible(self.gateway, PRICE_LIST_DOCTYPE, _PRICE_LIST_READ_FIELDS):
            return None
        try:
            rows = self.frappe.get_list(
                PRICE_LIST_DOCTYPE,
                filters={"name": name},
                fields=list(_PRICE_LIST_FIELDS),
                order_by="name asc",
                limit_page_length=2,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)) or len(rows) != 1:
            return None
        row = rows[0]
        if not isinstance(row, dict) or row.get("name") != name:
            return None
        if not row.get("selling") or not row.get("enabled"):
            return None
        return row

    def _effective_price_rows(self, item_name, price_list_name, uom, today):
        try:
            rows = self.frappe.get_list(
                PRICE_DOCTYPE,
                filters={
                    "item_code": item_name,
                    "price_list": price_list_name,
                    "uom": uom,
                    "selling": 1,
                    "docstatus": ("!=", 2),
                    "valid_from": ("<=", today),
                },
                or_filters=[
                    ["valid_upto", "is", "not set"],
                    ["valid_upto", ">=", today],
                ],
                fields=["name", *_PRICE_FIELDS],
                order_by="name asc",
                limit_page_length=2,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)) or len(rows) > 2:
            return None
        if any(not isinstance(row, dict) for row in rows):
            return None
        return list(rows)
