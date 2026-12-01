"""Item-bound native Batch master lookup, creation and deletion.

This is the master surface behind the receipt lot picker's **Create lot** and
**Delete lot record** actions. It is not a warehouse stock report: quantities,
balances, batches in a destination warehouse and unrelated stock facts are
deliberately absent, and no store receives a stock write here.

Reads and writes are bound to one selected item. Every Batch/Item document and
its field visibility is checked through the caller's own native permissions;
masked or permlevel-hidden identity or expiry data makes that lot ineligible
instead of being guessed. Optional display fields (manufacture date, disabled)
degrade to ``null`` and never remove an otherwise eligible lot.

Creation requires an explicit native ``batch_id``. Automatic native naming is
gated because a lost response cannot be reconciled safely without a durable
request key. After a lost response, read the exact ID with ``lot_detail``;
verify the Item and dates rather than repeating creation. A readable exact
collision returns ``409 OPERATION_CONFLICT``, not an implicit reuse. Explicit
creation requires unrestricted Batch and Item read and supported metadata.

Deletion always runs the installed normal document delete with ``force=False``
and ``ignore_missing=False``, so native DELETE permission, links and controller
checks apply (permission bypass is never passed and defaults stay in force).
Nothing is forced, no link or permission is ignored, and no Batch is deleted as
a side effect of removing a receipt allocation. A missing master and an
unreadable master both deny; a readable master with a changed version is stale.

Master writes are off by default. The enrolled site's private site config may
set ``clinic_ui_receipt_batch_create_enabled`` to JSON ``true`` for create only.
``clinic_ui_receipt_batch_master_write_enabled`` set to JSON ``true`` still
enables both create and delete. Neither flag grants native permission.
"""

import datetime
import hashlib
import json
import re

from clinic_ui.core import write_fence
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import common, production_read

BATCH = "Batch"
ITEM = "Item"
PAGE_SIZE = 25
HTTP_CONFLICT = 409
STALE_CODE = "STALE_VERSION"
CONFLICT_CODE = "OPERATION_CONFLICT"
WRITE_ENABLED_KEY = "clinic_ui_receipt_batch_master_write_enabled"
CREATE_ENABLED_KEY = "clinic_ui_receipt_batch_create_enabled"
MAX_IDENTIFIER_LENGTH = 140

LIST_KEYS = frozenset({"item", "query", "offset"})
CREATE_KEYS = frozenset({"item", "batch_id", "expiry_date", "manufacturing_date"})
DELETE_KEYS = frozenset({"name", "item", "version"})
# Required to identify and offer a lot safely; a hidden one makes the row or
# detail ineligible. Optional fields are returned as ``null`` when withheld.
REQUIRED_FIELDS = ("batch_id", "item", "expiry_date")
OPTIONAL_FIELDS = ("manufacturing_date", "disabled")
ITEM_FACT_FIELDS = ("has_batch_no", "create_new_batch", "has_expiry_date", "shelf_life_in_days")
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
VERSION_PATTERN = re.compile(r"[0-9a-f]{64}")


def _authorize(gateway, csrf_token, *, write=False):
    common.begin(gateway)
    result = production_read.authorize_if_selected(
        gateway, ("PHA",), begun=True, strict_selection=True,
    )
    if result is None or not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    frappe = gateway.frappe
    _, view, _ = result
    if not frappe.has_permission(BATCH, ptype="read", ignore_share_permissions=True):
        gateway.deny()
    writable_actor = view.user != write_fence.LATCH_ACTOR
    write_enabled = writable_actor and gateway.setting(WRITE_ENABLED_KEY) is True
    if write and not write_enabled:
        gateway.deny()
    create_enabled = write_enabled or (writable_actor and gateway.setting(CREATE_ENABLED_KEY) is True)
    return frappe, write_enabled, create_enabled


def _text(value):
    # Zod's string length counts UTF-16 code units, not Python code points.
    # The shared wire rule rejects surrogate code points before encoding.
    return (is_wire_safe_text(value, MAX_IDENTIFIER_LENGTH)
            and len(value.encode("utf-16-le")) // 2 <= MAX_IDENTIFIER_LENGTH)


def _date(value):
    if value is None:
        return None
    if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value):
        return None
    try:
        return value if datetime.date.fromisoformat(value).isoformat() == value else None
    except ValueError:
        return None


def _masked_fields(meta):
    return {df.fieldname for df in meta.get_masked_fields(parenttype=None)}


def _visible_fields(meta, fields, access):
    masked = _masked_fields(meta)
    visible = set()
    for field in fields:
        df = meta.get_field(field)
        if field in masked or df is None:
            continue
        if not df.permlevel or df.permlevel in access:
            visible.add(field)
    return visible


def _require_visibility(gateway, doc, fields):
    access = doc.get_permlevel_access("read")
    if not set(fields).issubset(_visible_fields(doc.meta, fields, access)):
        gateway.deny()


def _permission(frappe, doctype, doc, ptype):
    return (frappe.has_permission(doctype, ptype=ptype, doc=doc, ignore_share_permissions=True)
            and frappe.permissions.has_user_permission(doc, user=frappe.session.user, ptype=ptype))


def _require_permission(gateway, doc, ptype):
    if not _permission(gateway.frappe, BATCH, doc, ptype):
        gateway.deny()


def _version(doc):
    # Frappe supplies modified as a system column, not a Batch DocField.
    # Use it only for the opaque version; never expose the timestamp.
    modified = doc.get("modified")
    if not modified:
        return None
    return hashlib.sha256(json.dumps(
        [doc.get("name"), str(modified)], separators=(",", ":"),
    ).encode()).hexdigest()


def _project(doc):
    meta = doc.meta
    access = doc.get_permlevel_access("read")
    visible = _visible_fields(meta, (*REQUIRED_FIELDS, *OPTIONAL_FIELDS), access)
    if not set(REQUIRED_FIELDS).issubset(visible):
        return None
    batch_id, item = doc.get("batch_id"), doc.get("item")
    name = doc.get("name")
    if not all(_text(value) for value in (name, batch_id, item)):
        return None
    version = _version(doc)
    if version is None:
        return None
    if batch_id != name:
        # Native autoname is ``field:batch_id``; a divergent name is not this lot.
        return None
    expiry = doc.get("expiry_date")
    if expiry not in (None, "") and not _date(str(expiry)):
        return None
    manufacturing = doc.get("manufacturing_date")
    row = {
        "name": name,
        "batch_id": batch_id,
        "item": item,
        "expiry_date": str(expiry) if expiry else None,
        "manufacturing_date": (
            _date(str(manufacturing)) if "manufacturing_date" in visible else None
        ),
        "disabled": (
            bool(doc.get("disabled")) if "disabled" in visible and doc.get("disabled") in (0, 1)
            else None
        ),
        "version": version,
    }
    return row


def _readable_batch(frappe, name):
    try:
        doc = frappe.get_doc(BATCH, name)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        return None
    if not _permission(frappe, BATCH, doc, "read") or doc.get("name") != name:
        return None
    return doc


def _named_doc(gateway, doctype, name, *, lock=False):
    frappe = gateway.frappe
    if not _text(name):
        gateway.deny()
    try:
        rows = frappe.get_list(doctype, filters={"name": name}, fields=["name"], limit_page_length=2)
        if not any(row.get("name") == name for row in rows):
            gateway.deny()
        doc = frappe.get_doc(doctype, name, for_update=lock)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        gateway.deny()
    if not _permission(frappe, doctype, doc, "read") or doc.get("name") != name:
        gateway.deny()
    return doc


def _item_facts(gateway, item):
    frappe = gateway.frappe
    if not _text(item):
        frappe.throw("Invalid lot item.", frappe.ValidationError)
    doc = _named_doc(gateway, ITEM, item)
    visible = _visible_fields(
        doc.meta, ITEM_FACT_FIELDS, doc.get_permlevel_access("read"),
    )
    if "has_batch_no" not in visible:
        gateway.deny()
    has_batch_no = bool(doc.get("has_batch_no"))
    # Without a readable naming setting, treat it as automatic (unsupported).
    naming = (
        "manual" if "create_new_batch" in visible and not doc.get("create_new_batch")
        else "automatic"
    )
    shelf_life = doc.get("shelf_life_in_days")
    if type(shelf_life) is not int or shelf_life < 0:
        shelf_life = None
    return {
        "name": item,
        "has_batch_no": has_batch_no,
        "has_expiry_date": (
            bool(doc.get("has_expiry_date")) if "has_expiry_date" in visible else None
        ),
        "shelf_life_in_days": shelf_life if "shelf_life_in_days" in visible else None,
        "naming": naming,
    }


def _unrestricted_read(frappe, doctype, meta, permissions):
    if not frappe.has_permission(doctype, ptype="read", ignore_share_permissions=True):
        return False
    role = frappe.permissions.get_role_permissions(meta, user=frappe.session.user, is_owner=False)
    if not role.get("read") or "read" in role.get("if_owner", {}):
        return False
    if any(rules and frappe.permissions.get_allowed_docs_for_doctype(rules, doctype)
           for rules in permissions.values()):
        return False
    for hook in ("has_permission", "permission_query_conditions", "override_doctype_class", "extend_doctype_class"):
        entries = frappe.get_hooks(hook, default={})
        if not isinstance(entries, dict) or entries.get(doctype) or entries.get("*"):
            return False
    return not frappe.db.exists("Server Script", {
        "reference_doctype": doctype, "script_type": "Permission Query", "disabled": 0,
    })


def _unrestricted_create(frappe):
    # Native Batch ID is globally unique; a collision on another Item can be
    # safely reported only when both Batch and linked Item have unrestricted read.
    if not frappe.has_permission(BATCH, ptype="create", ignore_share_permissions=True):
        return False
    permissions = frappe.permissions.get_user_permissions(frappe.session.user)
    meta = frappe.get_meta(BATCH)
    return (_unrestricted_read(frappe, BATCH, meta, permissions)
            and _unrestricted_read(frappe, ITEM, frappe.get_meta(ITEM), permissions)
            and meta.autoname == "field:batch_id"
            and not frappe.db.exists("Document Naming Rule", {"document_type": BATCH, "disabled": 0}))


def _create_fields(doc, fields):
    meta = doc.meta
    visible = _visible_fields(meta, fields, doc.get_permlevel_access("read"))
    write_levels = doc.get_permlevel_access("write")
    return all(field in visible and (
        not (df := meta.get_field(field)).get("read_only")
        and not df.get("hidden") and (not df.permlevel or df.permlevel in write_levels)
    ) for field in fields)


def _creation_policy_available(facts):
    return (facts["has_batch_no"] and facts["naming"] == "manual"
            and facts["has_expiry_date"] is not None and facts["shelf_life_in_days"] is not None)


def _can_create(frappe, facts, draft, *, manufacturing=False):
    fields = REQUIRED_FIELDS + (("manufacturing_date",) if manufacturing or facts["shelf_life_in_days"] else ())
    return (_creation_policy_available(facts)
            and _unrestricted_create(frappe)
            and _create_fields(draft, fields)
            and "disabled" in _visible_fields(draft.meta, ("disabled",), draft.get_permlevel_access("read"))
            and all(_permission(frappe, BATCH, draft, ptype) for ptype in ("read", "create")))


def lots(gateway, payload, csrf_token):
    frappe, _, create_enabled = _authorize(gateway, csrf_token)
    offset, query = payload.get("offset", 0), payload.get("query", "")
    if (set(payload) - LIST_KEYS or type(offset) is not int or offset < 0 or offset % PAGE_SIZE
            or not isinstance(query, str) or len(query.strip()) > 140):
        frappe.throw("Invalid lot list fields.", frappe.ValidationError)
    query = query.strip()
    facts = _item_facts(gateway, payload.get("item"))
    facts["can_create"] = bool(
        create_enabled and _creation_policy_available(facts)
        and _can_create(frappe, facts, frappe.get_doc({"doctype": BATCH, "item": facts["name"]}))
    )
    if not facts["has_batch_no"]:
        return {"item": facts, "rows": [], "next_offset": None}
    candidates = frappe.get_list(
        BATCH, filters={"item": facts["name"]}, fields=["name"],
        order_by="modified desc, name desc", limit_start=offset, limit_page_length=PAGE_SIZE + 1,
    )
    search = query.casefold()
    rows = []
    for candidate in candidates[:PAGE_SIZE]:
        name = candidate.get("name") if hasattr(candidate, "get") else None
        if not _text(name):
            continue
        doc = _readable_batch(frappe, name)
        if doc is None or doc.get("item") != facts["name"]:
            continue
        row = _project(doc)
        if row is None:
            continue
        if search and search not in row["batch_id"].casefold():
            continue
        rows.append(row)
    return {
        "item": facts,
        "rows": rows,
        "next_offset": offset + PAGE_SIZE if len(candidates) > PAGE_SIZE else None,
    }


def lot_detail(gateway, payload, csrf_token):
    frappe, write_enabled, _ = _authorize(gateway, csrf_token)
    name = payload.get("name")
    if set(payload) != {"name"} or not _text(name):
        frappe.throw("Invalid lot identity.", frappe.ValidationError)
    return _detail(gateway, _named_doc(gateway, BATCH, name), write_enabled)


def _detail(gateway, doc, write_enabled):
    frappe = gateway.frappe
    row = _project(doc)
    if row is None:
        gateway.deny()
    _named_doc(gateway, ITEM, row["item"])
    return {
        "batch": row,
        "version": row["version"],
        "can_delete": bool(write_enabled and _permission(frappe, BATCH, doc, "delete")),
    }


def _rollback(gateway):
    # Nonthrowing unsafe requests (including a 409) can still commit in Frappe.
    gateway.suppress_traceback()
    gateway.rollback()
    gateway.suppress_traceback()


def _collision(gateway, batch_id):
    doc = _named_doc(gateway, BATCH, batch_id)
    row = _project(doc)
    if row is None:
        gateway.deny()
    _named_doc(gateway, ITEM, row["item"])
    return gateway.respond_write(HTTP_CONFLICT, {"code": CONFLICT_CODE})


def create_lot(gateway, payload, csrf_token):
    frappe, write_enabled, create_enabled = _authorize(gateway, csrf_token)
    if not create_enabled:
        gateway.deny()
    if set(payload) - CREATE_KEYS:
        frappe.throw("Invalid lot create fields.", frappe.ValidationError)
    item, batch_id = payload.get("item"), payload.get("batch_id")
    expiry, manufacturing = payload.get("expiry_date"), payload.get("manufacturing_date")
    if (not _text(item) or not _text(batch_id)
            or (expiry is not None and not _date(expiry))
            or (manufacturing is not None and not _date(manufacturing))):
        frappe.throw("Invalid lot create fields.", frappe.ValidationError)
    facts = _item_facts(gateway, item)
    if not facts["has_batch_no"]:
        frappe.throw("The selected item cannot have a lot.", frappe.ValidationError)
    if facts["naming"] != "manual":
        # Automatic native naming cannot be reconciled after a lost response;
        # gate it instead of risking a duplicate Batch master.
        frappe.throw("Automatic lot naming is not supported on this screen.", frappe.ValidationError)
    values = {"doctype": BATCH, "item": item, "batch_id": batch_id}
    if expiry is not None:
        values["expiry_date"] = expiry
    if manufacturing is not None:
        values["manufacturing_date"] = manufacturing
    doc = frappe.get_doc(values)
    if not _can_create(frappe, facts, doc, manufacturing=manufacturing is not None):
        gateway.deny()
    if frappe.db.exists(BATCH, batch_id):
        return _collision(gateway, batch_id)
    try:
        doc = gateway.insert_batch_master(doc)
    except frappe.DuplicateEntryError:
        _rollback(gateway)
        return _collision(gateway, batch_id)
    except frappe.ValidationError:
        _rollback(gateway)
        frappe.throw("The native lot is invalid.", frappe.ValidationError)
    except Exception:
        _rollback(gateway)
        raise RuntimeError("Native lot creation unavailable") from None
    try:
        if doc.get("name") != batch_id:
            frappe.throw("The native lot result is unavailable.", frappe.ValidationError)
        saved = _named_doc(gateway, BATCH, batch_id, lock=True)
        result = _detail(gateway, saved, write_enabled)
        row = result["batch"]
        if (row["batch_id"] != batch_id or row["item"] != item or row["disabled"] is not False
                or (expiry is not None and row["expiry_date"] != expiry)
                or (manufacturing is not None and row["manufacturing_date"] != manufacturing)):
            frappe.throw("The native lot result is unavailable.", frappe.ValidationError)
        return result
    except Exception:
        _rollback(gateway)
        raise


def delete_lot(gateway, payload, csrf_token):
    frappe, _, _ = _authorize(gateway, csrf_token, write=True)
    name, item, version = payload.get("name"), payload.get("item"), payload.get("version")
    if (set(payload) != DELETE_KEYS or not _text(name) or not _text(item)
            or not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version)):
        frappe.throw("Invalid lot delete fields.", frappe.ValidationError)
    _named_doc(gateway, ITEM, item)
    doc = _named_doc(gateway, BATCH, name, lock=True)
    _require_visibility(gateway, doc, REQUIRED_FIELDS)
    _require_permission(gateway, doc, "delete")
    _named_doc(gateway, ITEM, doc.get("item"))
    if doc.get("batch_id") != name or doc.get("item") != item:
        return gateway.respond_write(HTTP_CONFLICT, {"code": CONFLICT_CODE})
    if _version(doc) != version:
        return gateway.respond_write(HTTP_CONFLICT, {"code": STALE_CODE})
    try:
        frappe.delete_doc(
            BATCH, name, force=False, ignore_missing=False,
        )
    except frappe.LinkExistsError:
        _rollback(gateway)
        return gateway.respond_write(HTTP_CONFLICT, {"code": CONFLICT_CODE})
    except frappe.DoesNotExistError:
        _rollback(gateway)
        return gateway.respond_write(HTTP_CONFLICT, {"code": STALE_CODE})
    except Exception:
        _rollback(gateway)
        raise RuntimeError("Native lot deletion unavailable") from None
    try:
        if frappe.db.exists(BATCH, name):
            frappe.throw("The lot delete is incomplete.", frappe.ValidationError)
    except Exception:
        _rollback(gateway)
        raise
    return {"deleted": True, "name": name}
