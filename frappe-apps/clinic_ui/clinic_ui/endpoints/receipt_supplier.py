"""Select receipt Suppliers and create ordinary name-keyed ERPNext Suppliers."""

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import purchase_receipt_browse
from clinic_ui.endpoints import purchase_receipts as receipts
from clinic_ui.runtime import purchase_receipts as native

SUPPLIER = "Supplier"
MAX_TEXT = 140
MAX_PAGE_SIZE = 25
INPUTS = {"supplier_name": "Data", "supplier_type": "Select"}
DEFAULT_FIELDS = {*INPUTS, "supplier_group"}
INERT_DEFAULTS = {"naming_series": "SUP-.YYYY.-", "hold_type": "All"}
STANDARD_ZERO_CHECKS = {
    "is_transporter", "is_internal_supplier", "disabled", "warn_rfqs", "warn_pos",
    "prevent_rfqs", "prevent_pos", "on_hold", "is_frozen",
    "allow_purchase_invoice_creation_without_purchase_order",
    "allow_purchase_invoice_creation_without_purchase_receipt",
}


def _field_access(df, readable, writable):
    # Native Create can supply ordinary permlevel-0 fields without Write.
    return (df.fieldname in readable and not df.get("read_only") and not df.get("hidden")
            and (not df.permlevel or df.fieldname in writable))


def _doc_permission(frappe, doc, ptype):
    return (frappe.has_permission(SUPPLIER, ptype=ptype, doc=doc, ignore_share_permissions=True)
            and frappe.permissions.has_user_permission(doc, user=frappe.session.user, ptype=ptype))


def _receipt_supplier_allowlist(frappe):
    permissions = frappe.permissions.get_user_permissions(frappe.session.user).get(SUPPLIER, [])
    return frappe.permissions.get_allowed_docs_for_doctype(permissions, receipts.RECEIPT) if permissions else []


def bounded_suppliers(frappe, limit, query=None, *, exact=False):
    filters = [[field, "=", value] for field, value in receipts.SUPPLIER_FILTERS.items()]
    allowed = set(_receipt_supplier_allowlist(frappe))
    if allowed:
        # Apply before lookahead so inaccessible names cannot consume the page.
        filters.append(["name", "in", list(allowed)])
    if query is not None:
        # Don't interpret user wildcards. Use exact mode when literal LIKE
        # escaping would depend on the database engine.
        exact = exact or any(char in query for char in "%_\\")
        filters.append(["name", "=", query] if exact else ["name", "like", f"{query}%"])
    try:
        rows = frappe.get_list(
            SUPPLIER, filters=filters, fields=["name"], order_by="name asc",
            limit=1 if exact else limit + 1,
        )
    except frappe.PermissionError:
        return [], False
    if allowed:
        # SQL IN may match a differently cased/accented stale permission.
        # Match the legacy Python membership rule before computing lookahead.
        rows = [row for row in rows if row["name"] in allowed]
    if exact:
        # The database collation may treat different inputs as equal.
        return [row for row in rows if row["name"] == query], False
    return rows[:limit], len(rows) > limit


def _unavailable(gateway):
    gateway.suppress_traceback()
    raise RuntimeError("Receipt Supplier service unavailable")


def _paged_suppliers(frappe, query, offset):
    filters = [[field, "=", value] for field, value in receipts.SUPPLIER_FILTERS.items()]
    allowed = set(_receipt_supplier_allowlist(frappe))
    if allowed:
        filters.append(["name", "in", list(allowed)])
    search = query.casefold()
    suppliers = []
    start = 0
    while True:
        try:
            rows = frappe.get_list(
                SUPPLIER, filters=filters, fields=["name"], order_by="name asc",
                limit_start=start, limit_page_length=MAX_PAGE_SIZE + 1,
            )
        except frappe.PermissionError:
            return [], False
        cache = {}
        for row in rows:
            name = row["name"]
            if allowed and name not in allowed:
                continue
            title = purchase_receipt_browse._supplier_name(frappe, name, cache)
            if not name.casefold().startswith(search) and search not in (title or "").casefold():
                continue
            if offset:
                offset -= 1
                continue
            if len(suppliers) == MAX_PAGE_SIZE:
                return suppliers, True
            suppliers.append({"name": name, "supplier_name": title} if title is not None else {"name": name})
        if len(rows) < MAX_PAGE_SIZE + 1:
            return suppliers, False
        start += len(rows)


def search_suppliers(gateway, payload, csrf_token):
    frappe = receipts._authorize(gateway, csrf_token)
    query = payload.get("query")
    exact = payload.get("exact", False)
    offset = payload.get("offset")
    if (set(payload) - {"query", "exact", "offset"} or not is_wire_safe_text(query, MAX_TEXT)
            or type(exact) is not bool or ("offset" in payload and (
                exact or type(offset) is not int or offset < 0 or offset % MAX_PAGE_SIZE))):
        receipts._invalid(frappe)
    try:
        if offset is None:
            suppliers, has_more = bounded_suppliers(frappe, MAX_PAGE_SIZE, query, exact=exact)
        else:
            suppliers, has_more = _paged_suppliers(frappe, query, offset)
    except Exception:
        pass
    else:
        gateway.suppress_traceback()
        return {"suppliers": suppliers, "has_more": has_more}
    _unavailable(gateway)


def _unrestricted_read(frappe, meta):
    user = frappe.session.user
    role = frappe.permissions.get_role_permissions(meta, user=user, is_owner=False)
    # Frappe reports read=1 even for owner-only list access.
    if not role.get("read") or "read" in role.get("if_owner", {}):
        return False
    # Conservatively reject any permission applicable to Supplier, including
    # link restrictions on records other than the draft we can inspect.
    for rules in frappe.permissions.get_user_permissions(user).values():
        if rules and frappe.permissions.get_allowed_docs_for_doctype(rules, SUPPLIER):
            return False
    for name in ("has_permission", "permission_query_conditions", "override_doctype_class", "extend_doctype_class"):
        hooks = frappe.get_hooks(name, default={})
        if not isinstance(hooks, dict) or hooks.get(SUPPLIER) or hooks.get("*"):
            return False
    return not frappe.db.exists("Server Script", {
        "reference_doctype": SUPPLIER, "script_type": "Permission Query", "disabled": 0,
    })


def _setup(frappe):
    if (not frappe.has_permission(receipts.RECEIPT, ptype="create")
            or not frappe.has_permission(SUPPLIER, ptype="create", ignore_share_permissions=True)
            or not frappe.has_permission(SUPPLIER, ptype="read", ignore_share_permissions=True)):
        return None

    if _receipt_supplier_allowlist(frappe):
        # A new Supplier cannot already be among the user's receipt selections.
        return None

    meta = frappe.get_meta(SUPPLIER)
    if not _unrestricted_read(frappe, meta):
        return None
    # Frappe evaluates enabled Document Naming Rules before Supplier.autoname.
    # The controller's "Supplier Name" branch supplies our native unique key.
    if (frappe.defaults.get_global_default("supp_master_name") != "Supplier Name"
            or meta.autoname != "naming_series:"
            or frappe.db.exists("Document Naming Rule", {"document_type": SUPPLIER, "disabled": 0})):
        return None

    readable = set(meta.get_permitted_fieldnames(permission_type="read")) - receipts._masked_fields(meta)
    writable = set(meta.get_permitted_fieldnames(permission_type="write"))
    for fieldname, fieldtype in INPUTS.items():
        df = meta.get_field(fieldname)
        if not df or df.fieldtype != fieldtype or not _field_access(df, readable, writable):
            return None
    if meta.get_field("supplier_name").options:
        return None
    type_options = meta.get_field("supplier_type").options
    types = type_options.split("\n") if isinstance(type_options, str) else []
    if not types or not all(is_wire_safe_text(value, MAX_TEXT) and not set(value) & {"<", ">"} for value in types):
        return None

    # Use the same session-scoped defaults as Document.insert. Never apply a
    # custom required/defaulted field, or a default that can spawn side records.
    draft = native.supplier_with_defaults(frappe)
    default_type = draft.get("supplier_type")
    if default_type not in types:
        return None
    for df in meta.fields:
        fieldname = df.fieldname
        if fieldname in DEFAULT_FIELDS:
            continue
        if df.get("reqd") or df.get("mandatory_depends_on"):
            return None
        inert = INERT_DEFAULTS.get(fieldname)
        if fieldname in STANDARD_ZERO_CHECKS and df.fieldtype == "Check":
            inert = "0"
        if df.get("default") not in (None, "", inert):
            return None
        value = draft.get(fieldname)
        if value not in (None, "", 0, [], inert):
            return None

    group = meta.get_field("supplier_group")
    group_name = draft.get("supplier_group")
    if group and group.get("mandatory_depends_on"):
        return None
    if group_name:
        if (not receipts._text(group_name) or not group or group.fieldtype != "Link"
                or group.options != "Supplier Group" or not _field_access(group, readable, writable)):
            return None
        rows = frappe.get_list("Supplier Group", filters={"name": group_name, "is_group": 0}, fields=["name"])
        if not any(row["name"] == group_name for row in rows):
            return None
    elif group and group.get("reqd"):
        return None

    if not (_doc_permission(frappe, draft, "create") and _doc_permission(frappe, draft, "read")):
        return None
    return {"supplier_types": types, "default_supplier_type": default_type}, draft


def creation_options(gateway):
    try:
        setup = _setup(gateway.frappe)
        if setup is not None:
            return setup[0]
    except Exception:
        # Discovery must not disable selection of existing receipt suppliers.
        pass
    gateway.suppress_traceback()
    return None


def _selection(frappe, name, title):
    if name != title:
        raise frappe.PermissionError
    try:
        doc = frappe.get_doc(SUPPLIER, name)
    except frappe.DoesNotExistError:
        raise frappe.PermissionError from None
    if (doc.get("name") != name or doc.get("supplier_name") != title
            or not _doc_permission(frappe, doc, "read")):
        raise frappe.PermissionError
    rows, _ = bounded_suppliers(frappe, 1, name, exact=True)
    if not rows:
        raise frappe.PermissionError
    return {"name": doc.get("name"), "supplier_name": doc.get("supplier_name")}


def _write(frappe, draft, title, supplier_type):
    existing = frappe.db.get_value(SUPPLIER, title, "name")
    if existing is not None:
        return {"status": "existing", "supplier": _selection(frappe, existing, title)}
    draft.set("supplier_name", title)
    draft.set("supplier_type", supplier_type)
    try:
        inserted = native.insert_supplier(draft)
        return {"status": "created", "supplier": _selection(frappe, inserted.get("name"), title)}
    except frappe.DuplicateEntryError:
        # Full request rollback clears insert side effects and after-commit
        # callbacks, and permits a fresh read of the winning transaction.
        frappe.db.rollback()
    except Exception:
        frappe.db.rollback()
        raise
    winner = frappe.db.get_value(SUPPLIER, title, "name")
    return {"status": "existing", "supplier": _selection(frappe, winner, title)}


def create_supplier(gateway, payload, csrf_token):
    frappe = receipts._authorize(gateway, csrf_token)
    if set(payload) != INPUTS.keys() or not all(is_wire_safe_text(value, MAX_TEXT) for value in payload.values()):
        receipts._invalid(frappe)
    title = payload["supplier_name"]
    # Pinned Frappe validate_name rejects the exact DocType and this prefix.
    if title == SUPPLIER or title.startswith(f"New {SUPPLIER}") or any(char in title for char in "<>"):
        receipts._invalid(frappe)
    try:
        setup = _setup(frappe)
    except frappe.PermissionError:
        setup = None
    except Exception:
        _unavailable(gateway)
    if setup is None:
        gateway.deny()
    config, draft = setup
    if payload["supplier_type"] not in config["supplier_types"]:
        receipts._invalid(frappe)

    try:
        result = _write(frappe, draft, title, payload["supplier_type"])
    except (frappe.PermissionError, frappe.DuplicateEntryError):
        gateway.deny()
    except Exception:
        pass
    else:
        gateway.suppress_traceback()
        return result
    _unavailable(gateway)
