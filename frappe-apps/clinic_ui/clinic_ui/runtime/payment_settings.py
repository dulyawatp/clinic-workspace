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


def _mode(frappe, mode, *, lock=False, expected_type=None):
    expected_type = expected_type or MODE_TYPES.get(mode)
    if expected_type is None:
        raise ValueError("Unsupported payment mode")
    doc = _load(frappe, MODE, mode, lock=lock)
    _require(frappe, _fields_allowed(frappe, MODE, ("mode_of_payment", "type", "enabled", "accounts")))
    _require(frappe, _fields_allowed(frappe, MAPPING, MAPPING_FIELDS, parenttype=MODE))
    table = frappe.get_meta(MODE).get_field("accounts")
    if (table.fieldtype, table.options) != ("Table", MAPPING):
        raise ValueError("Unexpected payment mapping table")
    if (doc.mode_of_payment, doc.type) != (mode, expected_type) or not doc.modified:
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


def _wire_setup(frappe, company, secret, *, lock=False):
    from clinic_ui.runtime import transfer_destinations as transfer
    from clinic_ui.runtime.finance_publication import transfer_label

    doc = _mode(frappe, transfer.WIRE, lock=lock, expected_type="Bank")
    row, foreign = _mapping(frappe, doc, company)
    _, card_group = transfer.card_scope(frappe, company, lock=lock)
    native = _company(frappe, company, lock=lock)
    if native.default_currency != "THB":
        raise ValueError("Transfer setup requires THB")
    for table, fields in (
        (ACCOUNT, transfer.LEDGER_FIELDS), (transfer.BANK, ("bank_name",)),
        (transfer.BANK_ACCOUNT, transfer.BANK_LINK_FIELDS),
    ):
        _require(frappe, _can(frappe, table, "read") and _fields_allowed(frappe, table, fields))

    groups = {}
    banks = {}
    ledgers = {}
    destinations = {}
    versions = {}

    def names(table, query):
        rows = transfer._names(frappe, table, query)
        if len(rows) > transfer.LIMIT:
            raise ValueError("Transfer setup inventory too large")
        return rows

    filters = _account_filters(company, "THB", "Bank", group=True)
    for item in names(ACCOUNT, filters):
        account = _load(frappe, ACCOUNT, item["name"])
        if transfer.valid_ledger(account, company, group=True):
            groups[account.name] = None
            versions[(ACCOUNT, account.name)] = account.get("modified")
    for item in names(transfer.BANK, {}):
        bank = _load(frappe, transfer.BANK, item["name"])
        if bank.name == bank.bank_name and transfer.safe_label(bank.name):
            banks[bank.name] = None
            versions[(transfer.BANK, bank.name)] = bank.modified

    receiving = [group for group in groups if group != card_group]
    if receiving:
        filters.update(is_group=0, parent_account=["in", receiving])
        for item in names(ACCOUNT, filters):
            account = _load(frappe, ACCOUNT, item["name"])
            if account.parent_account in receiving and transfer.valid_ledger(account, company, group=False):
                ledgers[account.name] = {"name": account.name, "parent": account.parent_account}
                versions[(ACCOUNT, account.name)] = account.get("modified")
    if ledgers:
        for item in names(transfer.BANK_ACCOUNT, {"company": company, "account": ["in", list(ledgers)]}):
            bank_account = _load(frappe, transfer.BANK_ACCOUNT, item["name"])
            if (
                bank_account.account not in ledgers or bank_account.bank not in banks
                or not transfer.valid_link(bank_account, company, enabled=False)
                or transfer.links(frappe, bank_account.account) != [
                    {"name": bank_account.name, "account": bank_account.account}
                ]
            ):
                continue
            label = bank_account.name
            if secret is not None:
                label = f"{label} · {transfer_label(secret, company, bank_account.account)}"
            destinations[bank_account.name] = {
                "name": bank_account.name, "label": label, "account": bank_account.account,
                "enabled": bank_account.disabled == 0,
            }
            versions[(transfer.BANK_ACCOUNT, bank_account.name)] = bank_account.modified

    default = next((item["name"] for item in destinations.values() if row is not None
                    and item["account"] == row.default_account), None)
    can_create_ledger = _can_create(frappe) and _company_allows_creation(frappe, native)
    bank_fields = ("bank_name",)
    setup = {
        "company": company, "currency": "THB", "default_destination": default,
        "groups": list(groups), "banks": list(banks), "ledgers": list(ledgers.values()),
        "destinations": list(destinations.values()),
        "can_write": bool(doc.enabled and _can_write(frappe, doc, row)),
        "can_create_bank": bool(_can(frappe, transfer.BANK, "create")
                                and _fields_allowed(frappe, transfer.BANK, bank_fields, "create")),
        "can_create_ledger": bool(can_create_ledger and groups),
        "can_create_destination": bool(_can(frappe, transfer.BANK_ACCOUNT, "create")
                                       and _fields_allowed(frappe, transfer.BANK_ACCOUNT,
                                                           transfer.LINK_CREATE_FIELDS, "create")),
        "can_toggle_destination": bool(_can(frappe, transfer.BANK_ACCOUNT, "write")
                                       and _fields_allowed(frappe, transfer.BANK_ACCOUNT, ("disabled",), "write")),
    }
    setup["revision"] = transfer.revision(
        setup, doc.modified, row.default_account if row is not None else None, card_group,
        sorted((key, value) for key, value in versions.items()),
    )
    return setup, doc, row, foreign, versions, card_group


def transfer_setup(gateway, company, secret=None):
    return _wire_setup(gateway.frappe, company, secret)[0]


def save_transfer_setup(gateway, company, payload, secret=None):
    from clinic_ui.runtime import transfer_destinations as transfer

    frappe = gateway.frappe
    setup, doc, row, foreign, versions, card_group = _wire_setup(frappe, company, secret, lock=True)
    if payload["company"] != company:
        raise ValueError("Transfer setup company mismatch")
    if payload["revision"] != setup["revision"]:
        raise StaleSettings()
    mode_enabled = doc.enabled

    def reviewed(table, name):
        key = (table, name)
        if key not in versions:
            raise ValueError("Not a reviewed transfer setup choice")
        native = _load(frappe, table, name, lock=True)
        if native.get("modified") != versions[key]:
            raise StaleSettings()
        return native

    def insert(values):
        native = frappe.get_doc(values)
        _require(frappe, _can(frappe, native.doctype, "create", doc=native))
        native.insert()
        saved = _load(frappe, native.doctype, native.name, lock=True)
        if not _matches(saved, values):
            raise ValueError("Transfer setup creation readback mismatch")
        return saved.name

    action = payload["action"]
    name = payload.get("destination")
    if action in ("set_default", "set_destination_enabled"):
        destination = reviewed(transfer.BANK_ACCOUNT, name)
        account = reviewed(ACCOUNT, destination.account)
        parent = reviewed(ACCOUNT, account.parent_account)
        reviewed(transfer.BANK, destination.bank)
        if (
            not transfer.valid_link(destination, company, enabled=False)
            or not transfer.valid_ledger(account, company, group=False)
            or not transfer.valid_ledger(parent, company, group=True)
            or parent.name == card_group
            or transfer.links(frappe, account.name, lock=True) != [{"name": name, "account": account.name}]
        ):
            raise ValueError("Ineligible transfer destination")
        if action == "set_default":
            _require(frappe, setup["can_write"])
            if destination.disabled != 0:
                raise ValueError("Cannot select a disabled transfer destination")
            if row is None:
                doc.append("accounts", {"company": company, "default_account": account.name})
            else:
                row.default_account = account.name
            doc.save()
        else:
            _require(frappe, setup["can_toggle_destination"]
                     and _can(frappe, transfer.BANK_ACCOUNT, "write", doc=destination))
            if row is not None and row.default_account == account.name and not payload["enabled"]:
                raise ValueError("Choose a different transfer default first")
            # The native controller can unset other is_default rows on save.
            # This screen never changes or propagates the Bank Account default.
            if destination.get("is_default"):
                raise ValueError("Cannot edit a native default Bank Account")
            destination.disabled = int(not payload["enabled"])
            destination.save()
    elif action == "create_bank":
        _require(frappe, setup["can_create_bank"])
        if not transfer.safe_label(payload["bank_name"]):
            raise ValueError("Bank label must not contain account numbers")
        name = insert({"doctype": transfer.BANK, "bank_name": payload["bank_name"]})
    elif action in ("create_group", "create_ledger"):
        _require(frappe, setup["can_create_ledger"])
        parent = reviewed(ACCOUNT, payload["parent"])
        group = action == "create_group"
        if (not transfer.valid_ledger(parent, company, group=True) or (not group and parent.name == card_group)
                or not transfer.safe_label(payload["account_name"])):
            raise ValueError("Ineligible receiving parent or ledger label")
        name = insert({"doctype": ACCOUNT, "parent_account": parent.name, "company": company,
                       "account_name": payload["account_name"], "account_type": "Bank",
                       "account_currency": "THB", "is_group": int(group), "disabled": 0})
    elif action == "create_destination":
        _require(frappe, setup["can_create_destination"])
        account = reviewed(ACCOUNT, payload["account"])
        parent = reviewed(ACCOUNT, account.get("parent_account"))
        bank = reviewed(transfer.BANK, payload["bank"])
        if (
            not transfer.valid_ledger(account, company, group=False)
            or not transfer.valid_ledger(parent, company, group=True) or parent.name == card_group
            or not transfer.safe_label(f'{payload["account_name"]} - {bank.name}')
            or transfer.links(frappe, account.name, lock=True)
        ):
            raise ValueError("Ineligible ledger or destination alias")
        name = insert({"doctype": transfer.BANK_ACCOUNT, "account": account.name, "bank": bank.name,
                       "company": company, "is_company_account": 1, "disabled": 0,
                       "account_name": payload["account_name"], "is_default": 0, "is_credit_card": 0})
    else:
        raise ValueError("Unsupported transfer setup action")

    result, saved_mode, saved_row, saved_foreign, _, _ = _wire_setup(frappe, company, secret, lock=True)
    if saved_foreign != foreign or saved_mode.enabled != mode_enabled:
        raise ValueError("Transfer setup mapping readback mismatch")
    if action == "set_default":
        if result["default_destination"] != name:
            raise ValueError("Transfer default readback mismatch")
    else:
        if (saved_row.default_account if saved_row else None) != (row.default_account if row else None):
            raise ValueError("Transfer default changed unexpectedly")
        if action in ("create_group", "create_bank"):
            found = name in result["groups" if action == "create_group" else "banks"]
        elif action == "create_ledger":
            found = any(item["name"] == name for item in result["ledgers"])
        else:
            found = any(item["name"] == name and item["enabled"] == payload.get("enabled", True)
                        for item in result["destinations"])
        if not found:
            raise ValueError("Transfer setup readback mismatch")
    return result
