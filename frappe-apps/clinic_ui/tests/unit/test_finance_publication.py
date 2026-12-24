import importlib
import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.test_manager_finance import COMPANY, DATE, EARLIER, ITEM, PE, REF, SI, Native, invoice, payment

SUMMARY = "Clinic Financial Summary"
PUBLISHER = "Clinic Finance Publisher"
READER = "Clinic Finance Reader"
FIRST = "2026-12-20"
BASE_KEYS = {"state", "today", "start", "end", "revision"}


class NativeLedger(Native):
    class DuplicateEntryError(Exception):
        pass

    def __init__(self):
        super().__init__()
        self.user_rules = {"Company": [{"doc": COMPANY, "applicable_for": None}]}
        self.roles[SUMMARY] = {"read": 1, "create": 1, "if_owner": {}}
        self.utils = SimpleNamespace(today=lambda: DATE, now_datetime=lambda: datetime(2026, 12, 22, 17))
        self.local = SimpleNamespace(request=SimpleNamespace(args={}))
        self.on_insert = None
        self.failed_insert = False

    def has_permission(self, doctype, *, ptype, user, ignore_share_permissions, doc=None):
        if ptype == "create":
            assert doctype == SUMMARY and user == self.session.user and ignore_share_permissions
            return self.roles[SUMMARY]["create"] == 1
        return super().has_permission(doctype, ptype=ptype, user=user,
                                      ignore_share_permissions=ignore_share_permissions, doc=doc)

    def _fields_readable(self, meta, fields, parenttype=None):
        if meta.name == SUMMARY:
            # Native Meta.get_field only describes declared DocFields.
            assert "name" not in fields
        return super()._fields_readable(meta, fields, parenttype)

    def get_meta(self, doctype):
        meta = super().get_meta(doctype)
        if doctype == SUMMARY:
            meta.links = {"company": "Company"}
        return meta

    def get_list(self, doctype, *, filters, order_by, limit_page_length, pluck=None, fields=None):
        if doctype != SUMMARY:
            return super().get_list(doctype, filters=filters, order_by=order_by,
                                    limit_page_length=limit_page_length, pluck=pluck)
        assert filters["company"] == COMPANY and order_by == "generation desc"

        def matches(row):
            for key, value in filters.items():
                if isinstance(value, list):
                    op, bound = value
                    if op == "<=" and row[key] > bound or op == ">=" and row[key] < bound:
                        return False
                elif row[key] != value:
                    return False
            return True

        rows = sorted(filter(matches, self.docs[SUMMARY].values()),
                      key=lambda row: row["generation"], reverse=True)
        return [{key: row[key] for key in fields} for row in rows[:limit_page_length]]

    def get_doc(self, doctype, name=None):
        if not isinstance(doctype, dict):
            doc = super().get_doc(doctype, name)
            if doctype == SUMMARY:
                for key in ("start_date", "end_date"):
                    doc[key] = datetime.fromisoformat(doc[key]).date()
            return doc
        native = self

        class NewDoc(dict):
            def insert(self, *, set_name):
                from clinic_ui.runtime.finance_publication import require_publication_insert
                require_publication_insert(self, native)
                self["name"] = set_name
                if native.on_insert:
                    hook, native.on_insert = native.on_insert, None
                    hook()
                if self["name"] in native.docs[SUMMARY]:
                    raise native.DuplicateEntryError
                if native.failed_insert:
                    raise RuntimeError("private controller error")
                native.docs[SUMMARY][self["name"]] = dict(self, owner=native.session.user, docstatus=0)

        return NewDoc(doctype)

    def savepoint(self, _name):
        pass

    def rollback(self, *, save_point):
        assert save_point


class Gateway:
    def __init__(self):
        self.frappe = NativeLedger()
        self.company = COMPANY
        self.now_role = "CAS"
        self.supplemental = PUBLISHER
        self.sid = "current-sid"
        self.no_store = self.redacted = False

    def setting(self, key):
        assert key == "clinic_ui_manager_finance_company"
        return self.company

    def csrf_token_valid(self, token):
        return token == "same-session-csrf"

    def mark_no_store(self):
        self.no_store = True

    def suppress_traceback(self):
        self.redacted = True

    def strip_message_channels(self):
        pass

    def deny(self):
        raise self.frappe.PermissionError("not permitted")

    def _fields_readable(self, *args, **kwargs):
        return self.frappe._fields_readable(*args, **kwargs)


@pytest.fixture
def ledger(monkeypatch):
    from clinic_ui.endpoints import manager_finance as rpc

    gateway = Gateway()

    def authorize(g, allowed, *, begun, strict_selection, include_roles):
        assert g is gateway and begun and g.no_store and g.redacted and strict_selection and include_roles
        if g.now_role not in allowed:
            g.deny()
        return (SimpleNamespace(epoch_secret=b"opaque revision secret"),
                SimpleNamespace(user=g.frappe.session.user, sid=g.sid),
                g.now_role, (g.supplemental,))

    monkeypatch.setattr(rpc.production_read, "authorize_if_selected", authorize)

    def read(method, start=None, end=None):
        gateway.now_role, gateway.supplemental = ("MGR", READER) if method == rpc.report else ("CAS", PUBLISHER)
        gateway.frappe.local.request.args = {} if start is None else {"start": start, "end": end}
        return method(gateway)

    def publish(preview, csrf="same-session-csrf"):
        gateway.now_role, gateway.supplemental = "CAS", PUBLISHER
        return rpc.publish(gateway, {key: preview[key] for key in ("start", "end", "revision")}, csrf)

    return gateway, rpc, read, publish


def test_publishes_aggregate_only_four_pair_cohort(ledger):
    gateway, rpc, read, publish = ledger
    native = gateway.frappe
    for index, amount in enumerate(("300", "480", "780", "1320")):
        invoice(native, f"private-invoice-{index}", EARLIER, amount=amount)
    payment(native, "cash-split", allocations=(("private-invoice-0", "200"), ("private-invoice-1", "100")),
            paid_amount="300", received_amount="300")
    for name, mode, allocation, amount in (
        ("cash-second", "Cash", (("private-invoice-0", "100"), ("private-invoice-1", "380")), "480"),
        ("cash-third", "Cash", (("private-invoice-2", "780"),), "780"),
        ("card", "Card", (("private-invoice-3", "1320"),), "1320"),
    ):
        payment(native, name, allocations=allocation, mode_of_payment=mode, paid_amount=amount, received_amount=amount)
    payment(native, "supplier", party_type="Supplier", payment_type="Pay")
    payment(native, "cancelled", docstatus=2)
    invoice(native, "cancelled-invoice", docstatus=2)

    preview = read(rpc.preview, EARLIER, DATE)
    assert set(preview) == BASE_KEYS and preview["state"] == "unpublished"
    assert not native.doc_calls or all(doctype == "Company" for doctype, _ in native.doc_calls)
    result = publish(preview)
    assert set(result) == BASE_KEYS and result["state"] == "ready" and result["revision"] != preview["revision"]
    assert len(native.docs[SUMMARY]) == 1
    native.doc_calls.clear()
    native.list_calls.clear()
    report = read(rpc.report, EARLIER, DATE)
    assert set(report) == BASE_KEYS | {"published_at", "currency", "days", "totals"}
    assert report["published_at"] == "2026-12-22T17:00:00"
    assert report["currency"] == "THB"
    assert report["totals"] == {
        "invoiced": "2880", "invoiced_count": 4, "received": "2880", "received_count": 4,
        "outstanding": "0", "outstanding_count": 0,
        "channels": [{"mode": "Card", "amount": "1320", "count": 1}, {"mode": "Cash", "amount": "1560", "count": 3}],
        "categories": [{"category": "consultation", "amount": "2880", "count": 4}],
        "transfer_accounts": [],
    }
    first, second = report["days"]
    assert (first["date"], first["invoiced"], first["received"]) == (EARLIER, "2880", "0")
    assert (second["date"], second["invoiced"], second["received"]) == (DATE, "0", "2880")
    assert not native.list_calls and {doctype for doctype, _ in native.doc_calls} == {"Company", SUMMARY}
    serialized = json.dumps(report)
    assert not any(text in serialized for text in (COMPANY, "cashier", "private-", *native.docs[SUMMARY]))


def test_reports_old_wire_buckets_without_rewriting_or_misattributing(ledger):
    gateway, rpc, read, publish = ledger
    native = gateway.frappe
    invoice(native, EARLIER, EARLIER)
    invoice(native)
    payment(native, "early-wire", EARLIER, allocations=((EARLIER, "10.10"),),
            mode_of_payment="Wire Transfer", paid_to="Old ledger", bank_account="Old bank")
    payment(native, mode_of_payment="Wire Transfer", paid_to="Old ledger", bank_account="Old bank")
    assert publish(read(rpc.preview, FIRST, DATE))["state"] == "ready"
    current = read(rpc.report, FIRST, DATE)
    account, = current["totals"]["transfer_accounts"]
    assert (account["count"], account["amount"]) == (2, "20.20")
    row, = native.docs[SUMMARY].values()
    days = json.loads(row["daily_buckets"])
    assert days[0].pop("transfer_accounts") == []
    assert len(days[1].pop("transfer_accounts")) == 1
    old_storage = row["daily_buckets"] = json.dumps(days)

    report = read(rpc.report, FIRST, DATE)
    empty, first, second = report["days"]
    assert empty["transfer_accounts"] == []
    assert first["transfer_accounts"] is report["totals"]["transfer_accounts"] is None
    assert report["totals"]["channels"] == [{"mode": "Wire Transfer", "count": 2, "amount": "20.20"}]
    account, = second["transfer_accounts"]
    assert (account["count"], account["amount"]) == (1, "10.10")
    assert read(rpc.report)["totals"]["transfer_accounts"] == [account]
    assert row["daily_buckets"] == old_storage


@pytest.mark.parametrize("invalid", ["amount", "count", "duplicates", "raw_label", "private_field", "without_wire"])
def test_transfer_projection_rejects_unreconciled_or_unsafe_persisted_detail(ledger, invalid):
    gateway, rpc, read, publish = ledger
    invoice(gateway.frappe)
    payment(gateway.frappe, mode_of_payment="Wire Transfer", paid_to="Ledger", bank_account="Bank")
    assert publish(read(rpc.preview))["state"] == "ready"
    row, = gateway.frappe.docs[SUMMARY].values()
    days = json.loads(row["daily_buckets"])
    accounts = days[0]["transfer_accounts"]
    if invalid == "duplicates":
        accounts.append(accounts[0].copy())
    elif invalid == "raw_label":
        accounts[0]["label"] = "Ledger 1234567890"
    elif invalid == "private_field":
        accounts[0]["payment"] = "private-receipt"
    elif invalid == "without_wire":
        days[0]["channels"][0]["mode"] = "Cash"
    else:
        accounts[0][invalid] = "0.01" if invalid == "amount" else 2
    row["daily_buckets"] = json.dumps(days)
    with pytest.raises(Native.PermissionError, match="not permitted"):
        read(rpc.report)


def test_no_merge_partial_then_stale_then_replacement(ledger):
    gateway, rpc, read, publish = ledger
    assert publish(read(rpc.preview))["state"] == "ready"
    partial = read(rpc.report, FIRST, DATE)
    assert set(partial) == BASE_KEYS and partial["state"] == "incomplete"
    assert publish(read(rpc.preview, FIRST, DATE))["state"] == "ready"
    original = read(rpc.report, FIRST, DATE)
    assert original["state"] == "ready" and original["totals"]["received"] == "0"
    invoice(gateway.frappe, amount="103.21", outstanding="103.21")
    assert publish(read(rpc.preview))["state"] == "ready"
    outdated = read(rpc.report, FIRST, DATE)
    assert set(outdated) == BASE_KEYS and outdated["state"] == "stale"
    assert outdated["revision"] != original["revision"]
    assert read(rpc.report)["totals"]["outstanding"] == "103.21"
    assert publish(read(rpc.preview, FIRST, DATE))["state"] == "ready"
    assert read(rpc.report, FIRST, DATE)["totals"]["invoiced"] == "103.21"
    assert len(gateway.frappe.docs[SUMMARY]) == 4


def test_stale_token_replay_and_failed_refresh_leave_existing_revision(ledger):
    gateway, rpc, read, publish = ledger
    first = read(rpc.preview)
    assert publish(first)["state"] == "ready"
    assert publish(first)["state"] == "stale"
    report = read(rpc.report)
    old = read(rpc.preview)
    invoice(gateway.frappe, currency="USD")
    assert publish(old)["state"] == "incomplete"
    assert read(rpc.report) == report
    del gateway.frappe.docs["Sales Invoice"]["inv"]
    gateway.frappe.failed_insert = True
    with pytest.raises(Native.PermissionError, match="not permitted"):
        publish(old)
    assert read(rpc.report) == report
    assert len(gateway.frappe.docs[SUMMARY]) == 1


def test_concurrent_previews_for_different_periods_cannot_both_append(ledger):
    gateway, rpc, read, publish = ledger
    first = read(rpc.preview, EARLIER, DATE)
    second = read(rpc.preview)
    results = []
    gateway.frappe.on_insert = lambda: results.append(publish(second))
    assert publish(first)["state"] == "stale"
    assert results[0]["state"] == "ready"
    assert len(gateway.frappe.docs[SUMMARY]) == 1
    assert read(rpc.report, EARLIER, DATE)["state"] == "incomplete"


def test_report_subsets_covering_publication_without_disjoint_revision_churn(ledger):
    gateway, rpc, read, publish = ledger
    invoice(gateway.frappe, amount="5.01")
    invoice(gateway.frappe, "yesterday", day=EARLIER, amount="9.02")
    assert publish(read(rpc.preview, EARLIER, DATE))["state"] == "ready"
    today = read(rpc.report)
    assert today["totals"]["invoiced"] == "5.01"
    assert [bucket["date"] for bucket in today["days"]] == [DATE]
    assert publish(read(rpc.preview, FIRST, FIRST))["state"] == "ready"
    assert read(rpc.report) == today


def test_report_rechecks_document_access_and_rejects_non_aggregate_bucket(ledger):
    gateway, rpc, read, publish = ledger
    assert publish(read(rpc.preview))["state"] == "ready"
    (name, row), = gateway.frappe.docs[SUMMARY].items()
    gateway.frappe.doc_denied.add((SUMMARY, name))
    with pytest.raises(Native.PermissionError, match="not permitted"):
        read(rpc.report)
    gateway.frappe.doc_denied.clear()
    days = json.loads(row["daily_buckets"])
    days[0]["patient"] = "private-patient"
    row["daily_buckets"] = json.dumps(days)
    with pytest.raises(Native.PermissionError, match="not permitted"):
        read(rpc.report)


def test_publish_revision_is_bound_to_preview_period_and_browser_session(ledger):
    gateway, rpc, read, publish = ledger
    preview = read(rpc.preview)
    assert publish(dict(preview, start=EARLIER))["state"] == "stale"
    gateway.sid = "changed-sid"
    assert publish(preview)["state"] == "stale"
    assert not gateway.frappe.docs[SUMMARY]


@pytest.mark.parametrize("scope", [[], [{"doc": "Other"}], [{"doc": COMPANY, "applicable_for": "Sales Invoice"}],
                                   [{"doc": COMPANY}, {"doc": "Other"}]])
def test_report_needs_exact_applicable_company_scope(ledger, scope):
    gateway, rpc, read, _ = ledger
    gateway.frappe.user_rules = {"Company": scope}
    with pytest.raises(Native.PermissionError):
        read(rpc.report)


@pytest.mark.parametrize("restriction", ["query-hook", "summary-permission"])
def test_report_denies_native_restrictions_that_can_hide_latest_snapshot(ledger, restriction):
    gateway, rpc, read, publish = ledger
    assert publish(read(rpc.preview))["state"] == "ready"
    if restriction == "query-hook":
        gateway.frappe.hooks["permission_query_conditions"] = {SUMMARY: ["hide_newest"]}
    else:
        gateway.frappe.user_rules[SUMMARY] = [{"doc": "older-snapshot", "applicable_for": SUMMARY}]
    with pytest.raises(Native.PermissionError):
        read(rpc.report)


@pytest.mark.parametrize("operation", ["report", "preview"])
def test_workspace_role_alone_cannot_read_or_publish(ledger, operation):
    gateway, rpc, _, _ = ledger
    gateway.now_role = "MGR" if operation == "report" else "CAS"
    gateway.supplemental = "ordinary workspace role"
    with pytest.raises(Native.PermissionError):
        getattr(rpc, operation)(gateway)


def test_publish_needs_native_authority_and_csrf(ledger):
    gateway, rpc, read, publish = ledger
    preview = read(rpc.preview)
    with pytest.raises(Native.PermissionError):
        publish(preview, csrf="wrong")
    gateway.frappe.roles[SUMMARY]["create"] = 0
    with pytest.raises(Native.PermissionError):
        publish(preview)
    gateway.frappe.roles[SUMMARY]["create"] = 1
    gateway.frappe.denied.add("Sales Invoice")
    with pytest.raises(Native.PermissionError):
        publish(preview)
    assert not gateway.frappe.docs[SUMMARY]


@pytest.mark.parametrize("args", [{"start": FIRST}, {"end": DATE}, {"start": DATE, "end": EARLIER},
                                 {"start": "2026-12-23", "end": "2026-12-23"},
                                 {"start": "2025-12-21", "end": DATE},
                                 {"start": "20261222", "end": DATE}, {"company": COMPANY}])
def test_report_rejects_bad_period_and_company_input(ledger, args):
    gateway, rpc, _, _ = ledger
    gateway.now_role, gateway.supplemental = "MGR", READER
    gateway.frappe.local.request.args = args
    with pytest.raises(Native.PermissionError):
        rpc.report(gateway)


@pytest.mark.parametrize("applicable_for", [None, "", "Company", SI, PE, REF, ITEM, SUMMARY, "Customer", "Unknown"])
def test_unsafe_bank_scope(ledger, applicable_for):
    gateway, rpc, read, publish = ledger
    native = gateway.frappe
    preview = read(rpc.preview)
    native.user_rules["Bank Account"] = [
        {"doc": "East", "applicable_for": "Bank Account"},
        {"doc": "West", "applicable_for": applicable_for},
    ]
    with pytest.raises(Native.PermissionError, match="not permitted"):
        read(rpc.preview)
    with pytest.raises(Native.PermissionError, match="not permitted"):
        publish(preview)
    assert not native.docs[SUMMARY]


@pytest.mark.parametrize("scope", [
    {"Customer": [{"doc": "customer", "applicable_for": SI}]},
    {"Unknown": [{"doc": "unknown", "applicable_for": None}]},
    {"Bank Account": "East"},
    {"Bank Account": []},
    {"Bank Account": ["East"]},
    {"Bank Account": [{"applicable_for": "Bank Account"}]},
    {"Bank Account": [{"doc": "East ", "applicable_for": "Bank Account"}]},
    {"Bank Account": [{"doc": "East\x00", "applicable_for": "Bank Account"}]},
    {"Bank Account": [{"doc": "East"}]},
    {"Bank Account": [{"doc": "East", "applicable_for": []}]},
])
def test_unknown_or_malformed_scope_fails_closed(ledger, scope):
    from clinic_ui.runtime.manager_finance import FinanceSummaryUnavailable, _prove_scope

    gateway, rpc, read, publish = ledger
    native = gateway.frappe
    preview = read(rpc.preview)
    native.user_rules.update(scope)
    with pytest.raises(FinanceSummaryUnavailable):
        _prove_scope(gateway, native.session.user, COMPANY)
    with pytest.raises(Native.PermissionError, match="not permitted"):
        read(rpc.preview)
    with pytest.raises(Native.PermissionError, match="not permitted"):
        publish(preview)
    assert not native.docs[SUMMARY]


@pytest.mark.parametrize("target", ["Company", SI, PE, REF, ITEM, SUMMARY])
def test_native_effective_bank_scope_denies_publication(ledger, monkeypatch, target):
    gateway, rpc, read, publish = ledger
    native = gateway.frappe
    bank_rules = native.user_rules["Bank Account"] = [{"doc": "East", "applicable_for": "Bank Account"}]
    preview = read(rpc.preview)
    original = native.get_allowed_docs_for_doctype

    def effective_filter(rules, doctype):
        if rules is bank_rules and doctype == target:
            return ["East"]
        return original(rules, doctype)

    monkeypatch.setattr(native, "get_allowed_docs_for_doctype", effective_filter)
    with pytest.raises(Native.PermissionError, match="not permitted"):
        read(rpc.preview)
    with pytest.raises(Native.PermissionError, match="not permitted"):
        publish(preview)
    assert not native.docs[SUMMARY]


def test_bank_only_publisher(ledger):
    gateway, rpc, read, publish = ledger
    native = gateway.frappe
    native.user_rules["Bank Account"] = [
        {"doc": name, "applicable_for": "Bank Account"} for name in ("East", "West")
    ]
    preview = read(rpc.preview)
    assert set(preview) == BASE_KEYS and preview["state"] == "unpublished"
    assert not native.list_calls and all(doctype == "Company" for doctype, _ in native.doc_calls)
    assert not native.docs[SUMMARY]
    invoice(native)
    payment(native, mode_of_payment="Wire Transfer", paid_to="private-ledger", bank_account="East")
    result = publish(preview)
    assert set(result) == BASE_KEYS and result["state"] == "ready"
    assert result["revision"] != preview["revision"]
    assert publish(preview)["state"] == "stale"
    assert len(native.docs[SUMMARY]) == 1
    row, = native.docs[SUMMARY].values()
    assert not any(name in row["daily_buckets"] for name in ("East", "West", "private-ledger"))
    native.doc_calls.clear()
    native.list_calls.clear()
    report = read(rpc.report)
    assert report["state"] == "ready" and report["totals"]["invoiced"] == "10.10"
    assert report["totals"]["received"] == "10.10" and report["totals"]["outstanding"] == "0"
    account, = report["totals"]["transfer_accounts"]
    assert (account["count"], account["amount"]) == (1, "10.10")
    assert not native.list_calls and {doctype for doctype, _ in native.doc_calls} == {"Company", SUMMARY}
    assert len(native.docs[SUMMARY]) == 1
    serialized = json.dumps((preview, result, report))
    assert not any(name in serialized for name in ("East", "West", "private-ledger"))


def test_bank_scope_changed_after_preview(ledger):
    gateway, rpc, read, publish = ledger
    native = gateway.frappe
    native.user_rules["Bank Account"] = [
        {"doc": name, "applicable_for": "Bank Account"} for name in ("East", "West")
    ]
    invoice(native)
    payment(native)
    preview = read(rpc.preview)
    assert preview["state"] == "unpublished"
    native.user_rules["Bank Account"] = [
        {"doc": name, "applicable_for": "Sales Invoice"} for name in ("East", "West")
    ]
    with pytest.raises(Native.PermissionError):
        publish(preview)
    assert not native.docs[SUMMARY]


@pytest.mark.parametrize("operation", ["preview", "publish"])
@pytest.mark.parametrize("rule", [
    pytest.param({"doc": COMPANY, "applicable_for": []}, id="list-target"),
    pytest.param({"doc": COMPANY, "applicable_for": False}, id="bool-target"),
    pytest.param({"doc": COMPANY, "applicable_for": 0}, id="int-target"),
    pytest.param({"doc": COMPANY, "applicable_for": {}}, id="mapping-target"),
    pytest.param({"doc": COMPANY, "applicable_for": f"{SI}\x00"}, id="control-in-target"),
    pytest.param({"doc": f"{COMPANY}\x00", "applicable_for": SI}, id="control-in-doc"),
])
def test_malformed_company_scope_denied_with_valid_bank_scope(ledger, operation, rule):
    gateway, rpc, read, publish = ledger
    native = gateway.frappe
    native.user_rules["Bank Account"] = [{"doc": "East", "applicable_for": "Bank Account"}]
    preview = read(rpc.preview)
    assert preview["state"] == "unpublished"
    native.user_rules["Company"].append(rule)
    with pytest.raises(Native.PermissionError, match="not permitted"):
        if operation == "preview":
            read(rpc.preview)
        else:
            publish(preview)
    assert not native.docs[SUMMARY]


def test_native_summary_permissions_and_mutation_controller(monkeypatch):
    path = (Path(__file__).parents[2] / "clinic_ui/clinic_ui/doctype/clinic_financial_summary"
            / "clinic_financial_summary.json")
    assert path.is_file(), "native aggregate DocType missing"
    schema = json.loads(path.read_text())
    assert not schema.get("allow_rename") and not schema.get("allow_import")
    company = next(field for field in schema["fields"] if field["fieldname"] == "company")
    assert company["fieldtype"] == "Link" and company["options"] == "Company"
    assert company["reqd"] and not company.get("ignore_user_permissions")
    rights = {"select", "read", "write", "create", "delete", "report", "export", "print", "email",
              "share", "submit", "cancel", "amend", "import", "if_owner", "mask"}
    assert all(rights <= row.keys() for row in schema["permissions"]), "do not inherit native DocPerm defaults"
    assert {row["role"]: {key for key in rights if row.get(key)} for row in schema["permissions"]} == {
        PUBLISHER: {"read", "create"}, READER: {"read"},
    }

    monkeypatch.setitem(sys.modules, "frappe", SimpleNamespace(PermissionError=Native.PermissionError))
    monkeypatch.setitem(sys.modules, "frappe.model.document", SimpleNamespace(Document=object))
    name = "clinic_ui.clinic_ui.doctype.clinic_financial_summary.clinic_financial_summary"
    controller = importlib.import_module(name)
    try:
        doc = controller.ClinicFinancialSummary()
        # Generic API flags cannot impersonate the server-owned document.
        doc.flags = SimpleNamespace(in_insert=True, publication=True)
        for method in ("before_insert", "before_save", "on_trash", "before_rename"):
            with pytest.raises(Native.PermissionError):
                getattr(doc, method)()
    finally:
        monkeypatch.delitem(sys.modules, name)
