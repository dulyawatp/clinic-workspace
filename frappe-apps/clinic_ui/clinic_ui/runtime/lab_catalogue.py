"""Read-only external Lab catalogue: discovery, literal search and detail.

Everything here reads through the installed framework with the caller's own
permissions. There is no write, retry, cache, raw SQL or fallback to another
Item, price list, currency or unit.

Authority is re-established on every request through
``lab_catalogue_access``: cached versus fresh stored roles, one proven company,
and two independent Meta snapshots for every projected field (definitions,
permlevels, masks, non-owner-conditional read grants). A document is only loaded
after its native *list* membership has been proven, and the earlier list filter
is never authority.

A record is catalogued when it is a billable ``No Result`` template whose linked
Item exists, is readable, matches the template code and is a non-stock sales
Item. ``link_existing_item`` is a provenance hint, not a configuration
requirement, so an otherwise supported linked Item is included.

Pricing is optional: a missing or refused price authority keeps the authorized
master detail and reports ``null``. A price is reported only when the complete
active selling price population is provable for the current native date, the
configured selling list, its currency, the Item's stock unit and the visible
``UOM``/``Currency`` references: the raw candidate count, the rows this user can
list, and every row's document read must agree on exactly one effective row.
Anything overlapping, expired, differently scoped, hidden by permission,
unreadable or unprovable yields ``None`` rather than an invented amount or
currency.

Absent or forbidden records are one opaque denial; a mandatory native lookup
that fails transiently is a sanitized ``UNAVAILABLE``.
"""

import math
import re
from decimal import Decimal

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import lab_catalogue_access as access

TEMPLATE_DOCTYPE = access.TEMPLATE_DOCTYPE
ITEM_DOCTYPE = access.ITEM_DOCTYPE
PRICE_DOCTYPE = access.PRICE_DOCTYPE
PRICE_LIST_DOCTYPE = access.PRICE_LIST_DOCTYPE
DEPARTMENT_DOCTYPE = access.DEPARTMENT_DOCTYPE
UOM_DOCTYPE = access.UOM_DOCTYPE
CURRENCY_DOCTYPE = access.CURRENCY_DOCTYPE
SETTINGS_DOCTYPE = access.SETTINGS_DOCTYPE

SUPPORTED_TEMPLATE_TYPE = access.SUPPORTED_TEMPLATE_TYPE

_TEMPLATE_FIELDS = access.TEMPLATE_FIELDS
_ITEM_FIELDS = access.ITEM_FIELDS
_PRICE_FIELDS = access.PRICE_FIELDS
_PRICE_LIST_FIELDS = access.PRICE_LIST_FIELDS

PAGE_SIZE = 20
SCAN_BATCH = 100
MAX_SCAN = 1000

_CONDITIONAL_PRICE_FIELDS = ("customer", "supplier", "batch_no", "packing_unit")
# Pinned ``is not set`` treats numeric zero as empty on numeric fields only.
# That the installed ``packing_unit`` is really a numeric column with no
# non-zero default remains a deployment gate (see the task report).
_CONDITIONAL_NUMERIC_FIELDS = ("packing_unit",)
_MAX_AMOUNT = 10**12
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class CatalogueUnavailable(Exception):
    """The bounded read could not prove a complete, trustworthy page."""


def _day(value):
    text = str(value)[:10] if value not in (None, "") else ""
    return text if _DAY.fullmatch(text) else None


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


def _flag(value):
    """A native 0/1 (or False/True) as a bool; anything else is unproven."""

    if value is True or value is False:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    return None


def _unscoped(row, field):
    """True only for a proven-unset conditional field.

    ``None`` and the empty string are unset for every field; the pinned
    ``IS_SET_EMPTY_VALUES`` also counts numeric zero as unset on numeric fields,
    so only ``packing_unit`` accepts an explicit zero. Links (customer,
    supplier, batch_no) never do.
    """

    value = row.get(field)
    if value is None or value == "":
        return True
    return (
        field in _CONDITIONAL_NUMERIC_FIELDS
        and type(value) in (int, float)
        and not isinstance(value, bool)
        and value == 0
    )


def _text_matches(row, needle):
    for field in ("lab_test_name", "lab_test_code"):
        value = row.get(field)
        if isinstance(value, str) and needle in value.casefold():
            return True
    return False


def _price_row_effective(row, item_name, price_list_name, currency, uom, today):
    # A missing projected key is never treated as an unset value.
    if any(field not in row for field in _PRICE_FIELDS):
        return False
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
    return all(_unscoped(row, field) for field in _CONDITIONAL_PRICE_FIELDS)


def discovery_available(gateway):
    """Server-side discovery for the session bootstrap; never raises.

    Affirmative means current roles, one exact company and the master documents
    and fields are all proven. Pricing and write capability are deliberately
    excluded: the master lookup still works with an unavailable reference price.
    It does not require a named role or a feature switch, and a failed probe
    advertises nothing.
    """

    try:
        return access.master_scope(gateway) is True
    except Exception:
        return False


def _non_stock_sales(item):
    """True only with explicit non-stock and sales evidence on the linked Item."""

    return (
        _flag(item.get("is_stock_item")) is False
        and _flag(item.get("is_sales_item")) is True
    )


class Catalogue:
    """One request's permissioned view of the catalogue."""

    def __init__(self, gateway):
        self.gateway = gateway
        self.frappe = gateway.frappe

    # -- shared checks -------------------------------------------------
    def _require_scope(self):
        """Re-establish current authority, or refuse before any lookup."""

        try:
            authorised = access.master_scope(self.gateway)
        except access.LookupUnavailable as exc:
            raise CatalogueUnavailable() from exc
        if not authorised:
            self.gateway.deny()

    def _native_list(self, doctype, **query):
        """Permission-filtered list; ``None`` means this caller cannot list it."""

        try:
            rows = self.frappe.get_list(doctype, **query)
        except self.frappe.PermissionError:
            return None
        except Exception as exc:
            raise CatalogueUnavailable() from exc
        if not isinstance(rows, (list, tuple)):
            raise CatalogueUnavailable()
        return rows

    def _list_proven(self, doctype, name):
        """True only when the caller's own native list proves this exact row."""

        if not is_wire_safe_text(name):
            return False
        rows = self._native_list(
            doctype,
            filters={"name": name},
            fields=["name"],
            order_by="name asc",
            limit_page_length=2,
        )
        if rows is None:
            return False
        return (
            len(rows) == 1
            and isinstance(rows[0], dict)
            and rows[0].get("name") == name
        )

    def _readable_doc(self, doctype, name, fields):
        """List proof, then the document, then its current document/field read."""

        if not self._list_proven(doctype, name):
            return None
        try:
            doc = self.frappe.get_doc(doctype, name)
        except (self.frappe.DoesNotExistError, self.frappe.PermissionError):
            return None
        except Exception as exc:
            raise CatalogueUnavailable() from exc
        if getattr(doc, "name", None) != name:
            return None
        try:
            if access.doctype_readable(self.gateway, doctype) is not True:
                return None
            if access.can_read(self.gateway, doctype, name) is not True:
                return None
            fields_ok = access.fields_current(self.gateway, doctype, fields)
        except access.LookupUnavailable as exc:
            raise CatalogueUnavailable() from exc
        if not fields_ok:
            return None
        return doc

    # -- native batches ------------------------------------------------
    def _template_batch(self, limit, offset):
        rows = self._native_list(
            TEMPLATE_DOCTYPE,
            filters={},
            fields=["name", *_TEMPLATE_FIELDS],
            order_by="name asc",
            limit_start=offset,
            limit_page_length=limit,
        )
        if rows is None:
            self.gateway.deny()
        if len(rows) > limit or any(not isinstance(row, dict) for row in rows):
            raise CatalogueUnavailable()
        return list(rows)

    def _readable_items(self, names):
        names = sorted(
            {name for name in names if isinstance(name, str) and is_wire_safe_text(name)}
        )
        if not names:
            return {}
        rows = self._native_list(
            ITEM_DOCTYPE,
            filters={"name": ("in", names)},
            fields=["name", *_ITEM_FIELDS],
            order_by="name asc",
            limit_page_length=len(names) + 1,
        )
        if rows is None:
            self.gateway.deny()
        if len(rows) > len(names):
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
            if _flag(row.get("is_billable")) is not True:
                continue
            name = row.get("name")
            code = row.get("lab_test_code")
            item_name = row.get("item")
            if not (
                is_wire_safe_text(name)
                and row.get("lab_test_name") == name
                and is_wire_safe_text(code)
                and is_wire_safe_text(item_name)
            ):
                continue
            item = items.get(item_name)
            if item is None or item.get("item_code") != code:
                continue
            if not _non_stock_sales(item):
                continue
            if access.can_read(self.gateway, TEMPLATE_DOCTYPE, name) is not True:
                continue
            if access.can_read(self.gateway, ITEM_DOCTYPE, item_name) is not True:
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
        if getattr(doc, "lab_test_name", None) != name:
            return None
        if getattr(doc, "lab_test_template_type", None) != SUPPORTED_TEMPLATE_TYPE:
            return None
        if _flag(getattr(doc, "is_billable", None)) is not True:
            return None
        code = getattr(doc, "lab_test_code", None)
        item_name = getattr(doc, "item", None)
        department = getattr(doc, "department", None)
        if not (
            is_wire_safe_text(code)
            and is_wire_safe_text(item_name)
            and isinstance(department, str)
            and department == department.strip()
            and len(department) <= 140
            and not any(ord(char) < 32 or ord(char) == 127 for char in department)
        ):
            return None
        if department and not self._reference_visible(DEPARTMENT_DOCTYPE, department):
            return None
        item = self._readable_doc(ITEM_DOCTYPE, item_name, _ITEM_FIELDS)
        if item is None:
            return None
        if getattr(item, "item_code", None) != code or not (
            _flag(getattr(item, "is_stock_item", None)) is False
            and _flag(getattr(item, "is_sales_item", None)) is True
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
    def _reference_visible(self, doctype, name):
        """List proof plus current document read for one referenced master."""

        try:
            return (
                access.doctype_readable(self.gateway, doctype) is True
                and self._list_proven(doctype, name)
                and access.can_read(self.gateway, doctype, name) is True
            )
        except access.LookupUnavailable as exc:
            raise CatalogueUnavailable() from exc

    def _price_authority(self):
        """True only when the price documents, fields and rules are current.

        Pricing is optional for this surface, so a stale rule on a price-only
        doctype (Price List, UOM, Currency, an Item Price link) removes the
        reference price instead of refusing the authorized master.
        """

        try:
            return (
                access.documents_current(self.gateway, access.PRICE_REQUIREMENTS)
                and access.user_permissions_current(
                    self.gateway, access.PRICE_REQUIREMENTS
                )
            )
        except access.LookupUnavailable:
            return False

    def _reference_price(self, item):
        """Verified unique effective selling price, or ``None``.

        Missing or refused price authority is not an access failure for this
        surface: the authorized master detail is still returned without a price.
        """

        try:
            return self._proof_price(item)
        except (CatalogueUnavailable, access.LookupUnavailable):
            return None

    def _proof_price(self, item):
        if not self._price_authority():
            return None
        try:
            price_list_name = self.frappe.db.get_single_value(
                SETTINGS_DOCTYPE, "selling_price_list"
            )
        except Exception as exc:
            raise access.LookupUnavailable() from exc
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
        if not self._reference_visible(UOM_DOCTYPE, uom):
            return None
        if not self._reference_visible(CURRENCY_DOCTYPE, currency):
            return None
        try:
            today = str(self.frappe.utils.nowdate())
        except Exception as exc:
            raise access.LookupUnavailable() from exc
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
        """List proof, field check, then the document read for one price list."""

        if not self._list_proven(PRICE_LIST_DOCTYPE, name):
            return None
        try:
            fields_ok = access.fields_current(
                self.gateway, PRICE_LIST_DOCTYPE, _PRICE_LIST_FIELDS
            )
        except access.LookupUnavailable as exc:
            raise CatalogueUnavailable() from exc
        if not fields_ok:
            return None
        rows = self._native_list(
            PRICE_LIST_DOCTYPE,
            filters={"name": name},
            fields=["name", *_PRICE_LIST_FIELDS],
            order_by="name asc",
            limit_page_length=2,
        )
        if rows is None or len(rows) != 1:
            return None
        row = rows[0]
        if not isinstance(row, dict) or row.get("name") != name:
            return None
        if not row.get("selling") or not row.get("enabled"):
            return None
        try:
            if access.can_read(self.gateway, PRICE_LIST_DOCTYPE, name) is not True:
                return None
        except access.LookupUnavailable as exc:
            raise CatalogueUnavailable() from exc
        return row

    def _price_candidates(self, item_name, price_list_name, uom, today):
        """Exact, ordered predicates shared by the native list and the counts.

        ``frappe.get_list`` runs with ``db_query_compat`` (pinned
        ``model/qb_query.py``), which coalesces a nullable date column so a NULL
        ``valid_from`` can satisfy ``<= today``; ``frappe.db.count`` does not.
        The explicit ``valid_from is set`` predicate makes both sides exclude
        NULL identically, so a count/list disagreement can only mean a real
        difference in what this caller may see.
        """

        filters = [
            ["item_code", "=", item_name],
            ["price_list", "=", price_list_name],
            ["uom", "=", uom],
            ["selling", "=", 1],
            ["docstatus", "!=", 2],
            ["valid_from", "is", "set"],
            ["valid_from", "<=", today],
        ]
        for field in _CONDITIONAL_PRICE_FIELDS:
            filters.append([field, "is", "not set"])
        return filters

    def _effective_price_rows(self, item_name, price_list_name, uom, today):
        """Return the one provably complete, readable effective price row.

        The raw active population must be exactly one row and must equal the
        rows this user can list: a hidden active row, a NULL-start row that only
        the native list coerces into range, or any other count/list difference
        makes the price unprovable. Conditional scope is filtered natively, so a
        generic + customer + generic set can never look unique.
        """

        filters = self._price_candidates(item_name, price_list_name, uom, today)
        try:
            rows = self.frappe.get_list(
                PRICE_DOCTYPE,
                filters=filters,
                or_filters=[
                    ["valid_upto", "is", "not set"],
                    ["valid_upto", ">=", today],
                ],
                fields=["name", *_PRICE_FIELDS],
                order_by="name asc",
                limit_page_length=2,
            )
        except self.frappe.PermissionError:
            return None
        except Exception as exc:
            raise CatalogueUnavailable() from exc
        if (
            not isinstance(rows, (list, tuple))
            or len(rows) > 2
            or any(not isinstance(row, dict) for row in rows)
        ):
            raise CatalogueUnavailable()
        try:
            active = self.frappe.db.count(PRICE_DOCTYPE, filters)
            expired = self.frappe.db.count(
                PRICE_DOCTYPE, [*filters, ["valid_upto", "<", today]]
            )
        except Exception as exc:
            raise CatalogueUnavailable() from exc
        if type(active) is not int or type(expired) is not int:
            raise CatalogueUnavailable()
        if active - expired != 1 or len(rows) != 1:
            return None
        row = rows[0]
        if set(row) != {"name", *_PRICE_FIELDS}:
            return None
        if not is_wire_safe_text(row.get("name")):
            return None
        try:
            if access.can_read(self.gateway, PRICE_DOCTYPE, row["name"]) is not True:
                return None
        except access.LookupUnavailable as exc:
            raise CatalogueUnavailable() from exc
        return [row]
