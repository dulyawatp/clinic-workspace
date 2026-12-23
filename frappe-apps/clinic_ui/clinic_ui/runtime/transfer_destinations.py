"""Resolve native receiving bank links, never bank numbers or clearing ledgers."""

import hashlib
import json

from clinic_ui.core.finance_contract import FinanceTargetNotEligible
from clinic_ui.core.policy import CASHIER_BANK_SELECTOR_ROLE
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import payment_settings as settings


WIRE = "Wire Transfer"
BANK = "Bank"
BANK_ACCOUNT = "Bank Account"
LIMIT = 100
LEDGER_FIELDS = (*settings.ACCOUNT_FIELDS, "parent_account")
BANK_LINK_FIELDS = (
    "account", "account_name", "bank", "company", "is_company_account", "disabled",
    "is_credit_card", "party", "party_type",
)
LINK_CREATE_FIELDS = ("account_name", "bank", "company", "is_company_account", "account",
                      "disabled", "is_default", "is_credit_card")


def revision(*facts):
    return hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def safe_label(value):
    # Native Bank Account names incorporate account_name and bank name. Fail
    # closed for numeric names instead of disclosing a number entered as a label.
    return is_wire_safe_text(value, 140) and not any(ch.isnumeric() for ch in value)


def _facts(frappe, table, filters, fields, *, lock=False, limit=2):
    return frappe.db.get_values(
        table, filters, ["name", *fields], as_dict=True, cache=False,
        for_update=lock, order_by=None, limit=limit,
    )


def _exact(frappe, table, name, fields, *, lock=False):
    if not is_wire_safe_text(name, 140):
        raise FinanceTargetNotEligible()
    rows = _facts(frappe, table, name, fields, lock=lock)
    if len(rows) != 1 or rows[0].get("name") != name:
        raise FinanceTargetNotEligible()
    return rows[0]


def _mode(frappe, name, *, lock=False, optional=False):
    rows = _facts(frappe, settings.MODE, name, ("mode_of_payment", "type", "enabled", "modified"), lock=lock)
    if not rows and optional:
        return None
    if len(rows) != 1 or not settings._matches(rows[0], {"name": name, "mode_of_payment": name, "type": BANK}):
        raise FinanceTargetNotEligible()
    return rows[0]


def _company_row(frappe, mode, company, *, lock=False):
    filters = {"parent": mode, "parenttype": settings.MODE, "parentfield": "accounts", "company": company}
    rows = _facts(frappe, settings.MAPPING, filters, (*filters, "default_account"), lock=lock)
    if len(rows) > 1 or (rows and not settings._matches(rows[0], filters)):
        raise FinanceTargetNotEligible()
    return rows[0] if rows else None


def card_scope(frappe, company, *, lock=False):
    # Guard only: exact known mode and its server-derived company ledger.
    # Card permissions never become transfer permissions.
    card = _mode(frappe, "Credit Card", lock=lock, optional=True)
    row = _company_row(frappe, card["name"], company, lock=lock) if card else None
    if row is None:
        return None, None
    account = _exact(frappe, settings.ACCOUNT, row["default_account"], ("company", "parent_account"), lock=lock)
    if account.get("company") != company:
        raise FinanceTargetNotEligible()
    return account["name"], account.get("parent_account")


def valid_ledger(row, company, *, group):
    return settings._matches(row, settings._account_filters(company, "THB", BANK, group=group)) and (
        row.get("freeze_account") in (None, "", "No")
    )


def ledger(frappe, name, company, *, group=False, lock=False):
    row = _exact(frappe, settings.ACCOUNT, name, (*LEDGER_FIELDS, "modified"), lock=lock)
    if not valid_ledger(row, company, group=group):
        raise FinanceTargetNotEligible()
    return row


def valid_link(row, company, *, enabled=True):
    return (
        row.get("company") == company
        and row.get("is_company_account") == 1 and row.get("is_credit_card") == 0
        and row.get("disabled") in ((0,) if enabled else (0, 1))
        and row.get("party") in (None, "") and row.get("party_type") in (None, "")
        and all(safe_label(row.get(field)) for field in ("name", "account_name", "bank"))
    )


def links(frappe, account, *, lock=False):
    # Native Bank Account validates uniqueness by ledger, not by company or
    # enabled status. Check even hidden duplicates without returning their data.
    return _facts(frappe, BANK_ACCOUNT, {"account": account}, ("account",), lock=lock)


def _link(frappe, account, company, *, name=None, lock=False):
    rows = links(frappe, account, lock=lock)
    if len(rows) != 1 or rows[0].get("account") != account or (name is not None and rows[0]["name"] != name):
        raise FinanceTargetNotEligible()
    row = _exact(frappe, BANK_ACCOUNT, rows[0]["name"], (*BANK_LINK_FIELDS, "modified"), lock=lock)
    if row.get("account") != account or not valid_link(row, company):
        raise FinanceTargetNotEligible()
    _exact(frappe, BANK, row["bank"], (), lock=lock)
    return row


def _names(frappe, table, filters, *, lock=False):
    result = frappe.get_list(
        table, filters=filters, fields=["name"], order_by="name asc",
        limit_start=0, limit_page_length=LIMIT + 1, run=not lock,
    )
    return result.for_update().run(as_dict=True) if lock else result


def _cashier_rules(frappe, *, lock=False):
    user = frappe.session.user
    if not is_wire_safe_text(user, 140):
        raise FinanceTargetNotEligible()
    filters = {"parent": user, "parenttype": "User", "parentfield": "roles", "role": CASHIER_BANK_SELECTOR_ROLE}
    rows = _facts(frappe, "Has Role", filters, tuple(filters), lock=lock)
    # Cached roles and inherited native access cannot stand in for direct membership.
    if len(rows) != 1 or not settings._matches(rows[0], filters):
        raise FinanceTargetNotEligible()
    rules = frappe.permissions.get_user_permissions(user).get(BANK_ACCOUNT, ())
    if not rules:
        raise FinanceTargetNotEligible()
    return rules


def _account_scope(frappe, name, rules, *, lock=False):
    # With strict User Permissions off, native Select can allow every value
    # when there are no rules. Require an explicit applicable native rule.
    applicable = (None, "", BANK_ACCOUNT)
    scopes = {rule.get("applicable_for") or None for rule in rules
              if rule.get("doc") == name and rule.get("applicable_for") in applicable}
    if not scopes:
        raise FinanceTargetNotEligible()
    # The native projection can be cached after removal. Read only this actor
    # and destination, holding the matching rows through the posting transaction.
    filters = {"user": frappe.session.user, "allow": BANK_ACCOUNT, "for_value": name}
    rows = _facts(frappe, "User Permission", filters, (*filters, "applicable_for"), lock=lock, limit=LIMIT + 1)
    if len(rows) > LIMIT or not any(
        settings._matches(row, filters) and row.get("applicable_for") in applicable
        and (row.get("applicable_for") or None) in scopes for row in rows
    ):
        raise FinanceTargetNotEligible()


def _allowed_doc(frappe, row, *, lock=False):
    name = row["name"]
    doc = frappe.get_doc(BANK_ACCOUNT, name, for_update=lock)
    if (doc.doctype, doc.name) != (BANK_ACCOUNT, name) or not all(
        doc.get(field) == row[field] for field in (*BANK_LINK_FIELDS, "modified")
    ):
        raise FinanceTargetNotEligible()
    # has_permission("select") can fall back to Read. Check the native
    # document-level flags before that fallback instead.
    rights = frappe.permissions.get_doc_permissions(doc, user=frappe.session.user, ptype="select")
    if rights.get("select") != 1:
        raise frappe.PermissionError("Transfer destination permission denied")
    return doc


def _anchor(frappe, company, *, lock=False):
    wire = _mode(frappe, WIRE, lock=lock)
    if wire["enabled"] != 1 or not wire.get("modified"):
        raise FinanceTargetNotEligible()
    row = _company_row(frappe, WIRE, company, lock=lock)
    if row is None:
        raise FinanceTargetNotEligible()
    card, card_group = card_scope(frappe, company, lock=lock)
    if settings._company(frappe, company, lock=lock).default_currency != "THB":
        raise FinanceTargetNotEligible()
    default = ledger(frappe, row["default_account"], company, lock=lock)
    group = ledger(frappe, default["parent_account"], company, group=True, lock=lock)
    if default["name"] == card or group["name"] == card_group:
        raise FinanceTargetNotEligible()
    link = _link(frappe, default["name"], company, lock=lock)
    return (wire["modified"], row["name"], default, group, link, card)


def _choice(frappe, company, name, anchor, rules, *, lock=False):
    if not safe_label(name):
        raise FinanceTargetNotEligible()
    _account_scope(frappe, name, rules, lock=lock)
    group = anchor[3]["name"]
    # Name must already be in a permission-filtered query constrained to the
    # server-derived ledger scope before the document is loaded.
    row = _exact(frappe, BANK_ACCOUNT, name, ("account",), lock=lock)
    account = ledger(frappe, row["account"], company, lock=lock)
    if account["parent_account"] != group or account["name"] == anchor[5]:
        raise FinanceTargetNotEligible()
    link = _link(frappe, account["name"], company, name=name, lock=lock)
    doc = _allowed_doc(frappe, link, lock=lock)
    return doc, revision(company, anchor, account, link)


def destinations(gateway, company):
    frappe = gateway.frappe
    try:
        rules = _cashier_rules(frappe)
        anchor = _anchor(frappe, company)
        filters = {**settings._account_filters(company, "THB", BANK, group=False),
                   "parent_account": anchor[3]["name"]}
        rows = _facts(frappe, settings.ACCOUNT, filters, tuple(filters), limit=LIMIT + 1)
        if len(rows) > LIMIT:
            return []
        accounts = [row["name"] for row in rows if settings._matches(row, filters)]
        if not accounts:
            return []
        rows = _names(frappe, BANK_ACCOUNT, {"company": company, "account": ["in", accounts]})
        if len(rows) > LIMIT:
            return []
    except (FinanceTargetNotEligible, frappe.PermissionError, frappe.DoesNotExistError, ValueError):
        return []
    choices = []
    for row in rows:
        try:
            doc, reviewed = _choice(frappe, company, row.get("name"), anchor, rules)
            choices.append({"name": doc.name, "label": doc.name, "revision": reviewed})
        except (FinanceTargetNotEligible, frappe.PermissionError, frappe.DoesNotExistError, ValueError):
            continue
    return choices


def resolve_destination(gateway, company, name, revision):
    """Recheck a CAS-approved choice in the live write transaction."""
    frappe = gateway.frappe
    if not safe_label(name):
        raise FinanceTargetNotEligible()
    try:
        rules = _cashier_rules(frappe, lock=True)
        anchor = _anchor(frappe, company, lock=True)
        # The first lookup is permission-filtered and keyed by the exact name,
        # with the authorized company, before any caller-named document read.
        rows = _names(frappe, BANK_ACCOUNT, {"company": company, "name": name}, lock=True)
        if rows != [{"name": name}]:
            raise FinanceTargetNotEligible()
        doc, current = _choice(frappe, company, name, anchor, rules, lock=True)
    except (frappe.DoesNotExistError, frappe.PermissionError, ValueError):
        raise FinanceTargetNotEligible() from None
    if revision != current:
        raise FinanceTargetNotEligible()
    return doc
