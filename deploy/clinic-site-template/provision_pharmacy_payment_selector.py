"""Reconcile one native Pharmacy, Cashier or medication-catalog supplemental role."""

from collections import Counter


ROLE = "Clinic Pharmacy Payment Method Selector"
DOCTYPE = "Mode of Payment"
ACCOUNT_READER_ROLE = "Clinic Pharmacy Account Reader"
ACCOUNT_SELECTOR_ROLE = "Clinic Cashier Account Selector"
CUSTOMER_SELECTOR_ROLE = "Clinic Cashier Customer Selector"
ITEM_READER_ROLE = "Clinic Cashier Item Reader"
INVOICE_POSTER_ROLE = "Clinic Cashier Invoice Poster"
PAYMENT_POSTER_ROLE = "Clinic Cashier Payment Poster"
OWN_PAYMENT_PRINTER_ROLE = "Clinic Cashier Own Payment Printer"
DISPENSING_LINK_ROLE = "Clinic Pharmacy Dispensing Link"
DISPENSING_DOCTYPE = "Delivery Note"
PICK_LIST_LINK_ROLE = "Clinic Pharmacy Pick List Link"
PICK_LIST_DOCTYPE = "Pick List"
OWN_MEDICATION_SUBMITTER_ROLE = "Clinic Doctor Own Medication Submitter"
MEDICATION_REQUEST_DOCTYPE = "Medication Request"
MEDICATION_CATALOG = {
    "PHA_ITEM_CREATOR": ("Clinic Pharmacy Item Creator", "Item", ("create",)),
    "PHA_ITEM_PRICE_CREATOR": ("Clinic Pharmacy Item Price Creator", "Item Price", ("create",)),
    "PHA_PRICE_LIST_READER": ("Clinic Pharmacy Price List Reader", "Price List", ("read",)),
    "PHA_MEDICATION_READER": ("Clinic Pharmacy Medication Reader", "Medication", ("read",)),
    "PHA_MEDICATION_CREATOR": ("Clinic Pharmacy Medication Creator", "Medication", ("create",)),
    "PHA_MEDICATION_WRITER": ("Clinic Pharmacy Medication Writer", "Medication", ("write",)),
    "PHA_MEDICATION_CLASS_READER": (
        "Clinic Pharmacy Medication Class Reader", "Medication Class", ("read",)),
    "PHA_DOSAGE_FORM_READER": (
        "Clinic Pharmacy Dosage Form Reader", "Dosage Form", ("read",)),
    "DOC_MEDICATION_READER": ("Clinic Doctor Medication Reader", "Medication", ("read",)),
    "DOC_ITEM_READER": ("Clinic Doctor Item Reader", "Item", ("read",)),
}
POSTING_RIGHTS = ("read", "create", "write", "submit")
ROLE_METADATA = {
    "is_custom": 1, "disabled": 0, "desk_access": 0,
    "two_factor_auth": 0, "home_page": None, "restrict_to_domain": None,
}
# ERPNext v16.52.1 delivery_note.json: six L0 roles and the Stock Manager L1 row.
_DELIVERY_POSTING = (
    "amend", "cancel", "create", "delete", "email", "print",
    "read", "report", "share", "submit", "write",
)
_DELIVERY_BASELINE = Counter([
    (role, 0, 0, _DELIVERY_POSTING)
    for role in ("Stock User", "Stock Manager", "Sales User")
] + [
    ("Accounts User", 0, 0, ("read", "report")),
    ("Stock Manager", 1, 0, ("read", "write")),
] + [
    (role, 0, 0, tuple(sorted((*_DELIVERY_POSTING, "export"))))
    for role in ("Delivery User", "Delivery Manager")
])
_DISPENSING_GRANTS = Counter({
    (DISPENSING_LINK_ROLE, 0, 1, ("read",)): 1,
    (DISPENSING_LINK_ROLE, 2, 0, ("read", "write")): 1,
})
# Installed UAT Pick List baseline: four L0 roles with identical posting rights.
_PICK_LIST_BASELINE = Counter(
    (role, 0, 0, (
        "amend", "cancel", "create", "delete", "email", "export", "print",
        "read", "report", "share", "submit", "write",
    ))
    for role in ("Stock Manager", "Stock User", "Manufacturing Manager", "Manufacturing User")
)
_PICK_LIST_GRANTS = Counter({
    (PICK_LIST_LINK_ROLE, 0, 1, ("read",)): 1,
    (PICK_LIST_LINK_ROLE, 2, 0, ("read", "write")): 1,
})
_MEDICATION_REQUEST_BASELINE = Counter([
    ("Physician", 0, 0, ("create", "email", "export", "print", "read", "report", "share", "write")),
    ("Nursing User", 0, 0, ("email", "export", "print", "read", "report", "share")),
    ("System Manager", 0, 0,
     ("create", "delete", "email", "export", "print", "read", "report", "share", "write")),
    ("Healthcare Administrator", 0, 0,
     ("create", "delete", "email", "export", "print", "read", "report", "share", "write")),
])
_OWN_MEDICATION_SUBMITTER_GRANTS = Counter({
    (OWN_MEDICATION_SUBMITTER_ROLE, 0, 1, ("read", "submit", "write")): 1,
})


def _rights(frappe, doctype):
    standard, custom = (
        {field.get("fieldname") for field in frappe.get_meta(table, cached=False).fields
         if field.get("fieldtype") == "Check"}
        for table in ("DocPerm", "Custom DocPerm")
    )
    if not standard.issubset(custom):
        raise ValueError("Custom DocPerm cannot preserve all stock permission flags")
    return tuple(sorted((custom | set(frappe.permissions.get_rights(doctype))) - {"if_owner"}))


def _signature(row, rights):
    return (
        row.get("role"), row.get("permlevel"), row.get("if_owner"),
        tuple(right for right in rights if row.get(right)),
    )


def _effective(frappe, doctype, rights, *, check_flags=False):
    # Read fresh metadata without publishing an uncommitted permission overlay.
    meta = frappe.get_attr("frappe.model.meta.Meta")(doctype)
    if check_flags:
        return Counter(_checked_signatures(meta.permissions, rights, doctype))
    return Counter(_signature(row, rights) for row in meta.permissions)


def _has_foreign_role_links(frappe, role):
    for source, parent in (("DocField", "parent"), ("Custom Field", "dt")):
        links = frappe.get_all(
            source, filters={"fieldtype": "Link", "options": "Role"}, fields=[parent, "fieldname"],
        )
        for link in links:
            doctype, field = link[parent], link["fieldname"]
            if (doctype, field) in {("DocPerm", "role"), ("Custom DocPerm", "role"),
                                    ("Has Role", "role")}:
                continue
            if frappe.db.table_exists(doctype) and frappe.get_all(
                    doctype, filters={field: role}, fields=["name"]):
                return True
    return False


def _ready(frappe, doctype, grant_signature, rights, effective):
    role_name = grant_signature[0]
    roles = frappe.get_all("Role", filters={"name": role_name}, fields=["*"])
    grants = frappe.get_all("Custom DocPerm", filters={"role": role_name}, fields=["*"])
    assignments = frappe.get_all(
        "Has Role", filters={"role": role_name}, fields=["parenttype", "parentfield"],
    )
    if (
        len(roles) != len(grants) or len(roles) > 1
        or frappe.get_all("DocPerm", filters={"role": role_name}, fields=["name"])
        or any(not grants or (row.get("parenttype"), row.get("parentfield")) != ("User", "roles")
               for row in assignments)
        or _has_foreign_role_links(frappe, role_name)
    ):
        raise ValueError(f"Conflicting {role_name} privileges")
    if roles:
        role, grant = roles[0], grants[0]
        if (role.get("name"), role.get("role_name")) != (role_name, role_name) or any(
            (role.get(key) if value is not None else role.get(key) or None) != value
            for key, value in ROLE_METADATA.items()
        ):
            raise ValueError(f"Conflicting {role_name} metadata")
        if grant.get("parent") != doctype or _signature(grant, rights) != grant_signature:
            raise ValueError(f"Conflicting {role_name} permissions")
    actual = {row: count for row, count in effective.items() if row[0] == role_name}
    if actual != ({grant_signature: 1} if grants else {}):
        raise ValueError(f"{role_name} is not effective as configured")
    return bool(grants)


def reconcile(
    frappe, *, apply=False, account_reader=False, customer_selector=False, item_reader=False,
    account_selector=False, invoice_poster=False, payment_poster=False,
    medication_catalog_key=None,
):
    """Report or install one Role and grant. Caller commits or rolls back."""
    selected = [
        (role, doctype, permissions)
        for enabled, role, doctype, permissions in (
            (account_reader, ACCOUNT_READER_ROLE, "Account", ("read",)),
            (customer_selector, CUSTOMER_SELECTOR_ROLE, "Customer", ("select",)),
            (item_reader, ITEM_READER_ROLE, "Item", ("read",)),
            (account_selector, ACCOUNT_SELECTOR_ROLE, "Account", ("select",)),
            (invoice_poster, INVOICE_POSTER_ROLE, "Sales Invoice", POSTING_RIGHTS),
            (payment_poster, PAYMENT_POSTER_ROLE, "Payment Entry", POSTING_RIGHTS),
        )
        if enabled
    ]
    if medication_catalog_key is not None:
        if (not isinstance(medication_catalog_key, str)
                or medication_catalog_key not in MEDICATION_CATALOG):
            raise ValueError("Unknown medication catalog key")
        selected.append(MEDICATION_CATALOG[medication_catalog_key])
    if len(selected) > 1:
        raise ValueError("Choose only one role to reconcile")
    role, doctype, permissions = selected[0] if selected else (ROLE, DOCTYPE, ("select",))
    grant = (role, 0, 0, tuple(sorted(permissions)))
    rights = _rights(frappe, doctype)
    before = _effective(frappe, doctype, rights)
    if _ready(frappe, doctype, grant, rights, before):
        return {"status": "ready"}
    if not apply:
        return {"status": "pending"}

    def clear_cache():
        frappe.clear_cache(doctype=doctype)

    frappe.db.after_rollback.add(clear_cache)
    frappe.get_doc({"doctype": "Role", "role_name": role, **ROLE_METADATA}).insert()
    frappe.permissions.setup_custom_perms(doctype)
    frappe.get_doc({
        "doctype": "Custom DocPerm", "parent": doctype, "role": role,
        "permlevel": 0, "if_owner": 0,
        # Custom DocPerm defaults Read and Export to 1.
        **{right: int(right in permissions) for right in rights},
    }).insert()
    after = _effective(frappe, doctype, rights)
    before[grant] += 1
    if after != before or not _ready(frappe, doctype, grant, rights, after):
        raise ValueError(f"Effective {doctype} permissions changed unexpectedly")
    frappe.db.after_commit.add(clear_cache)
    return {"status": "ready"}


def _validate_dispensing_fields(frappe):
    meta = frappe.get_attr("frappe.model.meta.Meta")
    parent = meta(DISPENSING_DOCTYPE)
    tables = [
        (field.get("fieldname"), field.get("fieldtype"), field.get("options"))
        for field in parent.fields if field.get("fieldtype") in {"Table", "Table MultiSelect"}
    ]
    item = "Delivery Note Item"
    if [row for row in tables if row[0] == "items"] != [("items", "Table", item)]:
        raise ValueError("Delivery Note items table differs from the reviewed schema")
    inventory = {DISPENSING_DOCTYPE: parent.fields}
    for child in {row[2] for row in tables}:
        child_meta = meta(child)
        if child_meta.istable != 1:
            raise ValueError("Delivery Note table target is not a child DocType")
        inventory[child] = child_meta.fields
    level_two = [
        (doctype, field.get("fieldname"), field.get("fieldtype"), field.get("options"))
        for doctype, fields in inventory.items() for field in fields if field.get("permlevel") == 2
    ]
    if (level_two != [(item, "custom_medication_request", "Link", "Medication Request")]
            or sum(field.get("fieldname") == "custom_medication_request"
                   for field in inventory[item]) != 1):
        raise ValueError("Delivery Note level-2 field inventory differs from the reviewed schema")


def _validate_pick_list_fields(frappe):
    meta = frappe.get_attr("frappe.model.meta.Meta")
    parent = meta(PICK_LIST_DOCTYPE)
    item = "Pick List Item"
    tables = [
        (field.get("fieldname"), field.get("fieldtype"), field.get("options"))
        for field in parent.fields
        if field.get("fieldtype") in {"Table", "Table MultiSelect"} or field.get("fieldname") == "locations"
    ]
    if tables != [("locations", "Table", item)]:
        raise ValueError("Pick List locations table differs from the reviewed schema")
    child = meta(item)
    if child.istable != 1:
        raise ValueError("Pick List locations target is not a child DocType")
    links = [field for field in child.fields if field.get("fieldname") == "custom_medication_request"]
    if len(links) != 1 or any(field.get("permlevel") in (2, "2") for field in parent.fields) or any(
        field.get("permlevel") in (2, "2") and field.get("fieldname") != "custom_medication_request"
        for field in child.fields
    ):
        raise ValueError("Pick List level-2 field inventory differs from the reviewed schema")
    link = links[0]
    expected_flags = {
        "permlevel": 2, "reqd": 0, "no_copy": 1, "print_hide": 1, "report_hide": 1,
        "hidden": 0, "read_only": 0,
    }
    if (link.get("fieldtype"), link.get("options")) != ("Link", "Medication Request") or any(
        type(link.get(key)) is not int or link.get(key) != value
        for key, value in expected_flags.items()
    ) or any(
        link.get(key) not in (None, "") for key in ("default", "fetch_from")
    ) or link.get("mandatory_depends_on"):
        raise ValueError("Pick List medication request link differs from the reviewed schema")


def _checked_signatures(rows, rights, doctype):
    signatures = []
    for row in rows:
        bits = [row.get("if_owner"), *(row.get(right, 0) for right in rights)]
        if any(type(bit) is not int or bit not in (0, 1) for bit in bits):
            raise ValueError(f"{doctype} permission flags must be binary integers")
        signatures.append(_signature(row, rights))
    return signatures


def _reviewed_role_state(
    frappe, doctype, role, baseline, reviewed_grants, rights, *, installing=False,
    check_effective_flags=False,
):
    stock = _checked_signatures(
        frappe.get_all("DocPerm", filters={"parent": doctype}, fields=["*"]), rights, doctype,
    )
    if Counter(stock) != baseline:
        raise ValueError(f"{doctype} stock permissions differ from the reviewed baseline")
    overlay = frappe.get_all("Custom DocPerm", filters={"parent": doctype}, fields=["*"])
    roles = frappe.get_all("Role", filters={"name": role}, fields=["*"])
    grants = frappe.get_all("Custom DocPerm", filters={"role": role}, fields=["*"])
    assignments = frappe.get_all(
        "Has Role", filters={"role": role}, fields=["parenttype", "parentfield"],
    )
    if (
        len(roles) > 1 or bool(roles) != bool(grants)
        or frappe.get_all("DocPerm", filters={"role": role}, fields=["name"])
        or (installing and assignments)
        or any(not grants or (row.get("parenttype"), row.get("parentfield")) != ("User", "roles")
               for row in assignments)
        or _has_foreign_role_links(frappe, role)
    ):
        raise ValueError(f"Conflicting {role} privileges")
    if roles:
        metadata = roles[0]
        if (metadata.get("name"), metadata.get("role_name")) != (role, role) or any(
            (metadata.get(key) if value is not None else metadata.get(key) or None) != value
            for key, value in ROLE_METADATA.items()
        ):
            raise ValueError(f"Conflicting {role} metadata")
        if (any(row.get("parent") != doctype for row in grants)
                or Counter(_checked_signatures(grants, rights, doctype)) != reviewed_grants):
            raise ValueError(f"Conflicting {role} permissions")
    expected = baseline + reviewed_grants if roles else baseline
    effective_rows = _checked_signatures(overlay, rights, doctype) if overlay else stock
    if (Counter(effective_rows) != expected
            or _effective(frappe, doctype, rights, check_flags=check_effective_flags) != expected):
        raise ValueError(f"Effective {doctype} permissions differ from the reviewed rows")
    return bool(roles), [] if overlay else stock


def _reconcile_reviewed_role(
    frappe, doctype, role, baseline, grants, *, apply, check_fields=None, check_effective_flags=False,
):
    if type(apply) is not bool:
        raise ValueError("apply must be a boolean")
    if check_fields is not None:
        check_fields(frappe)
    rights = _rights(frappe, doctype)
    ready, stock_to_copy = _reviewed_role_state(
        frappe, doctype, role, baseline, grants, rights, check_effective_flags=check_effective_flags,
    )
    if ready:
        return {"status": "ready"}
    if not apply:
        return {"status": "pending"}
    if not frappe.has_permission("Custom DocPerm", "create"):
        raise ValueError("Native Custom DocPerm Create is required")

    def clear_cache():
        frappe.clear_cache(doctype=doctype)

    frappe.db.after_rollback.add(clear_cache)
    try:
        frappe.get_doc({"doctype": "Role", "role_name": role, **ROLE_METADATA}).insert()
        # Native setup_custom_perms bypasses permission checks on copied rows.
        # Use checked inserts and copy only the reviewed permission fields.
        for row_role, level, owner, allowed in (*stock_to_copy, *grants):
            frappe.get_doc({
                "doctype": "Custom DocPerm", "parent": doctype, "role": row_role,
                "permlevel": level, "if_owner": owner,
                **{right: int(right in allowed) for right in rights},
            }).insert()
        # Native validation must not update the stock DocPerm rows.
        frappe.get_attr("frappe.core.doctype.doctype.doctype.validate_permissions")(
            frappe.get_attr("frappe.model.meta.Meta")(doctype)
        )
        if check_fields is not None:
            check_fields(frappe)
        ready, _ = _reviewed_role_state(
            frappe, doctype, role, baseline, grants, rights, installing=True,
            check_effective_flags=check_effective_flags,
        )
        if not ready:
            raise ValueError(f"{role} grant was not installed")
        frappe.db.after_commit.add(clear_cache)
    except Exception:
        frappe.db.rollback()
        raise
    return {"status": "ready"}


def reconcile_dispensing_link(frappe, *, apply=False):
    """Dry-run or install exact Delivery Note role and grants in a dedicated transaction."""
    return _reconcile_reviewed_role(
        frappe, DISPENSING_DOCTYPE, DISPENSING_LINK_ROLE, _DELIVERY_BASELINE, _DISPENSING_GRANTS,
        apply=apply, check_fields=_validate_dispensing_fields,
    )


def reconcile_pick_list_link(frappe, *, apply=False):
    """Dry-run or install exact Pick List role and grants in a dedicated transaction."""
    return _reconcile_reviewed_role(
        frappe, PICK_LIST_DOCTYPE, PICK_LIST_LINK_ROLE, _PICK_LIST_BASELINE, _PICK_LIST_GRANTS,
        apply=apply, check_fields=_validate_pick_list_fields, check_effective_flags=True,
    )


def reconcile_own_medication_submitter(frappe, *, apply=False):
    """Dry-run or install the owner-scoped Medication Request grant in a dedicated transaction."""
    return _reconcile_reviewed_role(
        frappe, MEDICATION_REQUEST_DOCTYPE, OWN_MEDICATION_SUBMITTER_ROLE,
        _MEDICATION_REQUEST_BASELINE, _OWN_MEDICATION_SUBMITTER_GRANTS, apply=apply,
    )


def reconcile_own_payment_printer(frappe, *, apply=False):
    """Dry-run or add the own Payment Entry print grant in a dedicated transaction."""
    if type(apply) is not bool:
        raise ValueError("apply must be a boolean")
    doctype, role = "Payment Entry", OWN_PAYMENT_PRINTER_ROLE
    poster = (PAYMENT_POSTER_ROLE, 0, 0, tuple(sorted(POSTING_RIGHTS)))
    grant = (role, 0, 1, ("print", "read"))
    rights = _rights(frappe, doctype)
    if "print" not in rights:
        raise ValueError(f"{doctype} print permission flag is unavailable")

    def rows(table):
        return sorted(
            frappe.get_all(table, filters={"parent": doctype}, fields=["*"]),
            key=lambda row: row.get("name") or "",
        )

    def state():
        stock, overlay = rows("DocPerm"), rows("Custom DocPerm")
        effective = _effective(frappe, doctype, rights, check_flags=True)
        if not _ready(frappe, doctype, poster, rights, effective):
            raise ValueError(f"Existing exact {PAYMENT_POSTER_ROLE} grant is required")
        ready = _ready(frappe, doctype, grant, rights, effective)
        stock_signatures = _checked_signatures(stock, rights, doctype)
        overlay_signatures = _checked_signatures(overlay, rights, doctype)
        for signatures in (stock_signatures, overlay_signatures):
            if len({row[:3] for row in signatures}) != len(signatures):
                raise ValueError(f"Duplicate {doctype} permission rows")
        if effective != Counter(overlay_signatures):
            raise ValueError(f"Effective {doctype} permissions differ from the custom rows")
        return ready, stock, [row for row in overlay if row.get("role") != role]

    ready, stock, others = state()
    if ready:
        return {"status": "ready"}
    if not apply:
        return {"status": "pending"}
    if not frappe.has_permission("Custom DocPerm", "create"):
        raise ValueError("Native Custom DocPerm Create is required")

    def clear_cache():
        frappe.clear_cache(doctype=doctype)

    frappe.db.after_rollback.add(clear_cache)
    try:
        frappe.get_doc({"doctype": "Role", "role_name": role, **ROLE_METADATA}).insert()
        frappe.get_doc({
            "doctype": "Custom DocPerm", "parent": doctype, "role": role,
            "permlevel": 0, "if_owner": 1,
            **{right: int(right in grant[3]) for right in rights},
        }).insert()
        frappe.get_attr("frappe.core.doctype.doctype.doctype.validate_permissions")(
            frappe.get_attr("frappe.model.meta.Meta")(doctype)
        )
        ready, stock_after, others_after = state()
        if not ready or stock_after != stock or others_after != others:
            raise ValueError(f"Effective {doctype} permissions changed unexpectedly")
        if frappe.get_all("Has Role", filters={"role": role}, fields=["name"]):
            raise ValueError(f"Unexpected assignments for {role} during installation")
        frappe.db.after_commit.add(clear_cache)
    except Exception:
        frappe.db.rollback()
        raise
    return {"status": "ready"}
