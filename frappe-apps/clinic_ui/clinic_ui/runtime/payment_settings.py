"""Company-scoped native default accounts for Clinic payment modes."""

MODE = "Mode of Payment"
MAPPING = "Mode of Payment Account"
ACCOUNT = "Account"
MODE_TYPES = {"Cash": "Cash", "Credit Card": "Bank"}
MAPPING_FIELDS = ("company", "default_account")
ACCOUNT_FIELDS = ("company", "account_currency", "root_type", "account_type", "is_group", "disabled", "freeze_account")
CREATE_FIELDS = ("account_name", "parent_account", "company", "account_currency",
                 "account_type", "is_group", "disabled")


class StaleSettings(Exception):
    """The reviewed mode changed before the update acquired its lock."""


def _require(frappe, allowed):
    if not allowed:
        raise frappe.PermissionError("Payment settings permission denied")


def _can(frappe, doctype, permission, *, doc=None, parenttype=None):
    return frappe.has_permission(
        doctype, ptype=permission, doc=doc, parent_doctype=parenttype, user=frappe.session.user,
    )


def _fields_allowed(frappe, doctype, fields, permission="read", *, parenttype=None):
    meta = frappe.get_meta(doctype)
    user = frappe.session.user
    levels = set(meta.get_permlevel_access(permission, parenttype=parenttype, user=user))
    if permission == "create":
        # Insert uses create permission at level zero and write at higher
        # levels; unauthorized values can otherwise be reset by Document.
        levels = levels.intersection({0}) | (
            set(meta.get_permlevel_access("write", parenttype=parenttype, user=user)) - {0}
        )
    masked = {df.fieldname for df in meta.get_masked_fields(parenttype=parenttype)}
    for field in fields:
        df = meta.get_field(field)
        if df is None or df.permlevel not in levels or field in masked:
            return False
    return True


def _load(frappe, doctype, name, *, lock=False):
    try:
        doc = frappe.get_doc(doctype, name, for_update=lock)
    except frappe.DoesNotExistError:
        raise ValueError("Payment settings document not found") from None
    if (doc.doctype, doc.name) != (doctype, name):
        raise ValueError("Payment settings document identity mismatch")
    _require(frappe, _can(frappe, doctype, "read", doc=doc))
    return doc


def _company(frappe, company, *, lock=False):
    native = _load(frappe, "Company", company, lock=lock)
    _require(frappe, _fields_allowed(frappe, "Company", ("default_currency",)))
    if not isinstance(native.default_currency, str) or not native.default_currency:
        raise ValueError("Missing company currency")
    return native


def _company_allows_creation(frappe, native):
    # The native Account controller can copy a root account to descendants.
    # Check actual hierarchy, including companies invisible to this user.
    return native.get("is_group") == 0 and not frappe.db.exists(
        "Company", {"parent_company": native.name},
    )


def _mode(frappe, mode, *, lock=False):
    if mode not in MODE_TYPES:
        raise ValueError("Unsupported payment mode")
    doc = _load(frappe, MODE, mode, lock=lock)
    _require(frappe, _fields_allowed(frappe, MODE, ("mode_of_payment", "type", "enabled", "accounts")))
    _require(frappe, _fields_allowed(frappe, MAPPING, MAPPING_FIELDS, parenttype=MODE))
    table = frappe.get_meta(MODE).get_field("accounts")
    if (table.fieldtype, table.options) != ("Table", MAPPING):
        raise ValueError("Unexpected payment mapping table")
    if (doc.mode_of_payment, doc.type) != (mode, MODE_TYPES[mode]) or not doc.modified:
        raise ValueError("Unexpected native payment mode")
    return doc


def _mapping(frappe, doc, company):
    target = None
    foreign = []
    for row in doc.accounts:
        if (row.doctype, row.parenttype, row.parentfield, row.parent) != (
            MAPPING, MODE, "accounts", doc.name,
        ):
            raise ValueError("Unexpected payment mapping row identity")
        if row.company == company:
            if target is not None:
                raise ValueError("Duplicate company payment mapping")
            _require(frappe, _can(frappe, MAPPING, "read", doc=row, parenttype=MODE))
            target = row
        else:
            foreign.append((row.name, row.company, row.default_account))
    return target, foreign


def _can_write(frappe, doc, row):
    return (
        _can(frappe, MODE, "write", doc=doc)
        and _fields_allowed(frappe, MODE, ("accounts",), "write")
        # Before the first mapping exists, native child permission uses the
        # parent DocType; the exact parent document was checked above.
        and _can(frappe, MAPPING, "write", doc=row, parenttype=MODE)
        and _fields_allowed(frappe, MAPPING, MAPPING_FIELDS, "write", parenttype=MODE)
    )


def _can_create(frappe):
    return (
        _can(frappe, ACCOUNT, "create")
        and _fields_allowed(frappe, ACCOUNT, CREATE_FIELDS, "create")
        and _fields_allowed(frappe, ACCOUNT, ("account_name", "parent_account"))
    )


def _account_filters(company, currency, account_type, *, group):
    return dict(company=company, account_currency=currency, root_type="Asset",
                account_type=account_type, is_group=int(group), disabled=0)


def _matches(row, filters):
    return all(row.get(field) == value for field, value in filters.items())


def _account_names(frappe, filters, *, choices=False):
    start = 0
    limit = 100
    while True:
        rows = frappe.get_list(
            ACCOUNT, filters=filters, fields=["name", *ACCOUNT_FIELDS],
            order_by="name asc", limit_start=start, limit_page_length=limit,
        )
        for row in rows:
            if choices and not row.get("is_group") and row.get("freeze_account") == "Yes":
                continue
            # Link comparisons in the database can use a non-binary collation.
            if row.get("name") and _matches(row, filters):
                yield row["name"]
        if len(rows) < limit:
            return
        start += limit


def _choices(frappe, filters):
    try:
        return list(_account_names(frappe, filters, choices=True))
    except frappe.PermissionError:
        return []


def _selected_account(frappe, name, filters, *, lock=False):
    if not isinstance(name, str) or not name:
        raise ValueError("Missing payment account identity")
    doc = _load(frappe, ACCOUNT, name, lock=lock)
    _require(frappe, _fields_allowed(frappe, ACCOUNT, ACCOUNT_FIELDS))
    if not _matches(doc, filters):
        raise ValueError("Ineligible payment account")
    _require(frappe, name in _account_names(frappe, {**filters, "name": name}))
    return doc


def options(gateway, company):
    frappe = gateway.frappe
    native = _company(frappe, company)
    currency = native.default_currency
    company_allows_creation = _company_allows_creation(frappe, native)
    can_read_accounts = _fields_allowed(frappe, ACCOUNT, ACCOUNT_FIELDS)
    methods = []
    for mode, account_type in MODE_TYPES.items():
        doc = _mode(frappe, mode)
        row, _ = _mapping(frappe, doc, company)
        can_write = bool(doc.enabled and _can_write(frappe, doc, row))
        filters = _account_filters(company, currency, account_type, group=False)
        account = None
        if row is not None:
            account = _selected_account(frappe, row.default_account, filters).name
        accounts = _choices(frappe, filters) if can_read_accounts else []
        parents = _choices(frappe, _account_filters(
            company, currency, account_type, group=True,
        )) if can_read_accounts else []
        methods.append({
            "mode": mode, "type": account_type, "enabled": bool(doc.enabled),
            "modified": str(doc.modified),
            "account": account,
            "accounts": accounts, "parents": parents,
            "can_create": bool(company_allows_creation and can_write and parents and _can_create(frappe)),
            "can_write": bool(can_write),
        })
    return {"company": company, "currency": currency, "methods": methods}


def save_settings(gateway, company, payload):
    frappe = gateway.frappe
    if payload["company"] != company:
        raise ValueError("Payment settings company mismatch")
    mode = payload["mode"]
    doc = _mode(frappe, mode, lock=True)
    row, foreign = _mapping(frappe, doc, company)
    _require(frappe, _can_write(frappe, doc, row))
    if str(doc.modified) != payload["modified"]:
        raise StaleSettings()
    if not doc.enabled:
        raise ValueError("Payment mode is disabled")

    created = "account" not in payload
    native = _company(frappe, company, lock=created)
    if created and not _company_allows_creation(frappe, native):
        raise ValueError("Cannot create a payment account for a group company or a company with children")
    currency = native.default_currency
    filters = _account_filters(company, currency, MODE_TYPES[mode], group=False)
    if row is not None:
        _selected_account(frappe, row.default_account, filters, lock=True)
    if created:
        parent = payload["parent"]
        account_name = payload["account_name"]
        _selected_account(frappe, parent, {**filters, "is_group": 1}, lock=True)
        _require(frappe, _can_create(frappe))
        account = frappe.get_doc({
            "doctype": ACCOUNT, "company": company, "account_currency": currency,
            "account_type": MODE_TYPES[mode], "parent_account": parent,
            "account_name": account_name, "is_group": 0, "disabled": 0,
        })
        _require(frappe, _can(frappe, ACCOUNT, "create", doc=account))
        account.insert()
        account_name_native = account.name
        if not isinstance(account_name_native, str) or not account_name_native:
            raise ValueError("Missing new payment account identity")
        saved_account = _selected_account(frappe, account_name_native, filters, lock=True)
        if (saved_account.account_name, saved_account.parent_account) != (account_name, parent):
            raise ValueError("New payment account readback mismatch")
    else:
        account_name_native = payload["account"]
        saved_account = _selected_account(frappe, account_name_native, filters, lock=True)

    if saved_account.get("freeze_account") == "Yes":
        raise ValueError("Cannot select a frozen payment account")

    enabled = doc.enabled
    if row is None:
        doc.append("accounts", {"company": company, "default_account": account_name_native})
    else:
        row.default_account = account_name_native
    doc.save()

    saved = _mode(frappe, mode, lock=True)
    saved_row, saved_foreign = _mapping(frappe, saved, company)
    if (
        saved_row is None or saved_row.default_account != account_name_native
        or saved_foreign != foreign or saved.enabled != enabled
    ):
        raise ValueError("Payment mapping readback mismatch")
    return {"company": company, "mode": mode, "account": account_name_native,
            "modified": str(saved.modified), "created": created}
