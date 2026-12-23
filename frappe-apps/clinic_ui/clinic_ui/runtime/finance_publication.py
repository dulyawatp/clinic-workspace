"""Append-only, native company finance snapshots and aggregate projection."""

import hmac
import json
import re
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256

SUMMARY = "Clinic Financial Summary"
PUBLISHER = "Clinic Finance Publisher"
READER = "Clinic Finance Reader"
TRANSFER_MODE = "Wire Transfer"

_METRICS = ("invoiced", "received", "outstanding")
_GROUPS = (("channels", "mode"), ("categories", "category"), ("transfer_accounts", "label"))
_CATEGORIES = {"consultation", "service", "medication"}
_DAY_FIELDS = {"date", "channels", "categories", *_METRICS, *(f"{key}_count" for key in _METRICS)}
_TRANSFER_LABEL_PREFIX = "Bank account "
_TRANSFER_LABEL = re.compile(r"Bank account [0-9a-f]{16}")
_INSERT_DOC = ContextVar("clinic_finance_publication_doc", default=None)
_HEADER_FIELDS = ("company", "start_date", "end_date", "generation", "coverage")
FIELDS = (*_HEADER_FIELDS, "currency", "published_at", "daily_buckets")


def identifier(value):
    return (isinstance(value, str) and 0 < len(value) <= 140 and value == value.strip()
            and not re.search(r"[\x00-\x1f\x7f]", value))


def day(value):
    iso = str(value) if type(value) is date else value
    if not isinstance(iso, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", iso):
        raise ValueError("Invalid finance date")
    return date.fromisoformat(iso)


def revision(secret, audience, company, start, end, generation, *, sid=None):
    value = json.dumps([audience, company, start.isoformat(), end.isoformat(), generation, sid])
    return hmac.new(secret, value.encode("utf-8"), "sha256").hexdigest()


def transfer_label(secret, company, ledger):
    value = json.dumps(["transfer-account", company, ledger])
    return _TRANSFER_LABEL_PREFIX + hmac.new(secret, value.encode("utf-8"), "sha256").hexdigest()[:16]


def _publication_name(company, generation):
    return sha256(json.dumps([company, generation]).encode("utf-8")).hexdigest()


def require_publication_insert(doc, frappe):
    if _INSERT_DOC.get() is not doc:
        raise frappe.PermissionError("Financial summaries are append-only")


def append(frappe, company, start, end, generation, stamp, collected):
    if (collected["company"], collected["start"], collected["end"], collected["currency"]) != (
        company, start.isoformat(), end.isoformat(), "THB"
    ):
        raise ValueError("Invalid finance cohort")
    days, _ = project(collected["days"], start, end)
    name = _publication_name(company, generation)
    doc = frappe.get_doc({
        "doctype": SUMMARY, "company": company, "start_date": start.isoformat(), "end_date": end.isoformat(),
        "generation": generation, "currency": "THB", "coverage": "complete", "published_at": stamp,
        "daily_buckets": json.dumps(days, ensure_ascii=False, separators=(",", ":")),
    })
    # All periods compete for the same company-wide next primary key. A stale
    # transaction snapshot cannot create a second successor or publish twice.
    savepoint = "clinic_finance_append"
    frappe.db.savepoint(savepoint)
    token = _INSERT_DOC.set(doc)
    try:
        doc.insert(set_name=name)
    except frappe.DuplicateEntryError:
        frappe.db.rollback(save_point=savepoint)
        return False
    finally:
        _INSERT_DOC.reset(token)
    # Other exceptions escape to Frappe's request rollback.
    return True


def _latest(frappe, company, **filters):
    rows = frappe.get_list(
        SUMMARY, filters={"company": company, **filters}, fields=["name", *_HEADER_FIELDS],
        order_by="generation desc", limit_page_length=1,
    )
    if not rows:
        return None
    row, = rows
    start, end, number = day(row["start_date"]), day(row["end_date"]), row["generation"]
    if (row["company"] != company or type(number) is not int or number < 1
            or row["name"] != _publication_name(company, number) or row["coverage"] != "complete"
            or not 0 <= (end - start).days < 366):
        raise ValueError("Invalid finance publication")
    return row


def publication_state(frappe, company, start, end, *, publisher):
    # Pin the selection to the captured head. Even without repeatable reads,
    # classification and revision use one immutable view of publication history.
    head = _latest(frappe, company)
    generation = head["generation"] if head else 0
    if not head:
        return "unpublished", generation, None
    among_head = {"generation": ["<=", generation]}
    overlap = _latest(frappe, company, **among_head,
                      start_date=["<=", end.isoformat()], end_date=[">=", start.isoformat()])
    if overlap is None:
        return "unpublished", generation if publisher else 0, None
    number = overlap["generation"]
    if day(overlap["start_date"]) <= start <= end <= day(overlap["end_date"]):
        return "ready", generation if publisher else number, overlap
    covering = _latest(frappe, company, **among_head,
                       start_date=["<=", start.isoformat()], end_date=[">=", end.isoformat()])
    return ("stale" if covering else "incomplete"), generation if publisher else number, None


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Invalid finance count")
    return value


def _amount(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,50}(?:\.[0-9]{1,9})?", value):
        raise ValueError("Invalid finance amount")
    return Decimal(value)


def _groups(rows, label, totals):
    if not isinstance(rows, list):
        raise ValueError("Invalid finance breakdown")
    seen, amount, count = set(), Decimal(0), 0
    for row in rows:
        if not isinstance(row, dict) or set(row) != {label, "count", "amount"}:
            raise ValueError("Invalid finance breakdown")
        key = row[label]
        if not identifier(key) or key in seen or (label == "category" and key not in _CATEGORIES):
            raise ValueError("Invalid finance breakdown")
        seen.add(key)
        group_amount, group_count = _amount(row["amount"]), _count(row["count"])
        if not group_count or (label == "label" and (not _TRANSFER_LABEL.fullmatch(key) or group_amount <= 0)):
            raise ValueError("Invalid finance breakdown")
        prior_amount, prior_count = totals.get(key, (Decimal(0), 0))
        totals[key] = (prior_amount + group_amount, prior_count + group_count)
        amount += group_amount
        count += group_count
    return amount, count


def project(days, start, end, *, select_start=None, select_end=None):
    """Validate full coverage and allowlists; total only requested days."""
    if not isinstance(days, list) or len(days) != (end - start).days + 1:
        raise ValueError("Incomplete finance coverage")
    selected = []
    totals = dict.fromkeys(_METRICS, Decimal(0))
    totals.update(dict.fromkeys((f"{key}_count" for key in _METRICS), 0))
    totals.update(channels={}, categories={}, transfer_accounts={})
    categories_available = True
    transfers_available = True
    with localcontext() as context:
        context.prec = 64
        for index, bucket in enumerate(days):
            expected = start + timedelta(days=index)
            if (not isinstance(bucket, dict) or set(bucket) - {"transfer_accounts"} != _DAY_FIELDS
                    or bucket["date"] != expected.isoformat()):
                raise ValueError("Invalid finance bucket")
            include = (select_start or start) <= expected <= (select_end or end)
            for metric in _METRICS:
                amount = _amount(bucket[metric])
                key = f"{metric}_count"
                count = _count(bucket[key])
                if include:
                    totals[metric] += amount
                    totals[key] += count
            channel_amount, channel_count = _groups(bucket["channels"], "mode", totals["channels"] if include else {})
            if channel_amount != _amount(bucket["received"]) or channel_count != bucket["received_count"]:
                raise ValueError("Unreconciled finance channels")
            wire = next((row for row in bucket["channels"] if row["mode"] == TRANSFER_MODE), None)
            # Legacy snapshots have no destination evidence. Only a channel
            # total proving no transfers can establish an empty breakdown.
            accounts = bucket.get("transfer_accounts", [] if wire is None else None)
            if accounts is not None:
                account_total = _groups(accounts, "label", totals["transfer_accounts"] if include else {})
                if account_total != ((_amount(wire["amount"]), wire["count"]) if wire else (Decimal(0), 0)):
                    raise ValueError("Unreconciled finance transfer accounts")
            elif include:
                transfers_available = False
            if bucket["categories"] is not None:
                category_amount, _ = _groups(bucket["categories"], "category", totals["categories"] if include else {})
                if category_amount != _amount(bucket["invoiced"]):
                    raise ValueError("Unreconciled finance categories")
            elif include:
                categories_available = False
            if include:
                selected.append({**bucket, "transfer_accounts": accounts})
    for metric in _METRICS:
        totals[metric] = format(totals[metric], "f")
    for group, label in _GROUPS:
        totals[group] = [
            {label: key, "amount": format(amount, "f"), "count": count}
            for key, (amount, count) in sorted(totals[group].items())
        ]
    if not categories_available:
        totals["categories"] = None
    if not transfers_available:
        totals["transfer_accounts"] = None
    return selected, totals


def report_data(gateway, actor, row, start, end):
    frappe = gateway.frappe
    doc = frappe.get_doc(SUMMARY, row["name"])
    if (doc.get("doctype") != SUMMARY or doc.get("name") != row["name"] or doc.get("docstatus") != 0
            or doc.get("currency") != "THB"
            or any(doc.get(field) != row[field] for field in ("company", "generation", "coverage"))
            or any(day(doc.get(field)) != day(row[field]) for field in ("start_date", "end_date"))
            or frappe.has_permission(SUMMARY, ptype="read", doc=doc, user=actor,
                                     ignore_share_permissions=True) is not True):
        gateway.deny()
    stamp = datetime.fromisoformat(str(doc.get("published_at")))
    days, totals = project(json.loads(doc.get("daily_buckets")), day(row["start_date"]), day(row["end_date"]),
                           select_start=start, select_end=end)
    return {"published_at": stamp.isoformat(), "currency": "THB", "days": days, "totals": totals}
