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


def _effective(frappe, doctype, rights):
    # Read fresh metadata without publishing an uncommitted permission overlay.
    meta = frappe.get_attr("frappe.model.meta.Meta")(doctype)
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
