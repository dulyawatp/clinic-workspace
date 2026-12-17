"""Reconcile the native Pharmacy Payment Method Selector role and grant."""

from collections import Counter


ROLE = "Clinic Pharmacy Payment Method Selector"
DOCTYPE = "Mode of Payment"
ROLE_METADATA = {
    "role_name": ROLE, "is_custom": 1, "disabled": 0, "desk_access": 0,
    "two_factor_auth": 0, "home_page": None, "restrict_to_domain": None,
}
GRANT = (ROLE, 0, 0, ("select",))


def _rights(frappe):
    standard, custom = (
        {field.get("fieldname") for field in frappe.get_meta(doctype, cached=False).fields
         if field.get("fieldtype") == "Check"}
        for doctype in ("DocPerm", "Custom DocPerm")
    )
    if not standard.issubset(custom):
        raise ValueError("Custom DocPerm cannot preserve all stock permission flags")
    return tuple(sorted((custom | set(frappe.permissions.get_rights(DOCTYPE))) - {"if_owner"}))


def _signature(row, rights):
    return (
        row.get("role"), row.get("permlevel"), row.get("if_owner"),
        tuple(right for right in rights if row.get(right)),
    )


def _effective(frappe, rights):
    # Read fresh metadata without publishing an uncommitted permission overlay.
    meta = frappe.get_attr("frappe.model.meta.Meta")(DOCTYPE)
    return Counter(_signature(row, rights) for row in meta.permissions)


def _has_foreign_role_links(frappe):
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
                    doctype, filters={field: ROLE}, fields=["name"]):
                return True
    return False


def _ready(frappe, rights, effective):
    roles = frappe.get_all("Role", filters={"name": ROLE}, fields=["*"])
    grants = frappe.get_all("Custom DocPerm", filters={"role": ROLE}, fields=["*"])
    assignments = frappe.get_all("Has Role", filters={"role": ROLE}, fields=["parenttype", "parentfield"])
    if (
        len(roles) != len(grants) or len(roles) > 1
        or frappe.get_all("DocPerm", filters={"role": ROLE}, fields=["name"])
        or any(not grants or (row.get("parenttype"), row.get("parentfield")) != ("User", "roles")
               for row in assignments)
        or _has_foreign_role_links(frappe)
    ):
        raise ValueError(f"Conflicting {ROLE} privileges")
    if roles:
        role, grant = roles[0], grants[0]
        if role.get("name") != ROLE or any(
            (role.get(key) if value is not None else role.get(key) or None) != value
            for key, value in ROLE_METADATA.items()
        ):
            raise ValueError(f"Conflicting {ROLE} metadata")
        if grant.get("parent") != DOCTYPE or _signature(grant, rights) != GRANT:
            raise ValueError(f"Conflicting {ROLE} permissions")
    actual = {row: count for row, count in effective.items() if row[0] == ROLE}
    if actual != ({GRANT: 1} if grants else {}):
        raise ValueError(f"{ROLE} is not effective as configured")
    return bool(grants)


def reconcile(frappe, *, apply=False):
    """Report or install Role and Select grant only. Caller commits or rolls back."""
    rights = _rights(frappe)
    before = _effective(frappe, rights)
    if _ready(frappe, rights, before):
        return {"status": "ready"}
    if not apply:
        return {"status": "pending"}

    def clear_cache():
        frappe.clear_cache(doctype=DOCTYPE)

    frappe.db.after_rollback.add(clear_cache)
    frappe.get_doc({"doctype": "Role", **ROLE_METADATA}).insert()
    frappe.permissions.setup_custom_perms(DOCTYPE)
    frappe.get_doc({
        "doctype": "Custom DocPerm", "parent": DOCTYPE, "role": ROLE,
        "permlevel": 0, "if_owner": 0,
        # Custom DocPerm defaults Read and Export to 1.
        **{right: int(right == "select") for right in rights},
    }).insert()
    after = _effective(frappe, rights)
    before[GRANT] += 1
    if after != before or not _ready(frappe, rights, after):
        raise ValueError(f"Effective {DOCTYPE} permissions changed unexpectedly")
    frappe.db.after_commit.add(clear_cache)
    return {"status": "ready"}
