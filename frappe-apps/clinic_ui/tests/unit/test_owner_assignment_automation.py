import hashlib
import re
from types import SimpleNamespace

import pytest


class RuleConnection:
    def __init__(self):
        self.current = {}
        self.snapshot = {}
        self.unsafe_engine = False
        self.failed_scan = False
        self.no_index = False
        self.read_committed = False
        self.database = "_test_site"
        self.calls = []

    def cursor(self):
        return self

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if sql.startswith("SELECT @@SESSION.tx_isolation"):
            self.rows = [("READ-COMMITTED" if self.read_committed else "REPEATABLE-READ", 0, 1)]
        elif sql == "SELECT DATABASE()":
            self.rows = [(self.database,)]
        elif "information_schema.TABLES" in sql:
            self.rows = [("BASE TABLE", "MyISAM" if self.unsafe_engine else "InnoDB")]
        elif "information_schema.COLUMNS" in sql:
            self.rows = [(field, "tinyint" if i == 1 else "varchar") for i, field in enumerate(params[1:])]
        elif "information_schema.STATISTICS" in sql:
            self.rows = [] if self.no_index else [(0, 1, "name", None, "BTREE", "A")]
        elif "FORCE INDEX (PRIMARY)" in sql:
            if self.failed_scan:
                raise PermissionError("unavailable rule scan")
            table = sql.split(" FROM `", 1)[1].split("`", 1)[0]
            source = self.current if sql.endswith("LOCK IN SHARE MODE NOWAIT") else self.snapshot
            self.rows = source.get(table, [])
        else:
            raise AssertionError(f"unexpected query: {sql}")

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return self.rows

    def close(self):
        pass


@pytest.fixture
def runtime(monkeypatch):
    from clinic_ui.runtime import owner_assignment_automation as policy

    connection = RuleConnection()
    client_cache = {}
    hashed_cache = {}
    frappe = SimpleNamespace(
        db=SimpleNamespace(_conn=connection), conf={"db_type": "mariadb", "db_name": "_test_site"},
        client_cache=SimpleNamespace(get_value=client_cache.get),
        cache=SimpleNamespace(hget=lambda name, key: hashed_cache.get((name, key))),
    )
    monkeypatch.setattr(policy, "_pinned_runtime", lambda frappe: True)
    return SimpleNamespace(
        policy=policy, cn=connection, frappe=frappe, client=client_cache, hashed=hashed_cache,
        safe=lambda: policy.configured_user_automation_safe(frappe, connection),
    )


def test_locks_current_ranges_and_checks_snapshot_even_if_inactive_or_unrelated(runtime):
    runtime.cn.current["tabWebhook"] = [
        ("patient", 1, "Patient", "on_update"),
        ("off", 0, "User", "on_update"),
    ]
    runtime.cn.current["tabServer Script"] = [
        ("off", 1, "User", "DocType Event", "Before Save"),
        ("insert-only", 0, "User", "DocType Event", "After Insert"),
    ]
    assert runtime.safe()
    scans = [sql for sql, _ in runtime.cn.calls if "FORCE INDEX" in sql]
    assert len(scans) == 14
    assert sum(sql.endswith("LOCK IN SHARE MODE NOWAIT") for sql in scans) == 7


@pytest.mark.parametrize("table,active_rule", [
    ("tabServer Script", ("new", 0, "User", "DocType Event", "Before Save")),
    ("tabServer Script", ("new", 0, "User", "Permission Query", None)),
    ("tabWebhook", ("new", 1, "User", "on_update")),
    ("tabNotification", ("new", 1, "DocShare", "New", None)),
    ("tabWorkflow", ("new", 1, "Version")),
    ("tabAssignment Rule", ("new", 0, "Notification Settings")),
    ("tabMilestone Tracker", ("new", 0, "Comment")),
    ("tabAutomation Flow", ("new", 1, "User", "Field Value Changed")),
    ("tabNotification", ("new", 1, "*", "Save", None)),
    ("tabNotification", ("new", 1, "User", "Unknown event", None)),
])
def test_active_rule_enabled_after_preview_denies_even_if_snapshot_empty(runtime, table, active_rule):
    assert runtime.safe()
    runtime.cn.current[table] = [active_rule]
    assert not runtime.safe()


def test_snapshot_that_can_regenerate_stale_rule_denies(runtime):
    runtime.cn.snapshot["tabWorkflow"] = [("obsolete", 1, "User")]
    assert not runtime.safe()


@pytest.mark.parametrize("key,value", [
    ("server_script_map", {"User": {"Before Save": ["obsolete"]}}),
    ("server_script_map", {"permission_query": {"DocShare": "obsolete"}}),
    ("webhooks", {"Version": [{"webhook_docevent": "on_update"}]}),
    ("notifications::User", [{"event": "Method", "method": "before_save"}]),
    ("assignment_rule_map::User", [{"name": "obsolete"}]),
    ("assignment_rule_map::due_date_rules_for_User", [{"name": "obsolete"}]),
    ("milestone_tracker_map::User", [{"name": "obsolete"}]),
    ("automations::User", [{"trigger_type": "Doc Updated"}]),
])
def test_stale_runtime_dispatch_cache_is_not_a_database_absence_proof(runtime, key, value):
    runtime.client[key] = value
    assert not runtime.safe()


def test_stale_workflow_cache_denies(runtime):
    runtime.hashed[("workflow", "User")] = "old-active-workflow"
    assert not runtime.safe()


@pytest.mark.parametrize("failure", ["unsafe_engine", "failed_scan", "no_index", "read_committed"])
def test_unproven_lock_or_metadata_denies(runtime, failure):
    setattr(runtime.cn, failure, True)
    assert not runtime.safe()


def test_scan_cap_denies_even_unrelated_rows(runtime):
    runtime.cn.current["tabWorkflow"] = [
        (str(index), 0, "Patient") for index in range(runtime.policy._RULE_CAP + 1)
    ]
    assert not runtime.safe()


def test_connection_switch_denies_without_inspecting_other_connection(runtime):
    runtime.frappe.db._conn = RuleConnection()
    assert not runtime.safe()
    assert not runtime.cn.calls


def test_wrong_database_denies_without_scanning_its_rules(runtime):
    runtime.cn.database = "_another_site"
    assert not runtime.safe()
    assert not any("FORCE INDEX" in sql for sql, _ in runtime.cn.calls)


@pytest.mark.parametrize("change,expected", [
    ("deployed_shape", True),
    ("unknown_hook", False),
    ("additional_hook", False),
    ("effective_cache_drift", False),
    ("override", False),
    ("source_drift", False),
    ("non_user_share", False),
])
def test_pins_only_the_deployed_user_self_share_hook(tmp_path, monkeypatch, change, expected):
    from clinic_ui.runtime import owner_assignment_automation as policy

    photo_module = "clinic_photos.access.share"
    hook = f"{photo_module}.validate_docshare"
    photos_file = tmp_path / "share.py"
    photos_file.write_text("reviewed photo validator")
    photo_handler = lambda doc, method: None
    modules = {photo_module: SimpleNamespace(
        __file__=str(photos_file), validate_docshare=photo_handler,
    )}
    events = {"DocShare": {"validate": [hook]}}
    effective = events
    overrides = {}
    doctype = "User"
    monkeypatch.setattr(policy, "_hook_graph", lambda frappe: {})
    monkeypatch.setattr(policy, "_SOURCE_SHA256", {})
    monkeypatch.setattr(
        policy, "_DOCSHARE_HOOK_SHA256", hashlib.sha256(photos_file.read_bytes()).hexdigest(),
        raising=False,
    )
    monkeypatch.setattr(policy.importlib, "import_module", modules.__getitem__)
    if change == "unknown_hook":
        events["DocShare"]["validate"] = ["other.docshare_validator"]
    elif change == "additional_hook":
        events["DocShare"]["validate"].append("other.docshare_validator")
    elif change == "effective_cache_drift":
        effective = {}
    elif change == "override":
        overrides = {"DocShare": ["other.DocShare"]}
    elif change == "source_drift":
        photos_file.write_text("unexpected validator")
    elif change == "non_user_share":
        doctype = "Clinic Photo"
    frappe = SimpleNamespace(
        get_hooks=lambda key, default: {"doc_events": events, "override_doctype_class": overrides}
        .get(key, default),
        get_doc_hooks=lambda: effective,
        get_attr=lambda path: photo_handler,
    )
    options = {"doctype": doctype} if change == "non_user_share" else {}
    assert policy._pinned_runtime(frappe, **options) is expected


def test_webhook_pin_is_reviewed_package_dispatcher_not_doctype_controller():
    from clinic_ui.runtime import owner_assignment_automation as policy

    assert policy._SOURCE_SHA256["integrations.doctype.webhook"] == (
        "645a562a68282ae57b25dde88022da28b701c4a9c5bbc265854031896a027a7b"
    )
    assert "integrations.doctype.webhook.webhook" not in policy._SOURCE_SHA256


def test_dispatcher_pins_are_lowercase_sha256():
    from clinic_ui.runtime import owner_assignment_automation as policy

    pins = (*policy._SOURCE_SHA256.values(), policy._DOCSHARE_HOOK_SHA256)
    assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in pins)
